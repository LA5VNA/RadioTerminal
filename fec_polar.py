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
fec_polar.py - Polar(32,16) with CRC-4 aided ML decoding.

Implements:
- PolarCRCSCL: core codec (12 data bits + 4 CRC -> 32-bit codeword, rate 1/2)
- PolarFecHandler: BlockFECBase adapter with soft-decision, interleaving,
  and repeat-block support

Changes from original:
- Correct polar transform (F^⊗n butterfly), giving higher minimum distance.
- Pre-computed bipolar (±1) codebook for fast soft-decision correlation.
- PolarFecHandler now uses decode_chunk_llr() with channel confidence,
  symbol-level interleaving, and LLR soft-combine across repeat blocks.
"""

from __future__ import annotations

import math
from typing import Any, List, Optional, Tuple

try:
    from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes
except Exception:  # pragma: no cover
    BlockFECBase = object  # type: ignore
    bytes_to_symbols = None  # type: ignore
    symbols_to_bytes = None  # type: ignore


class PolarCRCSCL:
    """Polar (N=32) with CRC-aided ML decoding.

    Payload: 12 data bits + 4 CRC-4-ITU bits = 16 information bits.
    Code length N=32, rate 1/2.

    Information-bit positions are chosen by Hamming weight >= 3
    (Reed-Muller style selection maximising minimum distance for N=32, K=16).

    Encoding uses the standard polar transform (Kronecker product F^{⊗5}).
    Decoding is ML search over the full 4096-entry codebook, using either
    hard-decision Hamming distance or soft-decision LLR correlation.
    """

    DATA_BITS = 12
    CRC_BITS = 4
    CODE_BITS = 32
    N = 32

    def __init__(self) -> None:
        self.encoding_table: List[int] = [0] * (1 << self.DATA_BITS)
        self.decoding_table: dict[int, int] = {}

        self.info_positions = [
            i for i in range(self.N) if bin(i).count("1") >= 3
        ]
        if len(self.info_positions) != (self.DATA_BITS + self.CRC_BITS):
            raise ValueError("info_positions must have K=16 for N=32")

        self._codeword_bip: List[List[float]] = [
            [0.0] * self.CODE_BITS for _ in range(1 << self.DATA_BITS)
        ]

        self._init_tables()

    # -- Helpers --------------------------------------------------------------

    @staticmethod
    def _popcount(x: int) -> int:
        return bin(x).count("1")

    @staticmethod
    def _crc4_itu(data: int, n_bits: int) -> int:
        """CRC-4-ITU: polynomial x^4 + x + 1, init 0xF."""
        poly = 0x3
        crc = 0xF
        for i in range(n_bits):
            bit = (data >> (n_bits - 1 - i)) & 1
            crc ^= bit << 3
            if crc & 0x8:
                crc = ((crc << 1) ^ poly) & 0xF
            else:
                crc = (crc << 1) & 0xF
        return crc & 0xF

    def _polar_encode(
        self, info_bits: int, info_positions: List[int], N: int
    ) -> int:
        """Polar encoding with correct F^{⊗n} butterfly transform."""
        u = [0] * N
        info_idx = 0
        for pos in sorted(info_positions):
            u[pos] = (info_bits >> (len(info_positions) - 1 - info_idx)) & 1
            info_idx += 1

        stage = 1
        while stage < N:
            for i in range(0, N, 2 * stage):
                for j in range(stage):
                    u[i + j] ^= u[i + j + stage]
            stage *= 2

        codeword = 0
        for i in range(N):
            codeword |= (u[i] & 1) << i
        return codeword

    def _init_tables(self) -> None:
        for data in range(1 << self.DATA_BITS):
            crc = self._crc4_itu(data, self.DATA_BITS)
            info_bits = (data << self.CRC_BITS) | crc
            cw = self._polar_encode(info_bits, self.info_positions, self.N)
            self.encoding_table[data] = cw
            self.decoding_table[cw] = data

            bip = self._codeword_bip[data]
            for i in range(self.CODE_BITS):
                bip[i] = 1.0 if ((cw >> i) & 1) == 0 else -1.0

    # -- Encode / Decode ------------------------------------------------------

    def encode_chunk(self, data: int) -> int:
        """Encode 12-bit data -> 32-bit codeword."""
        return self.encoding_table[int(data) & 0xFFF]

    def decode_chunk(self, received: int) -> int:
        """Hard-decision ML decode (Hamming distance search)."""
        received = int(received) & 0xFFFFFFFF
        if received in self.decoding_table:
            return self.decoding_table[received]
        min_dist = 33
        best = 0
        for d, cw in enumerate(self.encoding_table):
            dist = bin(received ^ cw).count("1")
            if dist < min_dist:
                min_dist = dist
                best = d
        return best

    def decode_chunk_llr(self, llrs: List[float]) -> Tuple[int, float]:
        """Soft-decision ML decode via byte-partitioned partial-score lookup.

        Splits each 32-bit codeword into 4 bytes and pre-computes the
        partial correlation for each (byte position, byte value) pair.
        Reduces the inner search from 32 ops/codeword to 4 lookups + 3 adds.

        Returns (data, score) where score is the best correlation metric.
        """
        # Pre-compute partial scores for each byte position × 256 byte values
        p0 = [0.0] * 256
        p1 = [0.0] * 256
        p2 = [0.0] * 256
        p3 = [0.0] * 256
        for b in range(256):
            s0 = s1 = s2 = s3 = 0.0
            for i in range(8):
                sign = -1.0 if (b >> i) & 1 else 1.0
                s0 += llrs[i] * sign
                s1 += llrs[8 + i] * sign
                s2 += llrs[16 + i] * sign
                s3 += llrs[24 + i] * sign
            p0[b] = s0
            p1[b] = s1
            p2[b] = s2
            p3[b] = s3

        best_score = -1e30
        best = 0
        enc = self.encoding_table
        for d in range(1 << self.DATA_BITS):
            cw = enc[d]
            score = (
                p0[cw & 0xFF]
                + p1[(cw >> 8) & 0xFF]
                + p2[(cw >> 16) & 0xFF]
                + p3[(cw >> 24) & 0xFF]
            )
            if score > best_score:
                best_score = score
                best = d
        return best, best_score


# ---------------------------------------------------------------------------
# Symbol-level FEC plugin wrapper
# ---------------------------------------------------------------------------


class PolarFecHandler(BlockFECBase):
    """PolarCRCSCL adapter with soft-decision, interleaving, repeats.

    3 payload bytes (24 bits) -> split into two 12-bit chunks
    -> 2x Polar(32,16) -> 64 coded bits -> 8 bytes -> symbols.

    When confidence data is available, decode_block uses decode_chunk_llr()
    for soft-decision ML decoding.  With repeat_blocks > 1, LLR values
    are soft-combined across repeats before a single decode pass.
    """

    name = "polar_32_crc4"
    display_name = "POLAR"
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
    tail_ascii_min = None
    is_walsh = False

    def __init__(
        self,
        bits_per_symbol: int = 3,
        interleave_depth: int = 4,
        repeat_blocks: int = 1,
    ):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = PolarCRCSCL()

        self.bytes_per_block = 3
        self._enc_bytes = 8
        self._base_bits = self._enc_bytes * 8  # 64
        self._base_symbols_per_block = int(
            math.ceil(
                float(self._base_bits)
                / float(max(1, self.bits_per_symbol))
            )
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = (
            self._base_symbols_per_block * self.repeat_blocks
        )
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self._make_interleave_perm(
            self._base_symbols_per_block, self.interleave_depth
        )

        self.min_reencode_match = 0.80
        self.min_reencode_match_locked = 0.70
        self.min_reencode_match_tail = 0.55

    # -- Interleaving ---------------------------------------------------------

    @staticmethod
    def _make_interleave_perm(n: int, depth: int) -> List[int]:
        d = max(1, int(depth))
        cols = int(math.ceil(float(n) / float(d)))
        perm: List[int] = []
        for c in range(cols):
            for r in range(d):
                i = r * cols + c
                if i < n:
                    perm.append(i)
        return perm if len(perm) == n else list(range(n))

    def _interleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        return [int(syms[i]) & 0xFF for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        out = [0] * len(syms)
        for i, v in enumerate(syms):
            out[self._ilv_perm[i]] = int(v) & 0xFF
        return out

    def _deinterleave_conf(
        self, conf: Optional[List[float]]
    ) -> Optional[List[float]]:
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
        blk = [int(b) & 0xFF for b in (data_block or [])]
        if len(blk) < 3:
            blk += [0] * (3 - len(blk))
        else:
            blk = blk[:3]

        v = int.from_bytes(bytes(blk), "big", signed=False) & 0xFFFFFF
        d0 = (v >> 12) & 0xFFF
        d1 = v & 0xFFF

        c0 = int(self.codec.encode_chunk(d0)) & 0xFFFFFFFF
        c1 = int(self.codec.encode_chunk(d1)) & 0xFFFFFFFF
        enc = list(c0.to_bytes(4, "big") + c1.to_bytes(4, "big"))

        base_syms = bytes_to_symbols(
            enc, self.bits_per_symbol, self._base_symbols_per_block
        )
        base_syms = self._interleave_symbols(base_syms)

        if self.repeat_blocks <= 1:
            return list(base_syms)
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base_syms)
        return out

    # -- LLR extraction -------------------------------------------------------

    def _symbols_to_chunk_llrs(
        self,
        syms: List[int],
        conf: Optional[List[float]],
        llr_scale: float = 4.0,
    ) -> Tuple[List[float], List[float]]:
        """Convert base symbols + confidence to two 32-bit chunk LLR vectors.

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

        while len(bit_llr) < 64:
            bit_llr.append(0.0)

        # Big-endian byte packing means bit_llr[k] = codeword bit (31-k)
        # for chunk 0, and bit (31 - (k-32)) for chunk 1.
        llr0 = [0.0] * 32
        llr1 = [0.0] * 32
        for k in range(32):
            llr0[31 - k] = bit_llr[k]
            llr1[31 - k] = bit_llr[32 + k]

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
        bps = self.bits_per_symbol
        sym_mask = (1 << bps) - 1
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

        base = self._base_symbols_per_block
        use_soft = conf is not None

        if use_soft:
            # Collect per-repeat LLRs
            rep_llr0: List[List[float]] = []
            rep_llr1: List[List[float]] = []

            for rep in range(self.repeat_blocks):
                s0 = rep * base
                s1 = s0 + base
                part_syms = self._deinterleave_symbols(syms[s0:s1])
                part_conf = self._deinterleave_conf(
                    conf[s0:s1] if conf is not None else None
                )
                l0, l1 = self._symbols_to_chunk_llrs(
                    part_syms, part_conf
                )
                rep_llr0.append(l0)
                rep_llr1.append(l1)

            # LLR soft-combine across repeats
            comb0 = [0.0] * 32
            comb1 = [0.0] * 32
            for rl0, rl1 in zip(rep_llr0, rep_llr1):
                for i in range(32):
                    comb0[i] += rl0[i]
                    comb1[i] += rl1[i]

            d0, _s0 = self.codec.decode_chunk_llr(comb0)
            d1, _s1 = self.codec.decode_chunk_llr(comb1)
        else:
            # No confidence: hard-decision on first (or only) copy
            part_syms = self._deinterleave_symbols(syms[:base])
            enc_bytes = symbols_to_bytes(part_syms, bps, self._enc_bytes)
            b = bytes([x & 0xFF for x in enc_bytes])
            c0 = int.from_bytes(b[0:4], "big", signed=False) & 0xFFFFFFFF
            c1 = int.from_bytes(b[4:8], "big", signed=False) & 0xFFFFFFFF
            d0 = self.codec.decode_chunk(c0)
            d1 = self.codec.decode_chunk(c1)

        v = ((d0 & 0xFFF) << 12) | (d1 & 0xFFF)
        return list(int(v & 0xFFFFFF).to_bytes(3, "big"))


# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True
