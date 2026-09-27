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

"""rghf_modem.py - Rattlegram-HF (RGHF): COFDM burst modem tuned for HF paths.

Derived from rattlegram_modem.py, which is a port of Rattlegram by
Ahmet Inan (aicodix), an open source project from the internet.  Original
authorship is credited in README.md.  RGHF is a SEPARATE mode: it is NOT
wire-compatible with Rattlegram, it never imports from rattlegram_*, and
rattlegram_*.py is left untouched.  The two modes run side by side.

Provides RGHFModem with the same modem-level interface as CSSModem/BSModem:

  modulate(payload)      -> np.ndarray  (TX audio)
  process_buffer(block)  -> str         (decoded text or "")
  set_center_freq / set_tx_freq / set_rx_freq
  set_sync_callback(cb)
  _reset()

Unchanged from Rattlegram (these already suit HF):
  - 256 OFDM payload subcarriers, 6.25 Hz spacing, 1600 Hz occupied width
  - 160 ms symbol with a 20 ms guard interval (HF delay spread is 0.5-5 ms)
  - Polar code (N=2048) with CRC-32 for FEC
  - Schmidl-Cox synchronisation for time/frequency sync
  - BCH(255,71) preamble with CRC-16 for metadata (call sign + mode)
  - FFT length 1280 at 8 kHz base rate (scales with sample rate)

HF changes versus Rattlegram (see docs and Read_me_Changelog.txt):
  1. Differential QPSK across FREQUENCY instead of across TIME.  Rattlegram
     references the same subcarrier in the previous symbol, 180 ms earlier;
     on a fading ionospheric path the phase has already decorrelated by then,
     which produces an error floor that more transmit power cannot fix.  RGHF
     references the neighbouring subcarrier 6.25 Hz away in the SAME symbol,
     which stays correlated because the HF coherence bandwidth (roughly
     30-300 Hz) is far wider than one subcarrier.  Subcarrier 0 of each symbol
     keeps the old time reference so no capacity is lost; that is 2 bits out
     of 2048 and the polar code absorbs it.
  2. Bit interleaving across the whole codeword, so a fade or a carrier
     (heterodyne) spreads thin errors over the codeword instead of wiping out
     one contiguous block that the polar decoder cannot repair.
  3. Per-subcarrier soft-bit weighting.  Rattlegram scales every subcarrier in
     a symbol by one global precision figure; RGHF de-weights subcarriers that
     disagree strongly with their hard decision, which is what an interfering
     carrier looks like, and erases subcarriers with an implausible amplitude.
  4. Robust polar mode (rate ~1/3, 85 bytes/burst) as the default profile.
  5. Soft-combining of repeated bursts enabled by default.

Mode separation: RGHF uses different Schmidl-Cox and preamble whitening
polynomials and a different payload scrambler seed, so a Rattlegram receiver
does not even sync on an RGHF burst, and vice versa.  Both polynomials are
primitive and give full-period sequences (verified by the self-check at the
bottom of this file).
"""

from __future__ import annotations

import math
import time as _time_mod
from typing import Callable, List, Optional, Tuple

import numpy as np

try:
    import config as _cfg
except Exception:
    _cfg = None

from rghf_sync import RGHFSyncSystem, get_rghf_sync_system
from rghf_protocol import RGHFProtocol

