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

"""WinTOR spec-compliant physical layer + ARQ runner.

Wire format follows the WinTOR Level-1 specification by DL6MAA / DF4KV
(see ``doc/wintor.txt``):

- Mark = 1600 Hz, Space = 1400 Hz (200 Hz shift, mark *higher* than space,
  centered at 1500 Hz audio for SSB passband symmetry)
- 100 baud frame: 12 bytes = 96 bits = exactly 0.96 s of audio (no preamble)
- 200 baud frame: 24 bytes = 192 bits = exactly 0.96 s of audio (no preamble)
- Control signal: 12 bits at 100 baud = exactly 0.12 s of audio (no preamble)
- Cycle: 1.25 s = 0.96 s frame + ~0.13 s turnaround + 0.12 s CS + ~0.04 s margin
- Shift-lag (mark/space polarity) is INVERTED at every new packet (each new
  packet counter or new CS), enabling Memory-ARQ similarity tests and removing
  any DC bias in the channel.

Receiver synchronizes by sliding-window CRC-validating decode. There is no
explicit preamble; the slave finds the master by searching for its own
callsign inside CRC-OK frames (call-sync packets sent by master).

Modules contents
----------------
- :class:`WinTORPhyConfig`  : tone, amplitude and timing constants
- :class:`WinTORPhy`        : FSK render and decode (no preamble)
- :class:`LoopbackChannel`   : in-memory two-endpoint sample stream for tests
- :class:`WinTORArqRunner`  : event-driven ARQ runner using
  :class:`wintor.WinTORARQSession` on top of a :class:`WinTORPhy`
- :func:`run_loopback_arq`   : convenience function for end-to-end loopback
"""

from __future__ import annotations

import json
import math
import os
import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

import numpy as np

from wintor import (
    WINTOR_HEADER1,
    WINTOR_HEADER2,
    DecodedFrame,
    WinTORARQSession,
    WinTORCodec,
    decode_cs,
    encode_cs,
)

# ---------------------------------------------------------------------------
# Spec constants
# ---------------------------------------------------------------------------

WINTOR_MARK_HZ = 1600.0           # MARK is the higher tone (per WinTOR spec)
WINTOR_SPACE_HZ = 1400.0          # 200 Hz shift centered at 1500 Hz — standard
                                  # WinTOR audio center, best symmetry inside the
                                  # SSB radio audio passband (300-2700 Hz).
# Cycle is RELAXED relative to WinTOR spec (1.25 s) because Windows + USB
# CODEC + PTT switch latency cannot reliably hit the spec's 85 ms turnaround.
# Reactive design: slave responds within ~0.2 s of decode, master waits
# `master_post_ack_delay` after CS receipt before next TX. With cs_repeat=3,
# slave's TX burst is ~1.1 s (PTT lead + 3 CS + tail), and slave needs
# time to process the new frame too — set the master delay generously.
WINTOR_CYCLE_S = 8.0              # R10 known-good baseline
WINTOR_FRAME_S = 0.96
WINTOR_CS_S = 0.12
WINTOR_CS_WINDOW_S = 1.50
WINTOR_TURNAROUND_S = (WINTOR_CYCLE_S - WINTOR_FRAME_S - WINTOR_CS_S) / 2

# Session states where WinTORARQSession.next_tx_frame encodes 200-baud frames.
# Mirrors the body of WinTORARQSession.next_tx_frame so the modem renders at
# the same rate the codec encoded at.
_TX_FRAME_200_STATES = (
    "tx_200_cs1",
    "tx_200_cs2",
    "tx_100_200_cs1",
    "tx_100_200_cs2",
)


@dataclass
class WinTORPhyConfig:
    sample_rate: int = 8000
    mark_hz: float = WINTOR_MARK_HZ
    space_hz: float = WINTOR_SPACE_HZ
    amplitude: float = 0.5
    cycle_s: float = WINTOR_CYCLE_S
    frame_s: float = WINTOR_FRAME_S
    cs_s: float = WINTOR_CS_S
    cs_window_s: float = WINTOR_CS_WINDOW_S
    # Squelch threshold (RMS) for decode attempts. Real WINTOR signal at
    # amplitude=0.5 gives RMS ~0.35. A squelch of 0.15 rejects:
    # - silence (RMS ~ 1e-5)
    # - partial-window edges containing < ~18 % real signal energy
    # which is the regime where the sliding-window CS finder produced
    # spurious CS3 (= BREAK-IN) hits and deadlocked master/slave roles.
    squelch_rms: float = 0.15
    # After a successful CS or FRAME hit, also skip this many extra
    # samples of buffer to eliminate edge artifacts from being re-decoded
    # by the next sliding-window pass. ~80 ms at 100 baud is enough to
    # clear residual energy from one symbol period of jitter.
    decode_guard_s: float = 0.08
    # When True, the demodulator prints a line for every decode attempt
    # (CRC ok and CRC fail), every squelch rejection and every CS hit
    # including ones the runner subsequently filters as spurious. This
    # is very chatty (hundreds of lines per second on a busy channel)
    # and intended for diagnosing receive failures only.
    verbose_decode: bool = False
    # FFT auto-detect of mark/space tones before first decode. Compensates
    # for soundcard sample-clock drift between TX and RX (observed ~7 Hz on
    # a radio's USB CODEC). When True the runner does one FFT scan of the
    # incoming buffer to find the two strongest peaks in the WinTOR band,
    # then replaces the configured tones. Set to False for in-memory tests
    # and benchmarks where TX/RX share the same nominal sample rate.
    auto_calibrate: bool = True
    auto_calibrate_band_low_hz: float = 1100.0
    auto_calibrate_band_high_hz: float = 1700.0
    # Expected mark/space spacing (WinTOR spec = 200 Hz). Detected peaks
    # must be within this much of the configured spacing for calibration
    # to succeed; otherwise we keep the original tones and try again later.
    auto_calibrate_spacing_tol_hz: float = 40.0
    # Off-load periodic AUTO-CAL re-calibration to a background worker
    # thread. When True (default), the runner's step() returns immediately
    # after dispatching the FFT-heavy detection; the result is applied
    # on the NEXT step() call after the worker finishes. This eliminates
    # the ~150-300 ms spike that the in-line FFT used to cause every
    # recal_interval_s seconds (typically 30 s) — a spike long enough for
    # the slave's audio queue to back up and miss the master's next frame
    # attempt, forcing a T_retransmit-delayed re-tx. Set to False to fall
    # back to the legacy synchronous behaviour if the worker path causes
    # regressions; the only observable side effect of False is the
    # periodic re-tx pattern this option was added to fix.
    recal_in_worker: bool = True
    # R39+: HARQ chase combining. When True, the receive path buffers
    # soft-bits from CRC-failed frames and combines them with the next
    # attempt's soft-bits before re-deciding. Gives ~3 dB SNR per combine
    # when noise is independent between attempts (typical on HF with
    # >~2 s fade-correlation time vs. ~4.5 s retransmit interval). No
    # change to master-side TX — purely a receiver upgrade. Wire-format
    # compatible: a HARQ-enabled receiver still talks to a legacy peer.
    # v83: default ON, and the combine now lives in the piggyback link
    # (wintor_link.WinTORLink) that the app actually runs; the copy in
    # WinTORArqRunner below serves the legacy loopback rigs only.
    harq_enabled: bool = True
    # Maximum number of combines per frame before giving up and starting
    # fresh on the next retransmit. 1 = "store one failure, combine once,
    # then forget". Measured in v83: raising it to 3 delivered nothing extra, neither in a
    # forced three-reception WinTOR-FEC scenario (16/20 either way) nor in
    # the plain-WinTOR link matrix (0/16 and 1/16 third-reception
    # rescues) - the second reception is where the rescue happens. Keep 1.
    harq_max_combines: int = 1
    # Drop a buffered entry that hasn't seen its retx within this many
    # seconds. Protects against false combine when peer gave up and moved
    # to a new payload. 30 s easily covers a 100-baud retry at T_retx ≈
    # 9 s + a 4-cycle watchdog.
    harq_entry_max_age_s: float = 30.0
    # CS-burst repetition. The spec sends a single 12-bit CS (0.12 s).
    # On half-duplex HF that's a short window for the peer's sliding-CS
    # finder to lock onto, especially when its sliding-window step is
    # larger than the CS duration. Sending the CS back-to-back N times
    # gives the peer multiple shots at a clean decode and provides a
    # continuous signal it can use for any per-burst AFC/timing track.
    cs_repeat: int = 3
    cs_repeat_gap_s: float = 0.20
    # Demod algorithm for frame and CS decoding.
    #   "coherent"    — per-symbol DFT against sin/cos at exactly
    #                   mark/space_hz (the original implementation).
    #   "noncoherent" — same per-symbol envelope detect, but the metric
    #                   integrates magnitude-squared over mark/space ± a
    #                   few Hz so residual drift after AUTO-CAL doesn't
    #                   push the carrier out of the matched-filter
    #                   passband.
    # Both modes share AUTO-CAL, recalibrate_tones (sps stretch), CS-
    # burst handling, slide-search and CRC — only _demod_bits differs.
    demod_mode: str = "coherent"


# ---------------------------------------------------------------------------
# Bit / byte helpers
# ---------------------------------------------------------------------------


def bytes_to_bits_lsb(data: bytes) -> List[int]:
    bits: List[int] = []
    for b in data:
        for i in range(8):
            bits.append((b >> i) & 1)
    return bits


def bits_to_bytes_lsb(bits: List[int]) -> bytes:
    n = len(bits) // 8
    out = bytearray(n)
    for i in range(n):
        b = 0
        for j in range(8):
            b |= (bits[i * 8 + j] & 1) << j
        out[i] = b
    return bytes(out)


# ---------------------------------------------------------------------------
# Pre-computed tone tables
# ---------------------------------------------------------------------------


# Non-coherent demod widens the effective passband by integrating
# magnitude-squared response at mark/space ± these offsets (Hz). The
# total bracketed band is 2 × max(|offset|), so ±20 Hz tolerates ~20 Hz
# residual clock drift after AUTO-CAL without rebuilding tones.
_NONCOHERENT_BAND_OFFSETS_HZ: Tuple[float, ...] = (-20.0, 0.0, 20.0)


@dataclass
class _Tones:
    sample_rate: int
    baud: int
    sps: int
    mark_hz: float
    space_hz: float
    # Coherent demod references: per-symbol DFT against sin/cos at the
    # configured mark/space frequency. _demod_symbol computes
    # |X(f)|² = (·sin)² + (·cos)² for each, picks larger.
    mark_ref_sin: np.ndarray
    mark_ref_cos: np.ndarray
    space_ref_sin: np.ndarray
    space_ref_cos: np.ndarray
    # Non-coherent matched-filter bank: complex exponentials
    # exp(-j·2π·f·t) for f sweeping mark/space ± a few Hz around the
    # configured tone. _demod_bits_noncoherent reshapes the symbol
    # stream into (n_bits, sps) and matmuls the bank rows with each
    # row, sums |·|² across offsets per tone, and picks the larger sum.
    # Summing across offsets widens the effective per-symbol passband
    # so residual drift after AUTO-CAL does not depress the decoded
    # tone's energy below its competitor.
    mark_ref_bank: np.ndarray  # (n_offsets, sps) complex64
    space_ref_bank: np.ndarray  # (n_offsets, sps) complex64


def _make_tones(
    sample_rate: int,
    baud: int,
    mark_hz: float,
    space_hz: float,
    sps_override: Optional[int] = None,
) -> _Tones:
    """Build per-baud reference tones used by both demod modes.

    sps_override: if set, use this many samples per symbol instead of
    sample_rate/baud. Used by ``recalibrate_tones`` to compensate for
    soundcard sample-clock drift: when a peer's tones land at a fraction
    R = spec_mark/detected_mark of the configured frequency, the peer's
    actual symbol duration in our buffer is `(sample_rate/baud) * R`,
    not `sample_rate/baud`. The reference sinusoid is still timed at
    1/sample_rate per slot — coherent integration matches as long as
    the reference has the same number of cycles in `sps` slots as the
    received signal does in `sps` of our (drift-stretched) samples.
    """
    sps = int(sps_override) if sps_override is not None else int(round(sample_rate / baud))
    if sps < 4:
        raise ValueError(f"samples per symbol too small ({sps}) for sr={sample_rate} baud={baud}")
    t = np.arange(sps, dtype=np.float32) / np.float32(sample_rate)

    def _bank(f0: float) -> np.ndarray:
        rows = []
        for df in _NONCOHERENT_BAND_OFFSETS_HZ:
            f = float(f0) + float(df)
            phase = (2.0 * np.pi * f) * t.astype(np.float64)
            rows.append(np.exp(-1j * phase).astype(np.complex64))
        return np.stack(rows, axis=0)

    return _Tones(
        sample_rate=sample_rate,
        baud=baud,
        sps=sps,
        mark_hz=float(mark_hz),
        space_hz=float(space_hz),
        mark_ref_sin=np.sin(2.0 * np.pi * np.float32(mark_hz) * t).astype(np.float32),
        mark_ref_cos=np.cos(2.0 * np.pi * np.float32(mark_hz) * t).astype(np.float32),
        space_ref_sin=np.sin(2.0 * np.pi * np.float32(space_hz) * t).astype(np.float32),
        space_ref_cos=np.cos(2.0 * np.pi * np.float32(space_hz) * t).astype(np.float32),
        mark_ref_bank=_bank(mark_hz),
        space_ref_bank=_bank(space_hz),
    )


def _render_bits(bits: List[int], tones: _Tones, amplitude: float) -> np.ndarray:
    """Render a bit sequence as continuous-phase FSK (CPFSK).

    Phase accumulates across symbol boundaries so non-integer-cycle
    symbol periods (e.g. 1475 Hz at 44.1 kHz / 100 baud = 14.749 cycles
    per symbol) produce no audible phase-jump click at every transition.
    Pre-computed per-symbol waveforms cannot achieve this because each
    symbol would start with phase 0 again, regardless of what the
    previous symbol ended on.
    """
    if not bits:
        return np.zeros(0, dtype=np.float32)
    sps = tones.sps
    sr = float(tones.sample_rate)
    bit_arr = np.asarray(bits, dtype=np.bool_)
    per_symbol_freq = np.where(
        bit_arr, np.float32(tones.mark_hz), np.float32(tones.space_hz)
    )
    per_sample_freq = np.repeat(per_symbol_freq, sps)
    # Cumulative phase: phase[n] = 2*pi * dt * sum(freqs[0..n])
    dt = 1.0 / sr
    phase = np.cumsum(per_sample_freq) * (2.0 * np.pi * dt)
    return (np.sin(phase) * np.float32(amplitude)).astype(np.float32)


