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
olivia_sync_tones.py - Shared Olivia TX sync-tone (pilot) utilities.

Sync tones are intentionally independent of selected FEC protocol.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def tx_pilot_enabled(config_obj: Any) -> bool:
    """Global pilot enable, independent of FEC selection."""
    return bool(config_obj.OLIVIA_TX_PILOT_ENABLE)


def tx_pilot_duration_s(config_obj: Any) -> float:
    """Duration of 4-tone pilot lead-in, in seconds."""
    if not tx_pilot_enabled(config_obj):
        return 0.0
    tone_s = float(config_obj.OLIVIA_TX_PILOT_TONE_S)
    gap_s = float(config_obj.OLIVIA_TX_PILOT_GAP_S)
    return max(0.0, 4.0 * max(0.0, tone_s) + 4.0 * max(0.0, gap_s))


def build_tx_pilot_8k(
    config_obj: Any,
    sync_system: Any,
    center_freq: float,
    int_sr: float,
) -> np.ndarray:
    """
    Build fldigi-like 4-tone TX lead-in (low + high repeated once), independent of FEC.
    """
    if not tx_pilot_enabled(config_obj):
        return np.zeros(0, dtype=np.float32)

    tone_s = float(config_obj.OLIVIA_TX_PILOT_TONE_S)
    gap_s = float(config_obj.OLIVIA_TX_PILOT_GAP_S)
    ramp_s = float(config_obj.OLIVIA_TX_PILOT_RAMP_S)
    if tone_s <= 0.0:
        return np.zeros(0, dtype=np.float32)

    try:
        freqs = sync_system.get_freqs().astype(np.float32, copy=False)
        lo_hz = float(np.min(freqs))
        hi_hz = float(np.max(freqs))
    except Exception:
        lo_hz = float(center_freq - 125.0)
        hi_hz = float(center_freq + 125.0)

    sr = float(int_sr)

    def tone(f_hz: float, dur_s: float) -> np.ndarray:
        n = int(round(float(dur_s) * sr))
        if n <= 0:
            return np.zeros(0, dtype=np.float32)
        t = (np.arange(n, dtype=np.float32) / float(sr)).astype(np.float32, copy=False)
        y = np.sin(2.0 * float(math.pi) * float(f_hz) * t).astype(np.float32, copy=False)

        rn = int(round(float(ramp_s) * sr))
        rn = max(0, min(int(rn), int(n // 2)))
        if rn > 1:
            ramp = np.linspace(0.0, 1.0, rn, dtype=np.float32)
            y[:rn] *= ramp
            y[-rn:] *= ramp[::-1]
        return y

    gap_n = int(round(max(0.0, float(gap_s)) * sr))
    gap = np.zeros(int(gap_n), dtype=np.float32) if gap_n > 0 else np.zeros(0, dtype=np.float32)
    return np.concatenate(
        (
            tone(lo_hz, tone_s),
            gap,
            tone(hi_hz, tone_s),
            gap,
            tone(lo_hz, tone_s),
            gap,
            tone(hi_hz, tone_s),
            gap,
        )
    ).astype(np.float32, copy=False)