# =====================================================================
#  Constants derived from the C++ template at RATE = 8000
# =====================================================================
_BASE_RATE = 8000
_CODE_ORDER = 11
_CODE_LEN = 1 << _CODE_ORDER          # 2048
_MOD_BITS = 2
_SYMBOL_COUNT = 4
_PAY_CAR_CNT = 256
_PAY_CAR_OFF = -_PAY_CAR_CNT // 2     # -128
_COR_SEQ_LEN = 127
_COR_SEQ_OFF = 1 - _COR_SEQ_LEN      # -126
# RGHF sync/preamble whitening polynomials.  Different from Rattlegram's
# (0b10001001 / 0b100101011) so the two modes never sync on each other.
# Both are primitive: periods 127 and 255, asserted in _self_check().
_COR_SEQ_POLY = 0b10000011            # x^7 + x + 1
_PRE_SEQ_LEN = 255
_PRE_SEQ_OFF = -(_PRE_SEQ_LEN // 2)   # -127  (C++ truncation toward zero)
_PRE_SEQ_POLY = 0b100011101           # x^8 + x^4 + x^3 + x^2 + 1
_MAX_BITS = 1360

# ---------------------------------------------------------------------
#  RGHF HF profile
# ---------------------------------------------------------------------
# Payload scrambler seed.  Rattlegram uses the Xorshift32 default
# (2463534242); a different seed makes the two payload streams mutually
# undecodable even if a receiver ever got past the preamble.
_SCRAMBLE_SEED = 0x5A5A5A5A

# Bit interleaver.  idx -> (idx * stride) mod 2048.  2048 is a power of two,
# so any odd stride is coprime with it and the map is a bijection; no table of
# exceptions and no risk of collisions.  557 puts consecutive code bits about
# two OFDM symbols and 139 subcarriers apart, which is what breaks up a fade.
_ILV_STRIDE = 557

# ---------------------------------------------------------------------
#  Wire profiles
# ---------------------------------------------------------------------
# The three constants above (_COR_SEQ_POLY, _PRE_SEQ_POLY, _SCRAMBLE_SEED) are
# what keeps one mode from decoding another's burst.  RGHFEncoder and
# RGHFDecoder take them as constructor arguments so a second mode can occupy
# the same frame geometry on a different wire profile without a second copy of
# this file.  Both default to the RGHF values, so every existing caller and
# every byte on the air is unchanged.
#
# RGHFARQ is that second mode: same COFDM frame, ARQ link layer on top.  Its
# polynomials are primitive with full period (127 / 255), asserted in
# _self_check() alongside the RGHF pair.
_ARQ_COR_SEQ_POLY = 0b10001111        # x^7 + x^3 + x^2 + x + 1
_ARQ_PRE_SEQ_POLY = 0b100101101       # x^8 + x^5 + x^3 + x^2 + 1
_ARQ_SCRAMBLE_SEED = 0xA5A5A5A5

# The lowest usable subcarrier keeps the across-time reference; every
# subcarrier above it is differential against its left-hand neighbour in the
# same symbol.  Index 1 (offset -127) is the lowest subcarrier the preamble
# actually occupies -- the preamble spans -127..+127 while the payload spans
# -128..+127, so subcarrier 0 has no reference in either Rattlegram or RGHF.
_TIME_REF_CARRIER = 1

_BCH_MINIMAL_POLYS = [
    0b100011101, 0b101110111, 0b111110011, 0b101101001,
    0b110111101, 0b111100111, 0b100101011, 0b111010111,
    0b000010011, 0b101100101, 0b110001011, 0b101100011,
    0b100011011, 0b100111111, 0b110001101, 0b100101101,
    0b101011111, 0b111111001, 0b111000011, 0b100111001,
    0b110101001, 0b000011111, 0b110000111, 0b110110001,
]

# Status codes matching decoder.hh
STATUS_OKAY = 0
STATUS_FAIL = 1
STATUS_SYNC = 2
STATUS_DONE = 3
STATUS_HEAP = 4
STATUS_NOPE = 5
STATUS_PING = 6

# =====================================================================
#  Frozen-bit tables (from polar_tables.hh) -- 3 modes
# =====================================================================
_FROZEN_2048_1392 = np.array([
    0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
    0xffffffff, 0xffffffff, 0x7fffffff, 0x011f7fff,
    0xffffffff, 0x7fffffff, 0x17ffffff, 0x0117177f,
    0x177f7fff, 0x0001037f, 0x0001011f, 0x00000001,
    0xffffffff, 0x177fffff, 0x077f7fff, 0x0001011f,
    0x01173fff, 0x00010117, 0x00010117, 0x00000000,
    0x0117177f, 0x00000017, 0x00000003, 0x00000000,
    0x00000001, 0x00000000, 0x00000000, 0x00000000,
    0x7fffffff, 0x011f7fff, 0x011717ff, 0x00000117,
    0x0017177f, 0x00000003, 0x00000001, 0x00000000,
    0x0001037f, 0x00000001, 0x00000001, 0x00000000,
    0x00000001, 0x00000000, 0x00000000, 0x00000000,
    0x0001011f, 0x00000001, 0x00000001, 0x00000000,
    0x00000001, 0x00000000, 0x00000000, 0x00000000,
    0x00000001, 0x00000000, 0x00000000, 0x00000000,
    0x00000000, 0x00000000, 0x00000000, 0x00000000,
], dtype=np.uint32)

_FROZEN_2048_1056 = np.array([
    0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
    0xffffffff, 0xffffffff, 0xffffffff, 0x7fffffff,
    0xffffffff, 0xffffffff, 0xffffffff, 0x7fffffff,
    0xffffffff, 0x177fffff, 0x177f7fff, 0x0001017f,
    0xffffffff, 0xffffffff, 0xffffffff, 0x177f7fff,
    0x7fffffff, 0x013f7fff, 0x01171fff, 0x00000117,
    0x3fffffff, 0x011717ff, 0x0007177f, 0x00000001,
    0x0001017f, 0x00000001, 0x00000001, 0x00000000,
    0xffffffff, 0x7fffffff, 0x7fffffff, 0x01171fff,
    0x17ffffff, 0x0007177f, 0x0001037f, 0x00000001,
    0x077f7fff, 0x0001013f, 0x00010117, 0x00000001,
    0x00010117, 0x00000000, 0x00000000, 0x00000000,
    0x01173fff, 0x00010117, 0x00000117, 0x00000000,
    0x00000007, 0x00000000, 0x00000000, 0x00000000,
    0x00000001, 0x00000000, 0x00000000, 0x00000000,
    0x00000000, 0x00000000, 0x00000000, 0x00000000,
], dtype=np.uint32)

_FROZEN_2048_712 = np.array([
    0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
    0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
    0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
    0xffffffff, 0xffffffff, 0xffffffff, 0x177fffff,
    0xffffffff, 0xffffffff, 0xffffffff, 0xffffffff,
    0xffffffff, 0xffffffff, 0x7fffffff, 0x011f7fff,
    0xffffffff, 0x7fffffff, 0x1fffffff, 0x0017177f,
    0x177fffff, 0x0001037f, 0x0001011f, 0x00000001,
    0xffffffff, 0xffffffff, 0xffffffff, 0x7fffffff,
    0xffffffff, 0x1fffffff, 0x177fffff, 0x0001077f,
    0xffffffff, 0x177f7fff, 0x013f7fff, 0x00010117,
    0x01171fff, 0x00000117, 0x00000007, 0x00000000,
    0x7fffffff, 0x01173fff, 0x011717ff, 0x00000007,
    0x0003077f, 0x00000001, 0x00000001, 0x00000000,
    0x0001013f, 0x00000001, 0x00000001, 0x00000000,
    0x00000001, 0x00000000, 0x00000000, 0x00000000,
], dtype=np.uint32)

_MODE_TABLE = {
    16: (680,  _FROZEN_2048_712),
    15: (1024, _FROZEN_2048_1056),
    14: (1360, _FROZEN_2048_1392),
}


def _is_frozen(frozen: np.ndarray, idx: int) -> bool:
    return bool((int(frozen[idx // 32]) >> (idx % 32)) & 1)


# =====================================================================
#  Bit interleaver (RGHF addition -- see HF change 2 in the module docstring)
# =====================================================================

# _ILV_MAP[i] is the transmitted position of code bit i.
_ILV_MAP = (np.arange(_CODE_LEN, dtype=np.int64) * _ILV_STRIDE) % _CODE_LEN


def _interleave(code: list[int]) -> list[int]:
    """Reorder a full codeword for transmission."""
    arr = np.asarray(code)
    out = np.empty_like(arr)
    out[_ILV_MAP[:len(arr)]] = arr
    return out.tolist()


def _deinterleave(soft: list[float]) -> list[float]:
    """Undo _interleave on a full soft-bit (LLR) vector."""
    arr = np.asarray(soft, dtype=np.float64)
    return arr[_ILV_MAP].tolist()


# =====================================================================
#  Bit manipulation helpers (bitman.hh port)
# =====================================================================

def _set_be_bit(buf: bytearray, pos: int, val: int) -> None:
    mask = 1 << (7 - pos % 8)
    buf[pos // 8] = (buf[pos // 8] & ~mask) | ((val & 1) << (7 - pos % 8))


def _get_be_bit(buf: bytes | bytearray, pos: int) -> int:
    return (buf[pos // 8] >> (7 - pos % 8)) & 1


def _xor_be_bit(buf: bytearray, pos: int, val: int) -> None:
    buf[pos // 8] ^= (val & 1) << (7 - pos % 8)


def _set_le_bit(buf: bytearray, pos: int, val: int) -> None:
    mask = 1 << (pos % 8)
    buf[pos // 8] = (buf[pos // 8] & ~mask) | ((val & 1) << (pos % 8))


def _get_le_bit(buf: bytes | bytearray, pos: int) -> int:
    return (buf[pos // 8] >> (pos % 8)) & 1


# =====================================================================
#  CRC (crc.hh port) -- table-driven, works for 16- and 32-bit
# =====================================================================

class _CRC:
    def __init__(self, poly: int, width: int):
        self._width = width
        self._mask = (1 << width) - 1
        self._poly = poly & self._mask
        self._crc = 0
        self._lut = self._build_lut()

    def _build_lut(self) -> list[int]:
        lut = []
        for j in range(256):
            tmp = j
            for _ in range(8):
                tmp = ((tmp >> 1) ^ (self._poly if (tmp & 1) else 0)) & self._mask
            lut.append(tmp)
        return lut

    def reset(self, v: int = 0) -> None:
        self._crc = v & self._mask

    def __call__(self, data=None) -> int:
        if data is None:
            return self._crc
        if isinstance(data, bool):
            return self._feed_bit(data)
        if isinstance(data, (int, np.integer)):
            return self._feed_int(int(data))
        raise TypeError

    def _feed_bit(self, bit: bool) -> int:
        tmp = self._crc ^ int(bit)
        self._crc = ((self._crc >> 1) ^ ((tmp & 1) * self._poly)) & self._mask
        return self._crc

    def _feed_byte(self, b: int) -> int:
        tmp = self._crc ^ (b & 0xFF)
        self._crc = ((self._crc >> 8) ^ self._lut[tmp & 0xFF]) & self._mask
        return self._crc

    def _feed_int(self, data: int) -> int:
        nbytes = max(1, (data.bit_length() + 7) // 8)
        if nbytes <= 1:
            return self._feed_byte(data & 0xFF)
        for i in range(min(nbytes, 8)):
            self._feed_byte((data >> (8 * i)) & 0xFF)
        return self._crc

    def feed_u64(self, data: int) -> int:
        """Feed exactly 8 bytes (uint64_t), matching C++ CRC::operator()(uint64_t)."""
        for i in range(8):
            self._feed_byte((data >> (8 * i)) & 0xFF)
        return self._crc

    def feed_bytes(self, data: bytes | bytearray) -> int:
        for b in data:
            self._feed_byte(b)
        return self._crc


def _crc16(poly: int = 0xA8F4) -> _CRC:
    return _CRC(poly, 16)


def _crc32(poly: int = 0x8F6E37A0) -> _CRC:
    return _CRC(poly, 32)


# =====================================================================
#  MLS -- Maximum Length Sequence (mls.hh port)
# =====================================================================

class _MLS:
    def __init__(self, poly: int, reg: int = 1):
        self._poly = poly
        hb = self._hibit(poly)
        self._test = hb >> 1
        self._mask = (hb << 1) - 1
        self._reg = reg

    @staticmethod
    def _hibit(n: int) -> int:
        n |= n >> 1
        n |= n >> 2
        n |= n >> 4
        n |= n >> 8
        n |= n >> 16
        return n ^ (n >> 1)

    def reset(self, r: int = 1) -> None:
        self._reg = r

    def __call__(self) -> bool:
        fb = bool(self._reg & self._test)
        self._reg <<= 1
        self._reg ^= int(fb) * self._poly
        self._reg &= self._mask
        return fb


# =====================================================================
#  Xorshift32 scrambler (xorshift.hh port)
# =====================================================================

class _Xorshift32:
    _Y = np.uint32(2463534242)

    def __init__(self, seed: int | None = None):
        self._y = np.uint32(seed if seed is not None else self._Y)

    def reset(self, seed: int | None = None) -> None:
        self._y = np.uint32(seed if seed is not None else self._Y)

    def __call__(self) -> int:
        y = self._y
        y ^= np.uint32(y << np.uint32(13))
        y ^= np.uint32(y >> np.uint32(17))
        y ^= np.uint32(y << np.uint32(5))
        self._y = y
        return int(y) & 0xFF


# =====================================================================
#  Base-37 call sign encoding/decoding
# =====================================================================

_BASE37_CHARS = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _base37_encode(call_sign: str) -> int:
    acc = 0
    for c in call_sign:
        cu = c.upper()
        if '0' <= cu <= '9':
            v = ord(cu) - ord('0') + 1
        elif 'A' <= cu <= 'Z':
            v = ord(cu) - ord('A') + 11
        else:
            v = 0
        acc = 37 * acc + v
    return acc


def _base37_decode(val: int, length: int = 9) -> str:
    chars = []
    for _ in range(length):
        chars.append(_BASE37_CHARS[val % 37])
        val //= 37
    return ''.join(reversed(chars)).strip()


# =====================================================================
#  QPSK modulation / demodulation (psk.hh port)
# =====================================================================

_RCP_SQRT2 = 1.0 / math.sqrt(2.0)
_QPSK_DIST = 2.0 * _RCP_SQRT2


def _qpsk_map(b0: int, b1: int) -> complex:
    return _RCP_SQRT2 * complex(b0, b1)


def _qpsk_hard(c: complex) -> Tuple[int, int]:
    return (-1 if c.real < 0 else 1, -1 if c.imag < 0 else 1)


def _qpsk_soft(c: complex, precision: float) -> Tuple[float, float]:
    s = _QPSK_DIST * precision
    return (
        max(-127.0, min(127.0, round(c.real * s))),
        max(-127.0, min(127.0, round(c.imag * s))),
    )


def _bpsk_soft(c: complex, precision: float) -> float:
    s = 2.0 * precision
    return max(-127.0, min(127.0, round(c.real * s)))


def _qpsk_hard_vec(cons: np.ndarray) -> np.ndarray:
    """Vectorized QPSK hard decision -> complex constellation points."""
    b0 = np.where(cons.real < 0, -1.0, 1.0)
    b1 = np.where(cons.imag < 0, -1.0, 1.0)
    return _RCP_SQRT2 * (b0 + 1j * b1)


def _qpsk_soft_vec(cons: np.ndarray, precision: float) -> np.ndarray:
    """Vectorized QPSK soft bits. Returns (N, 2) array of soft values."""
    s = _QPSK_DIST * precision
    s0 = np.clip(np.round(cons.real * s), -127.0, 127.0)
    s1 = np.clip(np.round(cons.imag * s), -127.0, 127.0)
    return np.column_stack((s0, s1))


# =====================================================================
#  AGC (mirrors _BSAgc from bs_modem.py)
# =====================================================================

class _AGC:
    def __init__(self, target_rms: float = 0.12, max_gain: float = 40.0,
                 attack: float = 0.05, release: float = 0.003):
        self.target_rms = target_rms
        self.max_gain = max_gain
        self._gain = 1.0
        self._attack = attack
        self._release = release
        self._fast_attack = min(attack * 4, 0.5)

    def process(self, samples: np.ndarray) -> np.ndarray:
        rms = float(np.sqrt(np.mean(samples ** 2)))
        if rms < 1e-8:
            return samples
        desired = min(max(self.target_rms / rms, 1.0 / self.max_gain), self.max_gain)
        if desired > self._gain:
            ratio = desired / max(self._gain, 1e-6)
            alpha = self._fast_attack if ratio > 3.0 else self._attack
        else:
            alpha = self._release
        self._gain += alpha * (desired - self._gain)
        return (samples * np.float32(self._gain)).astype(np.float32)

    def reset(self) -> None:
        self._gain = 1.0


# =====================================================================
#  Theil-Sen estimator (theil_sen.hh port)
# =====================================================================

def _theil_sen_fit(x: np.ndarray, y: np.ndarray) -> Tuple[float, float]:
    """Return (intercept, slope) via Theil-Sen estimator.
    Uses numpy broadcasting for O(n^2) memory but vectorized computation."""
    n = len(x)
    if n < 2:
        return (0.0, 0.0)
    dx = x[np.newaxis, :] - x[:, np.newaxis]
    dy = y[np.newaxis, :] - y[:, np.newaxis]
    upper = np.triu_indices(n, k=1)
    dx_u = dx[upper]
    dy_u = dy[upper]
    valid = dx_u != 0
    if not np.any(valid):
        return (0.0, 0.0)
    slopes = dy_u[valid] / dx_u[valid]
    slope = float(np.median(slopes))
    intercepts = y - slope * x
    yint = float(np.median(intercepts))
    return (yint, slope)


# =====================================================================
#  BCH(255,71) encoder (bose_chaudhuri_hocquenghem_encoder.hh port)
# =====================================================================

class _BCHEncoder:
    N = 255
    K = 71
    NP = N - K  # 184

    def __init__(self, minimal_polynomials: list[int]):
        self._generator = self._build_generator(minimal_polynomials)

    def _build_generator(self, min_polys: list[int]) -> bytearray:
        NP = self.NP
        G = (NP + 1 + 7) // 8
        gen = bytearray(G)
        _set_be_bit(gen, NP, 1)
        gen_degree = 1
        for m in min_polys:
            m_degree = m.bit_length() - 1
            for i in range(gen_degree, -1, -1):
                if not _get_be_bit(gen, NP - i):
                    continue
                _set_be_bit(gen, NP - i, m & 1)
                for j in range(1, m_degree + 1):
                    _xor_be_bit(gen, NP - (i + j), (m >> j) & 1)
            gen_degree += m_degree
        for i in range(NP):
            _set_be_bit(gen, i, _get_be_bit(gen, i + 1))
        _set_be_bit(gen, NP, 0)
        return gen

    def encode(self, data: bytes | bytearray, data_len: int | None = None) -> bytearray:
        if data_len is None:
            data_len = self.K
        NP = self.NP
        parity = bytearray((NP + 7) // 8)
        gen = self._generator
        for i in range(data_len):
            if _get_be_bit(data, i) != _get_be_bit(parity, 0):
                for l in range((NP - 1) // 8):
                    parity[l] = (gen[l] ^ (((parity[l] << 1) | (parity[l + 1] >> 7)) & 0xFF)) & 0xFF
                parity[(NP - 1) // 8] = (gen[(NP - 1) // 8] ^ ((parity[(NP - 1) // 8] << 1) & 0xFF)) & 0xFF
            else:
                for l in range((NP - 1) // 8):
                    parity[l] = (((parity[l] << 1) | (parity[l + 1] >> 7)) & 0xFF)
                parity[(NP - 1) // 8] = ((parity[(NP - 1) // 8] << 1) & 0xFF)
        return parity


# =====================================================================
#  BCH(255,71) generator matrix + OSD decoder (osd.hh port)
# =====================================================================

class _BCHGeneratorMatrix:
    N = 255
    K = 71
    NP = N - K

    @staticmethod
    def build(minimal_polynomials: list[int]) -> np.ndarray:
        N, K, NP = 255, 71, 184
        genpoly = np.zeros(N, dtype=np.int8)
        genpoly[NP] = 1
        genpoly_degree = 1
        for m in minimal_polynomials:
            m_degree = m.bit_length() - 1
            for i in range(genpoly_degree, -1, -1):
                if not genpoly[NP - i]:
                    continue
                genpoly[NP - i] = m & 1
                for j in range(1, m_degree + 1):
                    genpoly[NP - (i + j)] ^= (m >> j) & 1
            genpoly_degree += m_degree

        genmat = np.zeros((K, N), dtype=np.int8)
        genmat[0, :NP + 1] = genpoly[:NP + 1]
        for j in range(1, K):
            genmat[j, j:j + NP + 1] = genpoly[:NP + 1]

        for k in range(K - 1, 0, -1):
            for j in range(k):
                if genmat[j, k]:
                    genmat[j] ^= genmat[k]
        return genmat


class _OSD:
    """Ordered Statistics Decoder for BCH(255,71) with order 2."""

    def __init__(self, genmat: np.ndarray):
        self._genmat_orig = genmat.copy()
        self.N = 255
        self.K = 71

    def decode(self, soft: np.ndarray) -> Optional[bytearray]:
        N, K = self.N, self.K
        perm = np.arange(N, dtype=np.int32)
        abs_soft = np.abs(np.clip(soft.astype(np.float64), -127, 127))
        order = np.argsort(-abs_soft)
        perm = perm[order]

        G = self._genmat_orig[:, perm].copy()

        if not self._row_echelon(G, perm, K, N):
            return None
        self._systematic(G, K, N)

        softperm = np.clip(soft[perm].astype(np.float64), -127, 127)

        codeword = np.zeros(N, dtype=np.int8)
        for i in range(K):
            codeword[i] = 1 if softperm[i] < 0 else 0
        self._encode_cw(codeword, G, K, N)

        candidate = codeword.copy()
        best = self._metric(codeword, softperm, N)

        for a in range(K):
            self._flip(codeword, G, a, N)
            met = self._metric(codeword, softperm, N)
            if met > best:
                best = met
                candidate[:] = codeword
            for b in range(a + 1, K):
                self._flip(codeword, G, b, N)
                met = self._metric(codeword, softperm, N)
                if met > best:
                    best = met
                    candidate[:] = codeword
                self._flip(codeword, G, b, N)
            self._flip(codeword, G, a, N)

        result = bytearray((N + 7) // 8)
        for i in range(N):
            _set_be_bit(result, int(perm[i]), int(candidate[i]))
        return result

    @staticmethod
    def _row_echelon(G: np.ndarray, perm: np.ndarray, K: int, N: int) -> bool:
        for k in range(K):
            pivot_found = False
            for j in range(k, K):
                if G[j, k]:
                    if j != k:
                        G[[j, k]] = G[[k, j]]
                    pivot_found = True
                    break
            if not pivot_found:
                for col in range(k + 1, N):
                    for h in range(k, K):
                        if G[h, col]:
                            perm[k], perm[col] = perm[col], perm[k]
                            G[:, [k, col]] = G[:, [col, k]]
                            if h != k:
                                G[[h, k]] = G[[k, h]]
                            pivot_found = True
                            break
                    if pivot_found:
                        break
            if not G[k, k]:
                return False
            for j in range(k + 1, K):
                if G[j, k]:
                    G[j] ^= G[k]
        return True

    @staticmethod
    def _systematic(G: np.ndarray, K: int, N: int) -> None:
        for k in range(K - 1, 0, -1):
            for j in range(k):
                if G[j, k]:
                    G[j] ^= G[k]

    @staticmethod
    def _encode_cw(cw: np.ndarray, G: np.ndarray, K: int, N: int) -> None:
        for i in range(K, N):
            cw[i] = cw[0] & G[0, i]
        for j in range(1, K):
            for i in range(K, N):
                cw[i] ^= cw[j] & G[j, i]

    @staticmethod
    def _flip(cw: np.ndarray, G: np.ndarray, j: int, N: int) -> None:
        cw[:N] ^= G[j, :N]

    @staticmethod
    def _metric(hard: np.ndarray, soft: np.ndarray, N: int) -> float:
        return float(np.sum((1 - 2 * hard[:N].astype(np.float64)) * soft[:N]))


# =====================================================================
#  Polar encoder (polar_encoder.hh + polar.hh port)
# =====================================================================

def _polar_butterfly(cw: np.ndarray, length: int) -> None:
    """In-place butterfly transform using numpy slicing."""
    h = 2
    while h < length:
        for i in range(0, length, 2 * h):
            cw[i:i + h] *= cw[i + h:i + 2 * h]
        h *= 2


def _polar_init_pairs(message: list[int], frozen: np.ndarray, length: int) -> np.ndarray:
    """Initialize codeword pairs from message and frozen bits."""
    cw = np.ones(length, dtype=np.int8)
    msg_idx = 0
    frozen_even = np.array([_is_frozen(frozen, i) for i in range(0, length, 2)], dtype=bool)
    frozen_odd = np.array([_is_frozen(frozen, i) for i in range(1, length, 2)], dtype=bool)
    for k in range(length // 2):
        if frozen_even[k]:
            m0 = 1
        else:
            m0 = message[msg_idx]; msg_idx += 1
        if frozen_odd[k]:
            m1 = 1
        else:
            m1 = message[msg_idx]; msg_idx += 1
        cw[2 * k] = m0 * m1
        cw[2 * k + 1] = m1
    return cw


class _PolarEnc:
    """Non-systematic polar encoder matching CODE::PolarEncoder<int8_t>."""

    def encode(self, message: list[int], frozen: np.ndarray, level: int) -> list[int]:
        length = 1 << level
        cw = _polar_init_pairs(message, frozen, length)
        _polar_butterfly(cw, length)
        return cw.tolist()


class _PolarSysEnc:
    """Systematic polar encoder matching CODE::PolarSysEnc<int8_t>."""

    def encode(self, message: list[int], frozen: np.ndarray, level: int) -> list[int]:
        length = 1 << level
        cw = _polar_init_pairs(message, frozen, length)
        _polar_butterfly(cw, length)

        frozen_even = np.array([_is_frozen(frozen, i) for i in range(0, length, 2)], dtype=bool)
        frozen_odd = np.array([_is_frozen(frozen, i) for i in range(1, length, 2)], dtype=bool)
        for k in range(length // 2):
            m0 = np.int8(1) if frozen_even[k] else cw[2 * k]
            m1 = np.int8(1) if frozen_odd[k] else cw[2 * k + 1]
            cw[2 * k] = m0 * m1
            cw[2 * k + 1] = m1

        _polar_butterfly(cw, length)
        return cw.tolist()


class _PolarEncoderWrapper:
    """Full polar encoder: message -> NRZ + CRC-32 -> systematic polar encode."""

    def __init__(self):
        self._crc = _crc32(0x8F6E37A0)
        self._sys_enc = _PolarSysEnc()

    def encode(self, message: bytes, frozen: np.ndarray, data_bits: int) -> list[int]:
        nrz_msg = []
        for i in range(data_bits):
            bit = _get_le_bit(message, i)
            nrz_msg.append(1 - 2 * bit)

        self._crc.reset()
        for i in range(data_bits // 8):
            self._crc(message[i])
        crc_val = self._crc()
        for i in range(32):
            nrz_msg.append(1 - 2 * ((crc_val >> i) & 1))

        code = self._sys_enc.encode(nrz_msg, frozen, _CODE_ORDER)
        return code


# =====================================================================
#  Polar SC decoder (simplified from SCL for Python performance)
# =====================================================================

class _PolarSCDecoder:
    """Successive Cancellation decoder for polar codes.

    Numpy-vectorized SC decoder (list size 1). The three inner operations
    (f, g, combine) use numpy slice arithmetic instead of Python loops,
    giving a large speedup for N=2048.
    """

    def __init__(self):
        self._frozen_cache: dict[int, np.ndarray] = {}

    def _get_frozen_mask(self, frozen: np.ndarray, length: int) -> np.ndarray:
        key = id(frozen)
        if key not in self._frozen_cache or len(self._frozen_cache[key]) != length:
            mask = np.array([_is_frozen(frozen, i) for i in range(length)], dtype=bool)
            self._frozen_cache[key] = mask
        return self._frozen_cache[key]

    def decode(self, soft_input: list[float], frozen: np.ndarray, level: int) -> list[int]:
        length = 1 << level
        llr = np.zeros(2 * length, dtype=np.float64)
        llr[length:2 * length] = soft_input[:length]

        hard = np.ones(length, dtype=np.float64)
        self._decode_recursive(llr, hard, frozen, 0, length)
        return hard.astype(np.int32).tolist()

    def _decode_recursive(self, llr: np.ndarray, hard: np.ndarray,
                          frozen: np.ndarray, offset: int, length: int) -> None:
        if length == 1:
            if _is_frozen(frozen, offset):
                hard[offset] = 1.0
            else:
                hard[offset] = 1.0 if llr[1] >= 0 else -1.0
            return

        half = length // 2
        pb = length
        lb = half

        a = llr[pb:pb + half]
        b = llr[pb + half:pb + length]
        llr[lb:lb + half] = np.sign(a * b) * np.minimum(np.abs(a), np.abs(b))

        self._decode_recursive(llr, hard, frozen, offset, half)

        a = llr[pb:pb + half]
        b = llr[pb + half:pb + length]
        u = hard[offset:offset + half]
        llr[lb:lb + half] = b + a * np.sign(u)

        self._decode_recursive(llr, hard, frozen, offset + half, half)

        hard[offset:offset + half] *= hard[offset + half:offset + length]


class _PolarDecoderWrapper:
    """Full polar decoder: soft code -> SC decode -> CRC-32 check -> descrambled message."""

    def __init__(self):
        self._crc = _crc32(0x8F6E37A0)
        self._sc = _PolarSCDecoder()
        self._unfrozen_cache: dict[int, np.ndarray] = {}

    def _get_unfrozen(self, frozen: np.ndarray) -> np.ndarray:
        key = id(frozen)
        if key not in self._unfrozen_cache:
            self._unfrozen_cache[key] = np.array(
                [i for i in range(_CODE_LEN) if not _is_frozen(frozen, i)], dtype=np.int32)
        return self._unfrozen_cache[key]

    def decode(self, code: list[int], frozen: np.ndarray, data_bits: int,
               skip_crc: bool = False) -> Optional[Tuple[bytearray, int]]:
        crc_bits = data_bits + 32

        decoded = self._sc.decode(code, frozen, _CODE_ORDER)
        dec_arr = np.asarray(decoded, dtype=np.float64)

        unfrozen = self._get_unfrozen(frozen)
        msg_vals = dec_arr[unfrozen[:crc_bits]]

        self._crc.reset()
        for v in msg_vals:
            self._crc(bool(v < 0))

        crc_ok = self._crc() == 0

        if not crc_ok and not skip_crc:
            return None

        data_vals = msg_vals[:data_bits]
        bits = (data_vals < 0).astype(np.uint8)
        message = bytearray(data_bits // 8)
        for i in range(data_bits):
            if bits[i]:
                message[i >> 3] |= 1 << (i & 7)

        code_arr = np.asarray(code, dtype=np.float64)
        data_indices = unfrozen[:data_bits]
        flips = int(np.sum((code_arr[data_indices] < 0) != (dec_arr[data_indices] < 0)))

        return (message, flips)


# =====================================================================
#  OFDM helpers
# =====================================================================

def _bin(carrier: int, symbol_length: int, carrier_offset: int = 0) -> int:
    return (carrier + carrier_offset + symbol_length) % symbol_length


def _nrz(bit: bool) -> int:
    return 1 - 2 * int(bit)


# =====================================================================
#  PAPR improvement (papr.hh port -- simplified single-pass)
# =====================================================================

def _improve_papr(freq: np.ndarray, symbol_length: int) -> np.ndarray:
    N = symbol_length
    used = (freq.real != 0) | (freq.imag != 0)
    td = np.fft.ifft(freq) * N          # unnormalized IFFT
    factor = 1.0 / np.sqrt(float(N))
    td *= factor                          # scale to unit power
    pwr = np.abs(td) ** 2
    clip_mask = pwr > 1.0
    if np.any(clip_mask):
        td[clip_mask] /= np.sqrt(pwr[clip_mask])
    result = factor * np.fft.fft(td)     # unnormalized FFT then scale
    return np.where(used, result, 0.0 + 0.0j)


# =====================================================================
#  Schmidl-Cox correlator (schmidl_cox.hh port)
# =====================================================================

class _SchmidlCoxCorrelator:
    """Streaming Schmidl-Cox correlator for OFDM sync detection."""

    def __init__(self, cor_sequence: np.ndarray, symbol_len: int, guard_len: int,
                 search_pos: int):
        self.symbol_len = symbol_len
        self.guard_len = guard_len
        self.search_pos = search_pos
        self.half_sym = symbol_len // 2

        kern = np.fft.fft(cor_sequence[:self.half_sym])
        self._kern = np.conj(kern) / self.half_sym

        match_len = guard_len | 1
        self._match_del = (match_len - 1) // 2
        self._match_len = match_len

        self._lo_thr = 0.17 * match_len
        self._hi_thr = 0.19 * match_len

        self.symbol_pos = 0
        self.cfo_rad = 0.0
        self.frac_cfo = 0.0

        self._cor_buf = np.zeros(symbol_len, dtype=np.complex128)
        self._pwr_buf = np.zeros(2 * symbol_len, dtype=np.float64)
        self._match_buf = np.zeros(match_len, dtype=np.float64)
        self._phase_buf = np.zeros(self._match_del + 1, dtype=np.float64)
        self._cor_idx = 0
        self._pwr_idx = 0
        self._match_idx = 0
        self._phase_idx = 0

        self._cor_sum = 0.0 + 0.0j
        self._pwr_sum = 0.0
        self._match_sum = 0.0

        self._collecting = False
        self._was_collecting = False
        self._timing_max = 0.0
        self._phase_max = 0.0
        self._index_max = 0

    def process_block(self, buf: np.ndarray, buf_offset: int) -> bool:
        sp = self.search_pos
        sl = self.symbol_len

        s1 = buf[buf_offset + sp + sl]
        s2 = buf[buf_offset + sp + 2 * sl]
        new_cor = s1 * np.conj(s2)
        old_cor = self._cor_buf[self._cor_idx]
        self._cor_buf[self._cor_idx] = new_cor
        self._cor_idx = (self._cor_idx + 1) % sl
        self._cor_sum += new_cor - old_cor
        P = self._cor_sum

        new_pwr = float(np.abs(s2) ** 2)
        old_pwr = self._pwr_buf[self._pwr_idx]
        self._pwr_buf[self._pwr_idx] = new_pwr
        self._pwr_idx = (self._pwr_idx + 1) % (2 * sl)
        self._pwr_sum += new_pwr - old_pwr
        R = max(0.5 * self._pwr_sum, 0.00001 * sl)

        P_norm = float(np.abs(P) ** 2)
        new_match = P_norm / (R * R)
        old_match = self._match_buf[self._match_idx]
        self._match_buf[self._match_idx] = new_match
        self._match_idx = (self._match_idx + 1) % self._match_len
        self._match_sum += new_match - old_match
        timing = self._match_sum

        phase_val = float(np.angle(P))
        if len(self._phase_buf) > 0:
            delayed_phase = self._phase_buf[self._phase_idx % len(self._phase_buf)]
            self._phase_buf[self._phase_idx % len(self._phase_buf)] = phase_val
            self._phase_idx += 1
        else:
            delayed_phase = phase_val

        collect = timing > self._lo_thr if not self._collecting else timing > self._lo_thr * 0.9
        if timing > self._hi_thr:
            self._collecting = True
        if not collect:
            self._collecting = False

        process = self._was_collecting and not self._collecting
        self._was_collecting = self._collecting

        if not collect and not process:
            return False

        if self._timing_max < timing:
            self._timing_max = timing
            self._phase_max = delayed_phase
            self._index_max = self._match_del
        elif self._index_max < sl + self.guard_len + self._match_del:
            self._index_max += 1

        if not process:
            return False

        self.frac_cfo = self._phase_max / sl

        sym_pos = sp - self._index_max
        self._index_max = 0
        self._timing_max = 0.0

        osc_phase = 0.0
        half = self.half_sym
        tmp1 = np.zeros(half, dtype=np.complex128)
        for i in range(half):
            osc = np.exp(1j * osc_phase)
            osc_phase += self.frac_cfo
            tmp1[i] = buf[buf_offset + i + sym_pos + sl] * osc

        tmp0 = np.fft.fft(tmp1)

        min_pwr = float(np.mean(np.abs(tmp0) ** 2))
        tmp1_demod = np.zeros(half, dtype=np.complex128)
        for i in range(half):
            prev_i = (i - 1 + half) % half
            cn = tmp0[i]
            cp = tmp0[prev_i]
            if np.abs(cn) ** 2 > min_pwr and np.abs(cp) ** 2 > min_pwr:
                cons = cn / cp
                if np.abs(cons) ** 2 < 4:
                    tmp1_demod[i] = cons
        tmp0_corr = np.fft.fft(tmp1_demod)
        tmp0_corr *= self._kern
        tmp1_result = np.fft.ifft(tmp0_corr)

        powers = np.abs(tmp1_result) ** 2
        shift = int(np.argmax(powers))
        peak = powers[shift]
        sorted_pwr = np.sort(powers)
        next_peak = sorted_pwr[-2] if len(sorted_pwr) > 1 else 0.0

        if peak <= next_peak * 4:
            return False

        pos_err = round(np.angle(tmp1_result[shift]) * half / (2 * np.pi))
        if abs(pos_err) > self.guard_len // 2:
            return False
        sym_pos -= pos_err

        self.cfo_rad = shift * (2 * np.pi / half) - self.frac_cfo
        if self.cfo_rad >= np.pi:
            self.cfo_rad -= 2 * np.pi

        self.symbol_pos = sym_pos
        return True


# =====================================================================
#  RGHFEncoder
# =====================================================================

class RGHFEncoder:
    def __init__(self, rate: int = 48000,
                 cor_poly: int = _COR_SEQ_POLY,
                 pre_poly: int = _PRE_SEQ_POLY,
                 scramble_seed: int = _SCRAMBLE_SEED):
        self._cor_poly = int(cor_poly)
        self._pre_poly = int(pre_poly)
        self._scramble_seed = int(scramble_seed)
        self._rate = rate
        self._symbol_length = (1280 * rate) // _BASE_RATE
        self._guard_length = self._symbol_length // 8
        self._extended_length = self._symbol_length + self._guard_length
        self._carrier_offset = 0
        self._bch = _BCHEncoder(_BCH_MINIMAL_POLYS)
        self._crc = _crc16(0xA8F4)
        self._polar = _PolarEncoderWrapper()
        self._code: list[int] = []
        self._meta_data = 0
        self._operation_mode = 0
        self._guard = np.zeros(self._guard_length, dtype=np.complex128)

    def configure(self, payload: bytes, call_sign: str = "",
                  carrier_frequency: int = 1500, noise_symbols: int = 0) -> None:
        plen = len(payload)
        if plen == 0:
            self._operation_mode = 0
        elif plen <= 85:
            self._operation_mode = 16
        elif plen <= 128:
            self._operation_mode = 15
        else:
            self._operation_mode = 14

        sl = self._symbol_length
        # Snap the carrier to an even FFT bin (12.5 Hz grid): odd-bin carriers
        # fall half-way between the receiver's correlator bins and cannot be
        # frequency-resolved by the decoder (ours or the Rattlegram app).
        # 1500 Hz maps to bin 240 and is unaffected.
        self._carrier_offset = 2 * int(round(carrier_frequency * sl / (2.0 * self._rate)))
        self._meta_data = (_base37_encode(call_sign) << 8) | self._operation_mode
        self._guard[:] = 0

        if self._operation_mode == 0:
            self._code = []
            return

        data_bits, frozen = _MODE_TABLE[self._operation_mode]
        scrambler = _Xorshift32(self._scramble_seed)
        mesg = bytearray(data_bits // 8)
        for i in range(data_bits // 8):
            b = payload[i] if i < plen else 0
            mesg[i] = b ^ scrambler()

        # HF change 2: interleave the finished codeword so that a fade or an
        # interfering carrier hits scattered bits instead of one solid block.
        self._code = _interleave(self._polar.encode(mesg, frozen, data_bits))

    def produce(self) -> np.ndarray:
        """Produce the full TX burst as a float32 array."""
        sl = self._symbol_length
        gl = self._guard_length
        el = self._extended_length

        symbols: list[np.ndarray] = []
        is_data = []

        sc_sym = self._make_schmidl_cox()
        symbols.append(sc_sym)
        is_data.append(True)

        pre_sym, prev = self._make_preamble()
        symbols.append(pre_sym)
        is_data.append(True)

        if self._operation_mode:
            for sym_num in range(_SYMBOL_COUNT):
                pay_sym, prev = self._make_payload_symbol(sym_num, prev)
                symbols.append(pay_sym)
                is_data.append(True)

        silence = np.zeros(sl, dtype=np.complex128)
        symbols.append(silence)
        is_data.append(False)

        output_parts: list[np.ndarray] = []
        guard = np.zeros(gl, dtype=np.complex128)

        x_arr = np.arange(gl, dtype=np.float64) / max(gl - 1, 1)
        x_data = np.minimum(x_arr, 0.5) / 0.5
        y_data = 0.5 * (1 - np.cos(np.pi * x_data))
        y_nodata = 0.5 * (1 - np.cos(np.pi * x_arr))

        for idx, (sym, data_sym) in enumerate(zip(symbols, is_data)):
            out = np.zeros(el, dtype=np.complex128)
            tail = sym[sl - gl:]
            y = y_data if data_sym else y_nodata
            out[:gl] = guard * (1 - y) + tail * y
            guard[:] = sym[:gl]
            out[gl:] = sym[:sl]
            output_parts.append(out.real.astype(np.float32))

        audio = np.concatenate(output_parts)
        np.clip(audio, -1.0, 1.0, out=audio)
        return audio.astype(np.float32)

    def _bin(self, carrier: int) -> int:
        return _bin(carrier, self._symbol_length, self._carrier_offset)

    def _transform(self, freq: np.ndarray) -> np.ndarray:
        """Unnormalized IFFT then scale by 1/sqrt(8*SL), matching the C++ encoder."""
        sl = self._symbol_length
        freq = _improve_papr(freq, sl)
        td = np.fft.ifft(freq) * sl
        td /= np.sqrt(8.0 * sl)
        return td

    def _make_schmidl_cox(self) -> np.ndarray:
        sl = self._symbol_length
        seq = _MLS(self._cor_poly)
        factor = np.sqrt(2.0 * sl / _COR_SEQ_LEN)
        freq = np.zeros(sl, dtype=np.complex128)
        freq[self._bin(_COR_SEQ_OFF - 2)] = factor
        for i in range(_COR_SEQ_LEN):
            freq[self._bin(2 * i + _COR_SEQ_OFF)] = _nrz(seq())
        for i in range(_COR_SEQ_LEN):
            freq[self._bin(2 * i + _COR_SEQ_OFF)] *= freq[self._bin(2 * (i - 1) + _COR_SEQ_OFF)]
        return self._transform(freq)

    def _make_preamble(self) -> Tuple[np.ndarray, np.ndarray]:
        sl = self._symbol_length
        md = self._meta_data

        data = bytearray(9)
        for i in range(55):
            _set_be_bit(data, i, (md >> i) & 1)
        self._crc.reset()
        self._crc.feed_u64(md << 9)
        cs = self._crc()
        for i in range(16):
            _set_be_bit(data, i + 55, (cs >> i) & 1)
        parity = self._bch.encode(data)

        seq = _MLS(self._pre_poly)
        factor = np.sqrt(float(sl) / _PRE_SEQ_LEN)
        freq = np.zeros(sl, dtype=np.complex128)
        freq[self._bin(_PRE_SEQ_OFF - 1)] = factor
        for i in range(71):
            freq[self._bin(i + _PRE_SEQ_OFF)] = _nrz(_get_be_bit(data, i))
        for i in range(71, _PRE_SEQ_LEN):
            freq[self._bin(i + _PRE_SEQ_OFF)] = _nrz(_get_be_bit(parity, i - 71))
        for i in range(_PRE_SEQ_LEN):
            freq[self._bin(i + _PRE_SEQ_OFF)] *= freq[self._bin(i - 1 + _PRE_SEQ_OFF)]
        for i in range(_PRE_SEQ_LEN):
            freq[self._bin(i + _PRE_SEQ_OFF)] *= _nrz(seq())

        prev = np.zeros(_PAY_CAR_CNT, dtype=np.complex128)
        for i in range(_PAY_CAR_CNT):
            prev[i] = freq[self._bin(i + _PAY_CAR_OFF)]

        return self._transform(freq), prev

    def _make_payload_symbol(self, sym_num: int, prev: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
        sl = self._symbol_length
        freq = np.zeros(sl, dtype=np.complex128)

        base = _MOD_BITS * _PAY_CAR_CNT * sym_num
        code_len = len(self._code)
        idx0 = np.arange(_PAY_CAR_CNT) * _MOD_BITS + base
        idx1 = idx0 + 1
        b0 = np.where(idx0 < code_len, np.array(self._code)[np.minimum(idx0, code_len - 1)], 1)
        b1 = np.where(idx1 < code_len, np.array(self._code)[np.minimum(idx1, code_len - 1)], 1)
        # Unit-magnitude QPSK phasors: b0, b1 are +/-1, so |mod_vals| == 1 and
        # the running product below neither grows nor decays.
        mod_vals = _RCP_SQRT2 * (b0.astype(np.float64) + 1j * b1.astype(np.float64))

        # HF change 1: differential across frequency.  Subcarrier r
        # (_TIME_REF_CARRIER) references the same subcarrier in the previous
        # symbol; every subcarrier above it references its left-hand
        # neighbour in this symbol, which is a running product.
        #
        # Subcarrier 0 sits at offset -128, one bin below the preamble's
        # -127..+127 span, so it has no reference and carries nothing.  The
        # Rattlegram reference implementation leaves that edge subcarrier
        # unused in the same way; keeping it unused holds the code-bit
        # numbering identical to the proven layout.
        r = _TIME_REF_CARRIER
        new_prev = np.zeros(_PAY_CAR_CNT, dtype=np.complex128)
        new_prev[r:] = prev[r] * np.cumprod(mod_vals[r:])

        bins = np.array([self._bin(i + _PAY_CAR_OFF) for i in range(_PAY_CAR_CNT)])
        freq[bins] = new_prev

        return self._transform(freq), new_prev


# =====================================================================
#  RGHFDecoder
# =====================================================================

def _real_to_analytic(sig: np.ndarray) -> np.ndarray:
    """Convert a real signal to its analytic representation via FFT."""
    N = len(sig)
    F = np.fft.fft(sig.astype(np.complex128))
    F[0] *= 0.5
    if N % 2 == 0:
        F[N // 2] *= 0.5
    F[N // 2 + 1:] = 0
    return np.fft.ifft(F) * 2


class RGHFDecoder:
    def __init__(self, rate: int = 48000, sc_threshold: float = 0.35,
                 weight_k: float = 3.0, erasure_amp_hi: float = 3.0,
                 erasure_amp_lo: float = 0.25,
                 cor_poly: int = _COR_SEQ_POLY,
                 pre_poly: int = _PRE_SEQ_POLY,
                 scramble_seed: int = _SCRAMBLE_SEED):
        self._cor_poly = int(cor_poly)
        self._pre_poly = int(pre_poly)
        self._scramble_seed = int(scramble_seed)
        self._weight_k = max(1e-3, float(weight_k))
        self._erasure_amp_hi = float(erasure_amp_hi)
        self._erasure_amp_lo = float(erasure_amp_lo)
        self._rate = rate
        self._symbol_length = (1280 * rate) // _BASE_RATE
        self._guard_length = self._symbol_length // 8
        self._extended_length = self._symbol_length + self._guard_length
        self._half_sym = self._symbol_length // 2
        self._sc_threshold = sc_threshold
        self.crc_check_enabled = True

        self._crc = _crc16(0xA8F4)
        self._polar = _PolarDecoderWrapper()

        genmat = _BCHGeneratorMatrix.build(_BCH_MINIMAL_POLYS)
        self._osd = _OSD(genmat)

        self._ring_max = 16 * self._extended_length
        self._ring_buf = np.zeros(self._ring_max, dtype=np.float64)
        self._ring_len = 0
        self._analytic_valid = False
        self._analytic_buf = np.zeros(0, dtype=np.complex128)

        self._cor_kern = self._build_cor_kernel()

        self._staged_cfo_rad = 0.0
        self._staged_position = 0
        self._staged_mode = 0
        self._staged_call = 0
        self._nco_phase = 0.0

        self._operation_mode = 0
        self._symbol_number = _SYMBOL_COUNT
        self._prev = np.zeros(_PAY_CAR_CNT, dtype=np.complex128)
        self._code: list[float] = [0.0] * _CODE_LEN
        self._code_alt: list[float] = [0.0] * _CODE_LEN
        self._alt_rot = 0.0
        self._state = "search"
        self._frame_start = -1
        self._debug_sync = False

        sl = self._symbol_length
        self._pay_bin_indices = np.array(
            [_bin(i + _PAY_CAR_OFF, sl) for i in range(_PAY_CAR_CNT)], dtype=np.int32)

    def _build_cor_kernel(self) -> np.ndarray:
        """Build the SC correlation kernel (frequency domain), matching C++ corSeq."""
        half = self._half_sym
        seq = _MLS(self._cor_poly)
        freq = np.zeros(half, dtype=np.complex128)
        for i in range(_COR_SEQ_LEN):
            b = (i + _COR_SEQ_OFF // 2 + half) % half
            freq[b] = complex(_nrz(seq()))
        kern = np.fft.fft(freq)
        kern = np.conj(kern) / float(half)
        return kern

    def reset(self) -> None:
        self._ring_len = 0
        self._analytic_valid = False
        self._analytic_buf = np.zeros(0, dtype=np.complex128)
        self._state = "search"
        self._symbol_number = _SYMBOL_COUNT
        self._frame_start = -1

    @property
    def _ring(self) -> np.ndarray:
        if not self._analytic_valid:
            raw = self._ring_buf[:self._ring_len]
            self._analytic_buf = _real_to_analytic(raw)
            self._analytic_valid = True
        return self._analytic_buf

    def _trim_ring(self, keep_from: int) -> None:
        """Discard samples before *keep_from* and adjust frame_start."""
        if keep_from <= 0:
            return
        keep_from = min(keep_from, self._ring_len)
        remaining = self._ring_len - keep_from
        if remaining > 0:
            self._ring_buf[:remaining] = self._ring_buf[keep_from:self._ring_len]
        self._ring_len = remaining
        self._analytic_valid = False
        if self._frame_start >= 0:
            self._frame_start -= keep_from

    def feed_block(self, block: np.ndarray) -> bool:
        """Append real samples to ring buffer (analytic conversion deferred to process)."""
        real_data = block.astype(np.float64).ravel()
        n_new = len(real_data)
        total = self._ring_len + n_new
        if total > self._ring_max:
            excess = total - self._ring_max
            self._trim_ring(excess)
        space = self._ring_max - self._ring_len
        to_copy = min(n_new, space)
        self._ring_buf[self._ring_len:self._ring_len + to_copy] = real_data[:to_copy]
        self._ring_len += to_copy
        self._analytic_valid = False
        return self._ring_len >= 2 * self._extended_length

    def process(self) -> int:
        if self._state == "search":
            return self._search_sync()
        elif self._state == "preamble":
            return self._do_preamble()
        elif self._state == "payload":
            return self._do_payload()
        return STATUS_OKAY

    def _search_sync(self) -> int:
        """Schmidl-Cox sync matching C++ SchmidlCox with Schmitt trigger."""
        sl = self._symbol_length
        half = self._half_sym
        gl = self._guard_length
        el = self._extended_length
        buf = self._ring

        n = len(buf)
        if n < sl + el:
            return STATUS_OKAY

        search_len = n - sl
        if search_len <= 0:
            return STATUS_OKAY

        products = buf[:n - half] * np.conj(buf[half:n])
        P_cum = np.cumsum(np.concatenate([[0], products]))
        P_arr = P_cum[half:search_len + half] - P_cum[:search_len]

        sq = np.abs(buf) ** 2
        sq_cum = np.cumsum(np.concatenate([[0], sq]))
        R_arr = 0.5 * (sq_cum[sl:search_len + sl] - sq_cum[:search_len])

        min_R = 0.00001 * half
        R_safe = np.maximum(R_arr, min_R)
        metric = np.abs(P_arr) ** 2 / (R_safe ** 2)

        above = metric > self._sc_threshold
        if not np.any(above):
            if self._debug_sync:
                max_m = float(np.max(metric))
                print(f"[SYNC] no metric above threshold={self._sc_threshold:.3f}, max_metric={max_m:.4f}, buf_len={n}")
            return STATUS_OKAY

        first_above = int(np.argmax(above))

        window_end = min(first_above + sl + 2 * gl, search_len)
        region = metric[first_above:window_end]
        if len(region) == 0:
            return STATUS_OKAY

        peak_in_region = int(np.argmax(region))
        symbol_pos = first_above + peak_in_region

        frac_cfo = float(np.angle(P_arr[min(symbol_pos, search_len - 1)])) / float(half)

        seg_start = symbol_pos + half
        seg_end = seg_start + half
        if seg_start < 0 or seg_end > n:
            return STATUS_OKAY

        osc_arr = np.exp(1j * frac_cfo * np.arange(half))
        seg = buf[seg_start:seg_end] * osc_arr
        tmp0 = np.fft.fft(seg)

        pwr0 = np.abs(tmp0) ** 2
        min_pwr = np.mean(pwr0)
        prev_tmp0 = np.roll(tmp0, 1)
        prev_pwr = np.roll(pwr0, 1)
        ok = (pwr0 > min_pwr) & (prev_pwr > min_pwr)
        c = np.where(ok, tmp0 / np.where(ok, prev_tmp0, 1.0), 0.0)
        c_ok = ok & (np.abs(c) ** 2 < 4.0)
        tmp1 = np.where(c_ok, c, 0.0 + 0.0j)

        corr_f = np.fft.fft(tmp1) * self._cor_kern
        corr_t = np.fft.ifft(corr_f)

        powers = np.abs(corr_t) ** 2
        shift = int(np.argmax(powers))
        peak = powers[shift]
        if len(powers) > 1:
            part = np.partition(powers, -2)
            next_pwr = float(part[-2])
        else:
            next_pwr = 0.0

        if peak > next_pwr * 4:
            pos_err = round(np.angle(corr_t[shift]) * half / (2 * np.pi))
            if abs(pos_err) <= gl // 2:
                symbol_pos -= pos_err
            cfo_rad = shift * (2 * np.pi / half) - frac_cfo
            if cfo_rad >= np.pi:
                cfo_rad -= 2 * np.pi
            # An integer carrier offset can be a per-symbol phase reset (TX
            # carrier bin placement) instead of a continuous CFO.  Under the
            # continuous NCO that leaves a constant extra rotation of
            # 2*pi*(bins mod 8)/8 on every inter-symbol ratio (guard = sl/8).
            # Stage the de-rotation for a second decode hypothesis in fetch().
            self._alt_rot = 2.0 * np.pi * ((2 * shift) % 8) / 8.0
        else:
            cfo_rad = -frac_cfo
            self._alt_rot = 0.0

        cfo_hz = abs(cfo_rad) * self._rate / (2 * np.pi)

        total_frame = el * (_SYMBOL_COUNT + 2)
        if symbol_pos + total_frame > n:
            return STATUS_OKAY

        if self._debug_sync:
            print(f"[SYNC] FOUND: metric={float(metric[symbol_pos]):.4f} pos={symbol_pos} cfo={cfo_hz:.1f}Hz shift={shift} peak_ratio={peak/max(next_pwr,1e-12):.1f}")

        self._staged_cfo_rad = cfo_rad
        self._frame_start = symbol_pos
        self._state = "preamble"
        return STATUS_SYNC

    def _do_preamble(self) -> int:
        sl = self._symbol_length
        el = self._extended_length
        buf = self._ring

        pre_start = self._frame_start + el
        if pre_start < 0:
            self._frame_start = -1
            self._state = "search"
            return STATUS_FAIL
        if pre_start + el > len(buf):
            return STATUS_OKAY

        omega = -self._staged_cfo_rad
        self._nco_phase = 0.0
        osc = np.exp(1j * (omega * np.arange(el) + self._nco_phase))
        corrected = buf[pre_start:pre_start + el] * osc
        self._nco_phase += omega * el
        temp = corrected[:sl]
        freq = np.fft.fft(temp)

        seq = _MLS(self._pre_poly)
        for i in range(_PRE_SEQ_LEN):
            freq[_bin(i + _PRE_SEQ_OFF, sl)] *= _nrz(seq())

        soft = np.zeros(_PRE_SEQ_LEN, dtype=np.float64)
        for i in range(_PRE_SEQ_LEN):
            curr = freq[_bin(i + _PRE_SEQ_OFF, sl)]
            prev = freq[_bin(i - 1 + _PRE_SEQ_OFF, sl)]
            if abs(prev) > 0:
                c = curr / prev
                if abs(c) ** 2 <= 4:
                    soft[i] = _bpsk_soft(c, 32.0)

        decoded = self._osd.decode(soft)
        if decoded is None:
            self._trim_ring(self._frame_start + el)
            self._frame_start = -1
            self._state = "search"
            return STATUS_FAIL

        md = 0
        for i in range(55):
            md |= _get_be_bit(decoded, i) << i
        cs = 0
        for i in range(16):
            cs |= _get_be_bit(decoded, i + 55) << i

        self._crc.reset()
        self._crc.feed_u64(md << 9)
        preamble_crc_ok = self._crc() == cs

        if not preamble_crc_ok and self.crc_check_enabled:
            self._trim_ring(self._frame_start + el)
            self._frame_start = -1
            self._state = "search"
            return STATUS_FAIL

        self._staged_mode = md & 255
        self._staged_call = md >> 8

        if self._staged_mode and (self._staged_mode < 14 or self._staged_mode > 16):
            self._trim_ring(self._frame_start + el)
            self._frame_start = -1
            self._state = "search"
            return STATUS_NOPE
        if self._staged_call >= 129961739795077:
            self._staged_call = 0
        if not self._staged_mode:
            self._trim_ring(self._frame_start + el)
            self._frame_start = -1
            self._state = "search"
            return STATUS_PING

        self._operation_mode = self._staged_mode
        self._symbol_number = -1
        self._nco_phase = 0.0
        self._code = [0.0] * _CODE_LEN
        self._code_alt = [0.0] * _CODE_LEN
        self._state = "payload"
        return STATUS_OKAY

    def _do_payload(self) -> int:
        sl = self._symbol_length
        el = self._extended_length
        buf = self._ring
        bins = self._pay_bin_indices

        sym_start = self._frame_start + el + (1 + self._symbol_number) * el
        if sym_start < 0:
            self._frame_start = -1
            self._state = "search"
            return STATUS_FAIL
        if sym_start + el > len(buf):
            return STATUS_OKAY

        omega = -self._staged_cfo_rad
        osc = np.exp(1j * (omega * np.arange(el) + self._nco_phase))
        corrected = buf[sym_start:sym_start + el] * osc
        self._nco_phase += omega * el
        freq = np.fft.fft(corrected[:sl])

        if self._symbol_number >= 0:
            curr = freq[bins]
            cons_raw = self._differential(curr, self._prev)
            cons = cons_raw.copy()

            self._compensate(cons)

            soft = self._soft_bits(cons)
            base = _MOD_BITS * self._symbol_number * _PAY_CAR_CNT
            end = min(_PAY_CAR_CNT, (_CODE_LEN - base + 1) // _MOD_BITS)
            if end > 0:
                flat = soft[:end].ravel()
                self._code[base:base + len(flat)] = flat.tolist()
                if self._alt_rot:
                    cons_alt = cons_raw * np.exp(1j * self._alt_rot)
                    self._compensate(cons_alt)
                    soft_alt = self._soft_bits(cons_alt)
                    flat_alt = soft_alt[:end].ravel()
                    self._code_alt[base:base + len(flat_alt)] = flat_alt.tolist()

        self._prev = freq[bins].copy()

        self._symbol_number += 1
        if self._symbol_number == _SYMBOL_COUNT:
            frame_end = self._frame_start + self._extended_length * (_SYMBOL_COUNT + 2)
            if frame_end > 0:
                self._trim_ring(frame_end)
            self._frame_start = -1
            self._state = "search"
            return STATUS_DONE

        return STATUS_OKAY

    def fetch(self) -> Optional[Tuple[bytes, int]]:
        if self._operation_mode not in _MODE_TABLE:
            return None
        data_bits, frozen = _MODE_TABLE[self._operation_mode]
        candidates = [self._code]
        if self._alt_rot:
            candidates.append(self._code_alt)
        for code in candidates:
            result = self._polar_decode(code, frozen, data_bits,
                                        skip_crc=not self.crc_check_enabled)
            if result is None:
                continue
            message, flips = result
            scrambler = _Xorshift32(self._scramble_seed)
            for i in range(data_bits // 8):
                message[i] ^= scrambler()
            return (bytes(message), flips)
        return None

    def staged_info(self) -> Tuple[float, int, str]:
        cfo_hz = self._staged_cfo_rad * (self._rate / (2 * np.pi))
        call = _base37_decode(self._staged_call)
        return (cfo_hz, self._staged_mode, call)

    def _build_cor_sequence(self) -> np.ndarray:
        half = self._half_sym
        seq = _MLS(self._cor_poly)
        freq = np.zeros(half, dtype=np.complex128)
        for i in range(_COR_SEQ_LEN):
            idx = (i + _COR_SEQ_OFF // 2 + half) % half
            freq[idx] = _nrz(seq())
        return freq

    @staticmethod
    def _differential(curr: np.ndarray, prev: np.ndarray) -> np.ndarray:
        """Recover the QPSK phasors from one received payload symbol.

        Mirrors the encoder (HF change 1): subcarrier _TIME_REF_CARRIER is
        divided by the same subcarrier of the previous symbol, and every
        subcarrier above it by its left-hand neighbour in this symbol.
        Subcarrier 0 has no reference and stays erased.
        """
        r = _TIME_REF_CARRIER
        ref = np.empty(_PAY_CAR_CNT, dtype=np.complex128)
        ref[:r + 1] = 0.0
        ref[r] = prev[r]
        ref[r + 1:] = curr[r:-1]

        ref_ok = np.abs(ref) > 0
        c = np.where(ref_ok, curr / np.where(ref_ok, ref, 1.0), 0.0)
        c_ok = ref_ok & (np.abs(c) ** 2 <= 4.0)
        return np.where(c_ok, c, 0.0 + 0.0j)

    def _soft_bits(self, cons: np.ndarray) -> np.ndarray:
        """QPSK soft bits with the RGHF per-subcarrier weighting (HF change 3)."""
        soft = _qpsk_soft_vec(cons, self._precision(cons))
        return soft * self._carrier_weights(cons)[:, np.newaxis]

    def _carrier_weights(self, cons: np.ndarray) -> np.ndarray:
        """Per-subcarrier confidence in [0, 1].

        Rattlegram scales a whole symbol by one global precision figure, so a
        single subcarrier sitting on a heterodyne feeds the polar decoder a
        confident wrong value.  Here each subcarrier is compared with the rest
        of its own symbol: one that disagrees with its hard decision far more
        than the symbol median is de-weighted, and one whose amplitude is
        implausible is erased outright.

        ponytail: median-based heuristic, no channel model.  Upgrade path is a
        real per-subcarrier SNR estimate once pilot subcarriers exist (that is
        step B of the HF work, which also changes the frame geometry).
        """
        active = (cons.real != 0) | (cons.imag != 0)
        weights = np.zeros(len(cons), dtype=np.float64)
        if not np.any(active):
            return weights

        hard = _qpsk_hard_vec(cons)
        err = np.abs(cons - hard) ** 2
        med_err = float(np.median(err[active]))
        if med_err <= 1e-12:
            weights[active] = 1.0
        else:
            weights[active] = 1.0 / (1.0 + err[active] / (self._weight_k * med_err))

        amp = np.abs(cons)
        med_amp = float(np.median(amp[active]))
        if med_amp > 1e-12:
            too_loud = amp > med_amp * self._erasure_amp_hi
            too_quiet = amp < med_amp * self._erasure_amp_lo
            weights[active & (too_loud | too_quiet)] = 0.0

        return weights

    def _polar_decode(self, code, frozen: np.ndarray, data_bits: int,
                      skip_crc: bool = False):
        """De-interleave a soft codeword (HF change 2), then polar-decode it."""
        return self._polar.decode(_deinterleave(code), frozen, data_bits,
                                  skip_crc=skip_crc)

    def _compensate(self, cons: np.ndarray) -> None:
        nz = (cons.real != 0) | (cons.imag != 0)
        if np.sum(nz) < 2:
            return

        hard = _qpsk_hard_vec(cons[nz])
        phase = np.angle(cons[nz] * np.conj(hard))
        carrier_idx = np.arange(_PAY_CAR_CNT, dtype=np.float64)[nz] + _PAY_CAR_OFF

        yint, slope = _theil_sen_fit(carrier_idx, phase)

        all_idx = np.arange(_PAY_CAR_CNT, dtype=np.float64) + _PAY_CAR_OFF
        correction = yint + slope * all_idx
        cons *= np.exp(-1j * correction)

    @staticmethod
    def _precision(cons: np.ndarray) -> float:
        hard = _qpsk_hard_vec(cons)
        sp = float(np.sum(np.abs(hard) ** 2))
        np_val = float(np.sum(np.abs(cons - hard) ** 2))
        if np_val < 1e-12:
            return 100.0
        return sp / np_val


# =====================================================================
#  Soft-combine slot for RX diversity combining
# =====================================================================

class _SoftCombineSlot:
    """Holds accumulated soft-bits (LLR) from one or more received frames
    sharing the same (call, mode) so they can be combined before decoding."""
    __slots__ = ("call", "mode", "code", "count", "timestamp")

    def __init__(self, call: int, mode: int, code: list, timestamp: float):
        self.call = call
        self.mode = mode
        self.code: list[float] = list(code)
        self.count = 1
        self.timestamp = timestamp


# =====================================================================
#  RGHFModem -- main modem class
# =====================================================================

class RGHFModem:
    """Rattlegram-HF COFDM burst modem, same interface as CSSModem/BSModem."""

    def __init__(self, config=None):
        cfg = config or _cfg
        self._rate = int(getattr(cfg, "RGHF_SAMPLE_RATE", 48000))
        self._center_freq = float(getattr(cfg, "RGHF_CENTER_FREQ", 1500.0))
        self._tx_volume = float(getattr(cfg, "RGHF_TX_VOLUME", 0.8))
        self._call_sign = str(getattr(cfg, "RGHF_CALL_SIGN", ""))
        self._debug = bool(getattr(cfg, "RGHF_DEBUG", False))
        self._dedup_window = float(getattr(cfg, "RGHF_RX_DEDUP_WINDOW_S", 4.0))
        self._agc_enable = bool(getattr(cfg, "RGHF_RX_AGC_ENABLE", True))
        self._robust_payload = bool(getattr(cfg, "RGHF_ROBUST_PAYLOAD", True))

        self._encoder = RGHFEncoder(self._rate)
        self._decoder = RGHFDecoder(
            self._rate,
            sc_threshold=float(getattr(cfg, "RGHF_SC_THRESHOLD", 0.35)),
            weight_k=float(getattr(cfg, "RGHF_CARRIER_WEIGHT_K", 3.0)),
            erasure_amp_hi=float(getattr(cfg, "RGHF_ERASURE_AMP_HI", 3.0)),
            erasure_amp_lo=float(getattr(cfg, "RGHF_ERASURE_AMP_LO", 0.25)),
        )

        self._agc = _AGC(
            target_rms=float(getattr(cfg, "RGHF_RX_AGC_TARGET_RMS", 0.12)),
            max_gain=float(getattr(cfg, "RGHF_RX_AGC_MAX_GAIN", 40.0)),
        )

        self._sync_callback: Optional[Callable] = None
        self._last_decoded: list[Tuple[float, str]] = []
        self._rx_state = "idle"
        self._rx_symbols_done = 0

        self.soft_combine = bool(getattr(cfg, "RGHF_SOFT_COMBINE", True))
        self._soft_combine_timeout = float(getattr(cfg, "RGHF_SOFT_COMBINE_TIMEOUT_S", 6.0))
        self._sc_pending: Optional[_SoftCombineSlot] = None

        self.center_freq = self._center_freq
        self.debug = self._debug
        self.samples_per_symbol = self._decoder._extended_length

    @property
    def debug(self) -> bool:
        return self._debug

    @debug.setter
    def debug(self, value: bool) -> None:
        self._debug = bool(value)
        self._decoder._debug_sync = self._debug

    @property
    def bandwidth_hz(self) -> float:
        return float(getattr(_cfg, "RGHF_BANDWIDTH_HZ", 1600.0))

    @property
    def crc_check_enabled(self) -> bool:
        return self._decoder.crc_check_enabled

    @crc_check_enabled.setter
    def crc_check_enabled(self, value: bool) -> None:
        self._decoder.crc_check_enabled = value

    def set_sync_callback(self, cb: Optional[Callable]) -> None:
        self._sync_callback = cb

    def set_center_freq(self, freq: float) -> None:
        self._center_freq = freq
        self.center_freq = freq
        self._log("FREQ", f"set_center_freq -> {freq:.1f} Hz")

    def set_tx_freq(self, freq: float) -> None:
        self._center_freq = freq
        self.center_freq = freq

    def set_rx_freq(self, freq: float) -> None:
        self._center_freq = freq
        self.center_freq = freq

    def _reset(self) -> None:
        self._log("STATE", f"_reset() rx_state={self._rx_state}")
        self._decoder.reset()
        self._agc.reset()
        self._rx_state = "idle"
        self._rx_symbols_done = 0
        self._sc_pending = None

    def _emit_sync(self, synced: bool, score: float = 0.0, info: str = "") -> None:
        if self._sync_callback:
            try:
                self._sync_callback(synced, score, info or "RGHF",
                                    self._center_freq if synced else None)
            except Exception:
                pass

    def _log(self, tag: str, msg: str) -> None:
        if self._debug:
            print(f"[RGHF:{tag}] {msg}")

    def modulate(self, payload: str) -> np.ndarray:
        """Encode text to audio. Returns float32 mono PCM.

        Text longer than one burst is split into consecutive frames with a
        short inter-frame gap so the receiver can decode each one.

        HF change 4: the robust profile caps a burst at 85 bytes, which puts
        the encoder in the rate-1/3 polar mode instead of the rate-2/3 mode.
        That costs airtime and buys the coding gain the fading path needs.
        Set RGHF_ROBUST_PAYLOAD = False in config.py for the 170-byte frame.
        """
        MAX_FRAME_BYTES = 85 if self._robust_payload else 170
        GAP_SAMPLES = int(self._rate * 0.15)

        raw = payload.encode("utf-8", errors="replace")
        chunks: list[bytes] = []
        while raw:
            chunks.append(raw[:MAX_FRAME_BYTES])
            raw = raw[MAX_FRAME_BYTES:]

        parts: list[np.ndarray] = []
        gap = np.zeros(GAP_SAMPLES, dtype=np.float32)
        for i, chunk in enumerate(chunks):
            self._encoder.configure(
                chunk,
                call_sign=self._call_sign,
                carrier_frequency=int(self._center_freq),
            )
            frame_audio = self._encoder.produce()
            peak = float(np.max(np.abs(frame_audio)))
            if peak > 1e-6:
                frame_audio = frame_audio * (self._tx_volume / peak)
            parts.append(frame_audio.astype(np.float32))
            if i < len(chunks) - 1:
                parts.append(gap)

        self._log("TX", f"payload={len(payload)}B, frames={len(chunks)}, "
                  f"cf={self._center_freq:.0f}Hz, vol={self._tx_volume}")
        return np.concatenate(parts)

    def process_buffer(self, block: np.ndarray) -> str:
        """Process an audio block. Returns decoded text or empty string."""
        if self._agc_enable:
            block = self._agc.process(block)

        mono = block.astype(np.float32).ravel()

        self._expire_soft_combine_slot()
        self._decoder.feed_block(mono)

        prev_state = self._decoder._state
        for _ in range(30):
            status = self._decoder.process()

            if status == STATUS_SYNC:
                self._rx_state = "receiving"
                self._rx_symbols_done = 0
                cfo_hz, mode, call = self._decoder.staged_info()
                info = f"RGHF sync CFO={cfo_hz:.1f}Hz call={call} mode={mode}"
                self._emit_sync(True, 1.0, info)
                self._log("SYNC", info)
                prev_state = self._decoder._state
                continue

            elif status == STATUS_DONE:
                text = self._handle_frame_done()
                if text:
                    self._log("DECODE", f"OK: {len(text)} chars")
                else:
                    self._log("DECODE", "frame done, no text decoded")
                self._rx_state = "idle"
                if text:
                    self._emit_sync(False, 0.0)
                    return text
                self._emit_sync(False, 0.0)
                break

            elif status == STATUS_FAIL or status == STATUS_NOPE:
                if self._rx_state == "receiving":
                    self._log("EOS", f"status={status} (FAIL/NOPE)")
                    self._rx_state = "idle"
                    self._emit_sync(False, 0.0)
                break

            else:
                cur_state = self._decoder._state
                if cur_state != prev_state:
                    prev_state = cur_state
                    continue
                break

        if self._rx_state == "receiving":
            self._emit_sync(True, 0.8, "RGHF decoding...")

        return ""

    def _handle_frame_done(self) -> str:
        """Handle a fully received frame – with optional soft-combining."""
        now = _time_mod.time()
        frame_code = list(self._decoder._code)
        frame_mode = self._decoder._operation_mode
        frame_call = self._decoder._staged_call

        result = self._decoder.fetch()
        if result is not None:
            message, flips = result
            text = message.rstrip(b'\x00').decode("utf-8", errors="replace")
            if text and not self._is_duplicate(text):
                self._record_decode(text)
                self._sc_pending = None
                if self._debug:
                    self._log("DECODE", f"CRC OK ({flips} flips): {len(text)} chars")
                return text
            self._sc_pending = None
            return ""

        if not self.soft_combine:
            return ""

        slot = self._sc_pending
        if (slot is not None
                and slot.call == frame_call
                and slot.mode == frame_mode):
            combined = [a + b for a, b in zip(slot.code, frame_code)]
            count = slot.count + 1

            if frame_mode not in _MODE_TABLE:
                self._sc_pending = None
                return ""
            data_bits, frozen = _MODE_TABLE[frame_mode]
            # Both frames were interleaved with the same map, so they can be
            # accumulated in transmit order; _polar_decode de-interleaves.
            combined_result = self._decoder._polar_decode(
                combined, frozen, data_bits,
                skip_crc=not self._decoder.crc_check_enabled)

            if combined_result is not None:
                message, flips = combined_result
                scrambler = _Xorshift32(self._decoder._scramble_seed)
                for i in range(data_bits // 8):
                    message[i] ^= scrambler()
                text = bytes(message).rstrip(b'\x00').decode("utf-8", errors="replace")
                if text and not self._is_duplicate(text):
                    self._record_decode(text)
                    self._sc_pending = None
                    if self._debug:
                        self._log("DECODE", f"SOFT-COMBINED ({count}x, {flips} flips): {len(text)} chars")
                    return text
                self._sc_pending = None
                return ""

            self._sc_pending = _SoftCombineSlot(frame_call, frame_mode, combined, now)
            self._sc_pending.count = count
            if self._debug:
                print(f"[RGHF] soft-combine: accumulated {count} frames, waiting for more")
        else:
            self._sc_pending = _SoftCombineSlot(frame_call, frame_mode, frame_code, now)
            if self._debug:
                print(f"[RGHF] soft-combine: stored frame (call={frame_call}, mode={frame_mode})")

        return ""

    def _expire_soft_combine_slot(self) -> None:
        """Drop pending soft-combine data if it has timed out."""
        slot = self._sc_pending
        if slot is None:
            return
        if (_time_mod.time() - slot.timestamp) > self._soft_combine_timeout:
            if self._debug:
                print(f"[RGHF] soft-combine: slot expired after {self._soft_combine_timeout:.1f}s")
            self._sc_pending = None

    def _is_duplicate(self, text: str) -> bool:
        now = _time_mod.time()
        cutoff = now - self._dedup_window
        self._last_decoded = [(t, s) for t, s in self._last_decoded if t > cutoff]
        return any(s == text for _, s in self._last_decoded)

    def _record_decode(self, text: str) -> None:
        self._last_decoded.append((_time_mod.time(), text))


# =====================================================================
#  Self-check
# =====================================================================

def _mls_period(poly: int, limit: int = 3000) -> Optional[int]:
    """Length of one full cycle of the MLS driven by *poly*, or None."""
    seq = _MLS(poly)
    values = [seq() for _ in range(limit)]
    head = values[:32]
    for period in range(1, len(values) - 32):
        if values[period:period + 32] == head:
            return period
    return None


def _self_check() -> None:
    """Smallest set of assertions that fail if the RGHF logic breaks.

    Run with:  python rghf_modem.py
    """
    # The whitening polynomials must be primitive, otherwise the sync and
    # preamble sequences repeat early and correlation collapses.
    assert _mls_period(_COR_SEQ_POLY) == _COR_SEQ_LEN, "Schmidl-Cox polynomial is not primitive"
    assert _mls_period(_PRE_SEQ_POLY) == _PRE_SEQ_LEN, "preamble polynomial is not primitive"
    # RGHFARQ wire profile: primitive as well, and distinct from both RGHF's
    # pair and Rattlegram's, so no receiver syncs on a foreign burst.
    assert _mls_period(_ARQ_COR_SEQ_POLY) == _COR_SEQ_LEN, "ARQ Schmidl-Cox polynomial is not primitive"
    assert _mls_period(_ARQ_PRE_SEQ_POLY) == _PRE_SEQ_LEN, "ARQ preamble polynomial is not primitive"
    assert _ARQ_COR_SEQ_POLY != _COR_SEQ_POLY and _ARQ_PRE_SEQ_POLY != _PRE_SEQ_POLY, \
        "ARQ wire profile must differ from RGHF's"
    assert _ARQ_SCRAMBLE_SEED != _SCRAMBLE_SEED, "ARQ scrambler seed must differ from RGHF's"

    # The interleaver must be a bijection and must round-trip exactly.
    assert len(set(_ILV_MAP.tolist())) == _CODE_LEN, "interleaver is not a bijection"
    probe = list(range(_CODE_LEN))
    assert _deinterleave(_interleave(probe)) == [float(v) for v in probe], \
        "interleaver does not round-trip"
    # It must actually spread neighbouring code bits apart.
    spread = int(abs(_ILV_MAP[1] - _ILV_MAP[0]))
    assert min(spread, _CODE_LEN - spread) > 256, "interleaver does not spread adjacent bits"

    # Differential mapping: encoder chain and decoder chain must be inverses.
    rng = np.random.default_rng(1)
    bits = rng.integers(0, 2, size=_PAY_CAR_CNT * _MOD_BITS) * 2 - 1
    mod = _RCP_SQRT2 * (bits[0::2].astype(np.float64) + 1j * bits[1::2].astype(np.float64))
    r = _TIME_REF_CARRIER
    prev = np.exp(1j * rng.uniform(0, 2 * np.pi, _PAY_CAR_CNT))
    sent = np.zeros(_PAY_CAR_CNT, dtype=np.complex128)
    sent[r:] = prev[r] * np.cumprod(mod[r:])
    got = RGHFDecoder._differential(sent, prev)
    assert np.allclose(got[r:], mod[r:], atol=1e-9), "frequency-differential mapping is not invertible"
    assert got[0] == 0, "subcarrier 0 should be erased"

    # Full offline loopback through the real modem, no audio hardware.
    modem = RGHFModem(_cfg)
    modem.debug = False
    text = "RGHF SELF CHECK 0123456789"
    audio = modem.modulate(text)
    block = int(modem.samples_per_symbol)
    padded = np.concatenate([np.zeros(block, dtype=np.float32),
                             audio.astype(np.float32),
                             np.zeros(4 * block, dtype=np.float32)])
    decoded = ""
    for start in range(0, len(padded) - block + 1, block):
        out = modem.process_buffer(padded[start:start + block])
        if out:
            decoded = out
            break
    assert decoded == text, f"loopback decode failed: {decoded!r} != {text!r}"

    print("rghf_modem self-check OK")


if __name__ == "__main__":
    _self_check()