def _detect_fsk_tones(
    samples: np.ndarray,
    sample_rate: int,
    band_low_hz: float,
    band_high_hz: float,
    expected_spacing_hz: float = 200.0,
    spacing_tol_hz: float = 25.0,
    min_peak_db_above_floor: float = 12.0,
    min_pair_db_above_third: float = 4.0,
) -> Optional[Tuple[float, float]]:
    """Find the two strongest FSK tones in ``samples`` via FFT.

    Returns ``(mark_hz, space_hz)`` where mark > space, or None if no
    valid pair was found. The two peaks must:
      - Lie within ``[band_low_hz, band_high_hz]``
      - Be separated by ``expected_spacing_hz ± spacing_tol_hz``
      - Both be at least ``min_peak_db_above_floor`` dB above the local
        median magnitude (avoids picking up two adjacent bins of one tone
        plus a noise floor "peak").
    """
    if samples.size < sample_rate // 4:
        return None
    # Hann window suppresses sidelobes that otherwise dominate ~50 Hz away
    # from a strong CW tone and cause split-peak false detections.
    win = samples.astype(np.float64) * np.hanning(samples.size)
    fft = np.abs(np.fft.rfft(win))
    freqs = np.fft.rfftfreq(samples.size, 1.0 / sample_rate)
    band_mask = (freqs >= band_low_hz) & (freqs <= band_high_hz)
    if not np.any(band_mask):
        return None
    band_fft = fft[band_mask]
    band_freqs = freqs[band_mask]
    floor = float(np.median(band_fft)) + 1e-12
    # Local-maxima sweep to avoid picking adjacent bins of the same peak.
    candidates: List[Tuple[float, float]] = []  # (freq, amp)
    for i in range(1, len(band_fft) - 1):
        if band_fft[i] >= band_fft[i - 1] and band_fft[i] >= band_fft[i + 1]:
            if 20.0 * math.log10(band_fft[i] / floor) >= min_peak_db_above_floor:
                candidates.append((float(band_freqs[i]), float(band_fft[i])))
    if len(candidates) < 2:
        return None
    candidates.sort(key=lambda x: x[1], reverse=True)
    # Search for any pair among the top candidates that satisfies the
    # expected spacing tolerance. Top-amplitude pair often misses when one
    # tone's energy leaks into a noise bin that happens to spike.
    top = candidates[: min(8, len(candidates))]
    best_pair: Optional[Tuple[float, float]] = None
    best_score = -math.inf
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            f1, a1 = top[i]
            f2, a2 = top[j]
            spacing = abs(f1 - f2)
            if abs(spacing - expected_spacing_hz) > spacing_tol_hz:
                continue
            score = (a1 + a2) - 0.1 * abs(spacing - expected_spacing_hz)
            if score > best_score:
                best_score = score
                best_pair = (max(f1, f2), min(f1, f2))  # mark > space
    if best_pair is None:
        return None
    # Final safety check: peaks AWAY from the chosen pair must be weaker
    # than the chosen pair. FSK main lobes spread ~5-10 Hz so candidates
    # within 15 Hz of either peak are sidelobes of the same tones; only
    # peaks outside that window count as "competition".
    f_mark, f_space = best_pair
    mark_amp = next(a for f, a in candidates if abs(f - f_mark) < 0.5)
    space_amp = next(a for f, a in candidates if abs(f - f_space) < 0.5)
    weakest_pair_amp = min(mark_amp, space_amp)
    other_amps = [a for f, a in candidates
                  if abs(f - f_mark) >= 15.0 and abs(f - f_space) >= 15.0]
    if other_amps:
        ratio_db = 20.0 * math.log10(weakest_pair_amp / (max(other_amps) + 1e-12))
        if ratio_db < min_pair_db_above_third:
            return None
    return best_pair


def _demod_symbol(seg: np.ndarray, tones: _Tones) -> Tuple[int, float]:
    if seg.size != tones.sps:
        return 0, 0.0
    sm = float(np.dot(seg, tones.mark_ref_sin))
    cm = float(np.dot(seg, tones.mark_ref_cos))
    mp = sm * sm + cm * cm
    ss = float(np.dot(seg, tones.space_ref_sin))
    cs = float(np.dot(seg, tones.space_ref_cos))
    sp = ss * ss + cs * cs
    return (1 if mp >= sp else 0), abs(mp - sp)


def _demod_bits(samples: np.ndarray, tones: _Tones, n_bits: int, start: int = 0) -> List[int]:
    bits: List[int] = []
    for i in range(n_bits):
        s = start + i * tones.sps
        seg = samples[s : s + tones.sps]
        b, _ = _demod_symbol(seg, tones)
        bits.append(b)
    return bits


def _demod_bits_noncoherent(
    samples: np.ndarray, tones: _Tones, n_bits: int, start: int = 0
) -> List[int]:
    """Per-symbol envelope detect with multi-bin band integration.

    For each of ``n_bits`` symbol windows of length ``sps``, compute the
    DFT magnitude-squared at mark_hz and space_hz AND at the same tones
    shifted by ±band Hz. The per-tone decision metric is the SUM of
    |response|² across all offset bins for that tone — equivalent to a
    short matched filter with a wider effective passband than a single
    Goertzel filter at the exact configured frequency.

    Why this is more drift-tolerant than _demod_bits (coherent):
    - The coherent path correlates each symbol window with a single sin/
      cos pair at exactly mark/space_hz. A residual ~10 Hz drift after
      AUTO-CAL pulls the received tone partway out of that bin, reducing
      its response, which is fine until shaped noise or fading brings
      the other tone's bin closer to the actual carrier.
    - The non-coherent path integrates over ±band around each tone, so
      energy that's drifted by a few Hz still lands inside the
      integration window for the correct tone.
    - Both paths are envelope-detected per symbol (|X|², no phase
      tracking across symbols), so phase errors do not accumulate over
      a 96-bit frame in either case. Drift in symbol TIMING is still
      handled by recalibrate_tones() rebuilding tones with stretched
      sps — that machinery applies to both modes unchanged.

    Behaves identically to the coherent path when start/end are out of
    range or the window is exactly one sample short: returns all-zero
    bits so the caller's CRC check rejects the frame cleanly.
    """
    sps = tones.sps
    need = n_bits * sps
    if start < 0 or start + need > len(samples):
        return [0] * n_bits
    block = samples[start : start + need]
    # Use complex64 throughout: matmul of complex64 × float32 promotes to
    # complex128 in some numpy builds (slower, larger), so cast block.
    grid = block.astype(np.complex64, copy=False).reshape(n_bits, sps)
    # Bank: (n_offsets, sps) complex × grid.T: (sps, n_bits) → (n_offsets, n_bits)
    mark_resp = tones.mark_ref_bank @ grid.T
    space_resp = tones.space_ref_bank @ grid.T
    mark_pow = np.sum(np.abs(mark_resp) ** 2, axis=0)
    space_pow = np.sum(np.abs(space_resp) ** 2, axis=0)
    return [1 if mp >= sp else 0 for mp, sp in zip(mark_pow, space_pow)]


# ---------------------------------------------------------------------------
# Decode results
# ---------------------------------------------------------------------------


@dataclass
class FrameDecodeResult:
    decoded: DecodedFrame
    raw: bytes
    inverted: bool
    # Per-symbol soft metric (V2 only). One float per payload bit,
    # POST-inversion: positive → bit 1 (mark), negative → bit 0 (space),
    # magnitude → decision confidence. Filled in by find_frame_with_soft
    # for HARQ chase-combining; left as None on the legacy decode path so
    # callers that don't need it pay no memory cost.
    soft_metrics: Optional["np.ndarray"] = None


@dataclass
class CsDecodeResult:
    code: int
    inverted: bool


@dataclass
class FrameSearchHit:
    offset: int
    baud: int
    result: FrameDecodeResult


@dataclass
class HarqEntry:
    """One pending HARQ chase-combining buffer entry.

    Stored per slave-side ``session.state`` key — the master keeps
    retransmitting the SAME payload as long as the slave doesn't ACK,
    and the slave's session state doesn't advance until ACK is sent,
    so ``session.state`` is a stable key across all attempts of the
    same payload.

    ``soft`` holds the POST-inversion per-symbol metric (positive →
    bit 1, negative → bit 0). Polarity is normalised at storage time
    so summing two entries with different physical inversions still
    adds the signal coherently.
    """
    state_key: str
    baud: int
    soft: "np.ndarray"
    n_combines: int
    first_seen_t: float


# ---------------------------------------------------------------------------
# WinTORPhy
# ---------------------------------------------------------------------------


