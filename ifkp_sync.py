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

"""ifkp_sync.py - Sync/tone mapping for IFKP+ mode."""

from __future__ import annotations

import math
from typing import List, Tuple

import numpy as np


def _gray_encode(n: int) -> int:
    return int(n ^ (n >> 1))


def _gray_decode(g: int) -> int:
    n = int(g)
    m = n >> 1
    while m:
        n ^= m
        m >>= 1
    return int(n)


class IFKPSyncSystem:
    """IFKP+ sync abstraction with incremental tone mapping."""

    def __init__(self, config_obj):
        self.config = config_obj
        self.name = "IFKP"
        self.sample_rate = float(getattr(config_obj, "IFKP_SAMPLE_RATE", 48000.0) or 48000.0)
        self.center_freq = float(getattr(config_obj, "IFKP_CENTER_FREQ", 1500.0) or 1500.0)
        self.num_tones = max(4, int(getattr(config_obj, "IFKP_NUM_TONES", 17) or 17))
        bw = float(getattr(config_obj, "IFKP_BANDWIDTH_HZ", 250.0) or 250.0)
        self.bandwidth_hz = max(80.0, min(600.0, bw))
        self.tone_spacing_hz = self.bandwidth_hz / float(max(1, self.num_tones - 1))

        raw_alpha = max(2, self.num_tones - 1)
        bps = int(math.floor(math.log2(raw_alpha)))
        self.bits_per_symbol = max(1, bps)
        self.alphabet_size = 1 << self.bits_per_symbol
        self.symbol_mask = self.alphabet_size - 1

        self.preamble_len = max(6, int(getattr(config_obj, "IFKP_PREAMBLE_LEN", 12) or 12))
        self.preamble_tones = self._build_preamble_tones(self.preamble_len)

    def get_name(self) -> str:
        return self.name

    def symbols_per_byte(self) -> int:
        return int(math.ceil(8.0 / float(self.bits_per_symbol)))

    def get_tone_spacing_hz(self) -> float:
        return float(self.tone_spacing_hz)

    def get_first_tone_hz(self) -> float:
        return float(self.center_freq - (self.bandwidth_hz * 0.5))

    def get_tone_freqs(self) -> np.ndarray:
        f0 = self.get_first_tone_hz()
        return np.asarray(
            [f0 + i * self.tone_spacing_hz for i in range(self.num_tones)],
            dtype=np.float64,
        )

    def payload_start_prev_tone(self) -> int:
        return int(self.preamble_tones[-1]) if self.preamble_tones else 0

    def _build_preamble_tones(self, length: int) -> List[int]:
        tones: List[int] = []
        idx = 0
        step = max(1, self.num_tones // 3)
        for i in range(max(1, int(length))):
            idx = (idx + step + i) % self.num_tones
            tones.append(idx)
        return tones

    def encode_header_fec_symbol_count(self, fec_symbol_count: int) -> List[int]:
        n = int(fec_symbol_count) & 0xFFFF
        nibbles = [
            (n >> 12) & 0xF,
            (n >> 8) & 0xF,
            (n >> 4) & 0xF,
            n & 0xF,
        ]
        return nibbles + nibbles

    def decode_header_fec_symbol_count(self, symbols: List[int]) -> int:
        if symbols is None or len(symbols) < 8:
            return -1
        a = [int(s) & 0xF for s in symbols[:4]]
        b = [int(s) & 0xF for s in symbols[4:8]]
        mism = sum(1 for x, y in zip(a, b) if x != y)
        if mism > 3:
            return -1
        merged_a = [x if x == y else x for x, y in zip(a, b)]
        n_a = ((merged_a[0] & 0xF) << 12) | ((merged_a[1] & 0xF) << 8) | ((merged_a[2] & 0xF) << 4) | (merged_a[3] & 0xF)
        if n_a > 0:
            return int(n_a)
        merged_b = [x if x == y else y for x, y in zip(a, b)]
        n_b = ((merged_b[0] & 0xF) << 12) | ((merged_b[1] & 0xF) << 8) | ((merged_b[2] & 0xF) << 4) | (merged_b[3] & 0xF)
        if n_b > 0:
            return int(n_b)
        return -1

    def symbol_to_tone(self, symbol: int, prev_tone: int) -> int:
        sym = int(symbol) & self.symbol_mask
        delta_bin = _gray_decode(sym) & self.symbol_mask
        delta = (delta_bin % self.alphabet_size) + 1
        return int((int(prev_tone) + delta) % self.num_tones)

    def tone_to_symbol(self, tone: int, prev_tone: int) -> Tuple[int, float]:
        t = int(tone) % self.num_tones
        prev = int(prev_tone) % self.num_tones
        delta = (t - prev) % self.num_tones
        if delta == 0:
            return 0, 0.30
        delta_bin = (delta - 1) & self.symbol_mask
        sym = _gray_encode(delta_bin) & self.symbol_mask
        return int(sym), 1.0

    def symbols_to_tones(self, symbols: List[int], prev_tone: int) -> List[int]:
        out: List[int] = []
        prev = int(prev_tone) % self.num_tones
        for s in symbols or []:
            t = self.symbol_to_tone(int(s), prev)
            out.append(t)
            prev = t
        return out

    def tones_to_symbols(self, tones: List[int], prev_tone: int) -> Tuple[List[int], List[float]]:
        syms: List[int] = []
        conf_scale: List[float] = []
        prev = int(prev_tone) % self.num_tones
        for t in tones or []:
            s, c = self.tone_to_symbol(int(t), prev)
            syms.append(s)
            conf_scale.append(float(c))
            prev = int(t) % self.num_tones
        return syms, conf_scale


def get_ifkp_sync_system(_name: str, config_obj):
    return IFKPSyncSystem(config_obj)


def get_sync_system(name: str, config_obj):
    return get_ifkp_sync_system(name, config_obj)

