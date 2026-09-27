# RadioTerminal - multi-mode digital HF terminal
# Copyright (C) 2026 Steinar Aanesland (LA5VNA) and contributors.
# Portions ported from fldigi and other GPL-licensed projects; upstream
# authorship is noted per file and in README.md.
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version. This program is distributed WITHOUT ANY WARRANTY; without even the
# implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.
# See the GNU General Public License (LICENSE) for details.

"""
fec_viterbi.py - Viterbi (K=7, R=1/2) FEC for generic FEC/ARQ use.

Implements:
- ViterbiK7R12: byte-oriented codec used by fec_arq.py
- ViterbiFecHandler: BlockFECBase adapter (symbols in/out)

Optimisations over the original implementation:
- Flat trellis arrays with pre-computed ±1 branch signs: eliminates
  per-step tuple unpacking and conditionals in the forward pass.
- Unrolled inner input-bit loop (u=0/1) to halve Python loop overhead.
- _decode_from_llr() accepts pre-computed LLR directly, enabling
  LLR-level soft-combining of repeat blocks in ViterbiFecHandler.
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Tuple

from fec_api import BlockFECBase

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


def _bytes_to_bits(data: List[int]) -> List[int]:
    out: List[int] = []
    for b in (data or []):
        v = int(b) & 0xFF
        for i in range(7, -1, -1):
            out.append((v >> i) & 1)
    return out


def _bits_to_bytes(bits: List[int]) -> List[int]:
    out: List[int] = []
    cur = 0
    cnt = 0
    for b in (bits or []):
        cur = (cur << 1) | (int(b) & 1)
        cnt += 1
        if cnt == 8:
            out.append(cur & 0xFF)
            cur = 0
            cnt = 0
    if cnt:
        out.append((cur << (8 - cnt)) & 0xFF)
    return out


def _bits_to_symbols(bits: List[int], bits_per_symbol: int, n_symbols: int) -> List[int]:
    bps = max(1, int(bits_per_symbol))
    target_bits = int(n_symbols) * bps
    bb = [int(x) & 1 for x in (bits or [])]
    if len(bb) < target_bits:
        bb += [0] * (target_bits - len(bb))
    else:
        bb = bb[:target_bits]
    out: List[int] = []
    for i in range(0, target_bits, bps):
        v = 0
        for j in range(bps):
            v = (v << 1) | bb[i + j]
        out.append(v)
    return out


def _symbols_to_bits(symbols: List[int], bits_per_symbol: int, n_bits: int) -> List[int]:
    bps = max(1, int(bits_per_symbol))
    out: List[int] = []
    mask = (1 << bps) - 1
    for s in (symbols or []):
        v = int(s) & mask
        for i in range(bps - 1, -1, -1):
            out.append((v >> i) & 1)
    if len(out) < n_bits:
        out += [0] * (n_bits - len(out))
    return out[:n_bits]


class ViterbiK7R12:
    """Convolutional code K=7, rate 1/2, generators (171,133) octal."""

    # 3 payload bytes -> 24 info bits + 6 tail -> 30 input bits -> 60 coded bits
    data_bytes_per_block = 3
    term_bits = 6
    coded_bits_per_block = 60
    coded_bytes_per_block = 8  # 60 bits packed into 8 bytes (4 pad bits)

    def __init__(
        self,
        g0: int = 0o171,
        g1: int = 0o133,
        llr_scale: float = 4.0,
    ):
        self.g0 = int(g0)
        self.g1 = int(g1)
        self.mem = 6
        self.num_states = 1 << self.mem
        self.llr_scale = float(llr_scale)

        self.min_reencode_match = 0.75
        self.min_reencode_match_locked = 0.58
        self.min_reencode_match_tail = 0.45

        self._next_state = [[0, 0] for _ in range(self.num_states)]
        self._out_bits = [[(0, 0), (0, 0)] for _ in range(self.num_states)]

        self._tns: List[int] = [0] * (self.num_states * 2)
        self._tb0: List[float] = [0.0] * (self.num_states * 2)
        self._tb1: List[float] = [0.0] * (self.num_states * 2)

        self._build_trellis()

    @staticmethod
    def _parity(x: int) -> int:
        try:
            return int(x.bit_count() & 1)
        except Exception:  # pragma: no cover
            return int(bin(x).count("1") & 1)

    def _build_trellis(self) -> None:
        ns = self.num_states
        for s in range(ns):
            for u in (0, 1):
                reg = ((int(u) & 1) << self.mem) | int(s)
                b0 = self._parity(reg & self.g0)
                b1 = self._parity(reg & self.g1)
                next_s = reg >> 1
                self._next_state[s][u] = next_s
                self._out_bits[s][u] = (b0, b1)

        for s in range(ns):
            for u in (0, 1):
                idx = (s << 1) | u
                self._tns[idx] = self._next_state[s][u]
                b0, b1 = self._out_bits[s][u]
                self._tb0[idx] = 1.0 if b0 == 0 else -1.0
                self._tb1[idx] = 1.0 if b1 == 0 else -1.0

    @staticmethod
    def _interleave_perm(n: int, depth: int) -> List[int]:
        d = max(1, int(depth))
        cols = int(math.ceil(float(n) / float(d)))
        perm: List[int] = []
        for c in range(cols):
            for r in range(d):
                i = r * cols + c
                if i < n:
                    perm.append(i)
        if len(perm) != n:
            return list(range(n))
        return perm

    def _encode_bits(self, info_bits: List[int], terminate: bool = True) -> List[int]:
        bits = [int(b) & 1 for b in (info_bits or [])]
        if terminate:
            bits = bits + [0] * self.term_bits
        s = 0
        out: List[int] = []
        for u in bits:
            b0, b1 = self._out_bits[s][u]
            out.append(int(b0))
            out.append(int(b1))
            s = self._next_state[s][u]
        return out

    def _pick_llr_scale(self, snr_db: Optional[float]) -> float:
        base = float(self.llr_scale)
        if config is None or snr_db is None:
            return base
        try:
            weak_th = float(config.FEC_SNR_THRESHOLD_WEAK)
            strong_th = float(config.FEC_SNR_THRESHOLD_STRONG)
            weak_scale = float(config.FEC_VITERBI_LLR_SCALE_WEAK)
            strong_cfg = config.FEC_VITERBI_LLR_SCALE_STRONG
            strong_scale = float(strong_cfg) if strong_cfg is not None else base
        except Exception:
            return base
        if snr_db < weak_th:
            return weak_scale
        if snr_db > strong_th:
            return strong_scale
        return base

    # -- Decoder --------------------------------------------------------------

    def _bits_conf_to_llr(
        self,
        coded_bits: List[int],
        conf_bits: Optional[List[float]],
        snr_db: Optional[float],
    ) -> List[float]:
        """Convert hard coded bits + per-bit confidence to LLR vector."""
        n2 = len(coded_bits) if coded_bits else 0
        n2 = n2 - (n2 % 2)
        if n2 <= 0:
            return []

        cb = coded_bits
        if conf_bits is None:
            conf = [0.6] * n2
        else:
            conf = [max(0.05, min(1.0, float(c))) for c in conf_bits[:n2]]
            if len(conf) < n2:
                conf += [0.6] * (n2 - len(conf))

        llr_scale = self._pick_llr_scale(snr_db)
        llr = [0.0] * n2
        for i in range(n2):
            sign = 1.0 if (int(cb[i]) & 1) == 0 else -1.0
            llr[i] = sign * llr_scale * conf[i]
        return llr

    def _decode_from_llr(
        self,
        llr: List[float],
        terminated: bool = True,
    ) -> Tuple[List[int], float]:
        """Viterbi decode from pre-computed LLR values.

        Uses flat trellis arrays with unrolled input-bit loop.
        Positive LLR = bit more likely 0; negative = more likely 1.
        """
        if not llr:
            return [], -1e30
        n = len(llr) // 2
        if n <= 0:
            return [], -1e30

        neg_inf = -1e30
        neg_inf_half = neg_inf * 0.5
        num_states = self.num_states
        tns = self._tns
        tb0 = self._tb0
        tb1 = self._tb1

        pm = [neg_inf] * num_states
        pm[0] = 0.0
        prev_state = [[0] * num_states for _ in range(n)]
        prev_in = [[0] * num_states for _ in range(n)]

        for t in range(n):
            l0 = float(llr[2 * t])
            l1 = float(llr[2 * t + 1])
            new_pm = [neg_inf] * num_states
            ps_t = prev_state[t]
            pi_t = prev_in[t]

            for s in range(num_states):
                base = pm[s]
                if base <= neg_inf_half:
                    continue
                idx = s << 1

                ns0 = tns[idx]
                score0 = base + l0 * tb0[idx] + l1 * tb1[idx]
                if score0 > new_pm[ns0]:
                    new_pm[ns0] = score0
                    ps_t[ns0] = s
                    pi_t[ns0] = 0

                idx1 = idx | 1
                ns1 = tns[idx1]
                score1 = base + l0 * tb0[idx1] + l1 * tb1[idx1]
                if score1 > new_pm[ns1]:
                    new_pm[ns1] = score1
                    ps_t[ns1] = s
                    pi_t[ns1] = 1

            pm = new_pm

        end_state = (
            0
            if terminated
            else max(range(num_states), key=lambda s: pm[s])
        )
        if pm[end_state] <= neg_inf_half:
            return [], -1e30

        uhat = [0] * n
        s = end_state
        for t in range(n - 1, -1, -1):
            uhat[t] = prev_in[t][s]
            s = prev_state[t][s]

        if terminated and len(uhat) >= self.term_bits:
            uhat = uhat[: len(uhat) - self.term_bits]
        return uhat, float(pm[end_state])

    def _decode_bits(
        self,
        coded_bits: List[int],
        conf_bits: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        terminated: bool = True,
    ) -> Tuple[List[int], float]:
        if not coded_bits:
            return [], -1e30
        llr = self._bits_conf_to_llr(coded_bits, conf_bits, snr_db)
        if not llr:
            return [], -1e30
        return self._decode_from_llr(llr, terminated=terminated)

    # -- Public byte-oriented encode / decode ---------------------------------

    def encode(self, data_bytes: List[int]) -> List[int]:
        data = [int(b) & 0xFF for b in (data_bytes or [])]
        bpb = int(self.data_bytes_per_block)
        pad = (-len(data)) % bpb
        if pad:
            data += [0] * pad

        out: List[int] = []
        for i in range(0, len(data), bpb):
            blk = data[i : i + bpb]
            bits = _bytes_to_bits(blk)
            coded = self._encode_bits(bits, terminate=True)
            out.extend(_bits_to_bytes(coded))
        return out

    def decode(
        self,
        enc_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        fec = [int(b) & 0xFF for b in (enc_bytes or [])]
        cbpb = int(self.coded_bytes_per_block)
        out: List[int] = []
        n = len(fec) - (len(fec) % cbpb)
        for i in range(0, n, cbpb):
            blk = fec[i : i + cbpb]
            bits64 = _bytes_to_bits(blk)
            coded = bits64[: self.coded_bits_per_block]
            cblk = None
            if conf is not None and len(conf) >= (i + cbpb):
                cblk = [max(0.05, min(1.0, float(x))) for x in conf[i : i + cbpb]]
            conf_bits = None
            if cblk is not None:
                conf_bits = []
                for c in cblk:
                    conf_bits.extend([c] * 8)
                conf_bits = conf_bits[: self.coded_bits_per_block]
            info_bits, _pm = self._decode_bits(
                coded, conf_bits=conf_bits, snr_db=snr_db, terminated=True
            )
            if len(info_bits) < (self.data_bytes_per_block * 8):
                continue
            info_bits = info_bits[: (self.data_bytes_per_block * 8)]
            reenc = self._encode_bits(info_bits, terminate=True)
            match = 0
            for a, b in zip(reenc, coded):
                if int(a) == int(b):
                    match += 1
            ratio = (float(match) / float(len(reenc))) if reenc else 0.0
            if ratio < self.min_reencode_match:
                continue
            out.extend(_bits_to_bytes(info_bits))
        return out


class ViterbiFecHandler(BlockFECBase):
    """Adapter: 3 payload bytes -> Viterbi K=7 R=1/2 -> symbols.

    When repeat_blocks > 1, decode_block performs LLR-level soft-combining
    across all repeats before a single Viterbi pass.  This is optimal for
    AWGN and near-optimal for fading (~3 dB gain per doubling of repeats
    compared to hard-decision pick-best).
    """

    name = "viterbi_k7_r12"
    display_name = "VITERBI"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = True
    prelock_ascii_min = 0.60
    locked_ascii_min = 0.40
    trim_trailing_nuls = False
    trim_noise_prefix = True
    tail_max_blocks = 3
    tail_min_reencode_match = 0.40
    tail_min_printable_ratio = 0.30
    tail_ascii_min = None
    is_walsh = False

    def __init__(
        self,
        bits_per_symbol: int = 3,
        interleave_depth: int = 8,
        repeat_blocks: int = 2,
    ):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = ViterbiK7R12()
        self.bytes_per_block = 3
        self.info_bits = self.bytes_per_block * 8
        self.coded_bits = int((self.info_bits + self.codec.term_bits) * 2)  # 60
        self._base_symbols_per_block = int(
            math.ceil(float(self.coded_bits) / float(max(1, self.bits_per_symbol)))
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = int(
            self._base_symbols_per_block * self.repeat_blocks
        )
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self.codec._interleave_perm(
            self._base_symbols_per_block, self.interleave_depth
        )

        self.min_reencode_match = 0.75
        self.min_reencode_match_locked = 0.58
        self.min_reencode_match_tail = 0.45
        self.min_reencode_match_disagree = 0.90

        self.min_block_metric = 0.35

    # -- Symbol interleaving --------------------------------------------------

    def _interleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        out = [0] * len(syms)
        for i, v in enumerate(syms):
            out[self._ilv_perm[i]] = int(v) & 0xFF
        return out

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self._base_symbols_per_block:
            return conf
        out = [0.5] * len(conf)
        for i, v in enumerate(conf):
            out[self._ilv_perm[i]] = float(v)
        return out

    # -- Encode ---------------------------------------------------------------

    def encode_block(self, data_block: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (data_block or [])][: self.bytes_per_block]
        if len(blk) < self.bytes_per_block:
            blk += [0] * (self.bytes_per_block - len(blk))
        bits = _bytes_to_bits(blk)
        coded = self.codec._encode_bits(bits, terminate=True)
        base_syms = _bits_to_symbols(
            coded, self.bits_per_symbol, self._base_symbols_per_block
        )
        base_syms = self._interleave_symbols(base_syms)
        if self.repeat_blocks <= 1:
            return list(base_syms)
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base_syms)
        return out

    # -- Decode ---------------------------------------------------------------

    def _extract_rep_llr(
        self,
        syms: List[int],
        conf: Optional[List[float]],
        rep: int,
        snr_db: Optional[float],
    ) -> Tuple[List[int], List[float]]:
        """Extract coded bits + LLR for one repeat copy."""
        s0 = rep * self._base_symbols_per_block
        s1 = s0 + self._base_symbols_per_block
        part_syms = self._deinterleave_symbols(syms[s0:s1])
        part_conf = self._deinterleave_conf(
            conf[s0:s1] if conf is not None else None
        )

        conf_bits: Optional[List[float]] = None
        if part_conf is not None:
            conf_bits = []
            for c in part_conf:
                cc = max(0.05, min(1.0, float(c)))
                conf_bits.extend([cc] * self.bits_per_symbol)
            conf_bits = conf_bits[: self.coded_bits]

        coded = _symbols_to_bits(part_syms, self.bits_per_symbol, self.coded_bits)
        llr = self.codec._bits_conf_to_llr(coded, conf_bits, snr_db)
        return coded, llr

    def _score_bits(self, info_bits: List[int], ref_coded: List[int]) -> float:
        """Re-encode and compare to received coded bits."""
        reenc = self.codec._encode_bits(info_bits, terminate=True)
        match = sum(1 for a, b in zip(reenc, ref_coded) if int(a) == int(b))
        return (float(match) / float(len(reenc))) if reenc else 0.0

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        sym_mask = (1 << self.bits_per_symbol) - 1
        syms = [int(s) & sym_mask for s in (symbols_block or [])]
        if len(syms) < self.symbols_per_block:
            syms += [0] * (self.symbols_per_block - len(syms))
        syms = syms[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            else:
                conf = conf[: self.symbols_per_block]

        # -- Collect per-repeat coded bits and LLRs ---------------------------
        rep_coded: List[List[int]] = []
        rep_llr: List[List[float]] = []
        rep_decoded: List[Optional[List[int]]] = []

        best_bits: Optional[List[int]] = None
        best_score = -1.0

        for rep in range(self.repeat_blocks):
            coded, llr = self._extract_rep_llr(syms, conf, rep, snr_db)
            rep_coded.append(coded)
            rep_llr.append(llr)

            info_bits, _pm = self.codec._decode_from_llr(llr, terminated=True)
            if len(info_bits) >= self.info_bits:
                info_bits = info_bits[: self.info_bits]
                ratio = self._score_bits(info_bits, coded)
                rep_decoded.append(
                    _bits_to_bytes(info_bits)[: self.bytes_per_block]
                )
                if ratio > best_score:
                    best_score = ratio
                    best_bits = info_bits
            else:
                rep_decoded.append(None)

        # -- LLR soft-combine across all repeats ------------------------------
        if self.repeat_blocks > 1 and len(rep_llr) >= 2:
            n_llr = len(rep_llr[0])
            combined = [0.0] * n_llr
            for rl in rep_llr:
                for i in range(n_llr):
                    combined[i] += rl[i]

            info_c, _pm_c = self.codec._decode_from_llr(
                combined, terminated=True
            )
            if len(info_c) >= self.info_bits:
                info_c = info_c[: self.info_bits]
                combined_hard = [
                    0 if combined[i] >= 0.0 else 1 for i in range(n_llr)
                ]
                ratio_c = self._score_bits(info_c, combined_hard)
                if ratio_c > best_score:
                    best_score = ratio_c
                    best_bits = info_c

        # -- Confidence-weighted bit voting (complementary to LLR combine) ----
        if self.repeat_blocks > 1 and len(rep_coded) >= 2:
            voted_bits: List[int] = []
            voted_conf: List[float] = []
            for i in range(self.coded_bits):
                w0 = 0.0
                w1 = 0.0
                for rep_idx in range(len(rep_coded)):
                    b = int(rep_coded[rep_idx][i]) & 1
                    w = abs(rep_llr[rep_idx][i]) if i < len(rep_llr[rep_idx]) else 1.0
                    if b == 0:
                        w0 += w
                    else:
                        w1 += w
                total = w0 + w1
                if w0 >= w1:
                    voted_bits.append(0)
                    rel = (w0 / total) if total > 0.0 else 0.5
                else:
                    voted_bits.append(1)
                    rel = (w1 / total) if total > 0.0 else 0.5
                voted_conf.append(max(0.05, min(1.0, rel)))
            info_v, _pm_v = self.codec._decode_bits(
                voted_bits, conf_bits=voted_conf, snr_db=snr_db, terminated=True
            )
            if len(info_v) >= self.info_bits:
                info_v = info_v[: self.info_bits]
                ratio_v = self._score_bits(info_v, voted_bits)
                if ratio_v > best_score:
                    best_score = ratio_v
                    best_bits = info_v

        if best_bits is None or best_score < self.min_reencode_match:
            return []

        # Repeat agreement check (unchanged logic).
        if self.repeat_blocks >= 2:
            valid_reps = [d for d in rep_decoded if d is not None]
            if len(valid_reps) >= 2:
                repeats_agree = all(
                    r == valid_reps[0] for r in valid_reps[1:]
                )
                if (
                    not repeats_agree
                    and best_score < self.min_reencode_match_disagree
                ):
                    return []

        out = _bits_to_bytes(best_bits)
        return out[: self.bytes_per_block]

    def block_metric(
        self,
        symbols_block: List[int],
        bits_per_symbol: int = 3,
        **kwargs: Any,
    ) -> float:
        """Repeat-correlation sync discriminator.

        For a correctly-aligned block the repeated symbol copies are identical
        (modulo channel noise), giving correlation close to 1.0.  A mis-aligned
        block spans two original blocks, so the repeats contain different data
        and correlate near chance level (1/num_tones ~ 0.125 for 8 tones).
        """
        _ = kwargs
        if self.repeat_blocks < 2:
            return 1.0
        sym_mask = (1 << self.bits_per_symbol) - 1
        syms = [int(s) & sym_mask for s in (symbols_block or [])]
        base = self._base_symbols_per_block
        if len(syms) < base * 2:
            return 0.0

        best_corr = 0.0
        n_reps = min(self.repeat_blocks, len(syms) // base)
        for i in range(n_reps):
            for j in range(i + 1, n_reps):
                rep_i = syms[i * base : (i + 1) * base]
                rep_j = syms[j * base : (j + 1) * base]
                match = sum(1 for a, b in zip(rep_i, rep_j) if a == b)
                corr = float(match) / float(base)
                if corr > best_corr:
                    best_corr = corr
        return best_corr


# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True