class WinTORPhy:
    """WinTOR spec-compliant FSK modem.

    All rendered audio is the exact bit count divided by baud — no preamble.
    Receiver tries both shift-lag polarities (mark/space inversion) for each
    decode, since real WINTOR inverts polarity at every new packet.
    """

    def __init__(self, codec: WinTORCodec, config: Optional[WinTORPhyConfig] = None) -> None:
        self.codec = codec
        self.config = config or WinTORPhyConfig()
        # RX-side reference tones: used by decode_*_at and find_*. These get
        # rebuilt by recalibrate_tones() whenever AUTO-CAL detects that the
        # peer's signal lands at non-spec frequencies in our buffer (typical
        # cause: our soundcard's sample-clock is off from nominal).
        self._tones_100 = _make_tones(
            self.config.sample_rate, 100, self.config.mark_hz, self.config.space_hz
        )
        self._tones_200 = _make_tones(
            self.config.sample_rate, 200, self.config.mark_hz, self.config.space_hz
        )
        # TX-side tones: ALWAYS at the spec frequencies. The peer is decoding
        # our signal against its own clock — what matters is that we emit the
        # nominal tones cleanly. Mixing RX-cal into TX produced a one-way link
        # where slave correctly decoded master but slave's reply landed at
        # wrong freq from master's perspective.
        self._tx_tones_100 = _make_tones(
            self.config.sample_rate, 100, WINTOR_MARK_HZ, WINTOR_SPACE_HZ
        )
        self._tx_tones_200 = _make_tones(
            self.config.sample_rate, 200, WINTOR_MARK_HZ, WINTOR_SPACE_HZ
        )
        # Sample lengths for the spec timings.
        self.samples_per_frame = int(round(self.config.sample_rate * self.config.frame_s))
        self.samples_per_cs = int(round(self.config.sample_rate * self.config.cs_s))
        self.samples_per_cycle = int(round(self.config.sample_rate * self.config.cycle_s))

    @property
    def sample_rate(self) -> int:
        return self.config.sample_rate

    def tones_for(self, baud: int) -> _Tones:
        return self._tones_100 if baud == 100 else self._tones_200

    def recalibrate_tones(self, mark_hz: float, space_hz: float) -> None:
        """Replace the configured FSK tones AND rebuild references with a
        sps-rate corrected for soundcard clock drift.

        Two failure modes when our hardware sample-clock disagrees with
        the peer's, both compensated here:

        1. Frequency offset: peer's 1475 Hz mark lands at e.g. 1468 Hz
           in our buffer. Fixed by using detected mark/space as the
           reference frequencies for coherent demod.

        2. Symbol-rate offset: peer's symbol period (1/baud wall-seconds)
           occupies (sample_rate/baud) * (WINTOR_MARK_HZ/detected_mark)
           of our samples — not the nominal (sample_rate/baud). With
           WINTOR_MARK_HZ=1475 and detected=1468, that's a 0.48% sps
           stretch — equivalent to 0.46 symbol drift over a 96-bit frame
           and dooms CRC. Fixed by computing the stretched sps from the
           detected-vs-spec frequency ratio and rebuilding tones with it.
        """
        self.config.mark_hz = float(mark_hz)
        self.config.space_hz = float(space_hz)
        clock_ratio = WINTOR_MARK_HZ / float(mark_hz)
        sps_100 = int(round(self.config.sample_rate / 100 * clock_ratio))
        sps_200 = int(round(self.config.sample_rate / 200 * clock_ratio))
        self._tones_100 = _make_tones(
            self.config.sample_rate, 100, self.config.mark_hz, self.config.space_hz,
            sps_override=sps_100,
        )
        self._tones_200 = _make_tones(
            self.config.sample_rate, 200, self.config.mark_hz, self.config.space_hz,
            sps_override=sps_200,
        )
        # samples_per_frame and friends are used by the runner to consume
        # the right number of buffer samples after a decoded frame/CS.
        # Update them to match the stretched symbol period so we don't
        # over- or under-consume after each decode.
        self.samples_per_frame = int(round(self.config.sample_rate * self.config.frame_s * clock_ratio))
        self.samples_per_cs = int(round(self.config.sample_rate * self.config.cs_s * clock_ratio))
        self.samples_per_cycle = int(round(self.config.sample_rate * self.config.cycle_s * clock_ratio))

    # ------------------------------------------------------------------
    # TX rendering (no preamble, matches spec)
    # ------------------------------------------------------------------

    def render_frame(self, frame_bytes: bytes, baud: int, invert: bool = False) -> np.ndarray:
        """Render an already-encoded WINTOR frame as 2-FSK audio.

        ``invert=True`` flips mark/space — used for shift-lag inversion at
        every new packet. The receiver tries both polarities.

        TX uses the SAME (possibly calibrated) tones as RX. Reasoning: our
        soundcard's DAC and ADC share a clock. If our ADC sees the peer's
        nominal mark at -8 Hz, our DAC is also offset by the same factor.
        Rendering at "1592 software" therefore puts out 1600 wall, which is
        what the peer expects — TX-at-spec would instead emit 1608 wall and
        the peer's CS decoder would mis-classify (observed: CS1 → CS4 on
        the over-air return path).
        """
        if baud not in (100, 200):
            raise ValueError("baud must be 100 or 200")
        expected = 12 if baud == 100 else 24
        if len(frame_bytes) != expected:
            raise ValueError(f"frame must be {expected} bytes for baud={baud}, got {len(frame_bytes)}")
        bits = bytes_to_bits_lsb(frame_bytes)
        if invert:
            bits = [b ^ 1 for b in bits]
        tones = self._tones_100 if baud == 100 else self._tones_200
        return _render_bits(bits, tones, self.config.amplitude)

    def render_cs(self, cs_code: int, invert: bool = False) -> np.ndarray:
        """Render a 12-bit Control Signal at 100 baud as 2-FSK audio.

        Uses the calibrated tones — see render_frame for the reasoning.
        Repeats the CS `cs_repeat` times with `cs_repeat_gap_s` silence
        between copies, so the peer's sliding-CS decoder has multiple
        shots at a clean lock.
        """
        bits12 = encode_cs(cs_code)
        cs_bits = [(bits12 >> i) & 1 for i in range(12)]
        if invert:
            cs_bits = [b ^ 1 for b in cs_bits]
        single = _render_bits(cs_bits, self._tones_100, self.config.amplitude)
        repeat = max(1, int(self.config.cs_repeat))
        if repeat == 1:
            return single
        gap_n = max(0, int(round(self.config.cs_repeat_gap_s * self.config.sample_rate)))
        gap = np.zeros(gap_n, dtype=np.float32) if gap_n > 0 else None
        pieces: List[np.ndarray] = []
        for i in range(repeat):
            pieces.append(single)
            if gap is not None and i < repeat - 1:
                pieces.append(gap)
        return np.concatenate(pieces)

    def render_silence(self, seconds: float) -> np.ndarray:
        n = int(round(max(0.0, seconds) * self.config.sample_rate))
        return np.zeros(n, dtype=np.float32)

    # ------------------------------------------------------------------
    # RX decoding
    # ------------------------------------------------------------------

    def decode_frame_at(
        self,
        samples: np.ndarray,
        baud: int,
        offset: int = 0,
        try_invert: bool = True,
        squelch_rms: Optional[float] = None,
    ) -> Optional[FrameDecodeResult]:
        """Decode a frame from ``samples[offset:offset + frame_samples]``.

        Tries both shift-lag polarities (when ``try_invert`` is True) and
        returns the polarity that gave a CRC-OK decode if any. If neither
        polarity decoded with CRC-OK, returns the best-effort result for
        diagnostics, or ``None`` if there were not enough samples or the
        sample window's RMS was below the squelch threshold.
        """
        if baud not in (100, 200):
            return None
        tones = self._tones_100 if baud == 100 else self._tones_200
        n_bytes = 12 if baud == 100 else 24
        n_bits = n_bytes * 8
        end = offset + n_bits * tones.sps
        if offset < 0 or end > len(samples):
            return None
        sq = self.config.squelch_rms if squelch_rms is None else float(squelch_rms)
        rms = 0.0
        if sq > 0.0:
            window = samples[offset:end]
            rms = float(np.sqrt(np.mean(np.square(window))))
            if rms < sq:
                if self.config.verbose_decode:
                    print(
                        f"[WINTOR:DEMOD] frame@{baud} off={offset} squelch "
                        f"RMS={rms:.4f}<{sq:.3f}", flush=True,
                    )
                return None
        if self.config.demod_mode == "noncoherent":
            bits = _demod_bits_noncoherent(samples, tones, n_bits, start=offset)
        else:
            bits = _demod_bits(samples, tones, n_bits, start=offset)
        polarities = (False, True) if try_invert else (False,)
        best: Optional[FrameDecodeResult] = None
        attempts: List[str] = []
        for inv in polarities:
            try_bits = [b ^ 1 for b in bits] if inv else bits
            raw = bits_to_bytes_lsb(try_bits)
            try:
                dec = self.codec.decode_frame(raw)
            except Exception as exc:
                if self.config.verbose_decode:
                    attempts.append(f"inv={inv}:exception={exc!r}")
                continue
            if self.config.verbose_decode:
                attempts.append(
                    f"inv={inv}:crc_ok={dec.crc_ok} cnt={dec.counter} "
                    f"qrt={dec.qrt} payload_len={len(dec.payload_bytes)}"
                )
            if dec.crc_ok:
                if self.config.verbose_decode:
                    print(
                        f"[WINTOR:DEMOD] frame@{baud} off={offset} "
                        f"RMS={rms:.4f} OK | " + " | ".join(attempts),
                        flush=True,
                    )
                return FrameDecodeResult(decoded=dec, raw=raw, inverted=inv)
            if best is None:
                best = FrameDecodeResult(decoded=dec, raw=raw, inverted=inv)
        if self.config.verbose_decode:
            print(
                f"[WINTOR:DEMOD] frame@{baud} off={offset} RMS={rms:.4f} "
                f"FAIL | " + " | ".join(attempts),
                flush=True,
            )
        return best

    def decode_cs_at(
        self,
        samples: np.ndarray,
        offset: int = 0,
        try_invert: bool = True,
        squelch_rms: Optional[float] = None,
    ) -> Optional[CsDecodeResult]:
        """Decode a 12-bit CS from ``samples[offset:offset + cs_samples]``.

        Returns ``None`` if the sample window is below the squelch RMS
        (which prevents the sliding-window finder from emitting random
        spurious CS codes from noise/silence — only 4 of 4096 12-bit
        patterns are valid CS codes, so unsquelched scans of noise have
        roughly a 0.1 % false-positive rate per attempt).
        """
        tones = self._tones_100
        end = offset + 12 * tones.sps
        if offset < 0 or end > len(samples):
            return None
        sq = self.config.squelch_rms if squelch_rms is None else float(squelch_rms)
        rms = 0.0
        if sq > 0.0:
            window = samples[offset:end]
            rms = float(np.sqrt(np.mean(np.square(window))))
            if rms < sq:
                if self.config.verbose_decode:
                    print(
                        f"[WINTOR:DEMOD] cs off={offset} squelch "
                        f"RMS={rms:.4f}<{sq:.3f}", flush=True,
                    )
                return None
        if self.config.demod_mode == "noncoherent":
            bits = _demod_bits_noncoherent(samples, tones, 12, start=offset)
        else:
            bits = _demod_bits(samples, tones, 12, start=offset)
        polarities = (False, True) if try_invert else (False,)
        attempts: List[str] = []
        for inv in polarities:
            try_bits = [b ^ 1 for b in bits] if inv else bits
            bits12 = 0
            for i, b in enumerate(try_bits):
                bits12 |= (b & 1) << i
            code = decode_cs(bits12)
            if self.config.verbose_decode:
                attempts.append(f"inv={inv}:bits=0x{bits12:03X} code={code}")
            if code in (1, 2, 3, 4):
                if self.config.verbose_decode:
                    print(
                        f"[WINTOR:DEMOD] cs off={offset} RMS={rms:.4f} "
                        f"OK CS{code} | " + " | ".join(attempts), flush=True,
                    )
                return CsDecodeResult(code=code, inverted=inv)
            if code in (9, 10, 11, 12):
                if self.config.verbose_decode:
                    print(
                        f"[WINTOR:DEMOD] cs off={offset} RMS={rms:.4f} "
                        f"OK CS{code-8} (inv) | " + " | ".join(attempts),
                        flush=True,
                    )
                return CsDecodeResult(code=code - 8, inverted=not inv)
        if self.config.verbose_decode:
            print(
                f"[WINTOR:DEMOD] cs off={offset} RMS={rms:.4f} no-match | "
                + " | ".join(attempts),
                flush=True,
            )
        return None

    def find_frame(
        self,
        buf: np.ndarray,
        baud: int,
        payload_must_contain: Optional[bytes] = None,
        step_samples: Optional[int] = None,
        start_offset: int = 0,
        max_offset: Optional[int] = None,
    ) -> Optional[FrameSearchHit]:
        """Sliding-window search for a CRC-OK frame in ``buf``.

        Search is restricted to ``[start_offset, max_offset]``. When the
        runner has cycle-phase lock it should pass a tight window around
        the expected master frame position to keep the false-positive
        rate down.

        If ``payload_must_contain`` is provided, only matches frames whose
        decoded ``payload_bytes`` contains this byte sequence (used by the
        slave to find the master's call-sync packet).
        """
        tones = self._tones_100 if baud == 100 else self._tones_200
        n_bytes = 12 if baud == 100 else 24
        needed = n_bytes * 8 * tones.sps
        if len(buf) < needed:
            return None
        step = step_samples if step_samples is not None else max(1, tones.sps // 4)
        upper = max_offset if max_offset is not None else (len(buf) - needed)
        upper = min(upper, len(buf) - needed)
        lower = max(0, start_offset)
        if lower > upper:
            return None
        for off in range(lower, upper + 1, step):
            res = self.decode_frame_at(buf, baud, offset=off, try_invert=True)
            if res is None or not res.decoded.crc_ok:
                continue
            if payload_must_contain is not None and payload_must_contain not in res.decoded.payload_bytes:
                continue
            return FrameSearchHit(offset=off, baud=baud, result=res)
        return None

    def find_cs(
        self,
        buf: np.ndarray,
        step_samples: Optional[int] = None,
        start_offset: int = 0,
        max_offset: Optional[int] = None,
    ) -> Optional[Tuple[int, CsDecodeResult]]:
        """Sliding-window search for a CS in ``buf`` within the given range."""
        tones = self._tones_100
        needed = 12 * tones.sps
        if len(buf) < needed:
            return None
        step = step_samples if step_samples is not None else max(1, tones.sps // 4)
        upper = max_offset if max_offset is not None else (len(buf) - needed)
        upper = min(upper, len(buf) - needed)
        lower = max(0, start_offset)
        if lower > upper:
            return None
        for off in range(lower, upper + 1, step):
            res = self.decode_cs_at(buf, offset=off, try_invert=True)
            if res is not None:
                return (off, res)
        return None


# ---------------------------------------------------------------------------
# Loopback channel for in-memory two-station tests
# ---------------------------------------------------------------------------


class LoopbackChannel:
    """Two-endpoint cross-wired sample stream for pure-compute tests.

    Optional impairments:
    - ``snr_db``        : add Gaussian noise targeting the given SNR
    - ``sample_loss_p`` : per-sample drop probability (sets sample to 0)
    """

    def __init__(
        self,
        sample_rate: int = 8000,
        snr_db: Optional[float] = None,
        sample_loss_p: float = 0.0,
        seed: int = 0,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.snr_db = snr_db
        self.sample_loss_p = float(sample_loss_p)
        self._rng = np.random.default_rng(seed)
        self._a_to_b = np.zeros(0, dtype=np.float32)
        self._b_to_a = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()

    def _impair(self, samples: np.ndarray) -> np.ndarray:
        out = samples.astype(np.float32, copy=True)
        if self.snr_db is not None:
            sig_p = float(np.mean(np.square(out))) + 1e-12
            noise_p = sig_p / (10.0 ** (self.snr_db / 10.0))
            noise = self._rng.normal(0.0, math.sqrt(noise_p), size=out.shape).astype(np.float32)
            out = out + noise
        if self.sample_loss_p > 0.0:
            mask = self._rng.random(out.shape) > self.sample_loss_p
            out = out * mask.astype(np.float32)
        return out

    def write_a(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        with self._lock:
            self._a_to_b = np.concatenate((self._a_to_b, self._impair(samples)))

    def write_b(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        with self._lock:
            self._b_to_a = np.concatenate((self._b_to_a, self._impair(samples)))

    def read_a(self, max_samples: Optional[int] = None) -> np.ndarray:
        with self._lock:
            if max_samples is None or max_samples >= len(self._b_to_a):
                out = self._b_to_a
                self._b_to_a = np.zeros(0, dtype=np.float32)
            else:
                out = self._b_to_a[:max_samples]
                self._b_to_a = self._b_to_a[max_samples:]
            return out

    def read_b(self, max_samples: Optional[int] = None) -> np.ndarray:
        with self._lock:
            if max_samples is None or max_samples >= len(self._a_to_b):
                out = self._a_to_b
                self._a_to_b = np.zeros(0, dtype=np.float32)
            else:
                out = self._a_to_b[:max_samples]
                self._a_to_b = self._a_to_b[max_samples:]
            return out


# ---------------------------------------------------------------------------
# WinTORArqRunner — event-driven ARQ over WinTORPhy
# ---------------------------------------------------------------------------


def _pad_call_to_8(call: str) -> bytes:
    """Pad a callsign to exactly 8 bytes per the WinTOR spec.

    Per the spec: shorter callsigns are padded with 0x0F (octal 17). The
    callsign is uppercase ASCII.
    """
    cs = call.upper().encode("ascii", errors="ignore")[:8]
    return cs + bytes([0x0F] * (8 - len(cs)))


@dataclass
class StepInfo:
    cycle: int = 0
    role_before: str = ""
    state_before: str = ""
    role_after: str = ""
    state_after: str = ""
    tx_kind: Optional[str] = None  # "frame" | "cs" | "callsync" | None
    tx_baud: Optional[int] = None
    tx_payload_len: Optional[int] = None
    tx_qrt: Optional[bool] = None
    tx_invert: Optional[bool] = None
    tx_cs: Optional[int] = None
    rx_frame: Optional[DecodedFrame] = None
    rx_new_text: Optional[bytes] = None  # set only when payload is genuinely new
    rx_cs: Optional[int] = None
    rx_cs_inverted: Optional[bool] = None
    acked: bool = False
    call_synced: bool = False
    disconnected: bool = False


class WinTORArqRunner:
    """Event-driven ARQ runner using WinTOR spec wire-format.

    Both stations start in IDLE phase. The operator calls
    :meth:`connect` to initiate a call (becomes master), or the runner
    automatically becomes slave when it detects its own callsign in an
    incoming frame from a remote master.

    Lifecycle phases::

        IDLE  →  CALLING (master, sending call-sync)
                         → LINKED (master, got CS1 from slave)
        IDLE  →  LINKED  (slave, detected own call in incoming frame)
        LINKED → DISCONNECTING → IDLE (after QRT handshake)
    """

    # Phase constants
    IDLE = "idle"
    CALLING = "calling"
    LINKED = "linked"
    DISCONNECTING = "disconnecting"

    def __init__(
        self,
        phy: WinTORPhy,
        codec: WinTORCodec,
        my_call: str,
        *,
        use_cycle_anchor: bool = False,
        debug: bool = False,
        auto_speedup: bool = True,
        start_200baud: bool = True,
        cal_cache_path: Optional[str] = None,
    ) -> None:
        self.phy = phy
        self.codec = codec
        self.my_call = my_call.upper()
        self.my_call_padded = _pad_call_to_8(my_call)
        self.debug = bool(debug)

        # Connection lifecycle
        self.phase: str = self.IDLE
        self.is_master: bool = False
        self.peer_call: Optional[str] = None
        self.peer_call_padded: Optional[bytes] = None
        self.session: Optional[WinTORARQSession] = None

        # RX accumulator
        self._rx_buf = np.zeros(0, dtype=np.float32)
        self._total_rx_samples: int = 0

        # TX text queue and payload management
        self._tx_text = bytearray()
        self._tx_pos = 0
        self._current_payload: Optional[bytes] = None
        self._current_is_qrt = False
        self._qrt_queued = False

        # Output
        self.rx_text = bytearray()
        self.last_rx_counter: Optional[int] = None
        self.cycles = 0
        self.events_log: List[str] = []

        # Shift-lag polarity
        self._tx_invert: bool = False
        self._last_tx_counter: Optional[int] = None

        # TX audio queue
        self._tx_audio_chunks: List[np.ndarray] = []

        # Event-driven TX gate (R37). When True, _make_tx is a no-op so
        # step() runs RX-absorb only. Audio runner toggles this between
        # ticks to enforce stop-and-wait: master inhibits TX while waiting
        # for slave's CS-ack, releases on either ACK or T_retransmit
        # timeout. No effect on slave (slave's CS replies are emitted from
        # _absorb_rx_role, not _make_tx).
        self.tx_inhibit: bool = False

        # CS whitelist (CS3/CS4 rejected to avoid false-positive deadlocks)
        # CS1, CS2 = ACKs (alternating bit). CS3 = NAK (request-for-repeat).
        # CS4 has two meanings: (a) BREAK-IN from a third station (we ignore),
        # (b) speedup transition signal from slave (we need to pass to session).
        # The session distinguishes by current state. Accept all four and let
        # the session decide.
        self._accept_cs_codes: Tuple[int, ...] = (1, 2, 3, 4)

        # R38: minimum vote count required to accept a CS from the burst.
        # 2 of 3 copies must agree. This rejects single-decode hits
        # from noise/echo (~0.1% false-positive rate per attempt would
        # otherwise leak through) and enforces the protocol's main rule:
        # master must have observed (and decoded) the FULL burst from
        # the peer before responding, not a fragment. To reach vote 2/3
        # with a real burst, the CS-decoder must align all 3 copy
        # positions against slave's actual 3 transmissions — see the
        # per-copy slide search in _absorb_tx_role.
        # Scale with cs_repeat: a single-copy CS (V2 PHY) cannot vote 2/3,
        # so we require >=1. For 3 copies (V1 default) we require 2.
        cs_rep = max(1, int(self.phy.config.cs_repeat))
        self._min_cs_votes: int = max(1, (cs_rep + 1) // 2)

        # QRT handling
        self._qrt_received_at_cycle: Optional[int] = None
        self._qrt_responder_cycles: int = 6
        self._qrt_tx_attempts: int = 0
        self._qrt_tx_max_attempts: int = 12

        # When True the runner automatically calls session.request_speedup()
        # right after the link comes up, so the WinTOR protocol negotiates
        # an upgrade from 100-baud (8 B payload) to 200-baud (20 B payload)
        # frames. Halves the number of packets needed for typical message
        # sizes without touching the protocol layer.
        self._auto_speedup: bool = bool(auto_speedup)

        # Skip the speedup-handshake entirely: initialize the session in
        # 200-baud state right from the start. First data frame is sent
        # at 200 baud, no transition frames needed. Both sides must use
        # this flag in agreement — otherwise the protocol mismatches.
        # When True, _auto_speedup is unnecessary (no upgrade to request).
        self._start_200baud: bool = bool(start_200baud)
        if self._start_200baud:
            self._auto_speedup = False

        # Cycle-phase anchor (disabled for loopback tests)
        self._use_cycle_anchor: bool = bool(use_cycle_anchor)
        self._next_frame_anchor_sample: Optional[int] = None
        self._next_cs_anchor_sample: Optional[int] = None
        self._anchor_search_window_s: float = 0.10

        # FFT tone auto-calibration. Triggered once when the RX buffer first
        # contains enough above-squelch signal to FFT, before any successful
        # decode. Compensates for soundcard sample-clock drift (~7 Hz on
        # a radio's USB CODEC) that otherwise breaks every frame's CRC.
        self._calibrated: bool = False
        self._calibration_cooldown_cycles: int = 0
        # If we've calibrated but still seen no successful decode after
        # this many cycles, allow a re-attempt — the first scan may have
        # picked spurious peaks from a co-channel signal.
        self._recalibration_after_cycles: int = 40
        # R38: periodic re-cal so we track ongoing sample-clock drift
        # over the session. AUTO-CAL is only ~1 Hz accurate from a
        # 1 s FFT window, and drift can shift by 1-2 Hz over minutes
        # due to temperature / USB-bus load. Without periodic re-cal,
        # frame CRC starts failing late in long sessions. Settable
        # from outside (audio runner) via attribute write.
        self._next_recal_t: float = 0.0
        self._recal_interval_s: float = 30.0
        # Worker-thread recal state. Used only when cfg.recal_in_worker
        # is True. The step thread snapshots the RX buffer and dispatches
        # _recal_worker_fn; that worker runs the (heavy) FFT + tone
        # detection off-thread, then drops the result here for the step
        # thread to apply on its next tick. All mutation of phy state
        # (recalibrate_tones / _calibrated / _next_recal_t) still happens
        # ONLY on the step thread, so we don't need a lock around the
        # demod itself — the worker only reads its own snapshot and
        # writes to a small handoff slot.
        self._recal_worker_busy: bool = False
        self._recal_pending_result: Optional[Tuple[Optional[Tuple[float, float]], float, float, float]] = None
        # (pair, peak, rms, win_seconds) — pair is None if FFT found no
        # acceptable tone pair (legacy code path goes into a 2-cycle
        # cooldown in that case; we mirror it here).
        self._recal_worker_lock = threading.Lock()

        # HARQ (chase combining) state. Indexed by slave-side session.state
        # key. Each entry holds the post-inversion soft metrics from a
        # previous CRC-failure of the SAME payload — master keeps the same
        # payload on the air until ACK'd, and slave's session.state doesn't
        # advance until ACK is sent, so the key is stable across attempts.
        # Stats are exposed via :meth:`harq_stats` for GUI/log display.
        self._harq_buffer: dict = {}
        self._harq_stats = {
            "frames_seen": 0,    # every find_frame_with_soft hit (CRC-OK or not)
            "crc_ok_first": 0,   # decoded clean on first attempt
            "rescued": 0,        # decoded after at least one combine
            "hard_miss": 0,      # NAK fired (no detect at all)
            "buffered": 0,       # entries currently held
            "expired": 0,        # entries dropped to max-age timeout
            "max_combines_hit": 0,  # entries reset because they hit harq_max_combines
        }

        # NAK throttle: don't send NAK more than once per ~3 s otherwise we
        # spam the channel with CS3 every time slave sees its own TX-tail
        # or master's PTT release. Also avoids back-to-back NAKs which give
        # master no breathing room.
        self._last_nak_t: float = 0.0
        self._nak_throttle_s: float = 3.0
        # NAK gating: only enable NAK after we've successfully decoded at
        # least one data frame. Before that, undecodable audio is most
        # likely master's CALLSYNC retransmits (which CRC-fail when
        # slightly drifted) — NAK-ing them creates a feedback loop where
        # master interprets the CS3 as retransmit-request and sends MORE
        # CALLSYNCs, slave NAKs again, ad infinitum. Set True on first
        # successful absorb_FRAME with payload != my_call.
        self._nak_enabled: bool = False
        # Track absolute sample index of the highest-amplitude segment of
        # the most recent frame attempt we already processed (ACK or NAK),
        # so we don't NAK the same audio twice.
        self._last_processed_burst_end_sample: int = 0

        # Persistent clock-calibration cache. Path to a JSON file that
        # stores the last detected mark/space tones. On startup we load
        # this and pre-apply it so AUTO-CAL doesn't need to run again —
        # slave can decode the master's first CALLSYNC immediately instead
        # of waiting ~20 s for FFT to converge.
        self._cal_cache_path: Optional[str] = cal_cache_path
        if cal_cache_path:
            self._load_calibration_cache()

        # Slave→Master role-swap support: when our session swaps from RX to
        # TX (because want_iss was set + on_rx_frame triggered the swap),
        # the FIRST frame we send back must have the breakin=True flag so
        # the master knows to swap to IRS. Set by _absorb_rx_role when it
        # detects role flipped after on_rx_frame; consumed by _make_tx.
        self._pending_breakin_on_first_tx: bool = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def connect(self, peer_call: str) -> bool:
        """Initiate a connection to ``peer_call``.

        Transitions from IDLE to CALLING. The runner will send call-sync
        packets with the peer's callsign until the peer answers with CS1.
        Returns False if not in IDLE phase.
        """
        if self.phase != self.IDLE:
            return False
        self.peer_call = peer_call.upper()
        self.peer_call_padded = _pad_call_to_8(peer_call)
        self.is_master = True
        # ok200=True starts master in tx_200_cs1 state — first data frame
        # is transmitted at 200 baud (20 B payload) instead of 100 baud
        # with a separate speedup negotiation. Saves ~8 s per session.
        self.session = WinTORARQSession(self.codec, is_master=True, ok200=self._start_200baud)
        self.phase = self.CALLING
        self._reset_link_state()
        self._log(f"connect({peer_call}) -> CALLING (ok200={self._start_200baud})")
        return True

    def disconnect(self) -> bool:
        """Initiate a clean QRT disconnect.

        Can be called in CALLING or LINKED phase. The QRT frame will be
        sent as soon as the connection reaches LINKED and any pending text
        has been transmitted. If still in CALLING, the QRT is queued and
        will fire automatically once linked.
        """
        if self.phase not in (self.CALLING, self.LINKED):
            return False
        self._qrt_queued = True
        self._log("disconnect() -> QRT queued")
        return True

    def cancel(self) -> None:
        """Cancel a CALLING attempt and return to IDLE."""
        if self.phase == self.CALLING:
            self._go_idle()
            self._log("cancel() -> IDLE")

    def queue_text(self, text: str) -> None:
        self._tx_text.extend(text.encode("utf-8", errors="replace"))

    def queue_bytes(self, data: bytes) -> None:
        self._tx_text.extend(data)

    @property
    def linked(self) -> bool:
        return self.phase == self.LINKED

    @property
    def disconnected(self) -> bool:
        return self.session.disconnected if self.session is not None else False

    @property
    def idle(self) -> bool:
        return self.phase == self.IDLE

    @property
    def role(self) -> str:
        if self.session is None:
            return "idle"
        return self.session.role

    def _reset_link_state(self) -> None:
        """Clear all per-connection state (used by connect/go_idle)."""
        self.rx_text = bytearray()
        self.last_rx_counter = None
        self._tx_text = bytearray()
        self._tx_pos = 0
        self._current_payload = None
        self._current_is_qrt = False
        self._qrt_queued = False
        self._tx_invert = False
        self._last_tx_counter = None
        self._tx_audio_chunks = []
        self._qrt_received_at_cycle = None
        self._qrt_tx_attempts = 0
        self._next_frame_anchor_sample = None
        self._next_cs_anchor_sample = None
        self._rx_buf = np.zeros(0, dtype=np.float32)

    def _go_idle(self) -> None:
        """Return to IDLE phase after disconnect or cancel."""
        # Preserve rx_text across disconnect — the operator may want to
        # review the text they received in the last connection.
        saved_rx_text = bytes(self.rx_text)
        self.phase = self.IDLE
        self.is_master = False
        self.peer_call = None
        self.peer_call_padded = None
        self.session = None
        self._reset_link_state()
        self.rx_text = bytearray(saved_rx_text)

    def _become_slave(self, peer_call_padded: bytes, dec: 'DecodedFrame') -> None:
        """Transition IDLE → LINKED as slave after detecting own call."""
        self.is_master = False
        self.peer_call_padded = peer_call_padded
        self.session = WinTORARQSession(self.codec, is_master=False, ok200=self._start_200baud)
        if not self._start_200baud:
            self.session.state = "rx_100_cs1"
        else:
            # ok200 default puts slave in rx_200_cs1, where next_tx_control
            # would return CS1. But master starts in tx_200_cs1 which expects
            # CS2 to advance (alternating-bit semantics — see on_rx_cs in
            # wintor.py). Override to rx_200_cs2 so slave's first reply
            # is CS2, matching master's expected ACK code.
            self.session.state = "rx_200_cs2"
        self.last_rx_counter = dec.counter
        self.session.last_rx_counter = dec.counter
        self.phase = self.LINKED
        # Request immediate 200-baud speedup. The slave's session will
        # signal this to master on its first CS reply; master switches
        # to 200-baud (20 B per frame) for subsequent data — halves the
        # number of frames for a typical message.
        if self._auto_speedup:
            self.session.request_speedup()
            self._log("auto-speedup requested (will upgrade to 200 baud)")

    def feed(self, samples: np.ndarray) -> None:
        """Append received samples to the RX buffer."""
        if samples is None or samples.size == 0:
            return
        if samples.ndim > 1:
            samples = np.mean(samples, axis=1).astype(np.float32)
        else:
            samples = samples.astype(np.float32, copy=False)
        self._total_rx_samples += int(samples.size)
        self._rx_buf = np.concatenate((self._rx_buf, samples))
        # Bound buffer (keep at most ~3 cycles).
        max_keep = self.phy.samples_per_cycle * 3
        if len(self._rx_buf) > max_keep * 2:
            self._rx_buf = self._rx_buf[-max_keep:]

    def _buffer_start_sample(self) -> int:
        """Absolute sample index of self._rx_buf[0]."""
        return self._total_rx_samples - len(self._rx_buf)

    def _consume_rx_buf(self, n: int) -> None:
        if n <= 0:
            return
        if n >= len(self._rx_buf):
            self._rx_buf = np.zeros(0, dtype=np.float32)
        else:
            self._rx_buf = self._rx_buf[n:]

    def _load_calibration_cache(self) -> None:
        """Read cached mark/space tones from disk, apply to phy.

        File format: ``{"mark_hz": 1592.0, "space_hz": 1392.0, "saved_at": "..."}``
        Missing or malformed file is silently ignored — calibration just
        won't be pre-applied and AUTO-CAL will run normally.
        """
        path = self._cal_cache_path
        if not path or not os.path.isfile(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            mark = float(data["mark_hz"])
            space = float(data["space_hz"])
            # Sanity: must be in band and 200 Hz apart (±20 Hz tol).
            if not (1100.0 <= mark <= 1700.0 and 1100.0 <= space <= 1700.0):
                return
            if abs((mark - space) - 200.0) > 20.0:
                return
            self.phy.recalibrate_tones(mark, space)
            self._calibrated = True
            self._log(
                f"loaded cached calibration: mark={mark:.1f}Hz space={space:.1f}Hz "
                f"(from {path})"
            )
        except (OSError, KeyError, ValueError, TypeError) as exc:
            self._log(f"could not load cal cache {path}: {exc}")

    def _save_calibration_cache(self) -> None:
        """Write current detected mark/space tones to disk."""
        path = self._cal_cache_path
        if not path:
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
            data = {
                "mark_hz": float(self.phy.config.mark_hz),
                "space_hz": float(self.phy.config.space_hz),
                "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            self._log(f"saved calibration to {path}")
        except OSError as exc:
            self._log(f"could not save cal cache {path}: {exc}")

    def _maybe_send_nak(self, info: StepInfo) -> None:
        """DISABLED in R38 per the protocol's main rule (quoted below).

        NAK is a speculative response — "I heard something but couldn't
        decode it" — which means slave responds without having fully
        received and decoded a packet from master.  That contradicts:
            "the SLAVE must wait until it has received the WHOLE PACKET FROM THE MASTER
             AND DECODED IT BEFORE IT REPLIES."

        With NAK enabled, slave would emit a CS3 burst on the tick
        after a successful ACK (under-decoded audio still in buf),
        showing on the air as two ACK/NACK bursts in succession.

        Without NAK, missed/corrupted frames are recovered by master's
        T_retransmit timer instead (master waits the configured margin
        past the expected rhythm, then resends).  Slower than NAK-driven
        retransmit but protocol-correct per the main rule.
        """
        return
        # --- Below is the legacy NAK logic, kept for reference. ---
        import time as _time
        if self.phase != self.LINKED:
            return
        # Only NAK after we've successfully absorbed at least one real
        # data frame. Before that, undecodable audio is almost certainly
        # master's CALLSYNC retransmits — NAK-ing those creates a feedback
        # loop because master interprets CS3 as retransmit-current-frame
        # and stays in CALLING, sending more CALLSYNCs, which slave then
        # NAKs again. The flag is flipped in _absorb_rx_role when a real
        # data frame (not the call-sync echo) is delivered.
        if not self._nak_enabled:
            return
        cfg = self.phy.config
        sr = self.phy.sample_rate
        # Need at least one 100-baud frame's worth of audio.
        min_n = self.phy.samples_per_frame
        if self._rx_buf.size < min_n:
            return
        # Peak in recent 1 s — frame audio is 0.96 s.
        recent_n = min(int(sr * 1.0), self._rx_buf.size)
        recent = self._rx_buf[-recent_n:]
        peak = float(np.max(np.abs(recent)))
        if peak < 2.0 * cfg.squelch_rms:
            return
        # Throttle: don't NAK twice within nak_throttle_s.
        now = _time.monotonic()
        if now - self._last_nak_t < self._nak_throttle_s:
            return
        # De-dupe: ignore if the burst end is at or before what we've
        # already processed (this catches the case where the same audio
        # sits in the buffer across multiple step() calls).
        burst_end_abs = self._buffer_start_sample() + self._rx_buf.size
        if burst_end_abs <= self._last_processed_burst_end_sample + sr:
            return
        # Issue NAK.
        self._last_nak_t = now
        self._last_processed_burst_end_sample = burst_end_abs
        cs_audio = self.phy.render_cs(3, invert=self._tx_invert)
        self._enqueue_tx(cs_audio)
        self._tx_invert = not self._tx_invert
        info.tx_kind = "cs"
        info.tx_cs = 3
        info.tx_invert = not self._tx_invert  # value we just used
        self._log(f"NAK (CS3) — undecodable burst, peak={peak:.3f}")
        # Consume the high-amplitude audio so we don't NAK the same data
        # again on the next step.
        self._consume_rx_buf(self._rx_buf.size)

    def _maybe_recalibrate_tones(self) -> None:
        """FFT-scan the RX buffer for actual FSK tone frequencies.

        Two execution modes, controlled by ``cfg.recal_in_worker``:

        * **Worker mode (default).** The cheap gate-checks (interval,
          buffer size, peak threshold) run inline; the expensive part
          (FFT + tone detection) is dispatched to a background thread
          via :meth:`_recal_worker_fn`. The result is consumed and
          applied on the NEXT step() tick by :meth:`_recal_apply`.
          This keeps ``step()`` predictably ~30-50 ms and removes the
          periodic 150-300 ms spike that previously caused the slave
          to miss the master's next frame every ~30 s.

        * **Inline mode.** Legacy synchronous behaviour, retained so the
          worker path can be disabled at runtime if it regresses. The
          FFT runs in the step thread; the spike is back but there is
          no concurrency surface.

        Trigger: PEAK above 2 × squelch in the last 0.5 s of buffer. This
        is much more sensitive than an RMS-over-1-s window — a 0.12 s CS
        burst surrounded by silence has RMS diluted 5× below its signal
        level, but peak amplitude is unchanged.

        FFT window: up to 1 s for best (1 Hz) bin resolution, falling
        back to whatever's available down to 0.6 s (1.6 Hz bin).
        """
        cfg = self.phy.config
        if not cfg.auto_calibrate:
            return

        # 1. Drain any result the worker has produced since last tick.
        #    Apply on the step thread so phy state is only mutated here.
        if self._recal_pending_result is not None:
            with self._recal_worker_lock:
                pending = self._recal_pending_result
                self._recal_pending_result = None
            if pending is not None:
                pair, peak, rms, win_seconds = pending
                self._recal_apply(pair, peak, rms, win_seconds)
            return  # exactly one apply or one trigger per tick

        # 2. Gate-checks (cheap).
        if self._calibrated and time.monotonic() < self._next_recal_t:
            return
        if self._calibration_cooldown_cycles > 0:
            self._calibration_cooldown_cycles -= 1
            return
        # If a worker is still grinding away from the previous tick,
        # don't pile another one on. The result will land on a future
        # tick and we'll apply it then.
        if self._recal_worker_busy:
            return
        sr = self.phy.sample_rate
        # Need at least a 0.6 s window to FFT for tones (FFT bin = 1.6 Hz).
        # 0.3 s windows (3.3 Hz bin) were tried and returned ±10 Hz off-
        # spec from half-cycle CS bursts, putting V2's matched filter
        # ~20 Hz outside the actual signal's passband and breaking CS
        # detection. 0.6 s also rules out windows that contain only own-
        # TX echo.
        min_win = max(int(sr * 0.6), 256)
        if self._rx_buf.size < min_win:
            return
        # Trigger on peak amplitude in recent ~0.5 s. Slave's CS is only
        # 0.12 s; silence dominates RMS but peak survives the dilution.
        recent_n = min(int(sr * 0.5), self._rx_buf.size)
        recent = self._rx_buf[-recent_n:]
        peak = float(np.max(np.abs(recent)))
        peak_threshold = max(2.0 * cfg.squelch_rms, 0.05)
        if peak < peak_threshold:
            return
        # 3. Snapshot the window — important: independent copy so the
        # worker can read it without coordinating with the demod's
        # writes to self._rx_buf.
        target_win = min(sr, self._rx_buf.size)
        win = np.array(self._rx_buf[-target_win:], copy=True)

        # 4. Dispatch.
        if cfg.recal_in_worker:
            with self._recal_worker_lock:
                self._recal_worker_busy = True
            try:
                threading.Thread(
                    target=self._recal_worker_fn,
                    args=(win, sr, cfg),
                    name="WinTOR-recal",
                    daemon=True,
                ).start()
            except RuntimeError:
                # Couldn't spawn (interpreter shutting down). Clear the
                # busy flag so the next tick can try again.
                with self._recal_worker_lock:
                    self._recal_worker_busy = False
                self._log("AUTO-CAL: worker spawn failed, will retry")
            return

        # 5. Inline fallback. Mirrors the legacy code path verbatim.
        pair = _detect_fsk_tones(
            win,
            sample_rate=sr,
            band_low_hz=cfg.auto_calibrate_band_low_hz,
            band_high_hz=cfg.auto_calibrate_band_high_hz,
            expected_spacing_hz=WINTOR_MARK_HZ - WINTOR_SPACE_HZ,
            spacing_tol_hz=cfg.auto_calibrate_spacing_tol_hz,
        )
        rms = float(np.sqrt(np.mean(np.square(win))))
        self._recal_apply(pair, peak, rms, float(win.size) / float(sr))

    def _recal_worker_fn(self, win: np.ndarray, sr: int, cfg) -> None:
        """Background-thread side of AUTO-CAL.

        Runs the heavy FFT + tone detection on a snapshot of the RX
        buffer, then drops the result in ``_recal_pending_result`` for
        the step thread to consume on its next tick. No phy state is
        mutated here — that all happens in :meth:`_recal_apply` on the
        step thread. Exceptions are swallowed (with a log) rather than
        propagated, because no caller is waiting.
        """
        try:
            pair = _detect_fsk_tones(
                win,
                sample_rate=sr,
                band_low_hz=cfg.auto_calibrate_band_low_hz,
                band_high_hz=cfg.auto_calibrate_band_high_hz,
                expected_spacing_hz=WINTOR_MARK_HZ - WINTOR_SPACE_HZ,
                spacing_tol_hz=cfg.auto_calibrate_spacing_tol_hz,
            )
            rms = float(np.sqrt(np.mean(np.square(win))))
            peak = float(np.max(np.abs(win)))
            win_seconds = float(win.size) / float(sr)
            with self._recal_worker_lock:
                self._recal_pending_result = (pair, peak, rms, win_seconds)
        except Exception as e:
            self._log(f"AUTO-CAL worker raised {type(e).__name__}: {e}")
            # Signal "no detection" so the step thread enters cooldown
            # instead of waiting forever.
            with self._recal_worker_lock:
                self._recal_pending_result = (None, 0.0, 0.0, 0.0)
        finally:
            with self._recal_worker_lock:
                self._recal_worker_busy = False

    def _recal_apply(
        self,
        pair: Optional[Tuple[float, float]],
        peak: float,
        rms: float,
        win_seconds: float,
    ) -> None:
        """Apply a tone-detection result. ALWAYS runs on the step thread.

        Mirrors the legacy synchronous apply: sanity-checks a re-cal
        against the previous tones, calls ``phy.recalibrate_tones`` if
        accepted, advances ``_next_recal_t``, persists the first cal,
        and logs.
        """
        cfg = self.phy.config
        if pair is None:
            # Don't burn CPU FFTing every cycle: back off briefly.
            self._calibration_cooldown_cycles = 2
            return
        mark_hz, space_hz = pair
        old_mark, old_space = cfg.mark_hz, cfg.space_hz
        is_recal = self._calibrated
        # Sanity check: a re-cal must stay within ±40 Hz of the previous
        # calibration. Real soundcard drift is at most 10-15 Hz; jumps
        # beyond ±40 Hz invariably point to AUTO-CAL locking onto a
        # harmonic of a near-clipping signal or an interference tone.
        if is_recal and (abs(mark_hz - old_mark) > 40.0 or abs(space_hz - old_space) > 40.0):
            self._log(
                f"AUTO-CAL: reject re-cal mark={mark_hz:.1f}Hz "
                f"({mark_hz - old_mark:+.1f}) space={space_hz:.1f}Hz "
                f"({space_hz - old_space:+.1f}) — too far from previous "
                f"cal ({old_mark:.1f}/{old_space:.1f}), probably "
                f"harmonic/interference, keeping old tones"
            )
            self._calibration_cooldown_cycles = 2
            return
        self.phy.recalibrate_tones(mark_hz, space_hz)
        self._calibrated = True
        self._next_recal_t = time.monotonic() + self._recal_interval_s
        delta_mark = mark_hz - old_mark
        delta_space = space_hz - old_space
        log_tag = "AUTO-CAL (re-cal)" if is_recal else "AUTO-CAL"
        if not is_recal or abs(delta_mark) > 0.5 or abs(delta_space) > 0.5:
            self._log(
                f"{log_tag} mark={mark_hz:.1f}Hz ({delta_mark:+.1f}) "
                f"space={space_hz:.1f}Hz ({delta_space:+.1f}) "
                f"peak={peak:.3f} rms={rms:.3f} win={win_seconds:.2f}s"
            )
        if not is_recal:
            self._save_calibration_cache()

    def step(self) -> StepInfo:
        """Run one logical cycle. Returns a :class:`StepInfo` with diagnostics."""
        self.cycles += 1
        info = StepInfo(
            cycle=self.cycles,
            role_before=self.role,
            state_before=self.session.state if self.session else "idle",
        )

        # Phase-A step timing instrumentation. Enabled by setting the env
        # variable WINTOR_STEP_TIMING=1 BEFORE launching RadioTerminal.
        # When on, we measure the duration of each sub-section of step()
        # and emit a single log line per step IF total step duration
        # exceeds STEP_SLOW_MS. Cheap when not slow (~3 time.monotonic
        # calls). The point: confirm whether the systematic ~30s slave
        # miss-pattern correlates with periodic slow steps (likely
        # AUTO-CAL re-cal apply / carrier rebuild), so we know whether
        # Phase-B (worker pre-warming) is worth implementing.
        _timing_enabled = getattr(self, "_step_timing_enabled", None)
        if _timing_enabled is None:
            _timing_enabled = os.environ.get("WINTOR_STEP_TIMING", "0") == "1"
            self._step_timing_enabled = _timing_enabled
        if _timing_enabled:
            _t_step_start = time.monotonic()
            _t_recal_start = _t_step_start
            self._maybe_recalibrate_tones()
            _t_recal_end = time.monotonic()
        else:
            self._maybe_recalibrate_tones()
            _t_step_start = 0.0
            _t_recal_start = 0.0
            _t_recal_end = 0.0

        # --- IDLE phase: just listen for incoming call-sync ---
        if self.phase == self.IDLE:
            if _timing_enabled:
                _t_absorb_start = time.monotonic()
            self._absorb_callsync_search(info)
            if _timing_enabled:
                self._maybe_log_slow_step(
                    _t_step_start, _t_recal_start, _t_recal_end,
                    _t_absorb_start, time.monotonic(), None, None,
                )
            info.role_after = self.role
            info.state_after = self.session.state if self.session else "idle"
            return info

        # --- CALLING phase: send call-sync, listen for CS1 ---
        if self.phase == self.CALLING:
            if _timing_enabled:
                _t_absorb_start = time.monotonic()
            self._absorb_rx(info)
            if _timing_enabled:
                _t_absorb_end = time.monotonic()
                _t_tx_start = _t_absorb_end
            if self.phase == self.LINKED:
                pass
            self._make_tx(info)
            if _timing_enabled:
                self._maybe_log_slow_step(
                    _t_step_start, _t_recal_start, _t_recal_end,
                    _t_absorb_start, _t_absorb_end, _t_tx_start, time.monotonic(),
                )
            info.role_after = self.role
            info.state_after = self.session.state if self.session else "idle"
            return info

        # --- LINKED / DISCONNECTING: full ARQ ---
        if self.session is None:
            self._go_idle()
            info.role_after = "idle"
            info.state_after = "idle"
            return info

        in_qrt_responder = (
            self._qrt_received_at_cycle is not None
            and (self.cycles - self._qrt_received_at_cycle) < self._qrt_responder_cycles
        )
        if self._qrt_received_at_cycle is not None and not in_qrt_responder:
            self._go_idle()
            info.disconnected = True
            info.role_after = "idle"
            info.state_after = "idle"
            return info

        if self.session.disconnected and not in_qrt_responder:
            self._go_idle()
            info.disconnected = True
            info.role_after = "idle"
            info.state_after = "idle"
            return info

        if _timing_enabled:
            _t_absorb_start = time.monotonic()
        self._absorb_rx(info)
        if _timing_enabled:
            _t_absorb_end = time.monotonic()

        if self.session is not None and self.session.disconnected and not in_qrt_responder:
            self._go_idle()
            info.disconnected = True
            info.role_after = "idle"
            info.state_after = "idle"
            return info

        if _timing_enabled:
            _t_tx_start = time.monotonic()
        self._make_tx(info)
        if _timing_enabled:
            _t_tx_end = time.monotonic()
            self._maybe_log_slow_step(
                _t_step_start, _t_recal_start, _t_recal_end,
                _t_absorb_start, _t_absorb_end, _t_tx_start, _t_tx_end,
            )

        info.role_after = self.role
        info.state_after = self.session.state if self.session else "idle"
        return info

    # Threshold above which step() durations are reported. 100 ms covers
    # one full 50 ms tick plus a fat safety margin, so normal steps don't
    # log even under modest contention; only true outliers (likely the
    # ~30 s AUTO-CAL apply + carrier rebuild combo) get printed.
    STEP_SLOW_MS: float = 100.0

    def _maybe_log_slow_step(
        self,
        t_step_start: float,
        t_recal_start: float, t_recal_end: float,
        t_absorb_start: float, t_absorb_end: float,
        t_tx_start: Optional[float], t_tx_end: Optional[float],
    ) -> None:
        """Log a per-section breakdown when total step duration is slow."""
        t_end = t_tx_end if t_tx_end is not None else t_absorb_end
        total_ms = (t_end - t_step_start) * 1000.0
        if total_ms < self.STEP_SLOW_MS:
            return
        recal_ms = (t_recal_end - t_recal_start) * 1000.0
        absorb_ms = (t_absorb_end - t_absorb_start) * 1000.0
        if t_tx_start is not None and t_tx_end is not None:
            tx_ms = (t_tx_end - t_tx_start) * 1000.0
        else:
            tx_ms = 0.0
        self._log(
            f"SLOW STEP total={total_ms:.1f}ms "
            f"recal={recal_ms:.1f}ms absorb={absorb_ms:.1f}ms "
            f"tx={tx_ms:.1f}ms phase={self.phase} role={self.role}"
        )

    def drain_tx(self) -> np.ndarray:
        """Collect and return all audio queued for transmission."""
        if self._tx_audio_chunks:
            out = np.concatenate(self._tx_audio_chunks) if len(self._tx_audio_chunks) > 1 else self._tx_audio_chunks[0]
            self._tx_audio_chunks = []
            return out
        return np.zeros(0, dtype=np.float32)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _log(self, msg: str) -> None:
        # When debug is enabled, log to BOTH the in-memory ring (for the
        # test framework / inspectors) AND stdout so the operator sees
        # every internal event in the terminal window. Format mirrors
        # the rest of the modems in RadioTerminal: ``[WINTOR:RUNNER] ...``
        if self.debug:
            line = f"[c{self.cycles}] {msg}"
            self.events_log.append(line)
            print(f"[WINTOR:RUNNER] {line}", flush=True)

    def _enqueue_tx(self, audio: np.ndarray) -> None:
        if audio is None or audio.size == 0:
            return
        self._tx_audio_chunks.append(audio)

    # ------------------------------------------------------------------
    # Cycle-phase search windows
    # ------------------------------------------------------------------

    def _frame_search_window(self) -> Tuple[int, Optional[int]]:
        """Return (start_offset, max_offset) for slave-side frame search.

        With cycle anchor enabled: tight window (±anchor_search_window_s)
        around the expected master frame start. Without anchor: full buffer.
        """
        if not self._use_cycle_anchor or self._next_frame_anchor_sample is None:
            return 0, None
        slack = int(round(self._anchor_search_window_s * self.phy.sample_rate))
        buffer_start = self._buffer_start_sample()
        anchor_off = self._next_frame_anchor_sample - buffer_start
        return max(0, anchor_off - slack), max(0, anchor_off + slack)

    def _cs_search_window(self) -> Tuple[int, Optional[int]]:
        """Return (start_offset, max_offset) for master-side CS search."""
        if not self._use_cycle_anchor or self._next_cs_anchor_sample is None:
            return 0, None
        slack = int(round(self._anchor_search_window_s * self.phy.sample_rate))
        buffer_start = self._buffer_start_sample()
        anchor_off = self._next_cs_anchor_sample - buffer_start
        return max(0, anchor_off - slack), max(0, anchor_off + slack)

    # ------------------------------------------------------------------
    # RX absorption
    # ------------------------------------------------------------------

    def _absorb_rx(self, info: StepInfo) -> None:
        if self._rx_buf.size == 0 or self.session is None:
            return

        # CALLING master: look for CS reply from slave.
        if self.phase == self.CALLING:
            self._absorb_tx_role(info)
            return

        # LINKED: Decide what we expect based on session role.
        if self.session.role == "rx":
            self._absorb_rx_role(info)
        else:
            self._absorb_tx_role(info)

    def _absorb_callsync_search(self, info: StepInfo) -> None:
        """IDLE phase: search for an incoming call-sync containing our callsign.

        R38: bound the search WINDOW (not the buffer) to the most
        recent ~5 s of audio.  find_frame is O(N) over the buffer
        (one decode_frame_at per sps/4 offset step), and an
        unrestricted scan over an 8 s buffer easily exceeds our 50 ms
        step tick, starving the step loop and making DIAG /
        peer-carrier / AUTO-CAL updates stall.  5 s covers more than
        a full CALLSYNC retransmit period at any plausible
        T_retransmit, so any CALLSYNC we care about will be inside.

        We do NOT trim the buffer here — the existing 6-cycle cap in
        feed() handles long-term growth, and AUTO-CAL needs a stable
        recent window of audio to FFT-detect tones from.
        """
        if self._rx_buf.size == 0:
            return
        sr = self.phy.sample_rate
        lookback_s = 5.0
        max_lookback = int(sr * lookback_s)
        start_off = max(0, self._rx_buf.size - max_lookback)
        for baud in (100, 200):
            hit = self.phy.find_frame(
                self._rx_buf, baud,
                payload_must_contain=self.my_call_padded,
                start_offset=start_off,
            )
            if hit is None:
                continue
            tones = self.phy.tones_for(baud)
            n_bytes = 12 if baud == 100 else 24
            guard = int(round(self.phy.config.decode_guard_s * self.phy.sample_rate))
            consumed = hit.offset + n_bytes * 8 * tones.sps + guard
            self._consume_rx_buf(consumed)
            dec = hit.result.decoded
            self._log(f"call-sync OK baud={baud} cnt={dec.counter}")
            # Become slave: create session, align state.
            self._become_slave(hit.result.decoded.payload_bytes[:8], dec)
            info.call_synced = True
            # Pick the right CS-ACK code for master's initial state. In
            # normal WinTOR flow master starts in tx_200_100 → CS1 advances.
            # With start_200baud master starts in tx_200_cs1 → needs CS2
            # to advance (alternating-bit table in session.on_rx_cs).
            cs_code = 2 if self._start_200baud else 1
            cs_audio = self.phy.render_cs(cs_code, invert=self._tx_invert)
            self._enqueue_tx(cs_audio)
            info.tx_kind = "cs"
            info.tx_cs = cs_code
            info.tx_invert = self._tx_invert
            self._tx_invert = not self._tx_invert
            return

    # ------------------------------------------------------------------
    # HARQ chase combining
    # ------------------------------------------------------------------

    def _harq_try_combine(
        self,
        state_key: str,
        baud: int,
        new_soft: "np.ndarray",
    ) -> Optional[FrameDecodeResult]:
        """Try to rescue a CRC-failed frame by combining with a buffered prior attempt.

        Returns a CRC-OK :class:`FrameDecodeResult` if combining succeeds,
        otherwise updates (or initialises) the buffer entry and returns
        None. The caller treats None as "no ACK, master will retransmit".

        Polarity: ``new_soft`` is already post-inversion (positive = bit 1)
        per :meth:`WinTORPhyV2.find_frame_with_soft`, and so is the
        buffered ``entry.soft``. Direct element-wise addition therefore
        adds the signal coherently regardless of physical mark/space
        inversion at either attempt.
        """
        cfg = self.phy.config
        entry = self._harq_buffer.get(state_key)
        # Stale-entry guard: baud change or symbol-count mismatch invalidates
        # the buffered metric (different payload structure). Treat as fresh
        # store rather than refuse — the next CRC-failure has its own use
        # for the new soft-bits.
        if entry is None or entry.baud != baud or entry.soft.size != new_soft.size:
            self._harq_buffer[state_key] = HarqEntry(
                state_key=state_key, baud=baud, soft=new_soft.copy(),
                n_combines=0, first_seen_t=time.monotonic(),
            )
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._log(
                f"HARQ store state={state_key} baud={baud} "
                f"n_bits={new_soft.size}"
            )
            return None

        # Coherent sum + sign-decide → bytes → re-decode.
        combined = entry.soft + new_soft
        new_bits = [1 if v > 0 else 0 for v in combined]
        raw = bits_to_bytes_lsb(new_bits)
        try:
            dec = self.codec.decode_frame(raw)
        except Exception as e:
            self._log(f"HARQ combine: codec.decode_frame raised: {e}")
            dec = None

        if dec is not None and dec.crc_ok:
            # Rescued. Clear buffer; caller will deliver text and ACK.
            del self._harq_buffer[state_key]
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._log(
                f"HARQ RESCUED state={state_key} baud={baud} "
                f"after n_combines={entry.n_combines + 1}"
            )
            return FrameDecodeResult(
                decoded=dec, raw=raw, inverted=False, soft_metrics=combined,
            )

        # Combine didn't help. Update buffer with combined metric for next
        # attempt (each combine can only help, never hurt — the existing
        # confidence is preserved and the new attempt's signal adds to it).
        entry.soft = combined
        entry.n_combines += 1
        if entry.n_combines >= cfg.harq_max_combines:
            del self._harq_buffer[state_key]
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._harq_stats["max_combines_hit"] += 1
            self._log(
                f"HARQ give-up state={state_key} (hit max_combines="
                f"{cfg.harq_max_combines})"
            )
        return None

    def _harq_expire_old(self) -> None:
        """Drop buffer entries that haven't seen a retx within max_age_s.

        Protects against false combine when master gives up and moves on
        to a new payload — we'd otherwise sum the old corrupt soft-bits
        with bytes that belong to a different message.
        """
        cfg = self.phy.config
        now = time.monotonic()
        max_age = cfg.harq_entry_max_age_s
        expired = [
            k for k, e in self._harq_buffer.items()
            if now - e.first_seen_t > max_age
        ]
        for k in expired:
            del self._harq_buffer[k]
            self._harq_stats["expired"] += 1
        if expired:
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._log(f"HARQ expired {len(expired)} entries")

    def harq_stats(self) -> dict:
        """Snapshot of HARQ counters, safe to read from any thread.

        Returned dict is a fresh copy — caller may mutate without side
        effects on the runner.
        """
        return dict(self._harq_stats)

    def _absorb_rx_role(self, info: StepInfo) -> None:
        # Try the baud the session expects first, then the other.
        if self.session.state in ("rx_200_cs1", "rx_200_cs2"):
            order = (200, 100)
        elif self.session.state in ("rx_100_cs1", "rx_100_cs2", "rx_100_200_cs1", "rx_100_200_cs2"):
            order = (100, 200)
        else:
            order = (100, 200)
        # Cycle-phase locked search window when we have an anchor.
        start_off, max_off = self._frame_search_window()
        cfg = self.phy.config
        # HARQ chase combining (R39+). Activates when the GUI checkbox
        # (Setup → "WinTOR HARQ") is on AND the V2 PHY is in use. The
        # Stage-2 path that captures CRC-failed frames is gated on a
        # recent-audio-RMS check (see find_frame_with_soft) so it only
        # fires when a real attempt is likely present — without this,
        # noise peaks during quiet periods caused the runner to consume
        # buffer audio that should have decoded later, breaking the link.
        # Emergency kill-switch: ``WINTOR_HARQ_DISABLE=1`` in the env
        # forces HARQ off even if the GUI checkbox is on.
        import os as _os
        harq_active = (
            getattr(cfg, "harq_enabled", False)
            and hasattr(self.phy, "find_frame_with_soft")
            and _os.environ.get("WINTOR_HARQ_DISABLE", "0") != "1"
        )
        if harq_active:
            self._harq_expire_old()
        hit = None
        for baud in order:
            if harq_active:
                hit = self.phy.find_frame_with_soft(
                    self._rx_buf, baud,
                    start_offset=start_off, max_offset=max_off,
                )
            else:
                hit = self.phy.find_frame(
                    self._rx_buf, baud,
                    start_offset=start_off, max_offset=max_off,
                )
            if hit is not None:
                break
        if hit is None:
            # No frame at all (CRC-OK or otherwise). Was there a frame
            # ATTEMPT we should NAK? If the recent buffer contains above-
            # squelch audio that didn't decode, treat it as a failed
            # transmission and send 3× CS3 so master retransmits.
            if harq_active:
                self._harq_stats["hard_miss"] += 1
            self._maybe_send_nak(info)
            return
        # Count every hit (CRC-OK or not) for diagnostics. CRC outcomes
        # are split into "first-attempt clean" vs "rescued by combine"
        # further down once we know.
        if harq_active:
            self._harq_stats["frames_seen"] += 1
        # If CRC failed AND HARQ is on AND this isn't a QRT (QRTs must
        # decode cleanly to be honoured), try chase combining. On rescue
        # we replace ``hit.result`` with the recovered one and fall
        # through to the normal absorb logic.
        if (
            harq_active
            and not hit.result.decoded.crc_ok
            and hit.result.soft_metrics is not None
            and not hit.result.decoded.qrt
        ):
            rescued = self._harq_try_combine(
                self.session.state, hit.baud, hit.result.soft_metrics,
            )
            if rescued is not None:
                self._harq_stats["rescued"] += 1
                hit = FrameSearchHit(
                    offset=hit.offset, baud=hit.baud, result=rescued,
                )
            else:
                # Stored / updated entry. We must consume FAR ENOUGH past
                # the detected sync to prevent re-locking on it next tick,
                # but NOT past the entire burst — early-buffer "best-effort"
                # peaks from Stage 2 are sometimes noise/echo locks whose
                # payload bytes don't decode. If we consume past the full
                # burst we'd also eat REAL frame audio that's about to
                # become decodable a few sample-positions later. Observed
                # over real radio: with full-burst consume on Stage 2 hits,
                # every subsequent master TX gets eaten and the link
                # delivers 0 frames; with sync-only consume, decode rate
                # returns to baseline + actual rescue activity on real
                # CRC failures.
                #
                # ``hit.offset`` = payload_start = sync_start + sync_hdr_samples.
                # So consuming hit.offset alone advances past the sync header,
                # preserving the payload audio plus any frames after it for
                # the next find pass to look at.
                consumed = max(1, hit.offset)
                self._consume_rx_buf(consumed)
                self._maybe_send_nak(info)
                return
        # CRC OK on first attempt — clear any stale HARQ entry for this
        # state so the next CRC-failure starts fresh. (A stale entry
        # would otherwise sit until expiry and might confuse stats.)
        if harq_active and hit.result.decoded.crc_ok:
            if self.session.state in self._harq_buffer:
                # Only counts as "rescued" if we actually combined to get
                # here; this branch is "got it clean", so the entry is
                # just stale-cleanup.
                del self._harq_buffer[self.session.state]
                self._harq_stats["buffered"] = len(self._harq_buffer)
            self._harq_stats["crc_ok_first"] += 1
        dec = hit.result.decoded
        # Phantom-QRT guard: discard BEFORE updating anchor or consuming
        # buffer. A legitimate QRT advances the counter past the last
        # absorbed data frame (WinTORArqSession._ack_transmit increments
        # pkt_counter before next_tx_frame). A "QRT" decoded at the same
        # counter as the last data frame cannot be the master's real QRT
        # — it's a CRC-16 false-positive from noise integrated through
        # the demod (cycle-27 / §10.2 mechanism, surfaces especially with
        # the wider-passband noncoherent demod). We skip just past the
        # phantom's first symbol so find_frame does not re-lock on the
        # same offset next step — and do NOT touch _next_frame_anchor_sample
        # because the phantom's offset is meaningless and would corrupt
        # the legitimate cycle-phase lock.
        if (dec.qrt and dec.crc_ok
                and self.last_rx_counter is not None
                and dec.counter == self.last_rx_counter):
            self._log(
                f"drop phantom QRT cnt={dec.counter} "
                f"(matches last_rx_counter, likely CRC false-positive)"
            )
            tones = self.phy.tones_for(hit.baud)
            self._consume_rx_buf(hit.offset + tones.sps)
            return
        # Re-anchor based on this confirmed decode: master's next frame
        # starts one cycle after this one. Replaces any previous anchor
        # to track soundcard clock drift.
        frame_abs_sample = self._buffer_start_sample() + hit.offset
        self._next_frame_anchor_sample = (
            frame_abs_sample + self.phy.samples_per_cycle
        )
        tones = self.phy.tones_for(hit.baud)
        n_bytes = 12 if hit.baud == 100 else 24
        guard = int(round(self.phy.config.decode_guard_s * self.phy.sample_rate))
        consumed = hit.offset + n_bytes * 8 * tones.sps + guard
        self._consume_rx_buf(consumed)
        # QRT frame: enter the post-disconnect responder window. We mirror
        # the spec's own CS reply selection (CS1 if state hints rx_*_cs2,
        # else CS2) and do NOT pass through session.on_rx_frame so the
        # session's disconnected flag is set by the runner's deferred
        # logic instead. This lets us keep responding to repeated QRT
        # frames while the master is retransmitting.
        if dec.qrt and dec.crc_ok:
            if self._qrt_received_at_cycle is None:
                self._qrt_received_at_cycle = self.cycles
                self._log(f"QRT received cnt={dec.counter}, entering responder window")
            cs_reply = (
                1 if self.session.state in ("rx_200_100", "rx_100_cs2", "rx_200_cs2", "rx_100_200_cs2")
                else 2
            )
            cs_audio = self.phy.render_cs(cs_reply, invert=self._tx_invert)
            self._enqueue_tx(cs_audio)
            self._tx_invert = not self._tx_invert
            info.tx_kind = "cs"
            info.tx_cs = cs_reply
            info.rx_frame = dec
            return
        # Stale call-sync echoes: master keeps no state about how many
        # call-sync packets it sent before slave acked, so several copies
        # may still be sitting in our RX buffer after we already linked.
        # Drop them entirely — do NOT pass to session.on_rx_frame, do NOT
        # send a CS reply. Identification: payload is exactly our own
        # padded callsign and qrt is False.
        if (
            self.phase == self.LINKED
            and not dec.qrt
            and dec.payload_bytes == self.my_call_padded
        ):
            self._log(f"drop callsync echo cnt={dec.counter}")
            return
        # A REPEAT of the breakin frame that already swapped us to RX must not
        # go to the session again. WinTORARQSession.on_rx_frame treats the
        # breakin bit as "you take over as sender": it flips us back to TX and
        # returns no CS reply. The slave keeps the bit set on every retransmit
        # until it receives an ACK, so honouring it a second time makes us
        # oscillate RX->TX, transmit on top of the slave, and never send the
        # ACK it is waiting for. Measured live: 26 such frames, link dead.
        # Just acknowledge it again; that is what the slave needs to advance.
        if (dec.breakin and dec.crc_ok and not dec.qrt
                and self.last_rx_counter is not None
                and dec.counter == self.last_rx_counter):
            cs_again = self.session.next_tx_control()
            if cs_again is not None:
                cs_audio = self.phy.render_cs(cs_again, invert=self._tx_invert)
                self._enqueue_tx(cs_audio)
                self._tx_invert = not self._tx_invert
                info.tx_kind = "cs"
                info.tx_cs = cs_again
            self._log(
                f"repeat breakin frame cnt={dec.counter} -> re-ACK CS{cs_again}, "
                f"session not re-entered (would flip us back to TX)"
            )
            info.rx_frame = dec
            return

        info.rx_frame = dec
        # Drive ARQ session
        role_before = self.session.role
        _, cs_reply, _ = self.session.on_rx_frame(hit.result.raw)
        # Detect ISS role swap: if our session just flipped from RX to TX
        # (triggered inside on_rx_frame when want_iss=True), arm the
        # breakin-on-first-tx-frame flag so master knows to swap to IRS.
        # See wintor.py on_rx_frame at the want_iss/breakin branch.
        if role_before == "rx" and self.session.role == "tx":
            self._pending_breakin_on_first_tx = True
            self._log("role swap rx -> tx (want_iss honoured); "
                      "next outgoing frame will set breakin=True")
        if dec.crc_ok and not dec.qrt:
            if self.last_rx_counter is None or dec.counter != self.last_rx_counter:
                self.last_rx_counter = dec.counter
                if dec.payload_bytes:
                    # Filter out stale call-sync echoes: if the payload is
                    # exactly our own callsign we already absorbed it during
                    # call-sync acquisition; treat as duplicate so the user
                    # does not see "RX: <my-call>" lines from buffered audio.
                    if dec.payload_bytes == self.my_call_padded:
                        self._log(f"skip stale call-sync echo cnt={dec.counter}")
                    else:
                        self.rx_text.extend(dec.payload_bytes)
                        info.rx_new_text = dec.payload_bytes
                        self._log(f"absorb FRAME baud={dec.baud} cnt={dec.counter} text={dec.payload_bytes!r}")
                        # First real data frame absorbed. Now it's safe
                        # to NAK on subsequent undecodable bursts — we
                        # know peer is sending real data, not just
                        # CALLSYNC echoes.
                        if not self._nak_enabled:
                            self._nak_enabled = True
                            self._log("NAK enabled (first data frame seen)")
        # Re-arm NAK throttle after every successful absorb so we
        # don't NAK the very next step (with _last_nak_t == 0 the
        # first NAK after enable would fire immediately, overwriting
        # the just-rendered ACK in the audio runner's pending buffer
        # and violating the user's "wait for full master packet
        # before responding" rule).
        self._last_nak_t = time.monotonic()
        if cs_reply is None:
            cs_reply = self.session.next_tx_control()
        if cs_reply is not None:
            cs_audio = self.phy.render_cs(cs_reply, invert=self._tx_invert)
            self._enqueue_tx(cs_audio)
            info.tx_kind = "cs"
            info.tx_cs = cs_reply
            info.tx_invert = self._tx_invert
            self._tx_invert = not self._tx_invert
        # Phase should already be LINKED here (from call-sync handshake).

    def _maybe_absorb_breakin_frame(self, info: StepInfo) -> None:
        """Detect a breakin frame from the IRS (slave) and swap master to RX.

        When the slave's session sets want_iss=True and on_rx_frame swaps it
        to TX, our runner sets the slave's _pending_breakin_on_first_tx
        flag. Slave then emits its first data frame with breakin=True.
        This method runs on the master side: it scans for a breakin frame
        in the recent RX buffer and, if found, force-swaps our session
        from TX→RX so the next tick processes slave's data via the normal
        _absorb_rx_role path.
        """
        if self._rx_buf.size == 0 or self.session is None:
            return
        # Search both V1 and V2 frame variants — slave's role-swap frame
        # is at whichever baud its session is currently in.
        for baud in (200, 100):
            try:
                fh = self.phy.find_frame(self._rx_buf, baud=baud)
            except Exception as e:
                self._log(f"_maybe_absorb_breakin_frame: find_frame baud={baud} raised: {e}")
                continue
            if fh is None:
                continue
            dec = fh.result.decoded
            self._log(
                f"_maybe_absorb_breakin_frame: candidate baud={baud} "
                f"crc_ok={dec.crc_ok} breakin={dec.breakin} qrt={dec.qrt} "
                f"cnt={dec.counter} payload={dec.payload_bytes!r}"
            )
            if not dec.crc_ok or not dec.breakin:
                continue
            # Duplicate guard: slave keeps emitting breakin frames until it
            # receives our CS-ACK. Without this guard we would deliver the
            # payload to rx_text once per retransmit. Compare counter to the
            # last one we already absorbed via this path.
            if (self.last_rx_counter is not None
                    and dec.counter == self.last_rx_counter):
                self._log(
                    f"breakin frame cnt={dec.counter} is duplicate "
                    f"(last={self.last_rx_counter}) -> re-send CS-ACK only, "
                    f"skip payload"
                )
                # Still queue a CS-ACK so slave eventually sees it and stops
                # retransmitting. Skip the payload absorb and state advance.
                try:
                    cs_reply = 2 if "_cs2" in self.session.state else 1
                    cs_audio = self.phy.render_cs(cs_reply, invert=self._tx_invert)
                    self._enqueue_tx(cs_audio)
                    self._tx_invert = not self._tx_invert
                    info.tx_kind = "cs"
                    info.tx_cs = cs_reply
                except Exception:
                    pass
                # Consume so we don't keep finding the same audio.
                try:
                    tones = self.phy.tones_for(baud)
                    n_bytes = 12 if baud == 100 else 24
                    guard = int(round(self.phy.config.decode_guard_s * self.phy.sample_rate))
                    self._consume_rx_buf(fh.offset + n_bytes * 8 * tones.sps + guard)
                except Exception:
                    pass
                return
            # Real breakin frame from slave. Swap us to RX.
            # State pairing in this codec is INVERTED: a sender at
            # tx_200_cs1 expects CS2 as the ACK (see on_rx_cs at the
            # tx_200_cs1 branch). The CS sent by a receiver at rx_200_cs2
            # is CS2 (see next_tx_control). So to ACK slave's tx_200_cs1
            # frame, master must be in rx_200_cs2 and emit CS2.
            self._log(
                f"detected breakin frame from peer (baud={baud} "
                f"cnt={dec.counter}) -> master swap TX->RX, role=IRS"
            )
            self.session.role = "rx"
            self.session.state = "rx_200_cs2" if baud == 200 else "rx_100_cs2"
            self.session.want_iss = False
            self.session.want_irs = False
            # Absorb the frame: extract payload into rx_text, update counter.
            if dec.payload_bytes and dec.payload_bytes != self.my_call_padded:
                self.rx_text.extend(dec.payload_bytes)
                info.rx_new_text = dec.payload_bytes
                self._log(
                    f"absorb FRAME baud={baud} cnt={dec.counter} "
                    f"text={dec.payload_bytes!r} (post-role-swap)"
                )
            info.rx_frame = dec
            self.last_rx_counter = dec.counter
            self._nak_enabled = True
            # Advance session pkt_counter so our CS-ACK on the next tick
            # matches what slave expects.
            self.session.last_rx_counter = dec.counter
            # Consume the burst from the buffer so we don't re-detect it.
            try:
                tones = self.phy.tones_for(baud)
                n_bytes = 12 if baud == 100 else 24
                guard = int(round(self.phy.config.decode_guard_s * self.phy.sample_rate))
                consumed = fh.offset + n_bytes * 8 * tones.sps + guard
                self._consume_rx_buf(consumed)
            except Exception:
                pass
            # CRITICAL: also enqueue a CS-ACK NOW so slave knows we got the
            # frame and stops retransmitting. Without this CS, slave's
            # T_retransmit keeps firing the same first frame forever (the
            # _absorb_rx_role path that normally emits ACK won't run again
            # for THIS frame since we already consumed it from the buffer).
            # next_tx_control returns CS1 in rx_*_cs1 state and CS2 in
            # rx_*_cs2 state. Since we set state=rx_*_cs2 above, ACK code = 2.
            cs_reply = 2 if "_cs2" in self.session.state else 1
            try:
                cs_audio = self.phy.render_cs(cs_reply, invert=self._tx_invert)
                self._enqueue_tx(cs_audio)
                self._tx_invert = not self._tx_invert
                info.tx_kind = "cs"
                info.tx_cs = cs_reply
                self._log(f"post-swap CS{cs_reply} enqueued (ACK to slave's breakin frame)")
            except Exception as e:
                self._log(f"failed to enqueue post-swap CS: {e}")
            # Do NOT advance state here. The slave keeps retransmitting the
            # same counter=N frame until it receives our CS-ACK; if we
            # advance state, the duplicate guard above will then compute
            # the wrong CS code (CS1 instead of CS2) and slave's session
            # rejects it. State advancement happens naturally when
            # _absorb_rx_role's session.on_rx_frame processes slave's NEXT
            # (counter=N+1) frame — that path correctly transitions from
            # rx_*_cs2 → rx_*_cs1 on pkt_new.
            return

    def _absorb_tx_role(self, info: StepInfo) -> None:
        # We are TX-role waiting for a CS reply. Slave sends cs_repeat
        # consecutive CS copies; we MUST wait until ALL of them have
        # arrived in our buffer before decoding, per the user's
        # main rule: "the MASTER must receive EVERYTHING (every ack/nack packet) and
        # decode it BEFORE the MASTER sends the next packet."
        start_off, max_off = self._cs_search_window()
        hit = self.phy.find_cs(
            self._rx_buf,
            start_offset=start_off,
            max_offset=max_off,
        )
        if hit is None:
            # Slave→Master role-swap detection: if no CS-burst is found,
            # also check for a data frame carrying breakin=True. This is
            # the IRS (slave) signalling that it wants to become ISS.
            # The CS3-as-NAK interpretation above precludes the standard
            # CS3 role-swap path; we use breakin-flagged frames instead.
            self._maybe_absorb_breakin_frame(info)
            return
        first_offset, first_cs = hit
        # Compute full CS-run footprint (cs_repeat copies + gaps).
        cs_repeat = max(1, int(self.phy.config.cs_repeat))
        cs_repeat_gap_n = int(round(self.phy.config.cs_repeat_gap_s * self.phy.sample_rate))
        cs_step_n = self.phy.samples_per_cs + cs_repeat_gap_n
        cs_run_n = (cs_repeat * self.phy.samples_per_cs
                    + max(0, cs_repeat - 1) * cs_repeat_gap_n)
        guard = int(round(self.phy.config.decode_guard_s * self.phy.sample_rate))
        # Have we received the FULL burst yet? If not, leave the rx_buf
        # untouched and try again next step. Without this guard we would
        # decode copies 2/3 from silence (not-yet-arrived audio), get
        # vote 1/3, and respond to a partially-received CS — violating
        # the "wait for ALL before responding" rule. We only require the
        # exact burst footprint to be in buf (no extra guard) so that
        # in-process loopback (which feeds exact-burst-size audio) also
        # passes the check.
        needed_end = first_offset + cs_run_n
        if len(self._rx_buf) < needed_end:
            return
        # Now anchor for next CS (only once full burst is in hand).
        cs_abs_sample = self._buffer_start_sample() + first_offset
        self._next_cs_anchor_sample = cs_abs_sample + self.phy.samples_per_cycle
        # Decode each of the cs_repeat copies and tally codes. The
        # first one is `first_cs` (found by find_cs's slide). For the
        # subsequent copies, search a small window around the expected
        # position (first_offset + k * cs_step_n) instead of locking
        # at the exact offset — small jitter (radio AGC, sample-clock
        # drift, slide-step granularity) can put copies 2 and 3 off by
        # tens of ms. Without this slide, a clean burst still reads as
        # vote 1/3 because the fixed offsets miss the actual CS audio.
        slide_step = max(1, self.phy.tones_for(100).sps // 4)
        slide_half = self.phy.samples_per_cs // 4  # ±25% of CS duration
        tally: dict = {}  # code -> count
        for k in range(cs_repeat):
            if k == 0:
                cs_k = first_cs
            else:
                center = first_offset + k * cs_step_n
                lo = max(0, center - slide_half)
                hi = min(len(self._rx_buf) - self.phy.samples_per_cs, center + slide_half)
                cs_k = None
                for off_k in range(lo, hi + 1, slide_step):
                    cs_k = self.phy.decode_cs_at(self._rx_buf, offset=off_k)
                    if cs_k is not None:
                        break
                if cs_k is None:
                    continue
            tally[cs_k.code] = tally.get(cs_k.code, 0) + 1
        # Majority winner. Ties broken by accepting the first CS code seen.
        if tally:
            majority_code = max(tally.keys(), key=lambda c: (tally[c], -c))
            majority_count = tally[majority_code]
        else:
            majority_code = first_cs.code
            majority_count = 1
        # Consume the full run regardless of result (guard already
        # computed above as part of the wait-for-full-burst check).
        consumed = first_offset + cs_run_n + guard

        # A DATA frame from the slave can be misread here as a CS burst with
        # a weak, split vote. Every rejection path below then returns, and
        # the breakin check at the top of this method — the only thing that
        # swaps us TX->RX when the slave wants to send — is never reached.
        # The slave retransmits its first frame forever while we sit in TX
        # role doing the same, and the link deadlocks until the watchdogs
        # fire. Measured on a clean channel: 396 consecutive rejections of
        # the same audio, both stations stuck in TX role, nothing delivered.
        #
        # So whenever we are about to reject, look for a breakin frame in
        # the SAME audio first, before consuming it. Only if that finds
        # nothing do we treat the audio as a failed CS and drop it.
        _reject = (
            majority_code not in self._accept_cs_codes
            or (self.phase == self.CALLING and majority_code not in (1, 2))
            or (cs_repeat == 1 and majority_code in (3, 4))
            or majority_count < self._min_cs_votes
        )
        if _reject:
            _role_before = self.session.role
            self._maybe_absorb_breakin_frame(info)
            if self.session.role != _role_before or info.rx_frame is not None:
                # It was the slave breaking in, not a CS. That path has
                # already absorbed the payload, swapped our role and
                # consumed its own audio.
                self._log(
                    f"CS{majority_code} (vote {majority_count}/{cs_repeat}) was "
                    f"actually a breakin frame -> handled as role swap"
                )
                return

        self._consume_rx_buf(consumed)
        if majority_code not in self._accept_cs_codes:
            self._log(
                f"reject CS{majority_code} (vote {majority_count}/{cs_repeat}, "
                f"whitelist={self._accept_cs_codes}, tally={tally})"
            )
            return
        # In CALLING phase only CS1/CS2 are meaningful (slave's ACK to our
        # call-sync). CS3 (NAK) and CS4 (speed-down) carry no information
        # before a link exists — they are almost certainly false positives
        # from own-TX echo or noise. Discard so they do not clear the
        # awaiting-CS gate and trigger a premature CALLSYNC retransmit.
        if self.phase == self.CALLING and majority_code not in (1, 2):
            self._log(
                f"CALLING: ignore non-ACK CS{majority_code} "
                f"(vote {majority_count}/{cs_repeat}, tally={tally})"
            )
            return
        # When cs_repeat is 1 (V2 PHY default — matched-filter sync gives
        # very strong CS1/CS2 detection with one copy), a single CS3/CS4
        # hit carries no real evidence: it can be a bit-flipped version of
        # the expected CS1/CS2 (hamming-distance 3 between CS2 and
        # inverted-CS3, observed over the air in a test breaking
        # at frame 9), or a 1/2048 noise hit. We don't have voting to
        # filter it. The fallback is benign — T_retransmit just retries
        # the same frame a couple of seconds later, which is exactly what
        # NAK-CS3 would have done immediately. So: treat CS3/CS4 as noise
        # when there is no vote to back them up. With cs_repeat>=2 the
        # vote requirement below still catches false positives.
        if cs_repeat == 1 and majority_code in (3, 4):
            self._log(
                f"ignore CS{majority_code} (vote {majority_count}/1, "
                f"cs_repeat=1) — too unreliable as single observation; "
                f"relying on T_retransmit"
            )
            return
        # R38: enforce minimum vote threshold to reject spurious CSes
        # decoded from own-TX echo or noise. A 1/3 vote is unsafe.
        if majority_count < self._min_cs_votes:
            self._log(
                f"reject CS{majority_code} (vote {majority_count}/{cs_repeat} "
                f"< min_votes={self._min_cs_votes}, tally={tally}) "
                f"-> probably noise/echo, not a real CS burst"
            )
            return
        info.rx_cs = majority_code
        info.rx_cs_inverted = first_cs.inverted
        # CS3 (NAK / request-for-repeat): retransmit the current frame
        # without advancing session state. The WinTOR session library
        # treats CS3 as a role-flip request which is wrong for our NAK
        # use case — we want master to stay in TX role and re-send the
        # same payload. Just log and return; the next _make_tx tick will
        # naturally re-render the same frame because _current_payload is
        # still set and state hasn't changed.
        if majority_code == 3:
            self._log(
                f"NAK CS3 (vote {majority_count}/{cs_repeat}, tally={tally}) "
                f"-> retransmit current frame, state unchanged ({self.session.state})"
            )
            return
        # CS4 in 200-baud TX states is the WinTOR spec's "speed-down"
        # signal — but for our WinTOR use case, a CS4 here is virtually
        # always a corrupted CS1/CS2/CS3 from the peer (cs_repeat=3 still
        # gets bit-flipped on noisy paths). Don't follow the protocol's
        # demand to downgrade; treat as no-op so the next CS attempt has
        # a chance to decode correctly. With low vote count this is
        # definitely corruption.
        if majority_code == 4 and self.session.state in ("tx_200_cs1", "tx_200_cs2"):
            self._log(
                f"ignore CS4 in {self.session.state} (vote {majority_count}/{cs_repeat}, "
                f"tally={tally}) -> probably corrupted CS, stay at 200 baud"
            )
            return
        prev_counter = self.session.pkt_counter
        self.session.on_rx_cs(majority_code)
        self._log(
            f"absorb CS{majority_code} (vote {majority_count}/{cs_repeat}, "
            f"tally={tally}) -> state={self.session.state}"
        )
        if self.session.pkt_counter != prev_counter:
            self._consume_payload_after_ack()
            info.acked = True
        # CALLING → LINKED on first valid CS from slave.
        if self.phase == self.CALLING:
            self.phase = self.LINKED
            self._log("CALLING -> LINKED (got CS from slave)")
            # In start_200baud mode the call-sync ACK might decode as the
            # "wrong" CS code on noisy paths (CS2 corrupted → CS1 etc.),
            # so the session.on_rx_cs may not have advanced the counter
            # above the call-sync's. Force counter to be ≥ call-sync+1
            # so master's first data frame is recognized as new by slave
            # (slave's last_rx_counter is the call-sync counter).
            if self._start_200baud and self.session.pkt_counter == 1:
                self.session.pkt_counter = 2
                # Pick a state consistent with new counter (even = cs2).
                self.session.state = "tx_200_cs2"
                self._log(
                    "start_200baud: forced pkt_counter=2, state=tx_200_cs2 "
                    "so first data frame is new vs call-sync"
                )

    # ------------------------------------------------------------------
    # TX scheduling
    # ------------------------------------------------------------------

    def _payload_cap(self) -> int:
        st = self.session.state
        if st in _TX_FRAME_200_STATES:
            return 20
        return 8

    def _next_payload(self) -> Tuple[Optional[bytes], bool]:
        # If a payload is already in flight, re-serve it — BUT if the
        # session has dropped down to a smaller-capacity state (e.g. a
        # speed-down from 200→100 baud during the pending TX), the saved
        # 20 B payload won't fit a 100 B frame. Re-slice the chunk to the
        # current cap so the codec gets a valid-sized payload. Without
        # this guard, encode_frame silently truncates → slave decodes
        # garbage → loop of NAKs.
        if self._current_payload is not None:
            cap = self._payload_cap()
            if not self._current_is_qrt and len(self._current_payload) > cap:
                self._log(
                    f"payload re-slice {len(self._current_payload)}B -> {cap}B "
                    f"(state={self.session.state} downgraded)"
                )
                self._current_payload = self._current_payload[:cap]
            return self._current_payload, self._current_is_qrt
        if self._tx_pos < len(self._tx_text):
            n = self._payload_cap()
            chunk = bytes(self._tx_text[self._tx_pos : self._tx_pos + n])
            self._current_payload = chunk
            self._current_is_qrt = False
            return chunk, False
        if self._qrt_queued:
            self._current_payload = b""
            self._current_is_qrt = True
            return b"", True
        return None, False

    def _consume_payload_after_ack(self) -> None:
        if self._current_payload is None:
            return
        if self._current_is_qrt:
            self._qrt_queued = False
        else:
            self._tx_pos += len(self._current_payload)
        self._current_payload = None
        self._current_is_qrt = False
        # Clear breakin flag — master has acknowledged the role-swap by
        # advancing our state, so subsequent frames don't need it.
        if self._pending_breakin_on_first_tx:
            self._pending_breakin_on_first_tx = False
            self._log("CS-ACK received -> breakin flag cleared (swap completed)")

    def _make_call_sync_payload(self) -> bytes:
        """Build the data field of a master call-sync packet.

        Per spec the call-sync layout is:
            /Header(0x55)/SLAVECALL[8 bytes]/SLAVECALL_partial[200bd]/
        which spans both 100-baud and 200-baud regions. For our pragmatic
        first cut we send the slave's 8-byte callsign as the data of a
        100-baud frame (header byte added by codec.encode_frame). The slave
        searches for its own padded callsign inside ``payload_bytes``.
        """
        return self.peer_call_padded or b""

    def _make_tx(self, info: StepInfo) -> None:
        if self.tx_inhibit:
            return
        if self.session is None or self.session.disconnected:
            return

        # CALLING: send call-sync until slave responds.
        if self.phase == self.CALLING:
            if self.peer_call_padded is None:
                return
            payload = self._make_call_sync_payload()
            counter = self.session.pkt_counter & 0x03
            frame = self.codec.encode_frame(
                payload=payload,
                baud=100,
                counter=counter,
                compression="ascii",
                qrt=False,
                header=WINTOR_HEADER1,
            )
            audio = self.phy.render_frame(frame, baud=100, invert=self._tx_invert)
            self._enqueue_tx(audio)
            info.tx_kind = "callsync"
            info.tx_baud = 100
            info.tx_invert = self._tx_invert
            self._tx_invert = not self._tx_invert
            self._log(f"TX CALLSYNC counter={counter}")
            return

        if self.phase != self.LINKED:
            return

        # LINKED. Behaviour depends on role.
        if self.session.role == "tx":
            payload, qrt = self._next_payload()
            if payload is None:
                # Nothing to send right now; stay silent.
                return
            # Max QRT retries: if the slave's CS-ACK was lost in transit,
            # we'd otherwise loop forever transmitting QRT. Give up after
            # a generous number of attempts so the test/operator gets
            # control back. The slave has already disconnected; this is
            # purely for our local termination.
            if qrt:
                self._qrt_tx_attempts += 1
                if self._qrt_tx_attempts > self._qrt_tx_max_attempts:
                    self.session.disconnected = True
                    info.disconnected = True
                    self._log(
                        f"QRT TX max attempts ({self._qrt_tx_max_attempts}) "
                        "reached, force disconnect (best-effort)"
                    )
                    return
                # Force a stable 100-baud QRT state. The WinTOR speedup
                # transitions (tx_100_200_*, tx_200_100) interact badly with
                # an empty-payload QRT frame — master and slave often end up
                # in different baud expectations, slave NAKs the QRT,
                # master never gets clean disconnect ACK. Snapping the
                # state to tx_100_cs1 forces both ends to settle on 100
                # baud for the QRT handshake. The payload is empty (qrt=True)
                # so this doesn't affect data delivery — only cleanup.
                if self.session.state not in ("tx_100_cs1", "tx_100_cs2"):
                    self._log(
                        f"QRT: forcing session.state {self.session.state} "
                        f"-> tx_100_cs1 for clean disconnect"
                    )
                    self.session.state = "tx_100_cs1"
            tx_baud = 200 if self.session.state in _TX_FRAME_200_STATES else 100
            # Slave→Master role-swap signalling: while the swap is in
            # progress, set breakin=True on every frame we emit so master
            # always sees the flag — find_frame on master locks onto the
            # most recent frame in its RX buffer, not necessarily the first
            # one we sent. The flag is cleared in _consume_payload_after_ack
            # when master sends its first CS-ACK (which only happens once
            # master has detected the breakin and swapped to IRS).
            want_breakin = self._pending_breakin_on_first_tx
            if want_breakin:
                self._log(
                    f"emitting frame with breakin=True (baud={tx_baud}, "
                    f"swap-in-progress)"
                )
            # Compression choice: Huffman only handles 7-bit ASCII — its
            # encoder breaks out silently at the first byte >= 0x80
            # (see wintor.py _encode_huffman), discarding the rest of
            # the payload and filling with IDLE bytes. That means a
            # UTF-8 multi-byte character like "ä" (0xC3 0xA4) anywhere
            # in the payload truncates the rest into IDLE filler — the
            # receiver decodes only the leading ASCII portion. Detect
            # high-bit bytes up-front and use ASCII (raw) compression
            # for those frames so all bytes get through.
            use_huffman = all((b & 0x80) == 0 for b in payload) and not qrt
            comp = "huffman" if use_huffman else "ascii"
            try:
                frame = self.session.next_tx_frame(payload=payload, qrt=qrt,
                                                    compression=comp,
                                                    breakin=want_breakin)
            except Exception:
                frame = self.session.next_tx_frame(payload=payload, qrt=qrt,
                                                    compression="ascii",
                                                    breakin=want_breakin)
            # The high-bit test above is not enough. Huffman is variable
            # length, so an ordinary ASCII payload can overflow the fixed
            # data area too, depending on which characters it holds, and the
            # encoder then silently drops the tail. Measured on the codec
            # directly: b"ABCDEFGHIJKLMNOPQRST" came back as 18 bytes and
            # b"0123456789ABCDEFGHIJ" as 17, in BOTH directions - the runner
            # advances _tx_pos by the length it MEANT to send, so those
            # characters are gone for good.
            #
            # So verify the frame really carries the whole payload, and fall
            # back to raw ASCII for this frame if it does not. Costs one
            # decode per frame, against modulating a frame that loses text.
            if frame is not None and comp == "huffman" and payload:
                try:
                    check = self.codec.decode_frame(frame)
                    carried = (check.data_text or "").encode("ascii", "replace")
                except Exception:
                    carried = b""
                if carried != bytes(payload):
                    self._log(
                        f"huffman frame carries {len(carried)}B of {len(payload)}B "
                        f"-> re-encoding this frame as ascii"
                    )
                    frame = self.session.next_tx_frame(payload=payload, qrt=qrt,
                                                       compression="ascii",
                                                       breakin=want_breakin)
            if frame is None:
                return
            # Update shift-lag polarity per new packet counter only.
            counter = self.session.pkt_counter
            if self._last_tx_counter is None or counter != self._last_tx_counter:
                # New packet -> use current invert and flip for next.
                use_invert = self._tx_invert
                self._tx_invert = not self._tx_invert
                self._last_tx_counter = counter
            else:
                # Retransmit -> keep same polarity (per spec, retransmissions
                # share the same polarity as the original).
                use_invert = not self._tx_invert  # invert was flipped after the original
            audio = self.phy.render_frame(frame, baud=tx_baud, invert=use_invert)
            self._enqueue_tx(audio)
            info.tx_kind = "frame"
            info.tx_baud = tx_baud
            info.tx_payload_len = len(payload)
            info.tx_qrt = qrt
            info.tx_invert = use_invert
            self._log(f"TX FRAME baud={tx_baud} len={len(payload)} qrt={qrt} state={self.session.state}")
        # If role is "rx", any CS reply was already queued in
        # _absorb_rx_role. We deliberately do NOT send a keepalive CS
        # here: rapid keepalive transmissions confuse the master because
        # each CS in the master's TX state is interpreted as an ACK or
        # REQUEST per the spec state machine, and bursts of alternating
        # CS1/CS2 from slave's own state-machine alternation produced
        # phantom ACKs that advanced the master's counter without any
        # data actually being transmitted. The master's stop-and-wait
        # retransmission alone is sufficient for retry; without bit-
        # synchronous timing a few percent of chunks may be lost which
        # ARQ will retransmit but cannot guarantee 100 % delivery on a
        # software-only audio path.


# ---------------------------------------------------------------------------
# Convenience: run a paired loopback ARQ session
# ---------------------------------------------------------------------------


@dataclass
class LoopbackArqResult:
    cycles: int
    master_disconnected: bool
    slave_disconnected: bool
    master_linked: bool
    slave_linked: bool
    rx_text_at_slave: bytes
    rx_text_at_master: bytes


def run_loopback_arq(
    message: str,
    *,
    master_call: str = "LA1AAA",
    slave_call: str = "LA1BBB",
    sample_rate: int = 8000,
    snr_db: Optional[float] = None,
    sample_loss_p: float = 0.0,
    max_cycles: int = 200,
    debug: bool = False,
    seed: int = 0,
    initial_baud: int = 100,
    queue_qrt_after: bool = True,
) -> LoopbackArqResult:
    """Drive a full master+slave WinTOR session over an in-memory channel.

    The driver alternately runs master.step() then slave.step(). Audio
    produced by each side's step is fed to the other's RX buffer. The loop
    terminates when both sides report ``disconnected`` (clean QRT) or when
    ``max_cycles`` is reached.
    """
    chan = LoopbackChannel(
        sample_rate=sample_rate,
        snr_db=snr_db,
        sample_loss_p=sample_loss_p,
        seed=seed,
    )

    config = WinTORPhyConfig(sample_rate=sample_rate)
    codec_m = WinTORCodec(mycall=master_call)
    codec_s = WinTORCodec(mycall=slave_call)
    phy_m = WinTORPhy(codec_m, config)
    phy_s = WinTORPhy(codec_s, config)

    master = WinTORArqRunner(phy_m, codec_m, my_call=master_call, debug=debug)
    slave = WinTORArqRunner(phy_s, codec_s, my_call=slave_call, debug=debug)

    # Master initiates the connection (just like typing "/connect LA1BBB").
    master.connect(slave_call)
    master.queue_text(message)
    if queue_qrt_after:
        master._qrt_queued = True  # QRT fires after all text is sent

    # Track whether each side was ever linked (for result reporting).
    master_was_linked = False
    slave_was_linked = False

    cycles = 0
    while cycles < max_cycles:
        if master.linked:
            master_was_linked = True
        if slave.linked:
            slave_was_linked = True
        # Both returned to IDLE after having been linked = clean QRT done.
        if master_was_linked and slave_was_linked and master.idle and slave.idle:
            break
        # Master takes its turn.
        master.feed(chan.read_a())
        master.step()
        out = master.drain_tx()
        chan.write_a(out)
        # Slave takes its turn.
        slave.feed(chan.read_b())
        slave.step()
        out = slave.drain_tx()
        chan.write_b(out)
        cycles += 1

    return LoopbackArqResult(
        cycles=cycles,
        master_disconnected=master.idle and master_was_linked,
        slave_disconnected=slave.idle and slave_was_linked,
        master_linked=master_was_linked,
        slave_linked=slave_was_linked,
        rx_text_at_slave=bytes(slave.rx_text),
        rx_text_at_master=bytes(master.rx_text),
    )
