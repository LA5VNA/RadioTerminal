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
fec_turbo.py - Turbo-like FEC codec for Olivia and generic FEC/ARQ use.

Implements:
- TurboCodec: byte-oriented codec used by fec_arq.py
- TurboFecHandler: Olivia BlockFECBase adapter (symbols in/out)

Design goals:
- Pure Python (no optional external dependencies)
- Stable block sizes for streaming use
- Soft-decision support via confidence values
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Tuple

from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf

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


def _qpp_interleaver(n: int) -> List[int]:
    n = max(1, int(n))
    if n == 1:
        return [0]

    candidates: List[Tuple[int, int]] = [
        (3, 10),
        (5, 8),
        (7, 12),
        (11, 18),
        (13, 20),
        (17, 26),
    ]
    for f1, f2 in candidates:
        perm = [((f1 * i) + (f2 * i * i)) % n for i in range(n)]
        if len(set(perm)) == n:
            return perm

    for step in range(3, n, 2):
        if math.gcd(step, n) == 1:
            return [(i * step) % n for i in range(n)]

    return list(range(n - 1, -1, -1))


def _invert_perm(perm: List[int]) -> List[int]:
    inv = [0] * len(perm)
    for i, p in enumerate(perm):
        inv[int(p)] = int(i)
    return inv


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


class _RSC4State:
    """Recursive systematic convolutional constituent code (memory=2)."""

    def __init__(self):
        self.num_states = 4
        self._next = [[0, 0] for _ in range(self.num_states)]
        self._parity = [[0, 0] for _ in range(self.num_states)]
        self._build_trellis()

    @staticmethod
    def _split_state(s: int) -> Tuple[int, int]:
        s0 = (int(s) >> 1) & 1
        s1 = int(s) & 1
        return s0, s1

    def _build_trellis(self) -> None:
        for s in range(self.num_states):
            s0, s1 = self._split_state(s)
            for u in (0, 1):
                fb = (int(u) ^ s0 ^ s1) & 1
                p = (fb ^ s1) & 1
                ns0 = fb
                ns1 = s0
                ns = ((ns0 << 1) | ns1) & 0x3
                self._next[s][u] = ns
                self._parity[s][u] = p

    def encode_bits(self, info_bits: List[int]) -> Tuple[List[int], List[int]]:
        sys_bits: List[int] = []
        par_bits: List[int] = []
        s = 0
        for b in (info_bits or []):
            u = int(b) & 1
            sys_bits.append(u)
            par_bits.append(self._parity[s][u])
            s = self._next[s][u]
        return sys_bits, par_bits

    @staticmethod
    def _clip(x: float, lim: float = 50.0) -> float:
        if x != x:
            return 0.0
        return max(-lim, min(lim, x))

    def siso_maxlogmap(
        self,
        llr_sys: List[float],
        llr_par: List[float],
        llr_apriori: List[float],
    ) -> List[float]:
        n = min(len(llr_sys), len(llr_par), len(llr_apriori))
        if n <= 0:
            return []

        neg_inf = -1e30

        alpha = [[neg_inf] * self.num_states for _ in range(n + 1)]
        beta = [[0.0] * self.num_states for _ in range(n + 1)]

        alpha[0][0] = 0.0

        for t in range(n):
            ls = float(llr_sys[t])
            lp = float(llr_par[t])
            la = float(llr_apriori[t])
            nxt = [neg_inf] * self.num_states
            for s in range(self.num_states):
                a = alpha[t][s]
                if a <= (neg_inf / 2):
                    continue
                for u in (0, 1):
                    ns = self._next[s][u]
                    p = self._parity[s][u]
                    su = 1.0 if u == 0 else -1.0
                    sp = 1.0 if p == 0 else -1.0
                    g = 0.5 * ((ls + la) * su + lp * sp)
                    m = a + g
                    if m > nxt[ns]:
                        nxt[ns] = m
            alpha[t + 1] = nxt

        for t in range(n - 1, -1, -1):
            ls = float(llr_sys[t])
            lp = float(llr_par[t])
            la = float(llr_apriori[t])
            cur = [neg_inf] * self.num_states
            for s in range(self.num_states):
                best = neg_inf
                for u in (0, 1):
                    ns = self._next[s][u]
                    p = self._parity[s][u]
                    su = 1.0 if u == 0 else -1.0
                    sp = 1.0 if p == 0 else -1.0
                    g = 0.5 * ((ls + la) * su + lp * sp)
                    m = g + beta[t + 1][ns]
                    if m > best:
                        best = m
                cur[s] = best
            beta[t] = cur

        extrinsic: List[float] = []
        for t in range(n):
            ls = float(llr_sys[t])
            la = float(llr_apriori[t])
            num0 = neg_inf
            num1 = neg_inf
            lp = float(llr_par[t])
            for s in range(self.num_states):
                a = alpha[t][s]
                if a <= (neg_inf / 2):
                    continue
                for u in (0, 1):
                    ns = self._next[s][u]
                    p = self._parity[s][u]
                    su = 1.0 if u == 0 else -1.0
                    sp = 1.0 if p == 0 else -1.0
                    g = 0.5 * ((ls + la) * su + lp * sp)
                    m = a + g + beta[t + 1][ns]
                    if u == 0:
                        if m > num0:
                            num0 = m
                    else:
                        if m > num1:
                            num1 = m
            llr_post = num0 - num1
            ext = llr_post - ls - la
            extrinsic.append(self._clip(ext))

        return extrinsic


