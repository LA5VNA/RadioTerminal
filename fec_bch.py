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
fec_bch.py - Binary BCH FEC codec for RadioTerminal.

Provides:
- BCHCodec: byte-oriented codec used by fec_arq.py (variable length)
- BCHFecHandler: BlockFECBase adapter (symbol in/out, fixed blocks)

Implementation notes
--------------------
This module uses a compact binary BCH(15,7,t=2) core:
- 7 information bits -> 15 coded bits
- Corrects up to 2 random bit errors per codeword (hard decision)

The user-facing `BCHCodec` API accepts constructor parameters
`BCHCodec(n=..., t=..., auto_params=...)` used by fec_arq.py. This
pure-Python implementation currently uses a fixed BCH(15,7,t=2) core
for deterministic performance.
"""

from __future__ import annotations

import math
from typing import Any, List, Optional

from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


# Exported availability flag used by radioterminal.py.
BCH_AVAILABLE = True


def _popcount(x: int) -> int:
    try:
        return int(x.bit_count())
    except Exception:  # pragma: no cover
        return bin(int(x) & 0xFFFFFFFF).count("1")


def _bits_from_bytes(data: List[int]) -> List[int]:
    out: List[int] = []
    for b in (data or []):
        v = int(b) & 0xFF
        for i in range(7, -1, -1):
            out.append((v >> i) & 1)
    return out


def _bytes_from_bits(bits: List[int], n_bytes: Optional[int] = None) -> List[int]:
    bb = [int(b) & 1 for b in (bits or [])]
    if n_bytes is not None:
        target = int(n_bytes) * 8
        if len(bb) < target:
            bb += [0] * (target - len(bb))
        else:
            bb = bb[:target]
    else:
        pad = (-len(bb)) % 8
        if pad:
            bb += [0] * pad

    out: List[int] = []
    for i in range(0, len(bb), 8):
        v = 0
        for j in range(8):
            v = (v << 1) | (bb[i + j] & 1)
        out.append(v & 0xFF)
    return out


def _bits_to_int(bits: List[int]) -> int:
    v = 0
    for b in (bits or []):
        v = (v << 1) | (int(b) & 1)
    return int(v)


def _int_to_bits(v: int, n_bits: int) -> List[int]:
    out: List[int] = []
    for i in range(int(n_bits) - 1, -1, -1):
        out.append((int(v) >> i) & 1)
    return out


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


class _BCH157:
    """Binary BCH(15,7,t=2) core codec over GF(2)."""

    n = 15
    k = 7
    t = 2

    # Standard BCH(15,7) generator polynomial:
    # g(x) = x^8 + x^7 + x^6 + x^4 + 1
    # represented as bit-mask 1_1101_0001b = 0x1D1.
    g = 0x1D1

    _tables = None  # (enc, exact, hard), built once per process: the build takes ~2 s

    def __init__(self):
        if _BCH157._tables is None:
            self._enc_table = [0] * (1 << self.k)
            self._dec_exact: dict[int, int] = {}
            self._dec_hard = [0] * (1 << self.n)
            self._build_tables()
            _BCH157._tables = (self._enc_table, self._dec_exact, self._dec_hard)
        # Read-only after the build, so every instance can share them.
        self._enc_table, self._dec_exact, self._dec_hard = _BCH157._tables

    @staticmethod
    def _poly_mod(dividend: int, divisor: int) -> int:
        d = int(dividend)
        pdeg = int(divisor).bit_length() - 1
        while d and (d.bit_length() - 1) >= pdeg:
            shift = (d.bit_length() - 1) - pdeg
            d ^= int(divisor) << shift
        return int(d)

    def _encode7(self, data7: int) -> int:
        d = int(data7) & 0x7F
        # Systematic cyclic encoding: c(x) = d(x)*x^(n-k) + rem
        rem = self._poly_mod(d << (self.n - self.k), self.g)
        cw = ((d << (self.n - self.k)) | rem) & ((1 << self.n) - 1)
        return int(cw)

    def _build_tables(self) -> None:
        for d in range(1 << self.k):
            cw = self._encode7(d)
            self._enc_table[d] = cw
            self._dec_exact[cw] = d

        # Hard-decision lookup table for all 15-bit received words.
        for r in range(1 << self.n):
            if r in self._dec_exact:
                self._dec_hard[r] = self._dec_exact[r]
                continue

            best_d = (r >> (self.n - self.k)) & 0x7F
            best_dist = 99
            for d, cw in enumerate(self._enc_table):
                dist = _popcount(cw ^ r)
                if dist < best_dist:
                    best_dist = dist
                    best_d = d
                    if best_dist == 0:
                        break
            self._dec_hard[r] = int(best_d)

    def encode_chunk(self, data7: int) -> int:
        return int(self._enc_table[int(data7) & 0x7F])

    def decode_chunk_hard(self, recv15: int) -> int:
        return int(self._dec_hard[int(recv15) & 0x7FFF])

    def decode_chunk_soft(self, recv15: int, conf_bits: List[float]) -> int:
        r = int(recv15) & 0x7FFF
        # Weighted nearest-neighbor metric. Lower is better.
        # Low confidence => low mismatch penalty.
        rel: List[float] = []
        for i in range(15):
            if i < len(conf_bits):
                c = float(conf_bits[i])
            else:
                c = 0.5
            c = max(0.05, min(1.0, c))
            rel.append(0.2 + (1.6 * c))

        best_d = (r >> 8) & 0x7F
        best_metric = 1e30
        for d, cw in enumerate(self._enc_table):
            diff = cw ^ r
            metric = 0.0
            # Bit order here is irrelevant for distance when weights are per-position.
            for i in range(15):
                if (diff >> i) & 1:
                    metric += rel[i]
            if metric < best_metric:
                best_metric = metric
                best_d = d
        return int(best_d)


class BCHCodec:
    """
    Byte-oriented BCH codec for generic FEC paths.

    Framing:
    - prepend 2-byte payload length (big-endian)
    - convert payload bits to 7-bit chunks (zero-padded tail)
    - BCH(15,7) encode each chunk
    - pack coded bits to bytes

    Decode reverses the process and trims to original length from header.
    """

    def __init__(self, n: int = 255, t: int = 4, auto_params: bool = True):
        # Constructor parameters are accepted and recorded.
        self.requested_n = int(n)
        self.requested_t = int(t)
        self.auto_params = bool(auto_params)

        self.core = _BCH157()
        self.n = int(self.core.n)
        self.k = int(self.core.k)
        self.t = int(self.core.t)

        # Guard thresholds used by RX quality checks when shared.
        self.min_reencode_match = 0.56
        self.min_reencode_match_locked = 0.48
        self.min_reencode_match_tail = 0.42

    def _encode_bits(self, bits: List[int]) -> List[int]:
        bb = [int(b) & 1 for b in (bits or [])]
        pad = (-len(bb)) % self.k
        if pad:
            bb += [0] * pad

        out_bits: List[int] = []
        for i in range(0, len(bb), self.k):
            data7 = _bits_to_int(bb[i : i + self.k])
            cw = self.core.encode_chunk(data7)
            out_bits.extend(_int_to_bits(cw, self.n))
        return out_bits

    def _decode_bits(self, bits: List[int], conf_bits: Optional[List[float]] = None) -> List[int]:
        bb = [int(b) & 1 for b in (bits or [])]
        n_full = (len(bb) // self.n) * self.n
        bb = bb[:n_full]

        conf_use: Optional[List[float]] = None
        if conf_bits is not None:
            conf_use = [max(0.05, min(1.0, float(c))) for c in conf_bits[:n_full]]
            if len(conf_use) < n_full:
                conf_use += [0.5] * (n_full - len(conf_use))

        out_bits: List[int] = []
        for i in range(0, n_full, self.n):
            recv = _bits_to_int(bb[i : i + self.n])
            if conf_use is None:
                d7 = self.core.decode_chunk_hard(recv)
            else:
                d7 = self.core.decode_chunk_soft(recv, conf_use[i : i + self.n])
            out_bits.extend(_int_to_bits(d7, self.k))
        return out_bits

    def encode(self, data_bytes: List[int]) -> List[int]:
        payload = [int(b) & 0xFF for b in (data_bytes or [])]
        ln = len(payload) & 0xFFFF
        framed = [(ln >> 8) & 0xFF, ln & 0xFF] + payload

        bits = _bits_from_bytes(framed)
        coded_bits = self._encode_bits(bits)
        return _bytes_from_bits(coded_bits)

    def decode(
        self,
        fec_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        _ = snr_db
        enc = [int(b) & 0xFF for b in (fec_bytes or [])]
        bits = _bits_from_bytes(enc)

        conf_bits: Optional[List[float]] = None
        if conf is not None:
            conf_bits = []
            for c in conf:
                cc = max(0.05, min(1.0, float(c)))
                conf_bits.extend([cc] * 8)

        dec_bits = self._decode_bits(bits, conf_bits=conf_bits)
        dec_bytes = _bytes_from_bits(dec_bits)
        if len(dec_bytes) < 2:
            return []

        ln = ((dec_bytes[0] & 0xFF) << 8) | (dec_bytes[1] & 0xFF)
        if ln <= 0:
            return []
        payload = dec_bytes[2 : 2 + ln]
        if len(payload) < ln:
            return payload
        return payload


class BCHFecHandler(BlockFECBase):
    """Adapter: 2 payload bytes -> 3x BCH(15,7) -> 45 coded bits -> symbols."""

    name = "bch_15_7"
    display_name = "BCH"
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

    def __init__(self, bits_per_symbol: int = 3, interleave_depth: int = 3, repeat_blocks: int = 2):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = BCHCodec()

        self.bytes_per_block = 2
        # 2 bytes -> 16 info bits -> 3x7-bit segments -> 3 codewords * 15 bits = 45 bits
        self._coded_bits_per_block = 45
        self._enc_bytes = 6  # ceil(45/8)

        self._base_symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = int(self._base_symbols_per_block * self.repeat_blocks)

        if config is not None:
            cfg_d = config.FEC_BCH_INTERLEAVE_DEPTH
            if cfg_d is not None:
                interleave_depth = int(cfg_d)
            cfg_r = config.FEC_BCH_REPEAT_BLOCKS
            if cfg_r is not None:
                repeat_blocks = int(cfg_r)
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = _interleave_perm(self._base_symbols_per_block, self.interleave_depth)

        # Slightly stricter than default to reduce false pre-lock garbage.
        self.min_reencode_match = 0.66
        self.min_reencode_match_locked = 0.56
        self.min_reencode_match_tail = 0.48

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

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self._base_symbols_per_block:
            return conf
        src = [float(c) for c in conf]
        out = [0.0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def _encode_base_block(self, data_block: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in list(data_block)[:2]]
        if len(blk) < 2:
            blk += [0] * (2 - len(blk))

        bits = _bits_from_bytes(blk)
        # Pad to 3 chunks of 7 bits -> 21 bits total.
        if len(bits) < 21:
            bits += [0] * (21 - len(bits))
        else:
            bits = bits[:21]

        coded_bits: List[int] = []
        for i in range(0, 21, 7):
            d7 = _bits_to_int(bits[i : i + 7])
            cw = self.codec.core.encode_chunk(d7)
            coded_bits.extend(_int_to_bits(cw, 15))

        # Pack into 6 bytes (48 bits), last 3 bits are padding.
        enc = _bytes_from_bits(coded_bits, n_bytes=self._enc_bytes)
        syms = bytes_to_symbols(enc, self.bits_per_symbol, self._base_symbols_per_block)
        return self._interleave_symbols(syms)

    def encode_block(self, data_block: List[int]) -> List[int]:
        base = self._encode_base_block(data_block)
        if self.repeat_blocks <= 1:
            return base
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base)
        return out

    def _decode_part(
        self,
        part_syms: List[int],
        part_conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        _ = snr_db
        enc_bytes = symbols_to_bytes(part_syms, self.bits_per_symbol, self._enc_bytes)
        byte_conf = symbols_conf_to_byte_conf(part_conf, self.bits_per_symbol, self._enc_bytes)

        bits = _bits_from_bytes(enc_bytes)[:45]

        conf_bits: Optional[List[float]] = None
        if byte_conf is not None:
            conf_bits = []
            for c in byte_conf:
                cc = max(0.05, min(1.0, float(c)))
                conf_bits.extend([cc] * 8)
            conf_bits = conf_bits[:45]

        dec_bits: List[int] = []
        for i in range(0, 45, 15):
            recv = _bits_to_int(bits[i : i + 15])
            if conf_bits is None:
                d7 = self.codec.core.decode_chunk_hard(recv)
            else:
                d7 = self.codec.core.decode_chunk_soft(recv, conf_bits[i : i + 15])
            dec_bits.extend(_int_to_bits(d7, 7))

        # Keep original 16 payload bits.
        data_bits = dec_bits[:16]
        return _bytes_from_bits(data_bits, n_bytes=2)

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs

        blk = [int(s) & 0xFF for s in symbols_block]
        if len(blk) < self.symbols_per_block:
            blk += [0] * (self.symbols_per_block - len(blk))
        if len(blk) > self.symbols_per_block:
            blk = blk[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            elif len(conf) > self.symbols_per_block:
                conf = conf[: self.symbols_per_block]

        best_dec: Optional[List[int]] = None
        best_score = -1.0

        for rep in range(self.repeat_blocks):
            s0 = rep * self._base_symbols_per_block
            s1 = s0 + self._base_symbols_per_block

            part_syms = self._deinterleave_symbols(blk[s0:s1])
            part_conf = self._deinterleave_conf(conf[s0:s1] if conf is not None else None)

            dec = self._decode_part(part_syms, part_conf, snr_db=snr_db)

            # Consistency score: decode -> re-encode vs received symbol slice.
            rec = self._encode_base_block(dec)
            n = min(len(rec), len(blk[s0:s1]))
            eq = 0
            for i in range(n):
                if (int(rec[i]) & 0xFF) == (int(blk[s0 + i]) & 0xFF):
                    eq += 1
            score = (float(eq) / float(n)) if n > 0 else 0.0
            if score > best_score:
                best_score = score
                best_dec = dec

        return best_dec if best_dec is not None else [0, 0]



# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True

__all__ = [
    "BCH_AVAILABLE",
    "BCHCodec",
    "BCHFecHandler",
    "FEC_SYNC_TONES_INDEPENDENT",
]
