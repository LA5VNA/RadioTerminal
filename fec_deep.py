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
fec_deep.py - Deep-space inspired concatenated FEC codec.

Implements a Voyager-style concatenated chain:
- Outer code: Reed-Solomon RS(255,223) over GF(256)
- Inner code: Convolutional (Viterbi K=7, R=1/2)

Public class:
- DeepSpaceCodec: byte-oriented encode/decode API used by fec_arq.py

Notes
-----
This module is pure Python and intentionally self-contained. It reuses:
- fec_rs.rs_encode_msg / fec_rs.rs_correct_msg for RS over GF(256)
- fec_viterbi.ViterbiK7R12 for inner convolutional code
"""

from __future__ import annotations

import math
from typing import List, Optional

from fec_rs import rs_encode_msg, rs_correct_msg, ReedSolomon84
from fec_viterbi import ViterbiK7R12
from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


class ReedSolomon255223:
    """RS(255,223) byte-block codec (nsym=32, up to 16 byte errors corrected)."""

    n = 255
    k = 223
    nsym = 32

    def encode_block(self, data223: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (data223 or [])][: self.k]
        if len(blk) < self.k:
            blk += [0] * (self.k - len(blk))
        return rs_encode_msg(blk, self.nsym)

    def decode_block(self, code255: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (code255 or [])][: self.n]
        if len(blk) < self.n:
            blk += [0] * (self.n - len(blk))
        try:
            dec = rs_correct_msg(blk, self.nsym)
            return dec[: self.k]
        except Exception:
            return []


class DeepSpaceCodec:
    """
    Concatenated deep-space codec.

    Pipeline:
    payload -> [2-byte length header] -> RS(255,223) -> Viterbi(K7,R1/2) -> bytes

    Decode reverses this path and trims back to original payload length.
    """

    def __init__(self):
        self.outer = ReedSolomon255223()
        self.inner = ViterbiK7R12()

        # Useful guards for consumers that use re-encode checks.
        self.min_reencode_match = 0.62
        self.min_reencode_match_locked = 0.54
        self.min_reencode_match_tail = 0.48

    def _rs_encode_stream(self, data: List[int]) -> List[int]:
        payload = [int(b) & 0xFF for b in (data or [])]
        k = int(self.outer.k)

        pad = (-len(payload)) % k
        if pad:
            payload += [0] * pad

        out: List[int] = []
        for i in range(0, len(payload), k):
            out.extend(self.outer.encode_block(payload[i : i + k]))
        return out

    def _rs_decode_stream(self, data: List[int]) -> List[int]:
        coded = [int(b) & 0xFF for b in (data or [])]
        n = int(self.outer.n)
        out: List[int] = []

        i = 0
        while i + n <= len(coded):
            dec = self.outer.decode_block(coded[i : i + n])
            if dec:
                out.extend(dec)
            i += n
        return out

    def encode(self, data_bytes: List[int]) -> List[int]:
        payload = [int(b) & 0xFF for b in (data_bytes or [])]
        ln = len(payload) & 0xFFFF
        framed = [(ln >> 8) & 0xFF, ln & 0xFF] + payload

        rs_bytes = self._rs_encode_stream(framed)
        return self.inner.encode(rs_bytes)

    def decode(
        self,
        fec_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        coded = [int(b) & 0xFF for b in (fec_bytes or [])]
        if not coded:
            return []

        try:
            rs_bytes = self.inner.decode(coded, conf=conf, snr_db=snr_db)
        except TypeError:
            rs_bytes = self.inner.decode(coded)

        dec = self._rs_decode_stream(rs_bytes)
        if len(dec) < 2:
            return []

        ln = ((dec[0] & 0xFF) << 8) | (dec[1] & 0xFF)
        if ln <= 0:
            return []
        return dec[2 : 2 + ln]


class DeepSpaceFastCodec:
    """
    HF-friendly concatenated codec.

    Pipeline:
    payload -> [2-byte length header] -> RS(8,4) stream -> Viterbi(K7,R1/2) -> bytes

    Compared to full DEEP_SPACE:
    - much shorter blocks
    - faster sync/first-text on noisy HF links
    - lower coding gain than RS(255,223)+Viterbi
    """

    def __init__(self):
        self.outer = ReedSolomon84()
        self.inner = ViterbiK7R12()

        self.min_reencode_match = 0.60
        self.min_reencode_match_locked = 0.52
        self.min_reencode_match_tail = 0.46

    def _rs_encode_stream(self, data: List[int]) -> List[int]:
        src = [int(b) & 0xFF for b in (data or [])]
        k = int(self.outer.k)  # 4
        pad = (-len(src)) % k
        if pad:
            src += [0] * pad
        out: List[int] = []
        for i in range(0, len(src), k):
            out.extend(self.outer.encode_block(src[i : i + k]))
        return out

    def _rs_decode_stream(self, data: List[int]) -> List[int]:
        src = [int(b) & 0xFF for b in (data or [])]
        n = int(self.outer.n)  # 8
        out: List[int] = []
        i = 0
        while i + n <= len(src):
            dec = self.outer.decode_block(src[i : i + n])
            if dec:
                out.extend(dec)
            i += n
        return out

    def encode(self, data_bytes: List[int]) -> List[int]:
        payload = [int(b) & 0xFF for b in (data_bytes or [])]
        ln = len(payload) & 0xFFFF
        framed = [(ln >> 8) & 0xFF, ln & 0xFF] + payload
        rs_bytes = self._rs_encode_stream(framed)
        return self.inner.encode(rs_bytes)

    def decode(
        self,
        fec_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        src = [int(b) & 0xFF for b in (fec_bytes or [])]
        if not src:
            return []
        try:
            rs_bytes = self.inner.decode(src, conf=conf, snr_db=snr_db)
        except TypeError:
            rs_bytes = self.inner.decode(src)
        dec = self._rs_decode_stream(rs_bytes)
        if len(dec) < 2:
            return []
        ln = ((dec[0] & 0xFF) << 8) | (dec[1] & 0xFF)
        if ln <= 0:
            return []
        return dec[2 : 2 + ln]


class DeepSpaceFastFecHandler(BlockFECBase):
    """
    Plugin adapter for DEEP_FAST.

    Fixed block:
    - 4 payload bytes
    - RS(8,4) outer code => 8 bytes
    - Viterbi K=7 R=1/2 => 24 bytes
    - symbols_per_block @ 3 bits/sym => 64 symbols
    """

    name = "deep_fast"
    display_name = "DEEP_FAST"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = True
    prelock_ascii_min = 0.55
    locked_ascii_min = 0.35
    trim_trailing_nuls = False
    trim_noise_prefix = True
    tail_max_blocks = 3
    tail_min_reencode_match = 0.40
    tail_min_printable_ratio = 0.30
    tail_ascii_min = None
    is_walsh = False

    def __init__(self, bits_per_symbol: int = 3, interleave_depth: int = 4):
        self.bits_per_symbol = int(bits_per_symbol)
        self.outer = ReedSolomon84()
        self.inner = ViterbiK7R12()

        self.bytes_per_block = int(self.outer.k)  # 4
        self._rs_bytes = int(self.outer.n)        # 8
        self._enc_bytes = 24
        self.symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )

        if config is not None:
            cfg_d = config.FEC_DEEP_FAST_INTERLEAVE_DEPTH
            if cfg_d is not None:
                interleave_depth = int(cfg_d)
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self._build_interleave_perm(self.symbols_per_block, self.interleave_depth)

        self.min_reencode_match = 0.56
        self.min_reencode_match_locked = 0.48
        self.min_reencode_match_tail = 0.42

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
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        out = [0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self.symbols_per_block:
            return conf
        src = [float(c) for c in conf]
        out = [0.0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def encode_block(self, data_block: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (data_block or [])][: self.bytes_per_block]
        if len(blk) < self.bytes_per_block:
            blk += [0] * (self.bytes_per_block - len(blk))

        rs_bytes = self.outer.encode_block(blk)
        enc = self.inner.encode(rs_bytes)
        if len(enc) < self._enc_bytes:
            enc += [0] * (self._enc_bytes - len(enc))
        elif len(enc) > self._enc_bytes:
            enc = enc[: self._enc_bytes]

        syms = bytes_to_symbols(enc, self.bits_per_symbol, self.symbols_per_block)
        return self._interleave_symbols(syms)

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs,
    ) -> List[int]:
        _ = kwargs
        deilv_syms = self._deinterleave_symbols(list(symbols_block))
        deilv_conf = self._deinterleave_conf(conf_block)
        enc_bytes = symbols_to_bytes(deilv_syms, self.bits_per_symbol, self._enc_bytes)
        byte_conf = symbols_conf_to_byte_conf(deilv_conf, self.bits_per_symbol, self._enc_bytes)

        try:
            rs_bytes = self.inner.decode(enc_bytes, conf=byte_conf, snr_db=snr_db)
        except TypeError:
            rs_bytes = self.inner.decode(enc_bytes)

        rs_in = [int(b) & 0xFF for b in (rs_bytes or [])][: self._rs_bytes]
        if len(rs_in) < self._rs_bytes:
            rs_in += [0] * (self._rs_bytes - len(rs_in))
        return self.outer.decode_block(rs_in)


class DeepSpaceFecHandler(BlockFECBase):
    """
    Plugin adapter for deep-space concatenated coding.

    Fixed block:
    - 221 payload bytes (+2-byte length header => 223 RS input bytes)
    - RS(255,223) outer code
    - Viterbi K=7 R=1/2 inner code => 680 encoded bytes
    """

    name = "deep_space"

    def __init__(self, bits_per_symbol: int = 3, interleave_depth: int = 8):
        self.bits_per_symbol = int(bits_per_symbol)
        self.outer = ReedSolomon255223()
        self.inner = ViterbiK7R12()

        # Reserve 2 bytes in RS payload for per-block length.
        self.bytes_per_block = int(self.outer.k) - 2   # 221
        self._rs_bytes = int(self.outer.n)         # 255
        self._enc_bytes = 680
        self.symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )

        if config is not None:
            cfg_d = config.FEC_DEEP_INTERLEAVE_DEPTH
            if cfg_d is not None:
                interleave_depth = int(cfg_d)
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self._build_interleave_perm(self.symbols_per_block, self.interleave_depth)

        self.min_reencode_match = 0.70
        self.min_reencode_match_locked = 0.62
        self.min_reencode_match_tail = 0.54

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
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        out = [0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self.symbols_per_block:
            return conf
        src = [float(c) for c in conf]
        out = [0.0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def encode_block(self, data_block: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (data_block or [])][: self.bytes_per_block]
        ln = len(blk) & 0xFFFF
        rs_payload = [(ln >> 8) & 0xFF, ln & 0xFF] + blk
        if len(rs_payload) < self.outer.k:
            rs_payload += [0] * (self.outer.k - len(rs_payload))
        rs_bytes = self.outer.encode_block(rs_payload)
        enc = self.inner.encode(rs_bytes)
        if len(enc) < self._enc_bytes:
            enc = enc + [0] * (self._enc_bytes - len(enc))
        elif len(enc) > self._enc_bytes:
            enc = enc[: self._enc_bytes]

        syms = bytes_to_symbols(enc, self.bits_per_symbol, self.symbols_per_block)
        return self._interleave_symbols(syms)

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs,
    ) -> List[int]:
        _ = kwargs
        deilv_syms = self._deinterleave_symbols(list(symbols_block))
        deilv_conf = self._deinterleave_conf(conf_block)
        enc_bytes = symbols_to_bytes(deilv_syms, self.bits_per_symbol, self._enc_bytes)
        byte_conf = symbols_conf_to_byte_conf(deilv_conf, self.bits_per_symbol, self._enc_bytes)

        try:
            rs_bytes = self.inner.decode(enc_bytes, conf=byte_conf, snr_db=snr_db)
        except TypeError:
            rs_bytes = self.inner.decode(enc_bytes)

        rs_in = [int(b) & 0xFF for b in (rs_bytes or [])][: self._rs_bytes]
        if len(rs_in) < self._rs_bytes:
            rs_in += [0] * (self._rs_bytes - len(rs_in))
        dec223 = self.outer.decode_block(rs_in)
        if len(dec223) < 2:
            return []
        ln = ((dec223[0] & 0xFF) << 8) | (dec223[1] & 0xFF)
        if ln < 0:
            ln = 0
        if ln > self.bytes_per_block:
            ln = self.bytes_per_block
        return dec223[2 : 2 + ln]



# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True

__all__ = [
    "DeepSpaceCodec",
    "DeepSpaceFastCodec",
    "ReedSolomon255223",
    "DeepSpaceFecHandler",
    "DeepSpaceFastFecHandler",
    "FEC_SYNC_TONES_INDEPENDENT",
]