class _RSC8State:
    """Recursive systematic convolutional constituent code (memory=3, 8 states).

    LTE-style transfer function G(D) = [1, g1(D)/g0(D)]:
      g0(D) = 1 + D^2 + D^3  (feedback)
      g1(D) = 1 + D + D^3    (feedforward)

    Compared to _RSC4State (memory=2, 4 states) this has significantly
    higher free distance, enabling real turbo coding gain at block
    lengths >= 128 bits.
    """

    def __init__(self) -> None:
        self.num_states = 8
        self.memory = 3
        self._next = [[0, 0] for _ in range(self.num_states)]
        self._parity = [[0, 0] for _ in range(self.num_states)]
        self._build_trellis()

    def _build_trellis(self) -> None:
        for s in range(self.num_states):
            s0 = s & 1
            s1 = (s >> 1) & 1
            s2 = (s >> 2) & 1
            for u in (0, 1):
                fb = (u ^ s1 ^ s2) & 1          # g0 taps: D^2, D^3
                p = (fb ^ s0 ^ s2) & 1           # g1 taps: D^0(=fb), D^1, D^3
                ns = (fb & 1) | ((s0 & 1) << 1) | ((s1 & 1) << 2)
                self._next[s][u] = ns
                self._parity[s][u] = p

    def encode_bits(self, info_bits: List[int]) -> Tuple[List[int], List[int]]:
        sys_bits: List[int] = []
        par_bits: List[int] = []
        s = 0
        for b in (info_bits or []):
            u = int(b) & 1
            sys_bits.append(u)
            par_bits.append(self._parity[s][u])
            s = self._next[s][u]
        return sys_bits, par_bits

    @staticmethod
    def _clip(x: float, lim: float = 50.0) -> float:
        if x != x:
            return 0.0
        return max(-lim, min(lim, x))

    def siso_maxlogmap(
        self,
        llr_sys: List[float],
        llr_par: List[float],
        llr_apriori: List[float],
    ) -> List[float]:
        n = min(len(llr_sys), len(llr_par), len(llr_apriori))
        if n <= 0:
            return []

        neg_inf = -1e30
        ns = self.num_states

        alpha = [[neg_inf] * ns for _ in range(n + 1)]
        alpha[0][0] = 0.0

        for t in range(n):
            ls = float(llr_sys[t])
            lp = float(llr_par[t])
            la = float(llr_apriori[t])
            nxt = [neg_inf] * ns
            for s in range(ns):
                a = alpha[t][s]
                if a <= (neg_inf / 2):
                    continue
                for u in (0, 1):
                    next_s = self._next[s][u]
                    p = self._parity[s][u]
                    su = 1.0 if u == 0 else -1.0
                    sp = 1.0 if p == 0 else -1.0
                    g = 0.5 * ((ls + la) * su + lp * sp)
                    m = a + g
                    if m > nxt[next_s]:
                        nxt[next_s] = m
            alpha[t + 1] = nxt

        beta = [[0.0] * ns for _ in range(n + 1)]

        for t in range(n - 1, -1, -1):
            ls = float(llr_sys[t])
            lp = float(llr_par[t])
            la = float(llr_apriori[t])
            cur = [neg_inf] * ns
            for s in range(ns):
                best = neg_inf
                for u in (0, 1):
                    next_s = self._next[s][u]
                    p = self._parity[s][u]
                    su = 1.0 if u == 0 else -1.0
                    sp = 1.0 if p == 0 else -1.0
                    g = 0.5 * ((ls + la) * su + lp * sp)
                    m = g + beta[t + 1][next_s]
                    if m > best:
                        best = m
                cur[s] = best
            beta[t] = cur

        extrinsic: List[float] = []
        for t in range(n):
            ls = float(llr_sys[t])
            la = float(llr_apriori[t])
            num0 = neg_inf
            num1 = neg_inf
            lp = float(llr_par[t])
            for s in range(ns):
                a = alpha[t][s]
                if a <= (neg_inf / 2):
                    continue
                for u in (0, 1):
                    next_s = self._next[s][u]
                    p = self._parity[s][u]
                    su = 1.0 if u == 0 else -1.0
                    sp = 1.0 if p == 0 else -1.0
                    g = 0.5 * ((ls + la) * su + lp * sp)
                    m = a + g + beta[t + 1][next_s]
                    if u == 0:
                        if m > num0:
                            num0 = m
                    else:
                        if m > num1:
                            num1 = m
            llr_post = num0 - num1
            ext = llr_post - ls - la
            extrinsic.append(self._clip(ext))

        return extrinsic


