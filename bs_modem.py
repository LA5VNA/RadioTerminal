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

"""bs_modem.py - BitSchreiber Manchester-OOK modem with streaming RX and audio TX.

Contains the receiver (HellBReceiver) and audio generation code
plus the BSModem class that provides the same modem-level interface as CSSModem:

  modulate(payload)      -> np.ndarray  (TX audio)
  process_buffer(block)  -> str         (decoded text or "")
  set_center_freq / set_tx_freq / set_rx_freq
  set_sync_callback(cb)
  _reset()

The receiver searches for a 63-bit m-sequence preamble, then reads
Manchester-encoded data bytes.  Each byte is 16 OOK bits, giving
~7x throughput compared to the old 7x7 Hellschreiber cell encoding.

Weak-signal optimisations (v2):
  - RX AGC normalises input level before magnitude detection
  - Narrower bandpass pre-filter (BW = symbol rate)
  - Per-bit soft confidence exported for Viterbi FEC
  - Improved adaptive threshold using median-split calibration
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

import numpy as np

import importlib.util
# v158: scipy.signal on first use, not at module load (2.8 s of start-up;
# radioterminal.py pre-loads it on a background thread - see css_modem.py).
# The availability flag comes from the module finder, which loads nothing.
_SCIPY_AVAILABLE = importlib.util.find_spec("scipy") is not None


def butter(*a, **k):
    from scipy.signal import butter as f
    return f(*a, **k)


def sosfilt(*a, **k):
    from scipy.signal import sosfilt as f
    return f(*a, **k)


def sosfilt_zi(*a, **k):
    from scipy.signal import sosfilt_zi as f
    return f(*a, **k)

try:
    import config as _config_module  # type: ignore
except Exception:
    _config_module = None  # type: ignore

from bs_sync import (
    FRAME_SYNC_BITS,
    MANCH_BITS_PER_BYTE,
    build_frame,
    crc16_xmodem,
    hamming_distance,
    manchester_decode_bytes,
)
from bs_protocol import BsProtocol
from bs_sync import BsSyncSystem, get_bs_sync_system


# ------------------------------------------------------------------
# Audio-engine insertion fault model
# ------------------------------------------------------------------

# ponytail: Windows audio engine period at 48 kHz - the measured insertions
# are one or two ~10.4-10.6 ms runs of exact-zero samples (~500 smp).  Used
# only as a PRIOR (candidate tie-break, minimum evidence size); the actual
# jump size always comes from the measured run, so a machine with a
# different period still resyncs - recalibrate this constant if another
# engine's period dominates a setup.
_ENGINE_PERIOD = 500
# Shortest zero-run that can hold an inserted period (0.55 x period).
_EV_MIN = 275


def _period_prox(c: int) -> int:
    """Distance of c from the nearest positive multiple of the engine period."""
    k = max(1, int(round(c / float(_ENGINE_PERIOD))))
    return abs(c - k * _ENGINE_PERIOD)


# ------------------------------------------------------------------
# AGC (Automatic Gain Control)
# ------------------------------------------------------------------

class _BSAgc:
    """IIR-based AGC that normalises input RMS to a target level.

    Mirrors the AGC used by CSS and FHSS for consistent weak-signal
    behaviour across all RadioTerminal modes.
    """

    def __init__(
        self,
        target_rms: float = 0.15,
        max_gain: float = 60.0,
        attack: float = 0.02,
        release: float = 0.005,
    ):
        self.target_rms = float(target_rms)
        self.max_gain = float(max_gain)
        self._gain = 1.0
        self._attack = float(attack)
        self._release = float(release)

    def process(self, samples: np.ndarray) -> np.ndarray:
        rms = float(np.sqrt(np.mean(samples ** 2)))
        if rms < 1e-8:
            return samples

        desired_gain = self.target_rms / rms
        desired_gain = min(desired_gain, self.max_gain)
        desired_gain = max(desired_gain, 1.0 / self.max_gain)

        alpha = self._attack if desired_gain < self._gain else self._release
        self._gain += alpha * (desired_gain - self._gain)

        return (samples * np.float32(self._gain)).astype(np.float32)

    def reset(self) -> None:
        self._gain = 1.0


# ------------------------------------------------------------------
# Audio generation
# ------------------------------------------------------------------

def make_tone_lut(
    samples_per_pixel: int,
    samplerate: int,
    tone_hz: float,
    amplitude: float,
) -> np.ndarray:
    t = np.arange(samples_per_pixel, dtype=np.float32) / np.float32(samplerate)
    return (amplitude * np.sin(2.0 * np.pi * np.float32(tone_hz) * t)).astype(np.float32)


def bits_to_audio(
    bits: Sequence[int],
    samplerate: int,
    pixel_ms: float,
    tone_hz: float,
    amplitude: float,
) -> np.ndarray:
    samples_per_pixel = int(round(samplerate * pixel_ms / 1000.0))
    if samples_per_pixel < 8:
        raise ValueError("pixel_ms is too small for the given samplerate")

    n_bits = len(bits)
    if n_bits == 0:
        return np.zeros(0, dtype=np.float32)

    total_samples = n_bits * samples_per_pixel

    phase_inc = 2.0 * np.pi * tone_hz / samplerate
    phase = np.arange(total_samples, dtype=np.float64) * phase_inc
    carrier = (amplitude * np.sin(phase)).astype(np.float32)

    # Raised-cosine ramp at 40% of bit duration suppresses OOK keying
    # sidebands while preserving enough bit contrast for preamble detection.
    ramp_len = max(4, int(samples_per_pixel * 0.40))
    ramp_up = np.float32(0.5) * (
        np.float32(1.0) - np.cos(np.linspace(0.0, np.pi, ramp_len, dtype=np.float32))
    )
    ramp_dn = ramp_up[::-1].copy()

    envelope = np.zeros(total_samples, dtype=np.float32)
    for i, bit in enumerate(bits):
        if not bit:
            continue
        start = i * samples_per_pixel
        end = start + samples_per_pixel
        envelope[start:end] = 1.0
        prev_bit = bits[i - 1] if i > 0 else 0
        next_bit = bits[i + 1] if i < n_bits - 1 else 0
        if not prev_bit:
            envelope[start:start + ramp_len] = ramp_up
        if not next_bit:
            envelope[end - ramp_len:end] = ramp_dn

    audio = carrier * envelope

    # TX bandpass removes residual spectral spread from OOK keying.
    # Warm up the filter on a mirrored copy of the start of the signal
    # so steady-state is reached before the real preamble bits.
    if _SCIPY_AVAILABLE and samplerate > 0:
        keying_rate = 1000.0 / pixel_ms
        half_bw = max(keying_rate * 0.75, 80.0)
        nyq = samplerate / 2.0
        lo = max(0.002, (tone_hz - half_bw) / nyq)
        hi = min(0.998, (tone_hz + half_bw) / nyq)
        if lo < hi:
            try:
                sos = butter(4, [lo, hi], btype="band", output="sos")
                warmup_len = min(samples_per_pixel * 16, len(audio))
                warmup = audio[:warmup_len][::-1].copy()
                _, zi = sosfilt(sos, warmup, zi=sosfilt_zi(sos) * warmup[0])
                audio, _ = sosfilt(sos, audio, zi=zi)
                audio = audio.astype(np.float32)
                peak = float(np.max(np.abs(audio)))
                if peak > amplitude and peak > 0:
                    audio *= np.float32(amplitude / peak)
            except Exception:
                pass

    return audio


# ------------------------------------------------------------------
# Streaming receiver
# ------------------------------------------------------------------

@dataclass
class ReceiverConfig:
    samplerate: int = 48000
    pixel_ms: float = 5.0
    tone_hz: float = 1500.0
    threshold: float = 0.12
    preamble_max_errors: int = 20
    end_max_errors: int = 10
    timing_oversample: int = 8
    agc_enable: bool = True
    agc_target_rms: float = 0.15
    agc_max_gain: float = 60.0
    filter_bw_factor: float = 1.0


class HellBReceiver:
    """Manchester-OOK streaming receiver with adaptive preamble search.

    State machine:
      SEARCHING -> found preamble -> READING_LEN (32 Manchester bits)
                -> got LEN -> READING_DATA (rest of frame)
                -> got all data -> validate CRC -> emit payload -> SEARCHING
    """

    def __init__(self, cfg: ReceiverConfig):
        self.cfg = cfg
        self.samples_per_pixel = int(round(cfg.samplerate * cfg.pixel_ms / 1000.0))
        if self.samples_per_pixel < 8:
            raise ValueError("pixel_ms is too small for the given samplerate")

        self.oversample = max(2, int(cfg.timing_oversample))
        self.phase_step = max(1, int(round(self.samples_per_pixel / self.oversample)))
        self.actual_oversample = max(1, int(round(self.samples_per_pixel / self.phase_step)))

        self._hann = np.hanning(self.samples_per_pixel).astype(np.float32)
        self._hann_energy = float(np.sum(self._hann))

        n = np.arange(self.samples_per_pixel, dtype=np.float32)
        phase = 2.0 * np.pi * np.float32(cfg.tone_hz) * n / np.float32(cfg.samplerate)
        self.ref_sin = (np.sin(phase) * self._hann).astype(np.float32)
        self.ref_cos = (np.cos(phase) * self._hann).astype(np.float32)

        self._preamble_arr = np.array(FRAME_SYNC_BITS, dtype=np.float32)
        self._preamble_bool = np.array(FRAME_SYNC_BITS, dtype=bool)

        self.sample_buffer = np.zeros(0, dtype=np.float32)
        # Absolute stream position (samples) of sample_buffer[0], counted from
        # receiver construction.  Diagnostic only: lets a debug line place a
        # buffer offset on the replay/wav timeline and against the feed-block
        # (= AGC gain step) boundaries.
        self._abs_pos = 0
        self.in_frame = False
        # LEN-phase read cursor and the sample position of the current lock's
        # preamble match.  The LEN field is read WITHOUT consuming the buffer, so
        # a lock whose length field is rejected can give every sample back and
        # the re-scan can still find a genuine preamble sitting just after - or
        # overlapping the tail of - the false match.
        self._len_pos = 0
        self._last_preamble_start = 0
        # Insertion the preamble matcher consumed for the current lock
        # (position, run length in pixels) - tells the LEN refine the
        # nearby zero-run evidence is already explained.
        self._last_preamble_ins: Optional[Tuple[int, int]] = None
        # Evidence log of engine-inserted silence: completed runs of
        # exact-zero RAW samples (scanned before AGC and bandpass, which
        # would smear them) whose length is suspicious.  (abs_start, length)
        # on the same absolute-sample timeline as _abs_pos.
        self._ev_runs: List[Tuple[int, int]] = []
        self._ev_pend = 0   # trailing zero-run still open at the stream end
        self._ev_abs = 0    # abs position of the next raw sample to arrive
        self.last_mag = 0.0
        self.peak_mag = 0.0
        self.crc_check_enabled = True
        self.debug = False
        # Minimum soft-decision confidence the length field must reach for a
        # preamble to be accepted (0.0 = disabled).  Set from BS_RX_MIN_LEN_CONF
        # in _make_receiver.  Guards against false preambles whose length decodes
        # from noise (the outer Manchester CRC is disabled, so this is the only
        # length sanity check).
        self.min_len_conf = 0.0

        self._calibrated_threshold: Optional[float] = None

        self._rx_mags: List[float] = []
        self._rx_expected_bytes: Optional[int] = None

        self.on_preamble_found = None

        self._last_frame_bit_conf: Optional[List[float]] = None

        self._agc: Optional[_BSAgc] = None
        if cfg.agc_enable:
            self._agc = _BSAgc(
                target_rms=cfg.agc_target_rms,
                max_gain=cfg.agc_max_gain,
            )

        self._bp_sos: Optional[np.ndarray] = None
        self._bp_zi: Optional[np.ndarray] = None
        if _SCIPY_AVAILABLE:
            self._init_bandpass(cfg)

    def _init_bandpass(self, cfg: ReceiverConfig) -> None:
        """Create a 4th-order Butterworth bandpass around the carrier.

        RX filter must be wide enough that the Goertzel detector can
        distinguish between tone-on (narrowband energy at carrier) and
        tone-off (broadband noise).  Too narrow a BPF concentrates all
        energy at the carrier and destroys OOK contrast.
        """
        try:
            keying_rate = 1000.0 / cfg.pixel_ms
            bw_factor = max(1.0, float(cfg.filter_bw_factor))
            filter_bw = max(200.0, bw_factor * keying_rate * 3.0)
            nyq = cfg.samplerate / 2.0
            lo = max(0.001, (cfg.tone_hz - filter_bw / 2.0) / nyq)
            hi = min(0.999, (cfg.tone_hz + filter_bw / 2.0) / nyq)
            if lo < hi:
                self._bp_sos = butter(4, [lo, hi], btype="band", output="sos")
                self._bp_zi = np.zeros((self._bp_sos.shape[0], 2), dtype=np.float64)
        except Exception:
            self._bp_sos = None
            self._bp_zi = None

    def _rebuild_refs(self) -> None:
        """Rebuild windowed reference signals for current tone_hz."""
        n = np.arange(self.samples_per_pixel, dtype=np.float32)
        phase = 2.0 * np.pi * np.float32(self.cfg.tone_hz) * n / np.float32(self.cfg.samplerate)
        self.ref_sin = (np.sin(phase) * self._hann).astype(np.float32)
        self.ref_cos = (np.cos(phase) * self._hann).astype(np.float32)
        if _SCIPY_AVAILABLE:
            self._init_bandpass(self.cfg)

    def tone_magnitude(self, chunk: np.ndarray) -> float:
        i = float(np.dot(chunk, self.ref_cos))
        q = float(np.dot(chunk, self.ref_sin))
        return (2.0 / self._hann_energy) * float(np.sqrt(i * i + q * q))

    def tone_snr(self, chunk: np.ndarray) -> float:
        """Spectral purity: fraction of windowed energy at the carrier.

        Returns a value in [0, 1].  Used by preamble search to reject
        noise-only matches that happen to pass the Hamming-distance check.
        """
        i = float(np.dot(chunk, self.ref_cos))
        q = float(np.dot(chunk, self.ref_sin))
        tone_power = i * i + q * q
        wc = chunk * self._hann
        total_power = float(np.dot(wc, wc))
        if total_power < 1e-12:
            return 0.0
        norm = 4.0 * tone_power / (total_power * self._hann_energy)
        return min(1.0, float(np.sqrt(max(0.0, norm))))

    def _mag_at(self, start: int) -> float:
        """Compute tone magnitude at sample position without updating state."""
        end = start + self.samples_per_pixel
        if end > len(self.sample_buffer):
            return 0.0
        return self.tone_magnitude(self.sample_buffer[start:end])

    def _current_threshold(self) -> float:
        if self._calibrated_threshold is not None:
            return self._calibrated_threshold
        return self.cfg.threshold

    def _bit_at(self, start: int) -> int:
        chunk = self.sample_buffer[start: start + self.samples_per_pixel]
        mag = self.tone_magnitude(chunk)
        self.last_mag = mag
        self.peak_mag = max(self.peak_mag, mag)
        return 1 if mag >= self._current_threshold() else 0

    # ---- preamble search (adaptive cluster-boundary algorithm) --------

    def _search_preamble(self) -> Optional[int]:
        plen = len(FRAME_SYNC_BITS)
        max_err = min(self.cfg.preamble_max_errors, max(3, plen // 5))
        strong_match = max(1, max_err // 4)

        n_preamble_ones = int(np.sum(self._preamble_arr))
        n_preamble_zeros = plen - n_preamble_ones

        best_consume: Optional[int] = None
        best_distance = plen
        best_preamble_start = 0
        best_contrast = 0.0
        best_ins: Optional[Tuple[int, int]] = None

        # Idle-noise gate: engine insertions ALWAYS leave a
        # logged exact-zero run in the raw stream (_scan_silence); band
        # noise never does.  Insertion hypotheses are only tried where
        # such a run overlaps the scanned window - without this the DP
        # matcher false-locks on idle noise (2 sync events / 20 s,
        # _test_bs_rx_progress item 2).  Cost (stated): no DP preamble
        # help on radio-path insertions where noise fills the gap.
        ev_gate = self._evidence_runs(0, len(self.sample_buffer))

        for phase_idx in range(self.actual_oversample):
            offset = phase_idx * self.phase_step
            available = len(self.sample_buffer) - offset
            if available < plen * self.samples_per_pixel:
                continue

            max_bits = available // self.samples_per_pixel
            mags = np.array(
                [self._mag_at(offset + i * self.samples_per_pixel) for i in range(max_bits)],
                dtype=np.float32,
            )

            max_scan = len(mags) - plen + 1
            for pos in range(max_scan):
                window_mags = mags[pos: pos + plen]

                sorted_m = np.sort(window_mags)
                boundary = max(1, min(n_preamble_zeros, plen - 1))
                gap_thresh = float(sorted_m[boundary - 1] + sorted_m[boundary]) / 2.0

                mag_hi = float(np.mean(sorted_m[boundary:]))
                mag_lo = float(np.mean(sorted_m[:boundary]))
                contrast = (mag_hi - mag_lo) / max(mag_hi, 1e-8)

                if contrast < 0.25:
                    continue

                for thresh in (gap_thresh, self.cfg.threshold):
                    bits = (window_mags >= thresh).astype(np.float32)
                    dist = int(np.sum(np.abs(bits - self._preamble_arr)))
                    if dist <= max_err and dist < best_distance:
                        best_distance = dist
                        best_consume = offset + (pos + plen) * self.samples_per_pixel
                        best_preamble_start = offset + pos * self.samples_per_pixel
                        best_contrast = contrast
                        best_ins = None
                    else:
                        # Contiguous match failed here.  Measured: the
                        # audio engine can INSERT ~10/20 ms of
                        # exact-zero samples mid-stream; one inserted pixel
                        # shifts the rest of the m-sequence and scores ~32
                        # errors - unfindable.  Try the same window with ONE
                        # inserted run of 1-4 zero pixels at any position -
                        # but only where zero-run evidence overlaps (gate
                        # above).
                        w_lo = offset + pos * self.samples_per_pixel
                        w_hi = w_lo + (plen + 4) * self.samples_per_pixel
                        found = (self._insertion_match(mags, pos, thresh)
                                 if any(o < w_hi and o + ln > w_lo
                                        for o, ln in ev_gate)
                                 else None)
                        if found is not None:
                            d_ins, p_ins, run_l = found
                            if d_ins <= max_err and d_ins < best_distance:
                                best_distance = d_ins
                                best_consume = offset + (pos + plen + run_l) * self.samples_per_pixel
                                best_preamble_start = offset + pos * self.samples_per_pixel
                                best_contrast = contrast
                                best_ins = (p_ins, run_l)

                if best_consume is not None and best_distance <= strong_match:
                    break

            if best_consume is not None and best_distance <= strong_match:
                break

        if best_consume is not None:
            self._last_preamble_start = best_preamble_start
            self._last_preamble_ins = best_ins
            self._calibrate_from_preamble(best_preamble_start, plen, best_ins)

        return best_consume

    def _insertion_match(
        self, mags: np.ndarray, pos: int, thresh: float,
    ) -> Optional[Tuple[int, int, int]]:
        """Best one-insertion alignment of the preamble at scan position pos.

        Models the measured audio-engine fault: a
        single run of L inserted zero pixels (L = 1..4 covers one or two
        ~10 ms engine periods at both the 5 ms and the 10 ms pixel) at ANY
        position p inside the preamble - pattern[0:p] reads on the grid,
        the L inserted pixels are skipped, pattern[p:] reads L pixels
        later.  Two cumulative-sum passes score every p at once, so the
        cost per window stays O(plen) per L.  Returns (distance, p, L) for
        the best hypothesis, or None when the buffer cannot hold the
        extended window yet (the search simply retries when more samples
        arrive).
        """
        plen = len(FRAME_SYNC_BITS)
        pat = self._preamble_bool
        best = None
        for run_l in range(1, 5):
            end = pos + plen + run_l
            if end > len(mags):
                break
            w = mags[pos:end] >= thresh
            mis0 = (w[:plen] != pat).astype(np.int32)
            mis_l = (w[run_l:run_l + plen] != pat).astype(np.int32)
            pre = np.concatenate(([0], np.cumsum(mis0)))
            cs = np.concatenate(([0], np.cumsum(mis_l)))
            # insertion after p pattern pixels, p = 1..plen-1
            d = pre[1:plen] + (cs[plen] - cs[1:plen])
            p_rel = int(np.argmin(d)) + 1
            dist = int(d[p_rel - 1])
            if best is None or dist < best[0]:
                best = (dist, p_rel, run_l)
        return best

    def _calibrate_from_preamble(self, preamble_start: int, plen: int,
                                 ins: Optional[Tuple[int, int]] = None) -> None:
        """Set adaptive threshold based on known preamble magnitudes.

        Uses median-based calibration: threshold = median(zeros) + 0.35 *
        (median(ones) - median(zeros)) which is more robust against outliers
        and works better at low SNR than mean-based calibration.

        Additionally checks spectral purity (tone_snr) of the 1-bits to
        reject false positives from broadband noise.
        """
        mags_1: List[float] = []
        mags_0: List[float] = []
        snr_1: List[float] = []

        for i, expected in enumerate(FRAME_SYNC_BITS):
            skip = ins[1] if (ins is not None and i >= ins[0]) else 0
            start = preamble_start + (i + skip) * self.samples_per_pixel
            end = start + self.samples_per_pixel
            if end > len(self.sample_buffer):
                break
            chunk = self.sample_buffer[start:end]
            mag = self.tone_magnitude(chunk)
            if expected:
                mags_1.append(mag)
                snr_1.append(self.tone_snr(chunk))
            else:
                mags_0.append(mag)

        if len(mags_1) >= 8 and len(mags_0) >= 8:
            med_1 = float(np.median(mags_1))
            med_0 = float(np.median(mags_0))
            med_snr = float(np.median(snr_1)) if snr_1 else 0.0

            if med_1 > med_0 * 1.2 and med_snr > 0.30:
                self._calibrated_threshold = med_0 + 0.35 * (med_1 - med_0)
                return

        self._calibrated_threshold = None

    # ---- bit / magnitude reading ----------------------------------------

    def _consume_exact_bits(self, n_bits: int) -> Optional[List[int]]:
        need = n_bits * self.samples_per_pixel
        if len(self.sample_buffer) < need:
            return None
        out: List[int] = []
        for i in range(n_bits):
            out.append(self._bit_at(i * self.samples_per_pixel))
        self.sample_buffer = self.sample_buffer[need:]
        self._abs_pos += need
        return out

    def _consume_exact_mags(self, n_bits: int) -> Optional[List[float]]:
        """Read n_bits worth of tone magnitudes, advancing sample_buffer."""
        need = n_bits * self.samples_per_pixel
        if len(self.sample_buffer) < need:
            return None
        mags: List[float] = []
        for i in range(n_bits):
            start = i * self.samples_per_pixel
            chunk = self.sample_buffer[start: start + self.samples_per_pixel]
            mag = self.tone_magnitude(chunk)
            self.last_mag = mag
            self.peak_mag = max(self.peak_mag, mag)
            mags.append(mag)
        self.sample_buffer = self.sample_buffer[need:]
        self._abs_pos += need
        return mags

    def _scan_silence(self, samples: np.ndarray) -> None:
        """Log runs of exact-zero raw samples as insertion evidence.

        The engine fault splices EXACT zeros into the stream.  Designed OOK
        silence also reaches exact zero (int16 captures; ~0.2-0.4 px per
        off pixel after the 40 % ramps), so a run is only EVIDENCE, sized
        and positioned; whether and how far to resync is decided at the
        consumer against the pixel grid (_ins_candidates).  Runs longer
        than cap are genuine inter-frame silence and are ignored - an
        insertion inside silence is harmless anyway.
        """
        cap = 8 * self.samples_per_pixel + 3 * _ENGINE_PERIOD
        n = int(samples.size)
        nz = np.flatnonzero(np.abs(samples) > 1e-6)
        if nz.size == 0:
            self._ev_pend += n
            self._ev_abs += n
            return
        head = self._ev_pend + int(nz[0])
        if _EV_MIN <= head <= cap:
            self._ev_runs.append((self._ev_abs - self._ev_pend, head))
        gaps = np.diff(nz) - 1
        for gi in np.flatnonzero((gaps >= _EV_MIN) & (gaps <= cap)):
            self._ev_runs.append(
                (self._ev_abs + int(nz[gi]) + 1, int(gaps[gi])))
        self._ev_pend = n - 1 - int(nz[-1])
        self._ev_abs += n
        if len(self._ev_runs) > 50:
            self._ev_runs = self._ev_runs[-50:]

    def _evidence_runs(self, off_lo: int, off_hi: int) -> List[Tuple[int, int]]:
        """Evidence runs overlapping [off_lo, off_hi) of sample_buffer.

        Returned as (buffer_offset, length), oldest first.  Stale entries
        (already consumed out of the buffer) are pruned on the way.
        """
        out: List[Tuple[int, int]] = []
        keep: List[Tuple[int, int]] = []
        for a, ln in self._ev_runs:
            off = a - self._abs_pos
            if off + ln < -self.samples_per_pixel:
                continue                      # scrolled out of the buffer
            keep.append((a, ln))
            if off + ln > off_lo and off < off_hi:
                out.append((off, ln))
        self._ev_runs = keep
        return out

    def _ins_candidates(self, run_len: int) -> Tuple[List[int], bool]:
        """Inserted-sample estimates for a zero-run of run_len samples.

        A run is (m designed off pixels) + (inserted periods): the m is
        unknown, so one candidate per plausible m - candidate = run minus
        the expected designed length (~(m-0.7) px, m = 0..6; the preamble
        tail holds up to 5-6 consecutive zeros, data at most 2).  strong =
        no m explains the run as designed silence ALONE, i.e. an insertion
        certainly happened.  Candidates below the evidence minimum or above
        2.5 engine periods (never observed) are dropped.
        """
        spp = self.samples_per_pixel
        strong = True
        cands: List[int] = []
        for m in range(0, 7):
            lo = (m - 0.85) * spp
            hi = (m - 0.55) * spp
            if lo <= run_len <= hi:
                strong = False
            mid = max(0.0, (m - 0.7) * spp)
            c = int(round(run_len - mid))
            if _EV_MIN <= c <= int(2.5 * _ENGINE_PERIOD):
                cands.append(c)
        return cands, strong

    def _pair_conf_at(self, start: int, n_pixels: int) -> float:
        """Mean Manchester pair confidence of n_pixels read at sample offset start.

        Used as the scoring metric for the data-phase timing re-search: a
        correctly aligned grid maximises |mag_a - mag_b| within each Manchester
        pair, a half-pixel offset collapses it.  Does not update receiver state.
        """
        spp = self.samples_per_pixel
        if start < 0 or start + n_pixels * spp > len(self.sample_buffer):
            return -1.0
        mags = [
            self.tone_magnitude(self.sample_buffer[start + i * spp: start + (i + 1) * spp])
            for i in range(n_pixels)
        ]
        total = 0.0
        n = 0
        for j in range(0, n_pixels - 1, 2):
            s = mags[j] + mags[j + 1]
            if s > 1e-8:
                total += abs(mags[j] - mags[j + 1]) / s
            n += 1
        return total / max(n, 1)

    def _consume_tracked_mags(self, n_bits: int) -> Optional[List[float]]:
        """Data-phase read with a per-block symbol-timing re-search.

        A live QSO proved that a real audio path can slip the
        pixel grid MID-FRAME (~150 samples over the first seconds of a 73 s
        frame, then stable), which a single preamble-locked grid cannot
        follow: every pixel after the slip is read ~0.6 px off and the bit
        confidence collapses to a coin toss.  Reading the data in ~1 s blocks
        and re-searching a small offset window before each block keeps the
        grid on the signal.  Same principle as IFKP early/late timing gate,
        adapted to Manchester OOK where pair contrast is the timing metric.

        Evidence-driven insertion resync: the
        Windows audio engine render path can INSERT one or two ~10 ms
        periods of exact-zero samples mid-stream, shifting the grid by
        whole pixels - beyond the fractional window.  Pair contrast alone
        CANNOT drive whole-pixel moves: an even-pixel offset reads valid
        Manchester pairs of the wrong data and scores a perfect replica
        (a blind +/-k px search was measured picking -1400 for a +505
        insertion).  So the resync is anchored in the sample domain
        instead: feed() logs every suspicious run of exact-zero raw
        samples (_scan_silence), and when such a run falls inside the
        block about to be read, the pixels before it are read on the
        current grid (they are undamaged), then the read position skips
        forward by the measured inserted length (run minus the designed
        off-pixel silence it merged with, candidates per _ins_candidates,
        pair-contrast refined, engine-period prior as tie-break).  Damage
        is confined to the single pair the run split.  Deletions
        (capture-side sample DROPS) leave no zero-run evidence and are NOT
        covered - stated, not hidden; the fractional tracker still absorbs
        sub-half-pixel slips as before.

        Waits (returns None) until the buffer holds the whole remaining frame
        plus the correction and resync margins - the same latency the
        previous bulk read had.  Advances sample_buffer past the samples
        actually consumed.
        """
        spp = self.samples_per_pixel
        # Search window per re-search: wide enough to climb OUT of the
        # adjacent-pair plateau (~0.6 pair confidence one full pixel off, a
        # local maximum a +/-1/8 px search got trapped on in a live test),
        # but strictly under half a pixel so the fractional tracker can never
        # drift onto the parity-swapped replica of the true grid one pixel
        # away.  Whole-pixel moves happen only on zero-run evidence above.
        coarse = max(6, (spp * 3) // 8)     # +/-90 samples at 240/px
        step = max(2, spp // 16)            # 15: coarse pass
        fine = max(1, spp // 48)            # 5:  refinement around the best
        block = 200                         # pixels between re-searches (~1 s)
        probe = 48                          # pixels scored per candidate offset
        hyst = 0.08                         # a faded probe window must not walk
                                            # the grid: scores there are noise
        max_total = 2 * spp                 # fractional correction ceiling
        jump_budget = 6 * _ENGINE_PERIOD    # max inserted samples per frame
        margin = max_total + jump_budget + spp + coarse
        if len(self.sample_buffer) < n_bits * spp + margin:
            return None

        mags: List[float] = []
        pos = 0
        total_corr = 0
        n_corr = 0
        jump_total = 0
        corr_log: List[str] = []
        while len(mags) < n_bits:
            n_block = min(block, n_bits - len(mags))
            n_probe = min(probe, n_block)
            # --- evidence-driven insertion resync (see docstring) ---
            ev = self._evidence_runs(pos, pos + n_block * spp)
            if ev:
                rs, rl = ev[0]
                rs_abs = rs + self._abs_pos
                self._ev_runs = [r for r in self._ev_runs if r[0] != rs_abs]
                n_pre = max(0, min(n_block - 2, ((rs - pos) // (2 * spp)) * 2))
                for i in range(n_pre):      # undamaged pixels before the run
                    chunk = self.sample_buffer[pos + i * spp:
                                               pos + (i + 1) * spp]
                    mag = self.tone_magnitude(chunk)
                    self.last_mag = mag
                    self.peak_mag = max(self.peak_mag, mag)
                    mags.append(mag)
                pos += n_pre * spp
                cands, strong = self._ins_candidates(rl)
                cands = [c for c in cands if jump_total + c <= jump_budget]
                if cands:
                    pos_eval = pos + 2 * spp    # skip the pair the run split
                    n_pp = min(probe, max(0, (n_bits - len(mags) - 2)))
                    stay = self._pair_conf_at(pos_eval, n_pp)
                    scored = []
                    for c in cands:
                        sc_b, c_b = -1.0, c
                        for d in range(-spp // 8, spp // 8 + 1, fine):
                            sc = self._pair_conf_at(pos_eval + c + d, n_pp)
                            if sc > sc_b:
                                sc_b, c_b = sc, c + d
                        scored.append((sc_b, c_b))
                    top = max(s for s, _ in scored)
                    # strong evidence (the run PROVES an insertion) may move
                    # on a tie; ambiguous evidence needs a clear win.
                    if top > stay + (-0.02 if strong else 0.05):
                        pool = [t for t in scored if t[0] >= top - 0.03]
                        _sc, jump_c = min(pool,
                                          key=lambda t: _period_prox(t[1]))
                        for i in range(2):  # the pair the run damaged
                            chunk = self.sample_buffer[pos + i * spp:
                                                       pos + (i + 1) * spp]
                            mag = self.tone_magnitude(chunk)
                            self.last_mag = mag
                            self.peak_mag = max(self.peak_mag, mag)
                            mags.append(mag)
                        pos += 2 * spp + jump_c
                        jump_total += jump_c
                        n_corr += 1
                        corr_log.append(
                            f"{len(mags) // block}:INS{jump_c:+d}")
                continue    # run handled (or dismissed) - fresh block next
            score0 = self._pair_conf_at(pos, n_probe)
            best_d, best_score = 0, score0
            for d in range(-coarse, coarse + 1, step):
                if d == 0 or abs(total_corr + d) > max_total:
                    continue
                score = self._pair_conf_at(pos + d, n_probe)
                if score > best_score:
                    best_score, best_d = score, d
            for d in (best_d - 2 * fine, best_d - fine,
                      best_d + fine, best_d + 2 * fine):
                if d == 0 or abs(d) > coarse or abs(total_corr + d) > max_total:
                    continue
                score = self._pair_conf_at(pos + d, n_probe)
                if score > best_score:
                    best_score, best_d = score, d
            # Hysteresis: only move the grid on a clear win, so a faded or
            # noisy probe window cannot walk the timing randomly.
            if best_d != 0 and best_score > score0 + hyst:
                pos += best_d
                total_corr += best_d
                n_corr += 1
                corr_log.append(f"{len(mags) // block}:{best_d:+d}")
            for i in range(n_block):
                chunk = self.sample_buffer[pos + i * spp: pos + (i + 1) * spp]
                mag = self.tone_magnitude(chunk)
                self.last_mag = mag
                self.peak_mag = max(self.peak_mag, mag)
                mags.append(mag)
            pos += n_block * spp
        self.sample_buffer = self.sample_buffer[pos:]
        self._abs_pos += pos
        if self.debug:
            agc_g = f"{self._agc._gain:.1f}" if self._agc else "N/A"
            corr_s = " ".join(corr_log) if corr_log else "none"
            print(f"[BS RX] timing track: total_corr={total_corr:+d} samples "
                  f"({total_corr / spp:+.2f} px) over {n_corr} correction(s)  "
                  f"corr[block:+samples]={corr_s}  agc_gain={agc_g}")
        return mags

    def _refine_len_grid(self) -> None:
        """One-shot symbol-timing re-search before the LEN field is read.

        The LEN field is read on the raw preamble lock, and a
        live run proved that lock can land a few samples outside the window
        where an air-smeared, marginal LEN pair still reads correctly: the
        lock sat 2 samples left of the flip boundary of pair 7, one length
        bit flipped (912 -> 656) and the decoder threw away the rest of an
        otherwise clean frame.  LEN has no FEC, so it gets the same
        early/late pair-contrast search the data phase already has
        (_consume_tracked_mags), run once over the 32 LEN pixels themselves.
        The window is strictly under half a pixel so the search can never
        jump to the parity-swapped replica of the grid, and the hysteresis
        keeps a noisy probe from moving a lock that was already good.
        Adjusts the _len_pos read cursor only; nothing is consumed and
        _reject_len_lock is unaffected.
        """
        spp = self.samples_per_pixel
        coarse = max(6, (spp * 3) // 8)     # same limits as the data-phase
        step = max(2, spp // 16)            # tracker: +/-90 samples at 240/px,
        fine = max(1, spp // 48)            # coarse pass 15, refine 5
        hyst = 0.08
        score0 = self._pair_conf_at(self._len_pos, 32)
        if score0 < 0.0:
            return
        best_d, best_score = 0, score0
        for d in range(-coarse, coarse + 1, step):
            if d == 0 or self._len_pos + d < 0:
                continue
            score = self._pair_conf_at(self._len_pos + d, 32)
            if score > best_score:
                best_score, best_d = score, d
        for d in (best_d - 2 * fine, best_d - fine,
                  best_d + fine, best_d + 2 * fine):
            if d == 0 or abs(d) > coarse or self._len_pos + d < 0:
                continue
            score = self._pair_conf_at(self._len_pos + d, 32)
            if score > best_score:
                best_score, best_d = score, d
        # Evidence-driven whole-pixel resync:
        # engine-inserted silence between the preamble and the LEN field
        # shifts the whole LEN grid by 1+ pixels - beyond the fractional
        # window above, and pair contrast cannot arbitrate whole-bit shifts
        # in a field that is mostly alternating pixels.  Two anchors do:
        #  - a run starting at/before the LEN field merges the KNOWN
        #    preamble tail (4 zero pixels + LEN pixel 0 = 5 designed off
        #    pixels, ~4.3 px) with the inserted periods, so the surplus is
        #    position-exact and the jump is taken on the evidence alone;
        #  - an interior run uses the generic candidates with the
        #    engine-period prior (an insertion INSIDE the 32 LEN pixels can
        #    still lose the lock on an even-pixel shift - stated, not
        #    hidden; the LEN sanity gates below still apply either way).
        # A preamble insertion match does NOT skip this wholesale: the DP
        # can match a FICTIONAL insertion over the leading silence (dist 1
        # vs 32 for the plain match at the true start - measured on the
        # recorded gap cases) while the REAL inserted zeros sit in the
        # preamble's own trailing-zero pixels, unconsumed.  Only runs
        # overlapping the region the matcher actually consumed as inserted
        # pixels are dropped as handled; anything else is still evidence.
        jump_c, jump_sc = 0, -1.0
        ev = self._evidence_runs(max(0, self._len_pos - 6 * spp),
                                 self._len_pos + 32 * spp)
        if self._last_preamble_ins is not None and ev:
            p_i, l_i = self._last_preamble_ins
            lo = self._last_preamble_start + p_i * spp
            hi = lo + l_i * spp
            ev = [(a, ln) for (a, ln) in ev if a + ln <= lo or a >= hi]
        if ev:
            rs, rl = ev[0]
            c = rl - int(4.3 * spp)
            boundary_region = rs - self._len_pos < spp // 2
            if boundary_region and c >= _EV_MIN:
                # position-exact boundary rule: the run merged the designed
                # 4.3 px preamble-tail silence (int16 capture paths)
                for d in range(-spp // 8, spp // 8 + 1, fine):
                    sc = self._pair_conf_at(self._len_pos + c + d, 32)
                    if sc > jump_sc:
                        jump_sc, jump_c = sc, c + d
            else:
                if boundary_region:
                    # Tail region, run too short for the merged 4.3 px
                    # rule.  Real int16 captures log DESIGNED-ONLY runs of
                    # ~1.4-1.9 px here (measured 683/765/907 smp in
                    # recorded runs); the (m-0.7)px width model
                    # does not hold for them and the whole-px LEN replica
                    # outscores the true grid (0.955 vs 0.875), so they
                    # must NOT move the grid.  A genuine insertion on a
                    # float path logs (almost) exactly the inserted
                    # samples - an engine-period multiple; only such runs
                    # may jump, by their own length.  Tolerance //16
                    # (~31 smp): measured designed-only tail runs sit
                    # 61-235 smp from a period multiple (683/765/907/939),
                    # measured real insertions <= 11 (504/505/511) - //7
                    # let the 939 run jump (+999 replica in one capture).
                    # Residual (stated): an insertion merging with the
                    # partial designed zeros of an int16 tail (~run 1200
                    # smp) is not a multiple and stays unrescued rather
                    # than risking the replica.
                    cands = ([rl]
                             if _period_prox(rl) <= _ENGINE_PERIOD // 16
                             else [])
                    strong = True
                else:
                    # interior run: generic candidates
                    cands, strong = self._ins_candidates(rl)
                if cands:
                    stay = self._pair_conf_at(self._len_pos, 32)
                    scored = []
                    for c in cands:
                        sc_b, c_b = -1.0, c
                        for d in range(-spp // 8, spp // 8 + 1, fine):
                            sc = self._pair_conf_at(
                                self._len_pos + c + d, 32)
                            if sc > sc_b:
                                sc_b, c_b = sc, c + d
                        scored.append((sc_b, c_b))
                    top = max(s for s, _ in scored)
                    if top > stay + (-0.02 if strong else 0.05):
                        pool = [t for t in scored if t[0] >= top - 0.03]
                        jump_sc, jump_c = min(
                            pool, key=lambda t: _period_prox(t[1]))
        if jump_c > 0 and jump_sc > 0.0:
            self._len_pos += jump_c
            if self.debug:
                print(f"[BS RX] LEN grid RESYNC JUMP: {jump_c:+d} samples "
                      f"({jump_c / spp:+.2f} px)  pair_conf {jump_sc:.3f}")
        elif best_d != 0 and best_score > score0 + hyst:
            self._len_pos += best_d
            if self.debug:
                print(f"[BS RX] LEN grid refine: {best_d:+d} samples "
                      f"({best_d / spp:+.2f} px)  pair_conf "
                      f"{score0:.3f} -> {best_score:.3f}")

    def _reject_len_lock(self) -> None:
        """Drop a lock whose length field was rejected, keeping the samples.

        Nothing has been consumed during the LEN phase (it reads at _len_pos),
        so re-scanning can resume half a preamble past the match START: a
        genuine preamble sitting just after - or overlapping the tail of - the
        false match is still in the buffer.  The old consume-then-reject lost
        those samples; measured live, two noise locks directly
        before a frame each read a bogus length and their rejection took the
        genuine preamble with them.
        """
        skip = self._last_preamble_start + 32 * self.samples_per_pixel
        self.sample_buffer = self.sample_buffer[skip:]
        self._abs_pos += skip
        self.in_frame = False
        self._rx_mags = []
        self._len_pos = 0
        self._calibrated_threshold = None

    @staticmethod
    def _soft_manchester_decode(mags: Sequence[float]) -> bytes:
        """Decode Manchester using soft-decision on magnitude pairs.

        For each pair (mag_a, mag_b), if mag_a > mag_b the data bit is 1
        (Manchester [high, low]), otherwise 0 (Manchester [low, high]).
        This avoids threshold quantization and gains ~3 dB over hard decisions.
        """
        n_pairs = len(mags) // 2
        n_bytes = n_pairs // 8
        out = bytearray()
        byte_val = 0
        bit_count = 0
        for i in range(n_bytes * 8):
            idx = i * 2
            data_bit = 1 if mags[idx] > mags[idx + 1] else 0
            byte_val = (byte_val << 1) | data_bit
            bit_count += 1
            if bit_count == 8:
                out.append(byte_val & 0xFF)
                byte_val = 0
                bit_count = 0
        return bytes(out)

    @staticmethod
    def _soft_manchester_decode_with_conf(
        mags: Sequence[float],
    ) -> Tuple[bytes, List[float]]:
        """Decode Manchester with per-bit confidence for Viterbi FEC.

        Returns (decoded_bytes, confidence_per_bit) where confidence is
        in [0, 1] representing the reliability of each decoded data bit.
        Higher = more confident.
        """
        n_pairs = len(mags) // 2
        n_bytes = n_pairs // 8
        out = bytearray()
        conf: List[float] = []
        byte_val = 0
        bit_count = 0
        for i in range(n_bytes * 8):
            idx = i * 2
            ma, mb = float(mags[idx]), float(mags[idx + 1])
            data_bit = 1 if ma > mb else 0
            total = ma + mb
            if total > 1e-8:
                c = abs(ma - mb) / total
            else:
                c = 0.0
            c = min(1.0, max(0.0, c))
            conf.append(c)
            byte_val = (byte_val << 1) | data_bit
            bit_count += 1
            if bit_count == 8:
                out.append(byte_val & 0xFF)
                byte_val = 0
                bit_count = 0
        return bytes(out), conf

    # ---- main feed loop ------------------------------------------------

    def feed(self, samples: np.ndarray) -> List[bytes]:
        if samples.ndim > 1:
            samples = samples[:, 0]
        samples = np.asarray(samples, dtype=np.float32)
        if samples.size == 0:
            return []
        _dbg = self.debug

        # Insertion evidence must be read from the RAW stream: the AGC
        # rescales and the bandpass rings out, but engine-inserted silence
        # is exact zeros only before both.
        self._scan_silence(samples)

        if self._agc is not None:
            samples = self._agc.process(samples)

        if self._bp_sos is not None:
            samples, self._bp_zi = sosfilt(
                self._bp_sos, samples, zi=self._bp_zi,
            )
            samples = np.asarray(samples, dtype=np.float32)

        self.sample_buffer = np.concatenate([self.sample_buffer, samples])
        messages: List[bytes] = []
        spp = self.samples_per_pixel

        while True:
            if not self.in_frame:
                consume = self._search_preamble()
                if consume is None:
                    keep = max(len(FRAME_SYNC_BITS) * spp * 3, spp * 200)
                    if len(self.sample_buffer) > keep:
                        self._abs_pos += len(self.sample_buffer) - keep
                        self.sample_buffer = self.sample_buffer[-keep:]
                    break
                # Do NOT consume yet: the LEN phase reads at _len_pos so a
                # rejected lock can give the samples back (_reject_len_lock).
                self._len_pos = consume
                self.in_frame = True
                self._rx_mags = []
                self._rx_expected_bytes = None
                if _dbg:
                    thr = self._calibrated_threshold if self._calibrated_threshold is not None else self.cfg.threshold
                    agc_g = f"{self._agc._gain:.1f}" if self._agc else "N/A"
                    print(f"[BS RX] Preamble found  threshold={thr:.4f}  "
                          f"peak_mag={self.peak_mag:.4f}  agc_gain={agc_g}  "
                          f"len_abs={self._abs_pos + self._len_pos}")
                if self.on_preamble_found is not None:
                    try:
                        self.on_preamble_found()
                    except Exception:
                        pass

            # Phase 1: read LEN (2 bytes = 32 Manchester OOK bits) at the
            # _len_pos cursor, without consuming the buffer.  On a fresh lock
            # the grid is first refined over the LEN pixels (_refine_len_grid),
            # so the wait includes the search margin.
            if self._rx_expected_bytes is None:
                need_len = 32 - len(self._rx_mags)
                if need_len > 0:
                    # + 3 engine periods: _refine_len_grid may resync past
                    # engine-inserted silence (up to two ~10 ms periods plus
                    # estimation slack), so the wait must include that reach.
                    refine_margin = (max(6, (spp * 3) // 8)
                                     + 3 * _ENGINE_PERIOD + spp
                                     if not self._rx_mags else 0)
                    if len(self.sample_buffer) < (self._len_pos
                                                  + need_len * spp
                                                  + refine_margin):
                        break
                    if not self._rx_mags:
                        self._refine_len_grid()
                    for i in range(need_len):
                        start = self._len_pos + i * spp
                        chunk = self.sample_buffer[start: start + spp]
                        mag = self.tone_magnitude(chunk)
                        self.last_mag = mag
                        self.peak_mag = max(self.peak_mag, mag)
                        self._rx_mags.append(mag)
                    self._len_pos += need_len * spp
                    if _dbg and len(self._rx_mags) >= 32:
                        len_abs = self._abs_pos + self._len_pos - 32 * spp
                        mag_s = " ".join(f"{m:.4f}" for m in self._rx_mags[:32])
                        print(f"[BS RX] LEN mags  abs_start={len_abs}  spp={spp}  "
                              f"[{mag_s}]")

                len_bytes, len_conf = self._soft_manchester_decode_with_conf(
                    self._rx_mags[:32])
                if len(len_bytes) < 2:
                    if _dbg:
                        print(f"[BS RX] LEN decode failed (got {len(len_bytes)} bytes, need 2)")
                    self._reject_len_lock()
                    continue
                payload_len = int.from_bytes(len_bytes[:2], "big")
                len_avg_conf = (sum(len_conf) / len(len_conf)) if len_conf else 0.0
                if payload_len > 4096:
                    if _dbg:
                        print(f"[BS RX] LEN invalid: {payload_len} > 4096, rejecting frame")
                    self._reject_len_lock()
                    continue
                # Reject a preamble whose length field decoded from noise (low soft-decision
                # confidence).  A false / mis-aligned preamble reads a bogus length and would
                # then consume the genuine frame's samples; dropping it here lets the receiver
                # re-scan for the real preamble.  The outer Manchester CRC is disabled (see
                # _make_receiver), so this is the only length sanity check.
                #
                # A low confidence alone is NOT proof of a false preamble: on a genuine
                # frame the AGC is still converging through the LEN field right after
                # the preamble and can drag its soft confidence down, and the live
                # runs proved the genuine and noise populations OVERLAP
                # on both metrics (genuine len_conf down to 0.431 / data probe down to
                # 0.390; noise up to 0.326 / 0.420).  No threshold separates them, so
                # gate by the DAMAGE a wrong accept can do instead:
                #   - a short frame (<= 330 B, ~26 s of air time) is always accepted:
                #     a false accept costs one bounded blind window and the re-scan
                #     resumes right after it, while a false REJECT silently loses a
                #     genuine message (it cost two of five runs in a test sweep);
                #   - a long frame is rejected only when BOTH metrics look like noise
                #     (len_conf below the gate AND data probe < 0.45), because a false
                #     accept there blinds the receiver for minutes - the original
                #     LEN=2048 noise lock swallowed a whole 73 s reply.
                if (self.min_len_conf > 0.0 and payload_len > 330
                        and len_avg_conf < self.min_len_conf):
                    if len(self.sample_buffer) < self._len_pos + 32 * spp:
                        break  # wait for the probe window before deciding
                    probe_conf = self._pair_conf_at(self._len_pos, 32)
                    if probe_conf < 0.45:
                        if _dbg:
                            print(f"[BS RX] LEN rejected: len_conf={len_avg_conf:.3f} "
                                  f"< {self.min_len_conf:.3f}  data_probe={probe_conf:.3f} "
                                  f"(LEN read={payload_len}) - re-scanning")
                        self._reject_len_lock()
                        continue
                    if _dbg:
                        print(f"[BS RX] LEN low conf {len_avg_conf:.3f} but "
                              f"data_probe={probe_conf:.3f} - accepting frame")
                # LEN accepted - NOW consume preamble + LEN and enter the data
                # phase, which reads from the start of the buffer.
                self.sample_buffer = self.sample_buffer[self._len_pos:]
                self._abs_pos += self._len_pos
                self._len_pos = 0
                self._rx_expected_bytes = 2 + payload_len + 2
                if _dbg:
                    thr = self._calibrated_threshold if self._calibrated_threshold is not None else self.cfg.threshold
                    agc_g = f"{self._agc._gain:.1f}" if self._agc else "N/A"
                    print(f"[BS RX] Frame LEN={payload_len}  len_conf={len_avg_conf:.3f}  "
                          f"total_frame={self._rx_expected_bytes}B  "
                          f"manchester_bits={self._rx_expected_bytes * MANCH_BITS_PER_BYTE}  "
                          f"threshold={thr:.4f}  agc_gain={agc_g}")

            # Phase 2: read remaining frame data, tracking the pixel grid.
            # The LEN field is 32 pixels (even), so the data phase starts on a
            # Manchester pair boundary and the tracked read keeps pair parity.
            total_manchester = self._rx_expected_bytes * MANCH_BITS_PER_BYTE
            need_data = total_manchester - len(self._rx_mags)
            if need_data > 0:
                mags = self._consume_tracked_mags(need_data)
                if mags is None:
                    break
                self._rx_mags.extend(mags)

            # All magnitudes received — soft-decode with confidence
            frame_bytes, bit_conf = self._soft_manchester_decode_with_conf(
                self._rx_mags[:total_manchester]
            )
            self._last_frame_bit_conf = bit_conf
            if _dbg:
                avg_c = sum(bit_conf) / max(len(bit_conf), 1) if bit_conf else 0.0
                min_c = min(bit_conf) if bit_conf else 0.0
                print(f"[BS RX] Manchester decoded {len(frame_bytes)}B  "
                      f"bit_conf avg={avg_c:.3f} min={min_c:.3f}  "
                      f"crc_check={self.crc_check_enabled}")
            msg = self._finish_frame(frame_bytes)
            self.in_frame = False
            self._rx_mags = []
            self._rx_expected_bytes = None
            self._calibrated_threshold = None
            if msg is not None:
                messages.append(msg)
                if _dbg:
                    print(f"[BS RX] Frame accepted  payload={len(msg)}B")
            elif _dbg:
                print(f"[BS RX] Frame REJECTED by _finish_frame")

        return messages

    def _finish_frame(self, frame_bytes: bytes) -> Optional[bytes]:
        _dbg = self.debug
        if len(frame_bytes) < 4:
            if _dbg:
                print(f"[BS RX] _finish_frame: too short ({len(frame_bytes)}B < 4)")
            return None

        length = int.from_bytes(frame_bytes[:2], "big")
        if 2 + length + 2 != len(frame_bytes):
            if _dbg:
                print(f"[BS RX] _finish_frame: length mismatch  "
                      f"LEN={length}  expected={2+length+2}B  got={len(frame_bytes)}B")
            return None

        payload = frame_bytes[2: 2 + length]
        rx_crc = int.from_bytes(frame_bytes[2 + length: 2 + length + 2], "big")
        calc_crc = crc16_xmodem(frame_bytes[: 2 + length])
        if rx_crc != calc_crc:
            if _dbg:
                print(f"[BS RX] _finish_frame: outer CRC FAIL  "
                      f"rx=0x{rx_crc:04X} calc=0x{calc_crc:04X}  "
                      f"crc_check_enabled={self.crc_check_enabled}  "
                      f"payload={length}B")
            if not self.crc_check_enabled:
                return payload
            return None
        if _dbg:
            print(f"[BS RX] _finish_frame: outer CRC OK  payload={length}B")
        return payload


# ------------------------------------------------------------------
# BSModem - main modem class for radioterminal integration
# ------------------------------------------------------------------

class BSModem:
    def __init__(
        self,
        protocol: Optional[BsProtocol] = None,
        config_obj=None,
        debug: bool = False,
        sync_system: Optional[BsSyncSystem] = None,
    ):
        cfg = config_obj if config_obj is not None else _config_module
        if cfg is None:
            raise RuntimeError("config object is required for BSModem")
        self.config = cfg
        self.debug = bool(debug)

        self.sample_rate: float = float(getattr(cfg, "BS_SAMPLE_RATE", 48000))
        self.center_freq: float = float(getattr(cfg, "BS_CENTER_FREQ", 1500.0))
        self.pixel_ms: float = float(getattr(cfg, "BS_PIXEL_MS", 5.0))
        self.threshold: float = float(getattr(cfg, "BS_THRESHOLD", 0.12))
        self.tx_volume: float = float(getattr(cfg, "BS_TX_VOLUME", 0.2))

        self.samples_per_pixel: int = int(round(self.sample_rate * self.pixel_ms / 1000.0))

        if sync_system is None:
            sync_system = get_bs_sync_system("BITSCHREIBER", cfg)
        self.sync_system = sync_system

        if protocol is None:
            protocol = BsProtocol(sync_system=sync_system)
        self.proto = protocol

        self._tx_freq: Optional[float] = None
        self._rx_freq: float = self.center_freq
        self._sync_callback = None
        self._synced = False

        # Progress ticks while a frame is arriving. A BitSchreiber frame only
        # produces text when it is COMPLETE, so without these the operator gets one
        # dot at the preamble and then nothing - and the sync indicator, which the
        # GUI holds for BS_RX_SYNC_HOLD_S after the last sync event, goes dark while
        # the transmission is still coming in. Counted in SAMPLES rather than wall
        # clock so the pacing follows the signal and is deterministic offline.
        self.rx_progress_interval_s: float = float(
            getattr(cfg, "BS_RX_PROGRESS_INTERVAL_S", 1.0) or 1.0)
        self._samples_seen: int = 0
        self._last_progress_sample: int = 0

        self._rx = self._make_receiver()

    # ---- receiver factory ----

    def _make_receiver(self) -> HellBReceiver:
        agc_enable = bool(getattr(self.config, "BS_AGC_ENABLE", True))
        agc_target = float(getattr(self.config, "BS_AGC_TARGET_RMS", 0.15))
        agc_max = float(getattr(self.config, "BS_AGC_MAX_GAIN", 60.0))
        bw_factor = float(getattr(self.config, "BS_FILTER_BW_FACTOR", 1.0))

        rx_cfg = ReceiverConfig(
            samplerate=int(self.sample_rate),
            pixel_ms=self.pixel_ms,
            tone_hz=self._rx_freq,
            threshold=self.threshold,
            preamble_max_errors=int(getattr(self.config, "BS_PREAMBLE_MAX_ERRORS", 20)),
            end_max_errors=int(getattr(self.config, "BS_END_MAX_ERRORS", 10)),
            timing_oversample=int(getattr(self.config, "BS_TIMING_OVERSAMPLE", 8)),
            agc_enable=agc_enable,
            agc_target_rms=agc_target,
            agc_max_gain=agc_max,
            filter_bw_factor=bw_factor,
        )
        rx = HellBReceiver(rx_cfg)
        # Outer (Manchester-level) CRC is disabled for ALL FEC types.
        # The bandpass filter causes inter-symbol interference that
        # introduces enough bit errors to consistently fail the outer
        # CRC even on clean signals.  Viterbi/RS use their own inner
        # FEC CRC for validation; OOK relies on preamble + frame
        # structure checks.
        rx.crc_check_enabled = False
        rx.debug = self.debug
        rx.min_len_conf = float(getattr(self.config, "BS_RX_MIN_LEN_CONF", 0.0) or 0.0)
        rx.on_preamble_found = self._on_preamble
        return rx

    def _on_preamble(self) -> None:
        """Fires when HellBReceiver detects a preamble."""
        self._synced = True
        self._emit_sync(True, 0.8, "\u25b8 receiving")
        if self.debug:
            rx = self._rx
            thr = rx._calibrated_threshold if rx._calibrated_threshold is not None else rx.cfg.threshold
            print(f"[BS RX] Preamble detected  threshold={thr:.4f}  "
                  f"peak_mag={rx.peak_mag:.4f}  agc={'ON' if rx._agc else 'OFF'}")

    def _log(self, tag: str, msg: str) -> None:
        if self.debug:
            print(f"[BS:{tag}] {msg}")

    # ---- frequency control ----

    def set_center_freq(self, freq_hz: float) -> None:
        f = float(freq_hz)
        self.center_freq = f
        if self._tx_freq is None:
            self._rx_freq = f
            self._rebuild_receiver_for_freq(f)

    def set_tx_freq(self, tx_freq_hz: Optional[float]) -> None:
        self._tx_freq = None if tx_freq_hz is None else float(tx_freq_hz)

    def effective_tx_freq(self) -> float:
        """Frequency this modem actually transmits data at (TX follows the centre
        unless an explicit TX freq was set). The RSID MUST be generated at this same
        frequency so the RSID and the data are never announced on different centres."""
        return self._tx_freq if self._tx_freq is not None else self.center_freq

    def set_rx_freq(self, rx_freq_hz: float) -> None:
        f = float(rx_freq_hz)
        if abs(f - self._rx_freq) > 0.5:
            self._rx_freq = f
            self._rebuild_receiver_for_freq(f)
        else:
            self._rx_freq = f

    def _rebuild_receiver_for_freq(self, freq_hz: float) -> None:
        """Recreate the HellBReceiver with updated tone_hz."""
        self._rx = self._make_receiver()
        self._rx.cfg.tone_hz = float(freq_hz)
        self._rx._rebuild_refs()

    # ---- sync callback ----

    def set_sync_callback(self, cb) -> None:
        self._sync_callback = cb

    def _emit_sync(self, synced: bool, score: float = 0.0, info: str = "") -> None:
        if self._sync_callback is None:
            return
        proto = self.sync_system.display_name
        if info:
            proto = f"{proto} {info}"
        try:
            self._sync_callback(bool(synced), float(score), proto, self._rx_freq)
        except Exception:
            pass

    # ---- TX ----

    def modulate(self, payload, fec_type: str = "OOK") -> np.ndarray:
        """Build frame and convert to audio waveform.

        FEC encoding (if enabled) is handled inside proto.encode().
        *fec_type* is applied to self.proto before encoding so the caller
        can override the default without mutating state permanently.
        """
        prev_fec = self.proto.fec_type
        self.proto.fec_type = fec_type
        tx_freq = self._tx_freq if self._tx_freq is not None else self.center_freq

        bits = self.proto.encode(payload)
        self.proto.fec_type = prev_fec
        audio = bits_to_audio(
            bits,
            samplerate=int(self.sample_rate),
            pixel_ms=self.pixel_ms,
            tone_hz=tx_freq,
            amplitude=self.tx_volume,
        )

        fade_n = min(len(audio) // 2, max(8, int(0.005 * self.sample_rate)))
        if fade_n > 0:
            ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            audio[:fade_n] *= ramp
            audio[-fade_n:] *= ramp[::-1]

        return audio.astype(np.float32, copy=False)

    # ---- RX ----

    def process_buffer(self, block: np.ndarray) -> str:
        """Feed audio block to the receiver and return decoded text."""
        if block is None:
            return ""
        x = np.asarray(block, dtype=np.float32).reshape(-1)
        if not np.isfinite(x).all():
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        if x.size == 0:
            return ""

        self._rx.debug = self.debug

        messages = self._rx.feed(x)

        # Tell the operator the transmission is still arriving. HellBReceiver holds
        # in_frame from the preamble until the frame ends, which is exactly "text is
        # coming in". Every consumer follows from this one event: the GUI adds a dot,
        # and each event re-arms the sync-indicator hold, so the indicator stays lit
        # for as long as the frame lasts instead of expiring mid-message. The dots are
        # cleared by the remove_dots the RX worker already sends before the decoded
        # text. Emitting only at the preamble left one dot and a dark indicator.
        self._samples_seen += int(x.size)
        if bool(getattr(self._rx, "in_frame", False)):
            step = max(1, int(self.rx_progress_interval_s * self.sample_rate))
            if (self._samples_seen - self._last_progress_sample) >= step:
                self._last_progress_sample = self._samples_seen
                self._synced = True
                self._emit_sync(True, 0.8, "▸ receiving")
        else:
            self._last_progress_sample = self._samples_seen

        if not messages:
            return ""

        bit_conf = getattr(self._rx, "_last_frame_bit_conf", None)
        _dbg = self.debug

        if _dbg:
            rx = self._rx
            thr = rx._calibrated_threshold if rx._calibrated_threshold is not None else rx.cfg.threshold
            agc_gain = f"{rx._agc._gain:.1f}" if rx._agc else "N/A"
            print(f"[BS RX] Frame received  payload_bytes={len(messages[0]) if messages else 0}  "
                  f"fec={self.proto.fec_type}  threshold={thr:.4f}  "
                  f"peak_mag={rx.peak_mag:.4f}  agc_gain={agc_gain}")
            if bit_conf:
                avg_c = sum(bit_conf) / max(len(bit_conf), 1)
                min_c = min(bit_conf)
                max_c = max(bit_conf)
                print(f"[BS RX] Bit confidence  avg={avg_c:.3f}  min={min_c:.3f}  max={max_c:.3f}  "
                      f"n_bits={len(bit_conf)}")

        outputs: List[str] = []
        dn = self.sync_system.display_name
        for msg in messages:
            self._synced = True
            self._emit_sync(True, 1.0, "\u25b8 decoded")

            if _dbg:
                hex_preview = msg[:32].hex() if len(msg) > 32 else msg.hex()
                trunc = "..." if len(msg) > 32 else ""
                print(f"[BS RX] Raw payload ({len(msg)}B): {hex_preview}{trunc}")

            text = self.proto.decode(msg, bit_conf=bit_conf)

            if _dbg:
                crc_status = getattr(self.proto, '_last_decode_crc_ok', None)
                crc_str = {True: "OK", False: "FAIL", None: "N/A"}.get(crc_status, "?")
                if text:
                    safe = text.encode('ascii', 'replace').decode('ascii')
                    print(f"[BS RX] Decoded text ({len(text)} chars): {safe}")
                    print(f"[BS RX] Inner CRC: {crc_str}  FEC: {self.proto.fec_type}")
                else:
                    print(f"[BS RX] Decode FAILED  Inner CRC: {crc_str}  FEC: {self.proto.fec_type}")

            if text:
                outputs.append(f"\n{text}\n")
        return "".join(outputs)

    # ---- reset ----

    def _reset(self) -> None:
        self._rx = self._make_receiver()
        self._samples_seen = 0
        self._last_progress_sample = 0
        if self._synced:
            self._synced = False
            self._emit_sync(False, 0.0)

    def fec_from_name(self, name: str):
        n = (name or "").upper().strip()
        if n in ("RS", "RS84", "REED-SOLOMON"):
            return "RS"
        if n in ("VITERBI", "VIT", "CONV"):
            return "VITERBI"
        return "OOK"
