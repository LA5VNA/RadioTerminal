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
RTTY protocol — Baudot (ITA2) coding + FEC block framing for RTTY-AM-FEC modem.

Handles conversion between text and Baudot 5-bit codes, FEC block
assembly/disassembly, and color-coded decode output.

Frame format per FEC block:
  RS mode:      4 data chars + 3 pad chars + 32 AM parity bits + 3 null bits
  VITERBI mode: 3 data chars + 10 pad chars + 64 coded AM bits + 1 null bit
  DUAL mode:    4 data chars + 9 pad chars + 64 RS parity AM bits + 1 spare bit

Independent of all other modem protocols (VGR4FSK, FHSS, CSS, Olivia, etc.).
Ported from open-source RTTY code by LA5VNA.
"""

from __future__ import annotations

from typing import List, Optional, Tuple, Dict

# ---------------------------------------------------------------------------
#  Baudot / ITA2 character tables
# ---------------------------------------------------------------------------

LTRS_SHIFT = 0x1F
FIGS_SHIFT = 0x1B
DUMMY_CHAR = 0x00

CHAR_MAP_LTRS: Dict[str, int] = {
    'A': 0x03, 'B': 0x19, 'C': 0x0E, 'D': 0x09, 'E': 0x01, 'F': 0x0D,
    'G': 0x1A, 'H': 0x14, 'I': 0x06, 'J': 0x0B, 'K': 0x0F, 'L': 0x12,
    'M': 0x1C, 'N': 0x0C, 'O': 0x18, 'P': 0x16, 'Q': 0x17, 'R': 0x0A,
    'S': 0x05, 'T': 0x10, 'U': 0x07, 'V': 0x1E, 'W': 0x13, 'X': 0x1D,
    'Y': 0x15, 'Z': 0x11, ' ': 0x04, '\r': 0x08, '\n': 0x02,
}

CHAR_MAP_FIGS: Dict[str, int] = {
    '1': 0x17, '2': 0x13, '3': 0x01, '4': 0x0A, '5': 0x10, '6': 0x15,
    '7': 0x07, '8': 0x06, '9': 0x18, '0': 0x16, '-': 0x03, '?': 0x19,
    ':': 0x0E, '!': 0x0D, '(': 0x0F, ')': 0x12, '.': 0x1C, ',': 0x0C,
    '/': 0x1D, ' ': 0x04, '\r': 0x08, '\n': 0x02,
}

INV_LTRS: Dict[int, str] = {v: k for k, v in CHAR_MAP_LTRS.items()}
INV_FIGS: Dict[int, str] = {v: k for k, v in CHAR_MAP_FIGS.items()}


# ---------------------------------------------------------------------------
#  Bit-level interleaver (DUAL mode)
# ---------------------------------------------------------------------------

def build_interleaver(depth: int, n: int = 64) -> Tuple[List[int], List[int]]:
    """Build forward and inverse permutation tables for bit interleaving."""
    d = max(1, depth)
    cols = (n + d - 1) // d
    perm = [0] * n
    inv = [0] * n
    for i in range(n):
        row = i // cols
        col = i % cols
        out_pos = col * d + row
        if out_pos >= n:
            out_pos = i
        perm[i] = out_pos
        inv[out_pos] = i
    return perm, inv


def interleave_bits64(bits64: List[int], perm: List[int]) -> List[int]:
    """Permute 64 bits via block interleaver (TX side)."""
    if len(perm) <= 1:
        return bits64
    out = [0] * len(perm)
    for i in range(len(perm)):
        out[perm[i]] = bits64[i]
    return out


def deinterleave_bits64(bits64: List[int], inv: List[int]) -> List[int]:
    """Inverse permutation of 64 bits (RX side)."""
    if len(inv) <= 1:
        return bits64
    out = [0] * len(inv)
    for i in range(len(inv)):
        out[inv[i]] = bits64[i]
    return out


# ---------------------------------------------------------------------------
#  FEC block parameters per mode
# ---------------------------------------------------------------------------

def get_fec_block_params(fec_mode: str) -> Tuple[int, int, int]:
    """Return (data_chars, pad_chars, chars_per_block) for given FEC mode."""
    if fec_mode == "VITERBI":
        return 3, 10, 13
    elif fec_mode == "DUAL":
        return 4, 9, 13
    else:  # RS
        return 4, 3, 7


# ---------------------------------------------------------------------------
#  RTTYProtocol
# ---------------------------------------------------------------------------

class RTTYProtocol:
    """RTTY Baudot protocol with FEC block framing.

    Converts between text and Baudot 5-bit codes, handles FEC block assembly.
    """

    def __init__(self, fec_mode: str = "DUAL"):
        self.fec_mode = fec_mode.upper()
        self._data_chars, self._pad_chars, self._chars_per_block = \
            get_fec_block_params(self.fec_mode)

    def set_fec_mode(self, fec_mode: str):
        self.fec_mode = fec_mode.upper()
        self._data_chars, self._pad_chars, self._chars_per_block = \
            get_fec_block_params(self.fec_mode)

    @property
    def data_chars(self) -> int:
        return self._data_chars

    @property
    def pad_chars(self) -> int:
        return self._pad_chars

    @property
    def chars_per_block(self) -> int:
        return self._chars_per_block

    # ------------------------------------------------------------------ TX
    def text_to_baudot(self, text: str) -> List[int]:
        """Convert text to Baudot codes with shift tracking and block padding."""
        text_upper = text.upper() + "\n"
        current_mode = 'LTRS'
        payload: List[int] = []

        for ch in text_upper:
            if ch in (' ', '\n', '\r'):
                payload.append(CHAR_MAP_LTRS[ch])
            elif ch in CHAR_MAP_LTRS:
                if current_mode != 'LTRS':
                    payload.append(LTRS_SHIFT)
                    current_mode = 'LTRS'
                payload.append(CHAR_MAP_LTRS[ch])
            elif ch in CHAR_MAP_FIGS:
                if current_mode != 'FIGS':
                    payload.append(FIGS_SHIFT)
                    current_mode = 'FIGS'
                payload.append(CHAR_MAP_FIGS[ch])

        while len(payload) % self._data_chars != 0:
            payload.append(LTRS_SHIFT if current_mode == 'LTRS' else FIGS_SHIFT)

        return payload

    def baudot_to_string(self, baudot_list: List[int]) -> str:
        """Convert Baudot code list to text string."""
        mode = 'LTRS'
        out = ""
        for code in baudot_list:
            if code == LTRS_SHIFT:
                mode = 'LTRS'
            elif code == FIGS_SHIFT:
                mode = 'FIGS'
            elif code == DUMMY_CHAR:
                continue
            else:
                ch = INV_LTRS.get(code, '') if mode == 'LTRS' else INV_FIGS.get(code, '')
                out += ch
        return out

    # ------------------------------------------------------------------ RX
    def decode_char(self, code: int, current_mode: str) -> Tuple[str, str]:
        """Decode a single Baudot code. Returns (char, new_mode)."""
        if code == LTRS_SHIFT:
            return '', 'LTRS'
        if code == FIGS_SHIFT:
            return '', 'FIGS'
        if code == DUMMY_CHAR:
            return '', current_mode
        ch = INV_LTRS.get(code, '?') if current_mode == 'LTRS' else INV_FIGS.get(code, '?')
        return ch, current_mode

    def ghost_correct(self, char_bits: int, fsk_conf: List[float]) -> int:
        """Ghost LTRS/FIGS correction for 1-bit Hamming distance codes."""
        _LTRS_GHOST = {0x1E: 0, 0x1D: 1, 0x17: 3, 0x0F: 4}
        _FIGS_GHOST = {0x1A: 0, 0x19: 1, 0x13: 3, 0x0B: 4}

        ghost_target = None
        ghost_bit = None
        if char_bits in _LTRS_GHOST:
            ghost_target = LTRS_SHIFT
            ghost_bit = _LTRS_GHOST[char_bits]
        elif char_bits in _FIGS_GHOST:
            ghost_target = FIGS_SHIFT
            ghost_bit = _FIGS_GHOST[char_bits]

        if ghost_target is None or len(fsk_conf) < 5:
            return char_bits

        diff_conf = fsk_conf[ghost_bit]
        other_confs = [fsk_conf[i] for i in range(5) if i != ghost_bit]
        other_avg = sum(other_confs) / 4.0
        is_weakest = all(fsk_conf[i] >= diff_conf for i in range(5) if i != ghost_bit)

        if (is_weakest and diff_conf < other_avg * 0.85 and other_avg >= 0.65):
            return ghost_target

        return char_bits
