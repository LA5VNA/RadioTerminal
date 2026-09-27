#!/usr/bin/env python3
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
waterfall_id.py – Generates audio that "writes" text in the waterfall (Waterfall ID)

Algorithm (synchronised with waterfall_monitor.py):
    The text is spread across the FREQUENCY axis (characters side by side in frequency).
    The font rows are sent sequentially in TIME, in reverse order so the text reads the right way up.
    Each row is held long enough for the waterfall's FFT to capture it cleanly.

Waterfall parameters from waterfall_monitor.py (these must match):
    FFT size:    16384 samples
    Chunk size:  2048 samples
    Sample rate: 48000 Hz (from config)
    Freq range:  1000 – 2000 Hz
    Window:      Blackman

Used by: radioterminal.py (WF-ID button)
Dependencies: numpy, waterfall_id_font.py, config.py
"""

from __future__ import annotations

import numpy as np
from waterfall_id_font import text_to_bitmap, FONT_HEIGHT

# Import config
try:
    import config
except ImportError as _e:
    config = None
    print(f"[WF-ID] config not available: {_e}")

# ============================================================================
# Waterfall parameters - read from config.py, shared with waterfall_monitor.py
# ============================================================================
WF_FFT_SIZE = getattr(config, "WATERFALL_FFT_SIZE", 16384)
WF_CHUNK_SIZE = getattr(config, "WATERFALL_CHUNK_SIZE", 2048)
WF_F_MIN = getattr(config, "WATERFALL_F_MIN", 1000)
WF_F_MAX = getattr(config, "WATERFALL_F_MAX", 2000)


def generate_waterfall_text(
    text: str,
    center_freq: float = None,
    bandwidth_hz: float = None,
    sample_rate: int = None,
    amplitude: float = None,
) -> np.ndarray:
    """
    Generates audio samples that show readable text in the waterfall.

    Algorithm:
        1. Convert the text to a bitmap (5×7 font)
        2. Map bitmap COLUMNS to FREQUENCIES (text reads left to right in the frequency domain)
        3. Send font ROWS sequentially in time, in reverse order: bottom to top
           so the text reads the right way up in the waterfall (top to bottom)
        4. Hold each row for enough waterfall updates that the FFT window captures it cleanly

    This approach gives:
        - 7 time steps (the font height) regardless of text length
        - Total duration ≈ 3–4 seconds
        - All characters are shown at the same time in the frequency domain
        - Clear, readable text synchronised with the waterfall's FFT

    Args:
        text:           The text to display, e.g. "LA1ABC SCAMP"
        center_freq:    Centre frequency in Hz (default from config: CENTER_FREQ)
        bandwidth_hz:   Total width of the text in Hz (default: 400 Hz)
        sample_rate:    Sample rate (default from config: SAMPLE_RATE)
        amplitude:      Maximum amplitude 0.0–1.0 (default: 0.20)

    Returns:
        numpy float32 array of audio samples
    """
    # ── Defaults from config ──
    if sample_rate is None:
        sample_rate = config.SAMPLE_RATE
    if center_freq is None:
        center_freq = config.WF_ID_CENTER_FREQ if config.WF_ID_CENTER_FREQ is not None else config.CENTER_FREQ
    if bandwidth_hz is None:
        bandwidth_hz = config.WF_ID_BANDWIDTH_HZ
    if amplitude is None:
        amplitude = config.WF_ID_AMPLITUDE

    # ── Generate the bitmap ──
    bitmap = text_to_bitmap(text)
    if not bitmap or not bitmap[0]:
        return np.zeros(int(sample_rate * 0.1), dtype=np.float32)

    num_rows = len(bitmap)       # FONT_HEIGHT = 7
    num_cols = len(bitmap[0])    # Total width in pixels (all characters + spaces)

    # ── Frequency mapping ──
    # Column 0 maps to the lowest frequency, the left of the waterfall
    # Column N-1 maps to the highest frequency, the right of the waterfall
    freq_resolution = sample_rate / WF_FFT_SIZE  # ~2.93 Hz per FFT bin

    # Keep the tones well separated, at least 2.5x the FFT resolution
    min_tone_spacing = freq_resolution * 2.5
    required_bw = (num_cols - 1) * min_tone_spacing if num_cols > 1 else min_tone_spacing
    if bandwidth_hz < required_bw:
        bandwidth_hz = required_bw

    # Clamp to the waterfall's visible range, with margin
    max_bandwidth = (WF_F_MAX - WF_F_MIN) * 0.85  # 85% of 1000 Hz = 850 Hz
    if bandwidth_hz > max_bandwidth:
        bandwidth_hz = max_bandwidth

    freq_min = center_freq - bandwidth_hz / 2.0
    freq_max = center_freq + bandwidth_hz / 2.0

    # Make sure the frequencies sit inside the waterfall's visible range
    if freq_min < WF_F_MIN + 10:
        freq_min = WF_F_MIN + 10
        freq_max = freq_min + bandwidth_hz
    if freq_max > WF_F_MAX - 10:
        freq_max = WF_F_MAX - 10
        freq_min = freq_max - bandwidth_hz

    tone_spacing = bandwidth_hz / max(num_cols - 1, 1)

    # Snap each tone to the nearest FFT bin for maximum brightness
    col_freqs = []
    for col_idx in range(num_cols):
        target_freq = freq_min + col_idx * tone_spacing
        bin_index = round(target_freq / freq_resolution)
        snapped_freq = bin_index * freq_resolution
        col_freqs.append(snapped_freq)

    # ── Timing parameters ──
    # Each font row is held for N waterfall updates (chunks).
    # The FFT window = WF_FFT_SIZE / sample_rate ≈ 341ms = 8 chunks
    # 12 chunks gives good margin, about 512 ms per row
    rows_per_font_row = config.WF_ID_ROWS_PER_FONT_ROW
    row_samples = rows_per_font_row * WF_CHUNK_SIZE
    row_duration_s = row_samples / sample_rate

    # A silent gap between rows lets the FFT buffer clear out the old data.
    # A short gap, one chunk or about 43 ms, gives a thin dark line without breaking up the characters.
    gap_chunks = config.WF_ID_ROW_GAP_CHUNKS
    gap_samples = gap_chunks * WF_CHUNK_SIZE

    # Total: tone time + gap time. Gaps sit between rows, not after the last one.
    total_samples = row_samples * num_rows + gap_samples * (num_rows - 1)
    audio = np.zeros(total_samples, dtype=np.float64)

    # ── Per-row envelope: soft ramp at the edges ──
    # A short 3 ms ramp stops the click without creating sidebands that leak into neighbouring tones.
    # A long ramp, 15 ms or more, gives +/-33 Hz sidebands which at 8-10 Hz tone spacing
    # hit 3-4 neighbouring tones and create "shadow" artefacts.
    ramp_samples = min(int(0.003 * sample_rate), row_samples // 4)  # 3ms ramp
    row_envelope = np.ones(row_samples, dtype=np.float64)
    if ramp_samples > 1:
        fade = np.linspace(0.0, 1.0, ramp_samples)
        row_envelope[:ramp_samples] = fade
        row_envelope[-ramp_samples:] = fade[::-1]

    # ── Tone-amplitude ──
    # WF-ID uses WF_ID_AMPLITUDE as the amplitude PER TONE.
    # Kept low (0.20) because many simultaneous tones add up.
    tone_amp = float(getattr(config, "WF_ID_AMPLITUDE", 0.20))

    # ── Generate the audio row by row ──
    # Rows are sent in REVERSE order: row 6 first, row 0 last
    # so the text reads the right way up in the waterfall:
    #   - row 6, the bottom of the character, goes first and lands at the bottom of the waterfall
    #   - row 0, the top of the character, goes last and lands at the top
    t = np.arange(row_samples, dtype=np.float64) / sample_rate

    # Phase tracking for continuity (keeps the phase correct even for inactive tones)
    phases = np.zeros(num_cols, dtype=np.float64)

    # Stride per row = tone samples + gap samples
    stride = row_samples + gap_samples

    for display_idx in range(num_rows):
        font_row = num_rows - 1 - display_idx  # reverse order

        row_audio = np.zeros(row_samples, dtype=np.float64)

        for col_idx in range(num_cols):
            freq = col_freqs[col_idx]
            if bitmap[font_row][col_idx]:
                row_audio += tone_amp * np.sin(2.0 * np.pi * freq * t + phases[col_idx])
            # Update the phase for ALL tones (including the gap time) for continuity
            total_row_time = row_duration_s + (gap_samples / sample_rate)
            phases[col_idx] = (phases[col_idx] + 2.0 * np.pi * freq * total_row_time) % (2.0 * np.pi)

        # Apply the per-row envelope
        row_audio *= row_envelope

        # Place the tone data in the audio buffer (the gap stays silent = 0)
        start = display_idx * stride
        end = start + row_samples
        audio[start:end] = row_audio

    # ── Soft fade-in/fade-out at the start/end ──
    overall_ramp = min(int(0.02 * sample_rate), total_samples // 4)
    if overall_ramp > 0:
        fade = np.linspace(0.0, 1.0, overall_ramp)
        audio[:overall_ramp] *= fade
        audio[-overall_ramp:] *= fade[::-1]

    return audio.astype(np.float32)


def build_wf_id_text(callsign: str = "", system: str = "") -> str:
    """
    Build the standard WF-ID text from the callsign and the selected system.

    Args:
        callsign: The user's callsign (e.g. "LA1ABC")
        system:   The selected mode/system (e.g. "SCAMP", "SoftARQ", "Olivia")

    Returns:
        Formatted text for the waterfall ID (e.g. "LA1ABC SCAMP")
    """
    parts = []
    if callsign.strip():
        parts.append(callsign.strip().upper())
    if system.strip():
        parts.append(system.strip().upper())

    if not parts:
        return "ID"

    return " ".join(parts)
