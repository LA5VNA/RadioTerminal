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

"""bs_sync.py - Sync system for the BitSchreiber Manchester-OOK modem.

Manchester-encoded OOK framing with Barker-13 sync word:

  TX: payload bytes -> LEN(2B) + PAYLOAD + CRC16(2B)
      -> Manchester encode -> prepend FRAME_SYNC -> append silence -> OOK bits

  RX: OOK bits -> preamble search (adaptive threshold)
      -> Manchester decode -> LEN/CRC validation -> payload

Each data byte becomes 16 OOK bits (Manchester: bit 1 -> [1,0], bit 0 -> [0,1]).
The preamble is a 48-bit alternating training sequence followed by a 13-bit
Barker sync word (61 bits total), giving ~7x throughput vs the old 7x7 cells.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

import numpy as np


# ------------------------------------------------------------------
# CRC
# ------------------------------------------------------------------

def crc16_xmodem(data: bytes) -> int:
    crc = 0x0000
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


# ------------------------------------------------------------------
# Manchester encoding
# ------------------------------------------------------------------

MANCH_BITS_PER_BYTE = 16  # 8 data bits x 2 Manchester symbols


def manchester_encode_byte(val: int) -> List[int]:
    """Encode one byte to 16 Manchester OOK bits (MSB first).
    Bit 1 -> [1, 0] (high-low), Bit 0 -> [0, 1] (low-high).
    """
    bits: List[int] = []
    for i in range(7, -1, -1):
        if (val >> i) & 1:
            bits.append(1)
            bits.append(0)
        else:
            bits.append(0)
            bits.append(1)
    return bits


def manchester_encode(data: bytes) -> List[int]:
    """Encode byte sequence to Manchester OOK bit stream."""
    bits: List[int] = []
    for b in data:
        bits.extend(manchester_encode_byte(b))
    return bits


def manchester_decode_bytes(manchester_bits: Sequence[int]) -> bytes:
    """Decode Manchester OOK bits back to bytes.

    Every 2 OOK bits -> 1 data bit.  Manchester violations are
    resolved by using the first symbol as a best-effort guess.
    """
    n_pairs = len(manchester_bits) // 2
    n_bytes = n_pairs // 8
    out = bytearray()
    byte_val = 0
    bit_count = 0
    for i in range(n_bytes * 8):
        idx = i * 2
        a = int(manchester_bits[idx])
        b = int(manchester_bits[idx + 1])
        if a == 1 and b == 0:
            data_bit = 1
        elif a == 0 and b == 1:
            data_bit = 0
        else:
            data_bit = a
        byte_val = (byte_val << 1) | data_bit
        bit_count += 1
        if bit_count == 8:
            out.append(byte_val & 0xFF)
            byte_val = 0
            bit_count = 0
    return bytes(out)


# ------------------------------------------------------------------
# Frame sync pattern
# ------------------------------------------------------------------

# 63-bit m-sequence (LFSR order 6, primitive polynomial x^6 + x + 1).
# Has 32 ones / 31 zeros with autocorrelation sidelobes of -1,
# meaning any cyclic shift gives Hamming distance ~32 — virtually
# impossible to false-match against silence or shifted copies.
FRAME_SYNC_BITS: List[int] = [
    1, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 0, 1, 0, 1,
    0, 1, 1, 0, 0, 1, 1, 0, 1, 1, 1, 0, 1, 1, 0, 1,
    0, 0, 1, 0, 0, 1, 1, 1, 0, 0, 0, 1, 0, 1, 1, 1,
    1, 0, 0, 1, 0, 1, 0, 0, 0, 1, 1, 0, 0, 0, 0,
]  # 63 bits

# Silence after Manchester data ensures the last bit is cleanly received
FRAME_END_BITS: List[int] = [0] * 8

# Backward-compatibility alias used by the receiver
PREAMBLE_BITS = FRAME_SYNC_BITS


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def hamming_distance(a: Sequence[int], b: Sequence[int]) -> int:
    return sum(int(x) ^ int(y) for x, y in zip(a, b))


def bytes_to_nibbles(data: bytes) -> List[int]:
    out: List[int] = []
    for b in data:
        out.append((b >> 4) & 0xF)
        out.append(b & 0xF)
    return out


def nibbles_to_bytes(nibbles: Sequence[int]) -> bytes:
    if len(nibbles) % 2 != 0:
        raise ValueError("Odd number of nibbles")
    out = bytearray()
    for i in range(0, len(nibbles), 2):
        out.append(((nibbles[i] & 0xF) << 4) | (nibbles[i + 1] & 0xF))
    return bytes(out)


# ------------------------------------------------------------------
# Frame building (Manchester OOK)
# ------------------------------------------------------------------

def build_frame(payload: bytes) -> List[int]:
    """Build a complete Manchester-encoded OOK frame:

      SYNC(61) | MANCHESTER(LEN(2B) + PAYLOAD + CRC16(2B)) | END(8)

    Total OOK bits = 61 + (len(payload) + 4) * 16 + 8
    """
    if len(payload) > 65535:
        raise ValueError("Payload too long")

    length_bytes = len(payload).to_bytes(2, "big")
    crc = crc16_xmodem(length_bytes + payload).to_bytes(2, "big")
    frame_data = length_bytes + payload + crc

    bits: List[int] = list(FRAME_SYNC_BITS)
    bits.extend(manchester_encode(frame_data))
    bits.extend(FRAME_END_BITS)
    return bits


# ------------------------------------------------------------------
# Legacy cell functions (kept for API compatibility)
# ------------------------------------------------------------------

CELL_H = 7
CELL_W = 7
GAP_COLS = 1
BITS_PER_CELL = CELL_H * CELL_W + CELL_H * GAP_COLS


def _blank_cell() -> np.ndarray:
    return np.zeros((CELL_H, CELL_W), dtype=np.uint8)


def make_data_cell(nibble: int) -> np.ndarray:
    nibble &= 0xF
    bits = [(nibble >> shift) & 1 for shift in (3, 2, 1, 0)]
    parity = sum(bits) & 1
    cell = _blank_cell()
    cell[0, 0:6] = 1
    cell[3, 0:6] = 1
    cell[6, 0:6] = 1
    for r in (1, 2, 4, 5):
        cell[r, 0] = 1
        for i, b in enumerate(bits):
            cell[r, 1 + i] = b
        cell[r, 5] = parity
    return cell


def make_sync_cell() -> np.ndarray:
    cell = _blank_cell()
    cell[:, 0:6] = 1
    cell[1:6, 1:5] = 0
    cell[3, 1:5] = 1
    return cell


def make_start_cell() -> np.ndarray:
    cell = _blank_cell()
    cell[0:7, 0] = 1
    cell[0, 0:6] = 1
    cell[6, 0:6] = 1
    cell[1:6, 5] = 1
    cell[3, 1:5] = 1
    return cell


def make_end_cell() -> np.ndarray:
    cell = _blank_cell()
    for i in range(6):
        cell[i, i] = 1
        cell[6 - i, i] = 1
    cell[:, 0] = 1
    return cell


def serialize_cell(cell: np.ndarray, gap_cols: int = GAP_COLS) -> List[int]:
    bits: List[int] = []
    for c in range(CELL_W):
        for r in range(CELL_H):
            bits.append(int(cell[r, c]))
    for _ in range(gap_cols):
        for _ in range(CELL_H):
            bits.append(0)
    return bits


def decode_data_cell(bits56: Sequence[int], max_errors: int = 12) -> Optional[int]:
    if len(bits56) != BITS_PER_CELL:
        return None
    gap = bits56[CELL_H * CELL_W:]
    if sum(gap) > 3:
        return None
    cell = np.zeros((CELL_H, CELL_W), dtype=np.uint8)
    idx = 0
    for c in range(CELL_W):
        for r in range(CELL_H):
            cell[r, c] = int(bits56[idx])
            idx += 1
    if cell[0, 0:6].sum() < 4:
        return None
    if cell[3, 0:6].sum() < 4:
        return None
    if cell[6, 0:6].sum() < 4:
        return None
    rows = (1, 2, 4, 5)
    if sum(int(cell[r, 0]) for r in rows) < 3:
        return None
    bits_out: List[int] = []
    for c in range(1, 5):
        votes = sum(int(cell[r, c]) for r in rows)
        bits_out.append(1 if votes >= 2 else 0)
    parity_votes = sum(int(cell[r, 5]) for r in rows)
    parity = 1 if parity_votes >= 2 else 0
    if parity != (sum(bits_out) & 1):
        return None
    nibble = 0
    for b in bits_out:
        nibble = (nibble << 1) | b
    return nibble


END_BITS = serialize_cell(make_end_cell())


# ------------------------------------------------------------------
# Sync system class (mirrors CssSyncSystem interface)
# ------------------------------------------------------------------

class BsSyncSystem:
    """BitSchreiber sync abstraction matching CssSyncSystem's modem-facing API."""

    display_name: str = "BitSchreiber/OOK"
    fec_label: str = "CRC16"

    def __init__(self, config_obj):
        self.config = config_obj
        self.name = "BITSCHREIBER"

        self.tone_hz: float = float(getattr(config_obj, "BS_CENTER_FREQ", 1500.0))
        self.pixel_ms: float = float(getattr(config_obj, "BS_PIXEL_MS", 5.0))
        self.samplerate: int = int(getattr(config_obj, "BS_SAMPLE_RATE", 48000))
        self.threshold: float = float(getattr(config_obj, "BS_THRESHOLD", 0.12))
        self.preamble_max_errors: int = int(getattr(config_obj, "BS_PREAMBLE_MAX_ERRORS", 20))
        self.end_max_errors: int = int(getattr(config_obj, "BS_END_MAX_ERRORS", 10))
        self.timing_oversample: int = int(getattr(config_obj, "BS_TIMING_OVERSAMPLE", 8))

        self.preamble_bits = list(FRAME_SYNC_BITS)

    def get_name(self) -> str:
        return self.name

    # ---- encode / decode payload (bit-level) ----

    def encode_payload(self, data_bytes: bytes | List[int]) -> List[int]:
        """Encode payload bytes into a complete frame bit list."""
        if isinstance(data_bytes, (list, tuple)):
            data_bytes = bytes(int(b) & 0xFF for b in data_bytes)
        return build_frame(data_bytes)

    def decode_payload(self, nibbles: List[int]) -> Optional[bytes]:
        """Legacy nibble-based decode (kept for API compatibility)."""
        try:
            raw = nibbles_to_bytes(nibbles)
        except Exception:
            return None
        if len(raw) < 4:
            return None
        length = int.from_bytes(raw[:2], "big")
        if len(raw) != 2 + length + 2:
            return None
        payload = raw[2: 2 + length]
        rx_crc = int.from_bytes(raw[2 + length: 2 + length + 2], "big")
        calc_crc = crc16_xmodem(raw[:2 + length])
        if rx_crc != calc_crc:
            return None
        return payload

    def reset_tx(self):
        pass

    def reset_rx(self):
        pass


def get_bs_sync_system(_name: str, config_obj) -> BsSyncSystem:
    """Factory matching get_css_sync_system signature."""
    return BsSyncSystem(config_obj)
