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

"""Standalone sync module for fldigi-style Olivia.

This module is intentionally independent of `softARQ_sync.py`.
It provides the sync API expected by `olivia_modem.py` and `olivia_protocol.py`.
"""

from __future__ import annotations

from typing import List

import numpy as np


class OliviaSyncSystem:
    """Olivia sync system with configurable tone/bandwidth defaults."""

    def __init__(self, config):
        self.config = config
        self.sample_rate = float(config.OLIVIA_INTERNAL_SR)
        self.reverse = bool(config.OLIVIA_REVERSE)
        self.center_freq = float(config.OLIVIA_CENTER_FREQ)
        self.num_tones = int(config.OLIVIA_NUM_TONES)
        self.bits_per_symbol = int(np.log2(max(2, self.num_tones)))

        bw_hz = float(config.OLIVIA_BANDWIDTH_HZ or 0.0)
        spacing_hz = float(config.OLIVIA_TONE_SPACING or 0.0)
        if spacing_hz <= 0.0:
            if bw_hz > 0.0 and self.num_tones > 0:
                spacing_hz = bw_hz / float(self.num_tones)
            else:
                spacing_hz = 31.25
        self.tone_spacing = float(spacing_hz)
        self.bandwidth_hz = float(
            bw_hz if bw_hz > 0.0 else self.tone_spacing * float(max(1, self.num_tones))
        )

        self.freqs = self.get_freqs()

    def get_name(self) -> str:
        return "Olivia"

    def symbols_per_byte(self) -> int:
        return (8 + self.bits_per_symbol - 1) // self.bits_per_symbol

    def get_tone_spacing_hz(self) -> float:
        return float(self.tone_spacing)

    def get_first_tone_hz(self) -> float:
        # the fldigi/pj_mfsk tone plan has an "inset" edge:
        # offset = BW * (1 - 0.5/tones) / 2
        tones = max(1.0, float(self.num_tones))
        bw = float(self.bandwidth_hz if self.bandwidth_hz > 0.0 else self.tone_spacing * tones)
        offset = bw * (1.0 - 0.5 / tones) / 2.0
        return float(self.center_freq + offset if self.reverse else self.center_freq - offset)

    def get_freqs(self) -> np.ndarray:
        first = self.get_first_tone_hz()
        step = float(self.tone_spacing)
        # Return in transmission order.
        if self.reverse:
            vals = [float(first - i * step) for i in range(int(self.num_tones))]
        else:
            vals = [float(first + i * step) for i in range(int(self.num_tones))]
        return np.asarray(vals, dtype=np.float32)

    def get_fft_size(self) -> int:
        # Keep simple/explicit default for Olivia path.
        return int(self.config.OLIVIA_RX_FFT_SIZE)

    def firstcarrier_bin_index(self, symbol_len: int) -> int:
        return int((float(symbol_len) / 16.0) * (self.get_first_tone_hz() / 500.0) + 1.0)

    def reset_tx(self):
        """Reset TX state."""
        return None

    def reset_rx(self):
        """Reset RX state."""
        return None

    def encode_byte(self, b: int) -> List[int]:
        b &= 0xFF
        bps = self.bits_per_symbol
        mask = (1 << bps) - 1
        spb = self.symbols_per_byte()
        syms: List[int] = []
        for i in range(spb):
            shift = (spb - 1 - i) * bps
            syms.append(self._binary_to_gray((b >> shift) & mask))
        return syms

    def decode_symbols(self, s: List[int]) -> int:
        bps = self.bits_per_symbol
        mask = (1 << bps) - 1
        spb = self.symbols_per_byte()
        if len(s) < spb:
            return 0
        val = 0
        for i in range(spb):
            val = (val << bps) | (self._gray_to_binary(s[i] & mask))
        return val & 0xFF

    def _binary_to_gray(self, n: int) -> int:
        mask = (1 << self.bits_per_symbol) - 1
        return (n ^ (n >> 1)) & mask

    def _gray_to_binary(self, gray: int) -> int:
        mask = (1 << self.bits_per_symbol) - 1
        binary = gray & mask
        shift = 1
        while shift < self.bits_per_symbol:
            binary ^= binary >> shift
            shift <<= 1
        return binary & mask


def get_olivia_sync_system(_name: str, config):
    return OliviaSyncSystem(config)


def get_sync_system(name: str, config):
    # Alias used by sync-system loader.
    return get_olivia_sync_system(name, config)
