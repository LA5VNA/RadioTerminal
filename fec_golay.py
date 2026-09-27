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
fec_golay.py - Extended binary Golay (24,12,8) FEC.

Implements:
- Golay2412: core codec (12 data bits -> 24-bit codeword, d_min=8, corrects <=3 errors)
- GolayFecHandler: BlockFECBase adapter with soft-decision, interleaving,
  and repeat-block LLR soft-combine

Improvements over original:
- decode_chunk_llr(): per-bit LLR soft-decision ML decoding (was per-byte only).
- Byte-partitioned partial-score lookup: reduces ML search from 24 to 3 ops/codeword.
- Pre-computed bipolar (±1) codebook for fast LLR correlation.
- GolayFecHandler.decode_block: LLR soft-combine across repeat blocks
  (was independent per-repeat pick-best).
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Tuple

try:
    from fec_api import (
        BlockFECBase,
        bytes_to_symbols,
        symbols_to_bytes,
        symbols_conf_to_byte_conf,
    )
except Exception:  # pragma: no cover
    BlockFECBase = object  # type: ignore
    bytes_to_symbols = None  # type: ignore
    symbols_to_bytes = None  # type: ignore
    symbols_conf_to_byte_conf = None  # type: ignore


class Golay2412:
    """Extended binary Golay (24,12,8) FEC.

    Encodes 12-bit data -> 24-bit codeword (systematic: upper 12 bits = data).
    Corrects up to 3 random bit errors per codeword (hard decision).
    With soft-decision LLR decoding, effective correction exceeds 3 errors.
    """

    def __init__(self) -> None:
        self.encoding_table: List[int] = [0] * 4096
        self.decoding_table: dict[int, int] = {}

        self._error_patterns_1_3: List[int] = []

        self._codeword_bip: List[List[float]] = [
            [0.0] * 24 for _ in range(4096)
        ]

        self._init_tables()
        self._init_error_patterns()

    # -- Helpers --------------------------------------------------------------

    @staticmethod
    def _popcount(x: int) -> int:
        try:
            return x.bit_count()
        except AttributeError:
            return bin(x).count("1")

    @staticmethod
    def _poly_mod(dividend: int, divisor: int) -> int:
        """GF(2) polynomial remainder."""
        dd = dividend
        deg_div = divisor.bit_length() - 1
        while dd and (dd.bit_length() - 1) >= deg_div:
            shift = (dd.bit_length() - 1) - deg_div
            dd ^= divisor << shift
        return dd

    # -- Table construction ---------------------------------------------------

    def _init_tables(self) -> None:
        """Build systematic extended Golay(24,12,8) via cyclic Golay(23,12,7).

        Generator polynomial: g(x) = x^11 + x^9 + x^7 + x^6 + x^5 + x + 1
        Layout: [data(12) | parity(11) | overall_parity(1)]
        """
        g = 0xAE3
        self.decoding_table.clear()

        for data in range(4096):
            d = data & 0xFFF
            dividend = d << 11
            rem = self._poly_mod(dividend, g) & 0x7FF
            payload = (d << 12) | (rem << 1)
            p0 = self._popcount(payload) & 1
            codeword = (payload | p0) & 0xFFFFFF

            self.encoding_table[d] = codeword
            self.decoding_table[codeword] = d

            bip = self._codeword_bip[d]
            for i in range(24):
                bip[i] = 1.0 if ((codeword >> i) & 1) == 0 else -1.0

    def _init_error_patterns(self) -> None:
        patterns: List[int] = []
        for i in range(24):
            patterns.append(1 << i)
        for i in range(24):
            bi = 1 << i
            for j in range(i + 1, 24):
                patterns.append(bi | (1 << j))
        for i in range(24):
            bi = 1 << i
            for j in range(i + 1, 24):
                bij = bi | (1 << j)
                for k in range(j + 1, 24):
                    patterns.append(bij | (1 << k))
        self._error_patterns_1_3 = patterns

    # -- Encode / Decode ------------------------------------------------------

    def encode_chunk(self, data_12bit: int) -> int:
        return self.encoding_table[data_12bit & 0xFFF]

    def decode_chunk(
        self,
        received_24bit: int,
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> int:
        """Decode 24-bit received word (backward-compatible API).

        Uses error-pattern search for ≤3 errors, then falls back to
        soft ML (if conf available) or hard ML.
        """
        r = received_24bit & 0xFFFFFF

        hit = self.decoding_table.get(r)
        if hit is not None:
            return hit

        for e in self._error_patterns_1_3:
            cand = r ^ e
            hit = self.decoding_table.get(cand)
            if hit is not None:
                return hit

        if conf is not None and len(conf) >= 3:
            return self._soft_ml_decode(r, conf)
        return self._hard_nearest_neighbor(r)

    def decode_chunk_llr(self, llrs: List[float]) -> Tuple[int, float]:
        """Soft-decision ML decode from per-bit LLR values.

        Two-stage: hard-decision → error-pattern search (fast for ≤3 errors),
        then byte-partitioned soft ML search if pattern search fails.

        Returns (data, score) where score is the best correlation metric.
        """
        # Stage 1: hard decision from LLR → error pattern search
        hard = 0
        for i in range(24):
            if llrs[i] < 0.0:
                hard |= 1 << i

        hit = self.decoding_table.get(hard)
        if hit is not None:
            bip = self._codeword_bip[hit]
            score = sum(llrs[i] * bip[i] for i in range(24))
            return hit, score

        for e in self._error_patterns_1_3:
            cand = hard ^ e
            hit = self.decoding_table.get(cand)
            if hit is not None:
                bip = self._codeword_bip[hit]
                score = sum(llrs[i] * bip[i] for i in range(24))
                return hit, score

        # Stage 2: byte-partitioned soft ML search
        p0 = [0.0] * 256
        p1 = [0.0] * 256
        p2 = [0.0] * 256
        for b in range(256):
            s0 = s1 = s2 = 0.0
            for i in range(8):
                sign = -1.0 if (b >> i) & 1 else 1.0
                s0 += llrs[i] * sign
                s1 += llrs[8 + i] * sign
                s2 += llrs[16 + i] * sign
            p0[b] = s0
            p1[b] = s1
            p2[b] = s2

        best_score = -1e30
        best = 0
        enc = self.encoding_table
        for d in range(4096):
            cw = enc[d]
            score = (
                p0[cw & 0xFF]
                + p1[(cw >> 8) & 0xFF]
                + p2[(cw >> 16) & 0xFF]
            )
            if score > best_score:
                best_score = score
                best = d
        return best, best_score

    # -- Legacy soft/hard ML (kept for decode_chunk backward compat) ----------

    def _soft_ml_decode(self, r: int, conf: List[float]) -> int:
        bit_rel: List[float] = []
        for byte_idx in range(3):
            c = (
                max(0.05, min(1.0, float(conf[byte_idx])))
                if byte_idx < len(conf)
                else 0.5
            )
            rel = 0.2 + 1.6 * c
            for _ in range(8):
                bit_rel.append(rel)

        best_data = (r >> 12) & 0xFFF
        best_metric = 1e30
        for data in range(4096):
            codeword = self.encoding_table[data]
            diff = codeword ^ r
            metric = 0.0
            for i in range(24):
                if (diff >> i) & 1:
                    metric += bit_rel[i]
            if metric < best_metric:
                best_metric = metric
                best_data = data
        return best_data

    def _hard_nearest_neighbor(self, r: int) -> int:
        best_data = (r >> 12) & 0xFFF
        best_dist = 99
        for data, codeword in enumerate(self.encoding_table):
            dist = self._popcount(codeword ^ r)
            if dist < best_dist:
                best_dist = dist
                best_data = data
        return best_data


# ---------------------------------------------------------------------------
# Symbol-level FEC plugin wrapper
# ---------------------------------------------------------------------------


class GolayFecHandler(BlockFECBase):
    """Golay2412 adapter with per-bit soft-decision and LLR soft-combine.

    3 payload bytes (24 bits) → split into two 12-bit chunks
    → 2× Golay(24,12,8) → 48 coded bits → 6 bytes → symbols.

    When confidence is available, decode_block extracts per-bit LLR from
    symbol confidence, sums LLR across repeat blocks, and calls
    decode_chunk_llr() for optimal soft-decision decoding.
    """

    name = "golay_2412"
    display_name = "GOLAY"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = True
    prelock_ascii_min = 0.60
    locked_ascii_min = 0.45
    trim_trailing_nuls = False
    trim_noise_prefix = True
    tail_max_blocks = 3
    tail_min_reencode_match = 0.40
    tail_min_printable_ratio = 0.30
    tail_ascii_min = 0.60
    is_walsh = False

    def __init__(
        self,
        bits_per_symbol: int = 3,
        interleave_depth: int = 8,
        repeat_blocks: int = 2,
    ):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = Golay2412()

        self.bytes_per_block = 3
        self._enc_bytes = 6
        self._base_bits = self._enc_bytes * 8  # 48
        self._base_symbols_per_block = int(
            math.ceil(
                float(self._base_bits)
                / float(max(1, self.bits_per_symbol))
            )
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = int(
            self._base_symbols_per_block * self.repeat_blocks
        )
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self._build_interleave_perm(
            self._base_symbols_per_block, self.interleave_depth
        )

        self.min_reencode_match = 0.70
        self.min_reencode_match_locked = 0.56
        self.min_reencode_match_tail = 0.42
        self.min_block_metric = 0.35

    # -- Interleaving ---------------------------------------------------------

    @staticmethod
    def _build_interleave_perm(n: int, depth: int) -> List[int]:
        d = max(1, int(depth))
        cols = int(math.ceil(float(n) / float(d)))
        perm: List[int] = []
        for c in range(cols):
            for r in range(d):
                i = r * cols + c
                if i < n:
                    perm.append(int(i))
        if len(perm) != n:
            return list(range(n))
        return perm

    def _interleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        out = [0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def _deinterleave_conf(
        self, conf: Optional[List[float]]
    ) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self._base_symbols_per_block:
            return conf
        src = [float(c) for c in conf]
        out = [0.0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    # -- Encode ---------------------------------------------------------------

    def _encode_base_block(self, data_block: List[int]) -> List[int]:
        blk = list(data_block)
        if len(blk) < 3:
            blk += [0] * (3 - len(blk))
        else:
            blk = blk[:3]

        v = (
            int.from_bytes(bytes([b & 0xFF for b in blk]), "big", signed=False)
            & 0xFFFFFF
        )
        d0 = (v >> 12) & 0xFFF
        d1 = v & 0xFFF

        c0 = int(self.codec.encode_chunk(d0)) & 0xFFFFFF
        c1 = int(self.codec.encode_chunk(d1)) & 0xFFFFFF
        enc = list(c0.to_bytes(3, "big") + c1.to_bytes(3, "big"))
        syms = bytes_to_symbols(
            enc, self.bits_per_symbol, self._base_symbols_per_block
        )
        return self._interleave_symbols(syms)

    def encode_block(self, data_block: List[int]) -> List[int]:
        base = self._encode_base_block(data_block)
        if self.repeat_blocks <= 1:
            return base
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base)
        return out

    # -- LLR extraction -------------------------------------------------------

    def _symbols_to_chunk_llrs(
        self,
        syms: List[int],
        conf: Optional[List[float]],
        llr_scale: float = 4.0,
    ) -> Tuple[List[float], List[float]]:
        """Convert base symbols + confidence to two 24-bit chunk LLR vectors.

        Returns (llr0, llr1) where llr_k[i] = channel LLR for codeword bit i
        (bit 0 = LSB, positive = more likely 0).
        """
        bps = self.bits_per_symbol
        sym_mask = (1 << bps) - 1

        bit_llr: List[float] = []
        for si in range(len(syms)):
            s = int(syms[si]) & sym_mask
            c = (
                max(0.05, min(1.0, float(conf[si])))
                if conf is not None and si < len(conf)
                else 0.6
            )
            for bi in range(bps - 1, -1, -1):
                b = (s >> bi) & 1
                sign = 1.0 if b == 0 else -1.0
                bit_llr.append(sign * llr_scale * c)

        while len(bit_llr) < 48:
            bit_llr.append(0.0)

        # Big-endian byte packing: bit_llr[k] = codeword bit (23-k) for chunk 0,
        # and codeword bit (23 - (k-24)) for chunk 1.
        llr0 = [0.0] * 24
        llr1 = [0.0] * 24
        for k in range(24):
            llr0[23 - k] = bit_llr[k]
            llr1[23 - k] = bit_llr[24 + k]
        return llr0, llr1

    # -- Decode ---------------------------------------------------------------

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        sym_mask = (1 << self.bits_per_symbol) - 1
        blk = [int(s) & sym_mask for s in (symbols_block or [])]
        if len(blk) < self.symbols_per_block:
            blk += [0] * (self.symbols_per_block - len(blk))
        blk = blk[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            else:
                conf = conf[: self.symbols_per_block]

        base = self._base_symbols_per_block
        use_soft = conf is not None

        # -- Collect per-repeat LLR or hard bytes ----------------------------
        rep_llr0: List[List[float]] = []
        rep_llr1: List[List[float]] = []
        all_decoded: List[List[int]] = []
        best_dec: Optional[List[int]] = None
        best_score = -1.0

        for rep in range(self.repeat_blocks):
            s0 = rep * base
            s1 = s0 + base
            part_syms = self._deinterleave_symbols(blk[s0:s1])
            part_conf = self._deinterleave_conf(
                conf[s0:s1] if conf is not None else None
            )

            if use_soft:
                l0, l1 = self._symbols_to_chunk_llrs(part_syms, part_conf)
                rep_llr0.append(l0)
                rep_llr1.append(l1)

                d0, _s0 = self.codec.decode_chunk_llr(l0)
                d1, _s1 = self.codec.decode_chunk_llr(l1)
            else:
                enc_bytes = symbols_to_bytes(
                    part_syms, self.bits_per_symbol, self._enc_bytes
                )
                b = bytes([x & 0xFF for x in enc_bytes])
                c0 = int.from_bytes(b[0:3], "big", signed=False) & 0xFFFFFF
                c1 = int.from_bytes(b[3:6], "big", signed=False) & 0xFFFFFF
                byte_conf = symbols_conf_to_byte_conf(
                    part_conf, self.bits_per_symbol, self._enc_bytes
                )
                d0 = self.codec.decode_chunk(c0, conf=byte_conf[:3] if byte_conf else None, snr_db=snr_db) & 0xFFF
                d1 = self.codec.decode_chunk(c1, conf=byte_conf[3:6] if byte_conf else None, snr_db=snr_db) & 0xFFF

            v = ((d0 & 0xFFF) << 12) | (d1 & 0xFFF)
            dec = list(int(v & 0xFFFFFF).to_bytes(3, "big"))
            all_decoded.append(dec)

            rec = self._encode_base_block(dec)
            n = min(len(rec), base)
            eq = sum(
                1
                for i in range(n)
                if (int(rec[i]) & 0xFF) == (int(blk[s0 + i]) & 0xFF)
            )
            score = float(eq) / float(n) if n > 0 else 0.0
            if score > best_score:
                best_score = score
                best_dec = dec

        # -- LLR soft-combine across repeats ---------------------------------
        if use_soft and self.repeat_blocks > 1 and len(rep_llr0) >= 2:
            comb0 = [0.0] * 24
            comb1 = [0.0] * 24
            for rl0, rl1 in zip(rep_llr0, rep_llr1):
                for i in range(24):
                    comb0[i] += rl0[i]
                    comb1[i] += rl1[i]

            d0c, _s0c = self.codec.decode_chunk_llr(comb0)
            d1c, _s1c = self.codec.decode_chunk_llr(comb1)
            vc = ((d0c & 0xFFF) << 12) | (d1c & 0xFFF)
            dec_c = list(int(vc & 0xFFFFFF).to_bytes(3, "big"))

            rec_c = self._encode_base_block(dec_c)
            n = min(len(rec_c), base)
            eq_c = sum(
                1
                for i in range(n)
                if (int(rec_c[i]) & 0xFF) == (int(blk[i]) & 0xFF)
            )
            score_c = float(eq_c) / float(n) if n > 0 else 0.0
            if score_c > best_score:
                best_score = score_c
                best_dec = dec_c

        # -- Repeat agreement check ------------------------------------------
        if self.repeat_blocks >= 2 and len(all_decoded) >= 2:
            if not all(d == all_decoded[0] for d in all_decoded[1:]):
                if best_score < 0.90:
                    return []

        return best_dec if best_dec is not None else [0, 0, 0]

    def block_metric(
        self,
        symbols_block: List[int],
        bits_per_symbol: int = 3,
        **kwargs: Any,
    ) -> float:
        """Repeat-correlation metric: at correct phase, repeated halves match."""
        _ = kwargs
        sym_mask = (1 << bits_per_symbol) - 1
        syms = [int(s) & sym_mask for s in symbols_block]
        base = self._base_symbols_per_block
        if self.repeat_blocks < 2:
            return 1.0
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