class TurboCodec:
    """
    Byte-oriented Turbo-like codec.

    Block:
    - data_bytes_per_block = 3 (24 bits)
    - encoded bits per block = 72 (rate 1/3)
    - encoded bytes per block = 9
    """

    data_bytes_per_block = 3
    info_bits_per_block = 24
    encoded_bits_per_block = 72
    encoded_bytes_per_block = 9

    def __init__(self, iterations: int = 6, llr_scale: float = 4.0):
        self.iterations = max(1, int(iterations))
        self.llr_scale = float(llr_scale)

        self.min_reencode_match = 0.70
        self.min_reencode_match_locked = 0.56
        self.min_reencode_match_tail = 0.42

        self._const = _RSC4State()
        self._perm = _qpp_interleaver(self.info_bits_per_block)
        self._perm_inv = _invert_perm(self._perm)

    def _pick_iterations(self, snr_db: Optional[float]) -> int:
        base = int(self.iterations)
        if config is None or snr_db is None:
            return base
        try:
            weak_th = float(config.FEC_SNR_THRESHOLD_WEAK)
            strong_th = float(config.FEC_SNR_THRESHOLD_STRONG)
            weak_iter = int(config.FEC_TURBO_ITERATIONS_WEAK)
            strong_cfg = config.FEC_TURBO_ITERATIONS_STRONG
            strong_iter = int(strong_cfg) if strong_cfg is not None else base
        except Exception:
            return base
        if snr_db < weak_th:
            return max(1, weak_iter)
        if snr_db > strong_th:
            return max(1, strong_iter)
        return base

    def _bit_llr(self, bit: int, conf: float) -> float:
        c = max(0.05, min(1.0, float(conf)))
        mag = self.llr_scale * (0.5 + c)
        return mag if (int(bit) & 1) == 0 else -mag

    def _interleave_bits(self, bits: List[int]) -> List[int]:
        src = [int(b) & 1 for b in bits]
        return [src[p] for p in self._perm]

    def _deinterleave_bits(self, bits: List[int]) -> List[int]:
        src = [int(b) & 1 for b in bits]
        out = [0] * len(src)
        for i, p in enumerate(self._perm):
            out[p] = src[i]
        return out

    def _interleave_floats(self, vals: List[float]) -> List[float]:
        src = [float(v) for v in vals]
        return [src[p] for p in self._perm]

    def _deinterleave_floats(self, vals: List[float]) -> List[float]:
        src = [float(v) for v in vals]
        out = [0.0] * len(src)
        for i, p in enumerate(self._perm):
            out[p] = src[i]
        return out

    def _encode_block_bits(self, info_bits: List[int]) -> List[int]:
        sys1, p1 = self._const.encode_bits(info_bits)
        inter = self._interleave_bits(info_bits)
        _sys2, p2 = self._const.encode_bits(inter)

        out: List[int] = []
        for i in range(self.info_bits_per_block):
            out.append(int(sys1[i]) & 1)
            out.append(int(p1[i]) & 1)
            out.append(int(p2[i]) & 1)
        return out

    def _decode_block_bits(
        self,
        coded_bits: List[int],
        conf_bits: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        k = self.info_bits_per_block
        if len(coded_bits) < (3 * k):
            return []

        cb = [int(x) & 1 for x in coded_bits[: (3 * k)]]
        if conf_bits is None:
            conf = [0.6] * (3 * k)
        else:
            conf = [max(0.05, min(1.0, float(c))) for c in conf_bits[: (3 * k)]]
            if len(conf) < (3 * k):
                conf += [0.6] * ((3 * k) - len(conf))

        llr_sys = [0.0] * k
        llr_p1 = [0.0] * k
        llr_p2 = [0.0] * k
        for i in range(k):
            llr_sys[i] = self._bit_llr(cb[(3 * i)], conf[(3 * i)])
            llr_p1[i] = self._bit_llr(cb[(3 * i) + 1], conf[(3 * i) + 1])
            llr_p2[i] = self._bit_llr(cb[(3 * i) + 2], conf[(3 * i) + 2])

        llr_sys_int = self._interleave_floats(llr_sys)
        llr_a = [0.0] * k

        iters = self._pick_iterations(snr_db)
        for _ in range(iters):
            ext1 = self._const.siso_maxlogmap(llr_sys, llr_p1, llr_a)
            llr_a2 = self._interleave_floats(ext1)
            ext2_i = self._const.siso_maxlogmap(llr_sys_int, llr_p2, llr_a2)
            llr_a = self._deinterleave_floats(ext2_i)

        hard: List[int] = []
        for i in range(k):
            llr_post = llr_sys[i] + llr_a[i]
            hard.append(0 if llr_post >= 0.0 else 1)
        return hard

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
            coded = self._encode_block_bits(bits)
            out.extend(_bits_to_bytes(coded))
        return out

    def decode(
        self,
        enc_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        fec = [int(b) & 0xFF for b in (enc_bytes or [])]
        cbpb = int(self.encoded_bytes_per_block)
        out: List[int] = []

        n = len(fec) - (len(fec) % cbpb)
        for i in range(0, n, cbpb):
            blk = fec[i : i + cbpb]
            bits = _bytes_to_bits(blk)[: self.encoded_bits_per_block]

            bit_conf: Optional[List[float]] = None
            if conf is not None and len(conf) >= (i + cbpb):
                cblk = [max(0.05, min(1.0, float(x))) for x in conf[i : i + cbpb]]
                bit_conf = []
                for c in cblk:
                    bit_conf.extend([c] * 8)
                bit_conf = bit_conf[: self.encoded_bits_per_block]

            info_bits = self._decode_block_bits(bits, conf_bits=bit_conf, snr_db=snr_db)
            if len(info_bits) < self.info_bits_per_block:
                continue
            info_bits = info_bits[: self.info_bits_per_block]

            reenc = self._encode_block_bits(info_bits)
            match = 0
            for a, b in zip(reenc, bits):
                if int(a) == int(b):
                    match += 1
            ratio = (float(match) / float(len(reenc))) if reenc else 0.0
            if ratio < self.min_reencode_match:
                continue

            out.extend(_bits_to_bytes(info_bits))

        return out


class TurboFecHandler(BlockFECBase):
    """Olivia adapter: TurboCodec block -> symbol block."""

    name = "turbo"
    display_name = "TURBO"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = True
    prelock_ascii_min = 0.70
    locked_ascii_min = 0.55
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
        iterations: int = 6,
        interleave_depth: int = 8,
        repeat_blocks: int = 2,
    ):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = TurboCodec(iterations=int(iterations))

        self.bytes_per_block = int(self.codec.data_bytes_per_block)
        self._enc_bytes = int(self.codec.encoded_bytes_per_block)
        self._base_symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = int(self._base_symbols_per_block * self.repeat_blocks)
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = _interleave_perm(self._base_symbols_per_block, self.interleave_depth)

        self.min_reencode_match = float(self.codec.min_reencode_match)
        self.min_reencode_match_locked = float(self.codec.min_reencode_match_locked)
        self.min_reencode_match_tail = float(self.codec.min_reencode_match_tail)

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

    def encode_block(self, data_block: List[int]) -> List[int]:
        blk = list(data_block)
        if len(blk) < self.bytes_per_block:
            blk += [0] * (self.bytes_per_block - len(blk))
        else:
            blk = blk[: self.bytes_per_block]

        enc = list(self.codec.encode(blk))[: self._enc_bytes]
        if len(enc) < self._enc_bytes:
            enc += [0] * (self._enc_bytes - len(enc))
        base_syms = bytes_to_symbols(enc, self.bits_per_symbol, self._base_symbols_per_block)
        base_syms = self._interleave_symbols(base_syms)
        if self.repeat_blocks <= 1:
            return base_syms
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base_syms)
        return out

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        syms = [int(s) & 0xFF for s in (symbols_block or [])]
        if len(syms) < self.symbols_per_block:
            syms += [0] * (self.symbols_per_block - len(syms))
        syms = syms[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            else:
                conf = conf[: self.symbols_per_block]

        def _score_decode(part_syms: List[int], part_conf: Optional[List[float]]) -> Tuple[Optional[List[int]], float]:
            enc_bytes = symbols_to_bytes(part_syms, self.bits_per_symbol, self._enc_bytes)
            byte_conf = symbols_conf_to_byte_conf(part_conf, self.bits_per_symbol, self._enc_bytes)
            dec = list(self.codec.decode(enc_bytes, conf=byte_conf, snr_db=snr_db))[: self.bytes_per_block]
            if len(dec) < self.bytes_per_block:
                return None, -1.0

            reenc = list(self.codec.encode(dec))[: self._enc_bytes]
            re_syms = bytes_to_symbols(reenc, self.bits_per_symbol, self._base_symbols_per_block)
            match = 0
            for a, b in zip(re_syms, part_syms):
                if int(a) == int(b):
                    match += 1
            ratio = (float(match) / float(len(re_syms))) if re_syms else 0.0
            return dec, ratio

        best_dec: Optional[List[int]] = None
        best_score = -1.0

        # First pass: decode each repeated block independently.
        reps_syms: List[List[int]] = []
        reps_conf: List[Optional[List[float]]] = []
        for rep in range(self.repeat_blocks):
            s0 = rep * self._base_symbols_per_block
            s1 = s0 + self._base_symbols_per_block
            part_syms = self._deinterleave_symbols(syms[s0:s1])
            part_conf = self._deinterleave_conf(conf[s0:s1] if conf is not None else None)
            reps_syms.append(part_syms)
            reps_conf.append(part_conf)

            dec, ratio = _score_decode(part_syms, part_conf)
            if ratio > best_score:
                best_score = ratio
                best_dec = dec

        # Second pass: soft-combine repeated symbol blocks before decode.
        if self.repeat_blocks > 1 and len(reps_syms) >= 2:
            combined_syms: List[int] = []
            combined_conf: List[float] = []
            for i in range(self._base_symbols_per_block):
                votes: dict[int, float] = {}
                total_w = 0.0
                for rep in range(len(reps_syms)):
                    sv = int(reps_syms[rep][i]) & 0xFF
                    if reps_conf[rep] is not None:
                        w = max(0.05, min(1.0, float(reps_conf[rep][i])))
                    else:
                        w = 1.0
                    total_w += w
                    votes[sv] = votes.get(sv, 0.0) + w
                if votes:
                    best_sym = max(votes, key=lambda k: votes[k])
                    best_w = float(votes.get(best_sym, 0.0))
                    rel = (best_w / total_w) if total_w > 0.0 else 0.5
                    combined_syms.append(int(best_sym) & 0xFF)
                    combined_conf.append(max(0.05, min(1.0, rel)))
                else:
                    combined_syms.append(0)
                    combined_conf.append(0.5)

            dec_c, ratio_c = _score_decode(combined_syms, combined_conf)
            if ratio_c > best_score:
                best_score = ratio_c
                best_dec = dec_c

        if best_dec is None or best_score < self.min_reencode_match:
            return []
        return best_dec[: self.bytes_per_block]



# ---------------------------------------------------------------------------
# Enhanced turbo codec: 8-state RSC, configurable block length, R=1/2 punct.
# ---------------------------------------------------------------------------

class TurboCodecEnhanced:
    """
    Enhanced byte-oriented Turbo codec.

    Key improvements over TurboCodec:
    - 8-state RSC constituent code (LTE polynomials, memory=3)
      vs 4-state (memory=2) -- higher free distance.
    - Configurable block length (default 32 bytes = 256 info bits)
      vs fixed 3 bytes (24 bits) -- enables real interleaver gain.
    - Rate-1/2 puncturing option (alternating p1/p2) vs fixed R=1/3.

    Expected coding gain: ~1.0-1.5 dB over Viterbi K=7 + RS(255,223) at
    comparable spectral efficiency (R ≈ 0.50 vs R ≈ 0.44).
    """

    def __init__(
        self,
        data_bytes_per_block: int = 32,
        iterations: int = 8,
        llr_scale: float = 4.0,
        rate_half: bool = True,
    ):
        self.data_bytes_per_block = max(1, int(data_bytes_per_block))
        self.info_bits_per_block = self.data_bytes_per_block * 8
        self.iterations = max(1, int(iterations))
        self.llr_scale = float(llr_scale)
        self.rate_half = bool(rate_half)

        if self.rate_half:
            self.encoded_bits_per_block = 2 * self.info_bits_per_block
        else:
            self.encoded_bits_per_block = 3 * self.info_bits_per_block

        self.encoded_bytes_per_block = int(
            math.ceil(self.encoded_bits_per_block / 8.0)
        )

        self.min_reencode_match = 0.62
        self.min_reencode_match_locked = 0.54
        self.min_reencode_match_tail = 0.46

        self._const = _RSC8State()
        self._perm = _qpp_interleaver(self.info_bits_per_block)
        self._perm_inv = _invert_perm(self._perm)

    def _pick_iterations(self, snr_db: Optional[float]) -> int:
        base = int(self.iterations)
        if config is None or snr_db is None:
            return base
        try:
            weak_th = float(config.FEC_SNR_THRESHOLD_WEAK)
            strong_th = float(config.FEC_SNR_THRESHOLD_STRONG)
            weak_iter = int(config.FEC_TURBO_ITERATIONS_WEAK)
            strong_cfg = config.FEC_TURBO_ITERATIONS_STRONG
            strong_iter = int(strong_cfg) if strong_cfg is not None else base
        except Exception:
            return base
        if snr_db < weak_th:
            return max(1, weak_iter)
        if snr_db > strong_th:
            return max(1, strong_iter)
        return base

    def _bit_llr(self, bit: int, conf: float) -> float:
        c = max(0.05, min(1.0, float(conf)))
        mag = self.llr_scale * (0.5 + c)
        return mag if (int(bit) & 1) == 0 else -mag

    def _interleave_bits(self, bits: List[int]) -> List[int]:
        src = [int(b) & 1 for b in bits]
        return [src[p] for p in self._perm]

    def _interleave_floats(self, vals: List[float]) -> List[float]:
        src = [float(v) for v in vals]
        return [src[p] for p in self._perm]

    def _deinterleave_floats(self, vals: List[float]) -> List[float]:
        src = [float(v) for v in vals]
        out = [0.0] * len(src)
        for i, p in enumerate(self._perm):
            out[p] = src[i]
        return out

    # -- Encode ---------------------------------------------------------------

    def _encode_block_bits(self, info_bits: List[int]) -> List[int]:
        sys1, p1 = self._const.encode_bits(info_bits)
        inter = self._interleave_bits(info_bits)
        _sys2, p2 = self._const.encode_bits(inter)

        out: List[int] = []
        k = len(sys1)
        if self.rate_half:
            for i in range(k):
                out.append(int(sys1[i]) & 1)
                if i % 2 == 0:
                    out.append(int(p1[i]) & 1)
                else:
                    out.append(int(p2[i]) & 1)
        else:
            for i in range(k):
                out.append(int(sys1[i]) & 1)
                out.append(int(p1[i]) & 1)
                out.append(int(p2[i]) & 1)
        return out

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
            coded = self._encode_block_bits(bits)
            out.extend(_bits_to_bytes(coded))
        return out

    # -- Decode ---------------------------------------------------------------

    def _decode_block_bits(
        self,
        coded_bits: List[int],
        conf_bits: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        k = self.info_bits_per_block
        bits_per_step = 2 if self.rate_half else 3
        total_coded = bits_per_step * k

        if len(coded_bits) < total_coded:
            return []

        cb = [int(x) & 1 for x in coded_bits[:total_coded]]
        if conf_bits is None:
            conf = [0.6] * total_coded
        else:
            conf = [max(0.05, min(1.0, float(c))) for c in conf_bits[:total_coded]]
            if len(conf) < total_coded:
                conf += [0.6] * (total_coded - len(conf))

        llr_sys = [0.0] * k
        llr_p1 = [0.0] * k
        llr_p2 = [0.0] * k

        if self.rate_half:
            for i in range(k):
                llr_sys[i] = self._bit_llr(cb[2 * i], conf[2 * i])
                if i % 2 == 0:
                    llr_p1[i] = self._bit_llr(cb[2 * i + 1], conf[2 * i + 1])
                    llr_p2[i] = 0.0   # punctured
                else:
                    llr_p1[i] = 0.0   # punctured
                    llr_p2[i] = self._bit_llr(cb[2 * i + 1], conf[2 * i + 1])
        else:
            for i in range(k):
                llr_sys[i] = self._bit_llr(cb[3 * i], conf[3 * i])
                llr_p1[i] = self._bit_llr(cb[3 * i + 1], conf[3 * i + 1])
                llr_p2[i] = self._bit_llr(cb[3 * i + 2], conf[3 * i + 2])

        llr_sys_int = self._interleave_floats(llr_sys)
        llr_a = [0.0] * k

        iters = self._pick_iterations(snr_db)
        for _ in range(iters):
            ext1 = self._const.siso_maxlogmap(llr_sys, llr_p1, llr_a)
            llr_a2 = self._interleave_floats(ext1)
            ext2_i = self._const.siso_maxlogmap(llr_sys_int, llr_p2, llr_a2)
            llr_a = self._deinterleave_floats(ext2_i)

        hard: List[int] = []
        for i in range(k):
            llr_post = llr_sys[i] + llr_a[i]
            hard.append(0 if llr_post >= 0.0 else 1)
        return hard

    def decode(
        self,
        enc_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        fec = [int(b) & 0xFF for b in (enc_bytes or [])]
        cbpb = int(self.encoded_bytes_per_block)
        out: List[int] = []

        n = len(fec) - (len(fec) % cbpb)
        for i in range(0, n, cbpb):
            blk = fec[i : i + cbpb]
            bits = _bytes_to_bits(blk)[: self.encoded_bits_per_block]

            bit_conf: Optional[List[float]] = None
            if conf is not None and len(conf) >= (i + cbpb):
                cblk = [max(0.05, min(1.0, float(x))) for x in conf[i : i + cbpb]]
                bit_conf = []
                for c in cblk:
                    bit_conf.extend([c] * 8)
                bit_conf = bit_conf[: self.encoded_bits_per_block]

            info_bits = self._decode_block_bits(
                bits, conf_bits=bit_conf, snr_db=snr_db
            )
            if len(info_bits) < self.info_bits_per_block:
                continue
            info_bits = info_bits[: self.info_bits_per_block]

            reenc = self._encode_block_bits(info_bits)
            match = 0
            for a, b in zip(reenc, bits):
                if int(a) == int(b):
                    match += 1
            ratio = (float(match) / float(len(reenc))) if reenc else 0.0
            if ratio < self.min_reencode_match:
                continue

            out.extend(_bits_to_bytes(info_bits))

        return out


class TurboFecHandlerEnhanced(BlockFECBase):
    """
    Olivia adapter for the enhanced Turbo codec.

    Default block (32 data bytes, R=1/2, 3 bits/symbol):
    - 32 payload bytes  (256 info bits)
    - 512 encoded bits  -> 64 encoded bytes
    - 171 base symbols  (at 3 bits/sym)
    - repeat_blocks=1   (strong code needs no repetition)
    - symbols_per_block = 171
    """

    name = "turbo_enhanced"

    def __init__(
        self,
        bits_per_symbol: int = 3,
        data_bytes_per_block: int = 32,
        iterations: int = 8,
        rate_half: bool = True,
        interleave_depth: int = 8,
        repeat_blocks: int = 1,
    ):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = TurboCodecEnhanced(
            data_bytes_per_block=data_bytes_per_block,
            iterations=iterations,
            rate_half=rate_half,
        )

        self.bytes_per_block = int(self.codec.data_bytes_per_block)
        self._enc_bytes = int(self.codec.encoded_bytes_per_block)
        self._base_symbols_per_block = int(
            math.ceil(
                (self._enc_bytes * 8) / float(max(1, self.bits_per_symbol))
            )
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = int(
            self._base_symbols_per_block * self.repeat_blocks
        )

        if config is not None:
            try:
                cfg_d = config.FEC_TURBO_ENHANCED_INTERLEAVE_DEPTH
                if cfg_d is not None:
                    interleave_depth = int(cfg_d)
            except Exception:
                pass
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = _interleave_perm(
            self._base_symbols_per_block, self.interleave_depth
        )

        self.min_reencode_match = float(self.codec.min_reencode_match)
        self.min_reencode_match_locked = float(
            self.codec.min_reencode_match_locked
        )
        self.min_reencode_match_tail = float(
            self.codec.min_reencode_match_tail
        )

    # -- Symbol interleaving (channel burst protection) -----------------------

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

    # -- Encode / Decode ------------------------------------------------------

    def encode_block(self, data_block: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (data_block or [])][: self.bytes_per_block]
        if len(blk) < self.bytes_per_block:
            blk += [0] * (self.bytes_per_block - len(blk))

        enc = list(self.codec.encode(blk))[: self._enc_bytes]
        if len(enc) < self._enc_bytes:
            enc += [0] * (self._enc_bytes - len(enc))

        base_syms = bytes_to_symbols(
            enc, self.bits_per_symbol, self._base_symbols_per_block
        )
        base_syms = self._interleave_symbols(base_syms)

        if self.repeat_blocks <= 1:
            return base_syms
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base_syms)
        return out

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        syms = [int(s) & 0xFF for s in (symbols_block or [])]
        if len(syms) < self.symbols_per_block:
            syms += [0] * (self.symbols_per_block - len(syms))
        syms = syms[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            else:
                conf = conf[: self.symbols_per_block]

        def _score_decode(
            part_syms: List[int], part_conf: Optional[List[float]]
        ) -> Tuple[Optional[List[int]], float]:
            enc_bytes = symbols_to_bytes(
                part_syms, self.bits_per_symbol, self._enc_bytes
            )
            byte_conf = symbols_conf_to_byte_conf(
                part_conf, self.bits_per_symbol, self._enc_bytes
            )
            dec = list(
                self.codec.decode(enc_bytes, conf=byte_conf, snr_db=snr_db)
            )[: self.bytes_per_block]
            if len(dec) < self.bytes_per_block:
                return None, -1.0

            reenc = list(self.codec.encode(dec))[: self._enc_bytes]
            re_syms = bytes_to_symbols(
                reenc, self.bits_per_symbol, self._base_symbols_per_block
            )
            match = 0
            for a, b in zip(re_syms, part_syms):
                if int(a) == int(b):
                    match += 1
            ratio = (float(match) / float(len(re_syms))) if re_syms else 0.0
            return dec, ratio

        best_dec: Optional[List[int]] = None
        best_score = -1.0

        reps_syms: List[List[int]] = []
        reps_conf: List[Optional[List[float]]] = []

        for rep in range(self.repeat_blocks):
            s0 = rep * self._base_symbols_per_block
            s1 = s0 + self._base_symbols_per_block
            part_syms = self._deinterleave_symbols(syms[s0:s1])
            part_conf = self._deinterleave_conf(
                conf[s0:s1] if conf is not None else None
            )
            reps_syms.append(part_syms)
            reps_conf.append(part_conf)

            dec, ratio = _score_decode(part_syms, part_conf)
            if ratio > best_score:
                best_score = ratio
                best_dec = dec

        # Soft-combine repeated blocks when available.
        if self.repeat_blocks > 1 and len(reps_syms) >= 2:
            combined_syms: List[int] = []
            combined_conf: List[float] = []
            for i in range(self._base_symbols_per_block):
                votes: dict[int, float] = {}
                total_w = 0.0
                for rep in range(len(reps_syms)):
                    sv = int(reps_syms[rep][i]) & 0xFF
                    if reps_conf[rep] is not None:
                        w = max(0.05, min(1.0, float(reps_conf[rep][i])))
                    else:
                        w = 1.0
                    total_w += w
                    votes[sv] = votes.get(sv, 0.0) + w
                if votes:
                    best_sym = max(votes, key=lambda k: votes[k])
                    best_w = float(votes.get(best_sym, 0.0))
                    rel = (best_w / total_w) if total_w > 0.0 else 0.5
                    combined_syms.append(int(best_sym) & 0xFF)
                    combined_conf.append(max(0.05, min(1.0, rel)))
                else:
                    combined_syms.append(0)
                    combined_conf.append(0.5)

            dec_c, ratio_c = _score_decode(combined_syms, combined_conf)
            if ratio_c > best_score:
                best_score = ratio_c
                best_dec = dec_c

        if best_dec is None or best_score < self.min_reencode_match:
            return []
        return best_dec[: self.bytes_per_block]


__all__ = [
    "TurboCodec",
    "TurboFecHandler",
    "TurboCodecEnhanced",
    "TurboFecHandlerEnhanced",
]

# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True

