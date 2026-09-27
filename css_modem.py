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

"""css_modem.py - HFCSS modem with correlation sync + timing refine + CFO correction."""

from __future__ import annotations

import copy
import math
import time
from typing import List, Optional, Tuple

import numpy as np


# v158: scipy.signal is imported on first use, not at module load - it costs
# 2.8 s of the station's 5.6-s start-up (scipy 1.18 pulls stats, interpolate
# and optimize in with it).  radioterminal.py pre-loads it on a background
# thread once the window is up, so the first mode start does not pay it.
def butter(*a, **k):
    from scipy.signal import butter as f
    return f(*a, **k)


def sosfilt(*a, **k):
    from scipy.signal import sosfilt as f
    return f(*a, **k)


def hilbert(*a, **k):
    from scipy.signal import hilbert as f
    return f(*a, **k)


def resample_poly(*a, **k):
    from scipy.signal import resample_poly as f
    return f(*a, **k)


try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore

from css_protocol import CssProtocol
from css_sync import get_css_sync_system


class CSSModem:
    def __init__(self, protocol=None, config_obj=None, debug: bool = False, sync_system=None):
        cfg = config_obj if config_obj is not None else config
        if cfg is None:
            raise RuntimeError("config object is required for CSSModem")
        self.config = cfg
        self.debug = bool(debug)

        self.sample_rate = float(getattr(cfg, "CSS_SAMPLE_RATE", 48000.0) or 48000.0)
        self.center_freq = float(getattr(cfg, "CSS_CENTER_FREQ", 1500.0) or 1500.0)
        bw_target = float(getattr(cfg, "CSS_BANDWIDTH_HZ", 500.0) or 500.0)
        bw_target = max(50.0, min(500.0, bw_target))

        self.spreading_factor = int(getattr(cfg, "CSS_SPREADING_FACTOR", 7) or 7)
        if self.spreading_factor not in (6, 7):
            self.spreading_factor = 7
        self.symbol_count = 1 << self.spreading_factor

        if sync_system is None:
            sync_system = get_css_sync_system("CSS", cfg)
        self.sync_system = sync_system

        if protocol is None:
            protocol = CssProtocol(sync_system=sync_system)
        self.proto = protocol

        self.samples_per_chip = max(1, int(math.ceil(self.sample_rate / bw_target)))
        self.bandwidth_hz = float(self.sample_rate / self.samples_per_chip)
        self.samples_per_symbol = int(self.symbol_count * self.samples_per_chip)
        self.symbol_duration = float(self.samples_per_symbol / self.sample_rate)

        self._t = np.arange(self.samples_per_symbol, dtype=np.float64) / self.sample_rate
        k = self.bandwidth_hz / self.symbol_duration
        f0 = -self.bandwidth_hz / 2.0
        phase = 2.0 * np.pi * (f0 * self._t + 0.5 * k * self._t * self._t)
        self._up_chirp = np.exp(1j * phase).astype(np.complex64)

        ss = self.sync_system
        self.preamble_len = max(4, int(getattr(ss, "preamble_len", getattr(cfg, "CSS_PREAMBLE_LEN", 8))))
        self.sync_word = self._sanitize_sync_word(getattr(ss, "sync_word", getattr(cfg, "CSS_SYNC_WORD", None)))
        self._len_header_symbols = int(self.sync_system.header_symbol_count())
        self.max_payload_symbols = int(getattr(ss, "max_payload_symbols", getattr(cfg, "CSS_MAX_PAYLOAD_SYMBOLS", 4096)))
        self._max_cfo_hz = float(getattr(ss, "cfo_max_hz", getattr(cfg, "CSS_CFO_MAX_HZ", 25.0)))
        self._sync_symbol_tol = max(0, int(getattr(ss, "sync_symbol_tol", getattr(cfg, "CSS_SYNC_SYMBOL_TOL", 1))))
        self._rx_acq_keep_symbols = max(24, int(getattr(ss, "acq_keep_symbols", getattr(cfg, "CSS_RX_ACQ_KEEP_SYMBOLS", 96))))
        self._max_symbols_per_call = max(1, int(getattr(cfg, "CSS_MAX_SYMBOLS_PER_CALL", 8) or 8))
        self._acq_min_rms = max(0.0, float(getattr(cfg, "CSS_RX_ACQ_MIN_RMS", 0.0025) or 0.0))
        # Hang grace is counted in SAMPLES of received audio, not in calls:
        # under CPU load the RX worker queue-merges blocks, so one call can
        # span tens of seconds and a call-counted grace (20 calls) burned up
        # to ~300 s of post-QRT audio on searches in silence (measured
        # at load x2.5). 15 s of audio covers the measured ~12.3 s
        # a frame needs from the previous decode to re-acquisition, at any
        # block size.
        self._acq_hang_samples = max(0, int(float(getattr(cfg, "CSS_RX_ACQ_HANG_S", 15.0) or 0.0) * self.sample_rate))
        # Activity gate opens at open_factor x the tracked pre-AGC noise floor
        # (never below _acq_min_rms_pre). Measured against post-AGC audio the gate
        # could never close on a radio: the AGC lifts the band noise toward its
        # target, so acquisition ran on every block, fell behind real time
        # (0.9-1.6 s search per 0.256 s block), and the keep-window trim then
        # dropped the preamble before a lagging search could reach it.
        self._acq_open_factor = max(1.0, float(getattr(cfg, "CSS_RX_ACQ_OPEN_FACTOR", 2.0) or 1.0))
        # Noise floor = minimum ~64 ms slice RMS over roughly the last 30 s
        # of ALL received audio (collecting included), kept as a ring of
        # per-second minima. Digital silence counts as quiet (a silent wired
        # channel gives floor 0 and the absolute minimum below governs); a
        # long multi-frame transmission keeps its own floor fresh through
        # the quiet inter-frame gaps, which the slices always resolve (see
        # process_buffer).
        self._acq_floor_ring = [float("inf")] * 30
        self._acq_floor_ring_pos = 0
        self._acq_floor_sec_min = float("inf")
        self._acq_floor_sec_left = int(self.sample_rate)
        # CSS_RX_ACQ_MIN_RMS was calibrated against post-AGC audio; the gate now
        # judges pre-AGC level, so the absolute floor must allow for the gain
        # the AGC would have applied (old gate opened at min_rms / max_gain of
        # pre-AGC input) or quiet-but-clean wired-link signals go deaf.
        if bool(getattr(cfg, "CSS_RX_AGC_ENABLE", True)):
            _agc_max_gain = max(1.0, float(getattr(cfg, "CSS_RX_AGC_MAX_GAIN", 40.0) or 40.0))
        else:
            _agc_max_gain = 1.0
        self._acq_min_rms_pre = self._acq_min_rms / _agc_max_gain
        # One preamble search per this much NEW audio. A search costs more than
        # real time per block (see the CSS_ACQ_REFINE_SPAN_DIV note in config),
        # so searching on every block starves the worker: the audio queue
        # (AUDIO_QUEUE_MAX_BLOCKS) overflows and drops blocks MID-SIGNAL, which
        # breaks the very frame being searched for. Reproduced offline from a
        # live recording: full-rate search dropped 12-51 blocks and
        # decoded 4-character garbage; rate-limited search decodes clean. The
        # keep-window (12.3 s) minus the frame-search span (~6.7 s) leaves a
        # 5.6 s landing zone, so a 2 s cadence still gives >=2 attempts per frame.
        self._acq_attempt_interval = int(max(0.0, float(getattr(cfg, "CSS_ACQ_MIN_INTERVAL_S", 2.0) or 0.0)) * self.sample_rate)
        self._acq_attempt_wait = 0
        # Last successful decode, for suppressing repeated sync notices while
        # the frames of one chunked transmission arrive (CSS_TX_MAX_FRAME_CHARS).
        self._last_decode_time = 0.0
        self._last_decode_freq = 0.0
        self._acq_max_candidates = max(1, int(getattr(ss, "acq_max_candidates", getattr(cfg, "CSS_ACQ_MAX_CANDIDATES", 6))))
        self._acq_refine_span_div = max(2, int(getattr(ss, "acq_refine_span_div", getattr(cfg, "CSS_ACQ_REFINE_SPAN_DIV", 8))))
        self._acq_multi_chirp_k = max(2, min(self.preamble_len, int(getattr(ss, "acq_multi_chirp_k", getattr(cfg, "CSS_ACQ_MULTI_CHIRP_K", 4)))))
        self._acq_sync_search_range = max(0, int(getattr(ss, "acq_sync_search_range", getattr(cfg, "CSS_ACQ_SYNC_SEARCH_RANGE", 3))))
        self._acq_min_peak_ratio = max(0.0, float(getattr(ss, "acq_min_peak_ratio", getattr(cfg, "CSS_ACQ_MIN_PEAK_RATIO", 0.0))))
        self._acq_min_preamble_coherence = max(0.0, float(getattr(ss, "acq_min_preamble_coherence", getattr(cfg, "CSS_ACQ_MIN_PREAMBLE_COHERENCE", 0.0))))

        freq_offsets_cfg = getattr(ss, "acq_freq_offsets_hz", getattr(cfg, "CSS_ACQ_FREQ_OFFSETS_HZ", (0.0,)))
        offs: List[float] = []
        if isinstance(freq_offsets_cfg, (list, tuple)):
            for v in freq_offsets_cfg:
                try:
                    fv = float(v)
                except Exception:
                    continue
                if np.isfinite(fv):
                    offs.append(fv)
        else:
            try:
                fv = float(freq_offsets_cfg)
            except Exception:
                fv = float("nan")
            if np.isfinite(fv):
                offs = [fv]
        if not offs:
            offs = [0.0]
        self._acq_freq_offsets_hz = tuple(offs)

        self._cfo_track_enable = bool(getattr(ss, "cfo_track_enable", getattr(cfg, "CSS_CFO_TRACK_ENABLE", True)))
        self._cfo_track_interval = max(1, int(getattr(ss, "cfo_track_interval", getattr(cfg, "CSS_CFO_TRACK_INTERVAL", 2))))
        self._cfo_track_alpha = max(0.01, min(0.5, float(getattr(ss, "cfo_track_alpha", getattr(cfg, "CSS_CFO_TRACK_ALPHA", 0.20)))))
        # v133: sample-clock mismatch between the two sound cards (SFO). Read
        # at the wrong clock, every symbol is ppm*1e-6*N samples shorter or
        # longer than the N-sample window (230 ppm = 2.8 samples), so the
        # window slides off the symbols - 280 samples over a 100-symbol frame
        # - and the dechirped peak drifts with it by ppm*1e-6*M bins per
        # symbol (0.029 bin = 0.115 Hz at SF7), which the CFO tracker above
        # followed only up to ~50-100 ppm (digital sweep: 48 chars
        # failed from -50/+100 ppm, 20 chars from -100/+150). The clock
        # mismatch is measured once on the preamble (_estimate_sfo_from_
        # preamble) and the read cursor then advances N -/+ that drift per
        # symbol (whole samples, fractional carry), so the window stays on
        # the symbols and the peak does not drift. MAX_PPM clamps the
        # measurement; 0 = correction off (the pre-v133 path). Tried first
        # and DROPPED: a frequency ramp fed into the CFO instead of the
        # cursor (left the window sliding, and the tracker's residual on
        # data chirps then followed the timing offset instead: 48 chars at
        # -150 ppm ran 0.7 bin away) and an integrating tracker term (wound
        # up on the acquisition's static frequency error).
        self._sfo_max_ppm = max(0.0, float(getattr(ss, "sfo_max_ppm", getattr(cfg, "CSS_SFO_MAX_PPM", 600.0))))
        self._sfo_fit_max_rms = max(0.0, float(getattr(ss, "sfo_fit_max_rms", getattr(cfg, "CSS_SFO_FIT_MAX_RMS_BINS", 0.15))))
        # v134: two-pass fit - the preamble window is re-centred on the peak
        # before the slope is read (see _estimate_sfo_from_preamble).
        self._sfo_recentre = bool(getattr(ss, "sfo_recentre", getattr(cfg, "CSS_SFO_RECENTRE", True)))

        _bpf_cfg = getattr(cfg, "CSS_RX_BPF_ENABLE", None)
        if _bpf_cfg is not None:
            self._rx_bpf_enable = bool(_bpf_cfg)
        else:
            self._rx_bpf_enable = bool(getattr(ss, "rx_bpf_enable_default", False))
        self._rx_bpf_margin_hz = float(getattr(ss, "rx_bpf_margin_hz", getattr(cfg, "CSS_RX_BPF_MARGIN_HZ", 80.0)))
        self._rx_bpf_order = int(getattr(ss, "rx_bpf_order", getattr(cfg, "CSS_RX_BPF_ORDER", 4)))
        self._bpf_sos: Optional[np.ndarray] = None
        self._bpf_zi: Optional[np.ndarray] = None
        self._bpf_center_freq: float = 0.0
        self._rx_retry_timing_enable = bool(getattr(cfg, "CSS_RX_RETRY_TIMING_ENABLE", True))
        self._rx_retry_timing_steps = int(getattr(ss, "rx_retry_timing_steps", getattr(cfg, "CSS_RX_RETRY_TIMING_STEPS", 8)))
        self._rx_retry_freq_steps = int(getattr(ss, "rx_retry_freq_steps", getattr(cfg, "CSS_RX_RETRY_FREQ_STEPS", 5)))

        self._tx_freq: Optional[float] = None
        self._rx_freq: float = self.center_freq
        self._sync_callback = None
        self._synced = False

        self.rx_buffer = np.zeros(0, dtype=np.float32)
        self._rx_buffer_abs_start = 0
        self._rx_collecting = False
        self._rx_cfo_hz = 0.0
        self._rx_sfo_ppm = 0.0          # v133: clock mismatch measured on the preamble
        self._rx_sfo_cursor_acc = 0.0   # v133: fractional cursor drift carried between symbols

        self._rx_locked_freq = self._rx_freq
        self._rx_len_syms: List[int] = []
        self._rx_len_confs: List[float] = []
        self._rx_payload_syms: List[int] = []
        self._rx_payload_confs: List[float] = []
        self._rx_payload_spectra: List[np.ndarray] = []
        self._rx_payload_target: Optional[int] = None
        self._use_soft_conf: bool = True
        self._acq_activity_left = 0
        # v158: the activity gate below reports "signal present" to the sync
        # indicator (score 0.0) as soon as it opens - ~0.3 s into a
        # transmission - so the operator sees that audio is arriving during
        # the ~11 s the acquisition needs (42 symbols) before "OK SYNC".
        self._signal_shown = False
        self._signal_emit_left = 0
        self._acq_excludes: list = []
        self._acq_saved_buffer: Optional[np.ndarray] = None
        self._acq_saved_abs_start: int = 0
        self._acq_current_payload_start: int = -1
        self._acq_current_freq: float = 0.0

        self._carrier_cache: dict[float, np.ndarray] = {}
        # One entry only: acquisition refines every shortlist entry for a
        # frequency offset before moving to the next offset.
        self._refine_ref_fft: dict[tuple, np.ndarray] = {}
        self._dechirp_cache: dict[float, np.ndarray] = {}
        self._last_demod_mag: Optional[np.ndarray] = None
        self._use_analytic: bool = self.spreading_factor <= 6
        # v158: decimation factor of the preamble search (see _try_acquire);
        # must divide the samples per chip, else the search runs at full rate.
        self._acq_decimation = max(1, int(getattr(cfg, "CSS_ACQ_DECIMATION", 1) or 1))
        if self.samples_per_chip % self._acq_decimation:
            self._acq_decimation = 1
        # v159: the end-of-message mark the sender appends to its last frame
        # ("" = none); stripped from the decoded text, reported as
        # "message complete", and the receive window's line is ended.
        self._end_mark = str(getattr(cfg, "CSS_END_OF_MESSAGE_MARK", "") or "")
        self._last_message_complete = False
        # v160: live preview of the text being received.  After every
        # complete outer-interleave group the decoder runs on the symbols
        # collected so far (no CRC yet) and the payload bytes that group
        # completes are handed to the station, which shows them in blue; the
        # CRC-checked decode replaces them at frame end.  Config
        # CSS_PREVIEW_ENABLE = False keeps the old dots-only reception.
        self._preview_cb = None
        self._preview_group = 0
        if bool(getattr(cfg, "CSS_PREVIEW_ENABLE", True)):
            self._preview_group = int(getattr(ss, "preview_group_symbols", lambda: 0)())
        self._rx_preview_bytes = 0   # payload bytes handed out for this frame

        self._symbol_direction = 1
        self._calibrate_symbol_direction()

    def _sanitize_sync_word(self, sw) -> tuple[int, int]:
        if isinstance(sw, (list, tuple)) and len(sw) >= 2:
            return (int(sw[0]) % self.symbol_count, int(sw[1]) % self.symbol_count)
        return (self.symbol_count // 4, (3 * self.symbol_count) // 4)

    def _carrier_local(self, freq_hz: float, n_offset: int = 0) -> np.ndarray:
        n = np.arange(self.samples_per_symbol, dtype=np.float64) + float(n_offset)
        return np.exp(1j * 2.0 * np.pi * float(freq_hz) * n / self.sample_rate)

    def _sym_to_baseband(self, symbol: int) -> np.ndarray:
        shift = int((int(symbol) % self.symbol_count) * self.samples_per_chip)
        return np.roll(self._up_chirp, shift)

    def _symbol_to_samples(self, symbol: int, tx_freq_hz: float, n_offset: int = 0) -> np.ndarray:
        bb = self._sym_to_baseband(symbol)
        rf = np.real(bb * self._carrier_local(tx_freq_hz, n_offset=n_offset)).astype(np.float32)
        return rf

    def _demod_symbol_raw(self, chunk: np.ndarray, rx_freq_hz: float, cfo_hz: float = 0.0, abs_start: int = 0) -> int:
        x = np.asarray(chunk, dtype=np.float32)
        if len(x) != self.samples_per_symbol:
            if len(x) < self.samples_per_symbol:
                xx = np.zeros(self.samples_per_symbol, dtype=np.float32)
                xx[: len(x)] = x
                x = xx
            else:
                x = x[: self.samples_per_symbol]

        z = x.astype(np.complex64)
        if abs(cfo_hz) > 1e-12:
            n = np.arange(self.samples_per_symbol, dtype=np.float64) + float(abs_start)
            z = z * np.exp(-1j * 2.0 * np.pi * float(cfo_hz) * n / self.sample_rate).astype(np.complex64)

        de = z * np.conj(self._carrier_local_cached(rx_freq_hz)) * np.conj(self._up_chirp)
        chips = de[:: self.samples_per_chip]
        if len(chips) < self.symbol_count:
            cc = np.zeros(self.symbol_count, dtype=np.complex64)
            cc[: len(chips)] = chips
            chips = cc
        elif len(chips) > self.symbol_count:
            chips = chips[: self.symbol_count]
        X = np.fft.fft(chips, n=self.symbol_count)
        mag = np.abs(X)
        M = self.symbol_count
        k = int(np.argmax(mag))
        alpha = float(mag[(k - 1) % M])
        beta = float(mag[k])
        gamma = float(mag[(k + 1) % M])
        denom = alpha - 2.0 * beta + gamma
        if abs(denom) > 1e-12:
            delta = 0.5 * (alpha - gamma) / denom
            k = int(round(k + delta)) % M
        return k

    def _demod_symbol_frac(self, chunk: np.ndarray, rx_freq_hz: float,
                           cfo_hz: float = 0.0, abs_start: int = 0) -> float:
        """Demodulate returning fractional bin position (for CFO refinement).
        v158: a complex chunk (the decimated search) is taken as is."""
        x = np.asarray(chunk, dtype=np.complex64 if np.iscomplexobj(chunk) else np.float32)
        N = self.samples_per_symbol
        if len(x) != N:
            if len(x) < N:
                xx = np.zeros(N, dtype=x.dtype)
                xx[:len(x)] = x
                x = xx
            else:
                x = x[:N]
        z = x.astype(np.complex64)
        if abs(cfo_hz) > 1e-12:
            n = np.arange(N, dtype=np.float64) + float(abs_start)
            z = z * np.exp(-1j * 2.0 * np.pi * float(cfo_hz) * n / self.sample_rate).astype(np.complex64)
        de = z * np.conj(self._carrier_local_cached(rx_freq_hz)) * np.conj(self._up_chirp)
        chips = de[::self.samples_per_chip]
        M = self.symbol_count
        if len(chips) < M:
            cc = np.zeros(M, dtype=np.complex64)
            cc[:len(chips)] = chips
            chips = cc
        elif len(chips) > M:
            chips = chips[:M]
        X = np.fft.fft(chips, n=M)
        mag = np.abs(X)
        k = int(np.argmax(mag))
        alpha = float(mag[(k - 1) % M])
        beta = float(mag[k])
        gamma = float(mag[(k + 1) % M])
        denom = alpha - 2.0 * beta + gamma
        delta = 0.0
        if abs(denom) > 1e-12:
            delta = 0.5 * (alpha - gamma) / denom
        frac = float(k) + delta
        if self._symbol_direction < 0:
            frac = -frac
        half = float(M) / 2.0
        if frac > half:
            frac -= float(M)
        elif frac < -half:
            frac += float(M)
        return frac

    def _dechirp_spectrum(self, chunk: np.ndarray, rx_freq_hz: float,
                          cfo_hz: float = 0.0, abs_start: int = 0) -> np.ndarray:
        """v133: the complex M-point spectrum of one dechirped symbol window -
        the common front end of _estimate_residual_cfo and
        _estimate_sfo_from_preamble (same math as _demod_symbol_frac).
        v158: a complex chunk (the decimated search) is taken as is."""
        x = np.asarray(chunk, dtype=np.complex64 if np.iscomplexobj(chunk) else np.float32)
        N = self.samples_per_symbol
        if len(x) != N:
            if len(x) < N:
                xx = np.zeros(N, dtype=x.dtype)
                xx[:len(x)] = x
                x = xx
            else:
                x = x[:N]
        z = x.astype(np.complex64)
        if abs(cfo_hz) > 1e-12:
            n_arr = np.arange(N, dtype=np.float64) + float(abs_start)
            z = z * np.exp(-1j * 2.0 * np.pi * float(cfo_hz)
                           * n_arr / self.sample_rate).astype(np.complex64)
        de = (z * np.conj(self._carrier_local_cached(rx_freq_hz))
              * np.conj(self._up_chirp))
        chips = de[::self.samples_per_chip]
        M = self.symbol_count
        if len(chips) < M:
            cc = np.zeros(M, dtype=np.complex64)
            cc[:len(chips)] = chips
            chips = cc
        elif len(chips) > M:
            chips = chips[:M]
        return np.fft.fft(chips, n=M)

    @staticmethod
    def _peak_frac_jacobsen(X: np.ndarray) -> tuple[int, float]:
        """v133: peak bin and its fractional offset from the three COMPLEX bins
        around the magnitude maximum (Jacobsen's estimator), used for the
        PREAMBLE only. The chip decimation leaves a rectangular window, for
        which the magnitude parabola is heavily biased toward the integer bin
        - measured on the ideal signal: a true offset of 0.10 bin
        read 0.01, 0.30 read 0.09 - so no clock-drift slope could be fitted
        from it. Jacobsen reads the same offsets as 0.10 / 0.30 / 0.50 on the
        preamble's plain up-chirps. It is NOT used for the data-symbol
        residual: a data chirp wraps inside the window, and with the anchor's
        residual timing offset the two parts' phases make the complex-ratio
        estimate symbol-dependent (48 chars at +150 ppm: the tracker ran
        -3 Hz away on it); the parabola's bias hides exactly that. Sign as
        the parabola: positive = peak above bin k. Returns (k, delta), delta
        clipped to [-0.5, 0.5]."""
        M = len(X)
        k = int(np.argmax(np.abs(X)))
        Xm, X0, Xp = X[(k - 1) % M], X[k], X[(k + 1) % M]
        den = 2.0 * X0 - Xm - Xp
        delta = 0.0
        if abs(den) > 1e-12:
            delta = float(np.real((Xm - Xp) / den))
            delta = max(-0.5, min(0.5, delta))
        return k, delta

    def _estimate_residual_cfo(self, chunk: np.ndarray, rx_freq_hz: float,
                               cfo_hz: float, abs_start: int,
                               detected_sym: int = 0) -> float:
        """Estimate residual CFO in Hz from the sub-bin offset of the dechirped FFT peak.

        The sub-bin interpolation delta directly represents the fractional-bin
        frequency error; the detected symbol value is not needed. (v133 only
        moved the dechirp into _dechirp_spectrum; the magnitude parabola
        stays - see _peak_frac_jacobsen for why.)
        """
        X = self._dechirp_spectrum(chunk, rx_freq_hz, cfo_hz, abs_start)
        mag = np.abs(X)
        M = self.symbol_count
        k = int(np.argmax(mag))
        alpha = float(mag[(k - 1) % M])
        beta = float(mag[k])
        gamma = float(mag[(k + 1) % M])
        denom = alpha - 2.0 * beta + gamma
        delta = 0.0
        if abs(denom) > 1e-12:
            delta = 0.5 * (alpha - gamma) / denom
        bin_hz = self.bandwidth_hz / float(M)
        return delta * bin_hz

    def _demod_symbol(self, chunk: np.ndarray, rx_freq_hz: float, cfo_hz: float = 0.0, abs_start: int = 0) -> int:
        sym, _ = self._demod_symbol_conf(chunk, rx_freq_hz, cfo_hz=cfo_hz, abs_start=abs_start)
        return sym

    def _demod_symbol_conf(self, chunk: np.ndarray, rx_freq_hz: float,
                           cfo_hz: float = 0.0, abs_start: int = 0) -> tuple[int, float]:
        """Demodulate returning (symbol, confidence).

        Also stores the full FFT magnitude spectrum in self._last_demod_mag
        (remapped to symbol domain) for optional per-bit soft decoding.
        """
        x = np.asarray(chunk, dtype=np.float32)
        N = self.samples_per_symbol
        if len(x) != N:
            if len(x) < N:
                xx = np.zeros(N, dtype=np.float32)
                xx[:len(x)] = x
                x = xx
            else:
                x = x[:N]
        if self._use_analytic:
            z = hilbert(x).astype(np.complex64)
        else:
            z = x.astype(np.complex64)
        if abs(cfo_hz) > 1e-12:
            n_arr = np.arange(N, dtype=np.float64) + float(abs_start)
            z = z * np.exp(-1j * 2.0 * np.pi * float(cfo_hz) * n_arr / self.sample_rate).astype(np.complex64)
        de = z * np.conj(self._carrier_local_cached(rx_freq_hz)) * np.conj(self._up_chirp)
        M = self.symbol_count
        energy = self._dechirp_energy_spectrum(de)
        mag = np.sqrt(energy).astype(np.float32)
        k = int(np.argmax(mag))
        peak = float(mag[k])

        alpha = float(mag[(k - 1) % M])
        beta = peak
        gamma = float(mag[(k + 1) % M])
        denom = alpha - 2.0 * beta + gamma
        if abs(denom) > 1e-12:
            delta = 0.5 * (alpha - gamma) / denom
            k = int(round(k + delta)) % M

        mag_copy = mag.copy()
        for offset in (-2, -1, 0, 1, 2):
            mag_copy[(k + offset) % M] = 0.0
        remaining = mag_copy[mag_copy > 0]
        if len(remaining) > 2:
            noise_rms = float(np.sqrt(np.mean(remaining ** 2)))
            ratio = peak / noise_rms if noise_rms > 1e-12 else 100.0
        else:
            ratio = 100.0
        conf = max(0.05, min(1.0, 1.0 - 1.0 / ratio))

        if self._symbol_direction < 0:
            idx = (-k) % M
            spec = np.zeros(M, dtype=np.float32)
            for b in range(M):
                spec[(-b) % M] = float(mag[b])
            self._last_demod_mag = spec
        else:
            idx = k % M
            self._last_demod_mag = mag.astype(np.float32)
        return idx, conf

    def _demod_symbol_corrected(self, chunk: np.ndarray, rx_freq_hz: float,
                                cfo_hz: float = 0.0, abs_start: int = 0,
                                bin_corr: "np.ndarray | None" = None) -> int:
        """Demodulate with optional fractional-bin phase correction."""
        x = np.asarray(chunk, dtype=np.float32)
        N = self.samples_per_symbol
        if len(x) != N:
            if len(x) < N:
                xx = np.zeros(N, dtype=np.float32)
                xx[:len(x)] = x
                x = xx
            else:
                x = x[:N]
        z = x.astype(np.complex64)
        if abs(cfo_hz) > 1e-12:
            n = np.arange(N, dtype=np.float64) + float(abs_start)
            z = z * np.exp(-1j * 2.0 * np.pi * float(cfo_hz) * n / self.sample_rate).astype(np.complex64)
        de = z * np.conj(self._carrier_local_cached(rx_freq_hz)) * np.conj(self._up_chirp)
        chips = de[::self.samples_per_chip]
        M = self.symbol_count
        if len(chips) < M:
            cc = np.zeros(M, dtype=np.complex64)
            cc[:len(chips)] = chips
            chips = cc
        elif len(chips) > M:
            chips = chips[:M]
        if bin_corr is not None:
            chips = chips * bin_corr
        X = np.fft.fft(chips, n=M)
        mag = np.abs(X)
        k = int(np.argmax(mag))
        alpha = float(mag[(k - 1) % M])
        beta = float(mag[k])
        gamma = float(mag[(k + 1) % M])
        denom = alpha - 2.0 * beta + gamma
        if abs(denom) > 1e-12:
            delta = 0.5 * (alpha - gamma) / denom
            k = int(round(k + delta)) % M
        if self._symbol_direction < 0:
            return (-k) % M
        return k % M

    def _demod_symbol_full(self, chunk: np.ndarray, rx_freq_hz: float, cfo_hz: float = 0.0, abs_start: int = 0) -> tuple[int, complex]:
        """Demodulate symbol returning (symbol_index, peak_fft_complex) for CFO tracking."""
        x = np.asarray(chunk, dtype=np.float32)
        N = self.samples_per_symbol
        if len(x) != N:
            if len(x) < N:
                xx = np.zeros(N, dtype=np.float32)
                xx[: len(x)] = x
                x = xx
            else:
                x = x[:N]
        z = x.astype(np.complex64)
        if abs(cfo_hz) > 1e-12:
            n = np.arange(N, dtype=np.float64) + float(abs_start)
            z = z * np.exp(-1j * 2.0 * np.pi * float(cfo_hz) * n / self.sample_rate).astype(np.complex64)
        de = z * np.conj(self._carrier_local_cached(rx_freq_hz)) * np.conj(self._up_chirp)
        chips = de[:: self.samples_per_chip]
        M = self.symbol_count
        if len(chips) < M:
            cc = np.zeros(M, dtype=np.complex64)
            cc[: len(chips)] = chips
            chips = cc
        elif len(chips) > M:
            chips = chips[:M]
        X = np.fft.fft(chips, n=M)
        idx = int(np.argmax(np.abs(X)) % M)
        peak_val = complex(X[idx])
        if self._symbol_direction < 0:
            return (-idx) % M, peak_val
        return idx % M, peak_val

    def _calibrate_symbol_direction(self) -> None:
        tests = [1, 5, max(1, self.symbol_count // 3)]
        direct_hits = 0
        reverse_hits = 0
        for sym in tests:
            y = self._symbol_to_samples(sym, self.center_freq, n_offset=0)
            got = self._demod_symbol_raw(y, self.center_freq) % self.symbol_count
            if got == sym:
                direct_hits += 1
            if got == ((-sym) % self.symbol_count):
                reverse_hits += 1
        self._symbol_direction = -1 if reverse_hits > direct_hits else 1

    def _design_bpf(self, center_hz: float) -> Tuple[np.ndarray, np.ndarray]:
        """Design a bandpass Butterworth filter centered on the CSS signal band."""
        margin = self._rx_bpf_margin_hz
        lo = max(30.0, center_hz - self.bandwidth_hz / 2.0 - margin)
        hi = min(self.sample_rate / 2.0 - 30.0, center_hz + self.bandwidth_hz / 2.0 + margin)
        nyq = self.sample_rate / 2.0
        sos = butter(self._rx_bpf_order, [lo / nyq, hi / nyq], btype='band', output='sos')
        zi = np.zeros((sos.shape[0], 2), dtype=np.float64)
        return sos, zi

    def _apply_bpf(self, x: np.ndarray, center_hz: float) -> np.ndarray:
        """Apply streaming bandpass filter, redesigning if center freq changed."""
        if self._bpf_sos is None or abs(center_hz - self._bpf_center_freq) > 5.0:
            self._bpf_sos, self._bpf_zi = self._design_bpf(center_hz)
            self._bpf_center_freq = center_hz
        y, self._bpf_zi = sosfilt(self._bpf_sos, x.astype(np.float64), zi=self._bpf_zi)
        return y.astype(np.float32)

    def _dechirp_energy_spectrum(self, de: np.ndarray) -> np.ndarray:
        """Non-coherent accumulation over chip offsets for improved detection.

        Computes M-point FFTs for each of spc chip offsets and sums
        the squared magnitudes, yielding ~6 dB effective gain at low SNR.
        """
        M = self.symbol_count
        spc = self.samples_per_chip
        N = M * spc
        if len(de) < N:
            tmp = np.zeros(N, dtype=np.complex64)
            tmp[:len(de)] = de
            de = tmp
        elif len(de) > N:
            de = de[:N]
        matrix = de.reshape(M, spc)
        X_all = np.fft.fft(matrix, n=M, axis=0)
        return np.sum(np.abs(X_all) ** 2, axis=1)

    def _carrier_local_cached(self, freq_hz: float) -> np.ndarray:
        """Cached version of _carrier_local for common frequencies."""
        key = round(freq_hz, 4)
        if key not in self._carrier_cache:
            self._carrier_cache[key] = self._carrier_local(freq_hz).astype(np.complex64)
            if len(self._carrier_cache) > 64:
                oldest = next(iter(self._carrier_cache))
                del self._carrier_cache[oldest]
        return self._carrier_cache[key]

    def _dechirp_ref(self, rx_freq_hz: float) -> np.ndarray:
        """Precomputed conjugate(carrier) * conjugate(up_chirp) for demodulation."""
        key = round(rx_freq_hz, 4)
        if key not in self._dechirp_cache:
            self._dechirp_cache[key] = (
                np.conj(self._carrier_local_cached(rx_freq_hz)) * np.conj(self._up_chirp)
            )
            if len(self._dechirp_cache) > 64:
                oldest = next(iter(self._dechirp_cache))
                del self._dechirp_cache[oldest]
        return self._dechirp_cache[key]

    def _demod_symbols_batch(self, audio: np.ndarray, rx_freq_hz: float,
                             cfo_hz: float = 0.0, abs_start: int = 0,
                             count: int = -1,
                             analytic: Optional[np.ndarray] = None) -> Tuple[List[int], List[float]]:
        """Demodulate multiple consecutive symbols in one vectorized pass.

        analytic (v158): the analytic signal of `audio` already computed by
        the caller (_try_acquire takes ONE hilbert of the whole rx buffer per
        attempt instead of one per slot - 7004 calls, 3.8 s of a 15-s
        acquisition).  Sliced per slot exactly as the per-slot
        hilbert was; the only difference is the absence of the per-slot edge
        transient, which the integrating demod averages away."""
        N = self.samples_per_symbol
        M = self.symbol_count
        spc = self.samples_per_chip
        if count < 0:
            count = len(audio) // N
        if count <= 0:
            return [], []

        dechirp = self._dechirp_ref(rx_freq_hz)

        use_ht = self._use_analytic
        segs = np.empty((count, N), dtype=np.complex64)
        for i in range(count):
            s = audio[i * N:(i + 1) * N]
            if len(s) < N:
                tmp = np.zeros(N, dtype=np.float32)
                tmp[:len(s)] = s
                s = tmp
            if analytic is not None:
                a = analytic[i * N:(i + 1) * N]
                if len(a) < N:
                    tmp = np.zeros(N, dtype=np.complex64)
                    tmp[:len(a)] = a
                    a = tmp
                segs[i] = a
            elif use_ht:
                segs[i] = hilbert(s).astype(np.complex64)
            else:
                segs[i] = np.asarray(s, dtype=np.complex64)

        if abs(cfo_hz) > 1e-12:
            n_arr = np.arange(N, dtype=np.float64)
            for i in range(count):
                a = float(abs_start + i * N)
                phase = np.exp(-1j * 2.0 * np.pi * cfo_hz * (n_arr + a) / self.sample_rate).astype(np.complex64)
                segs[i] *= phase

        de = segs * dechirp[np.newaxis, :]
        de_r = de[:, :M * spc].reshape(count, M, spc)
        X_all = np.fft.fft(de_r, n=M, axis=1)
        energy = np.sum(np.abs(X_all) ** 2, axis=2)
        mag = np.sqrt(energy)
        raw_peaks = np.argmax(mag, axis=1)

        syms = []
        confs = []
        for i in range(count):
            k = int(raw_peaks[i])
            peak = float(mag[i, k])
            alpha = float(mag[i, (k - 1) % M])
            beta = peak
            gamma = float(mag[i, (k + 1) % M])
            denom = alpha - 2.0 * beta + gamma
            if abs(denom) > 1e-12:
                delta = 0.5 * (alpha - gamma) / denom
                k = int(round(k + delta)) % M

            mag_copy = mag[i].copy()
            for off in (-2, -1, 0, 1, 2):
                mag_copy[(k + off) % M] = 0.0
            remaining = mag_copy[mag_copy > 0]
            if len(remaining) > 2:
                noise_rms = float(np.sqrt(np.mean(remaining ** 2)))
                ratio = peak / noise_rms if noise_rms > 1e-12 else 100.0
            else:
                ratio = 100.0
            conf = max(0.05, min(1.0, 1.0 - 1.0 / ratio))

            idx = (-k) % M if self._symbol_direction < 0 else k % M
            syms.append(idx)
            confs.append(conf)

        return syms, confs

    def _demod_symbols_batch_spectra(self, audio: np.ndarray, rx_freq_hz: float,
                                      cfo_hz: float = 0.0, abs_start: int = 0,
                                      count: int = -1) -> Tuple[List[int], List[float], List[np.ndarray]]:
        """Demodulate returning symbols, confidences, and full FFT magnitude spectra.

        Each spectrum is a length-M array of FFT bin magnitudes, enabling
        per-bit soft decoding downstream.
        """
        N = self.samples_per_symbol
        M = self.symbol_count
        spc = self.samples_per_chip
        if count < 0:
            count = len(audio) // N
        if count <= 0:
            return [], [], []

        dechirp = self._dechirp_ref(rx_freq_hz)

        use_ht = self._use_analytic
        segs = np.empty((count, N), dtype=np.complex64)
        for i in range(count):
            s = audio[i * N:(i + 1) * N]
            if len(s) < N:
                tmp = np.zeros(N, dtype=np.float32)
                tmp[:len(s)] = s
                s = tmp
            if use_ht:
                segs[i] = hilbert(s).astype(np.complex64)
            else:
                segs[i] = np.asarray(s, dtype=np.complex64)

        if abs(cfo_hz) > 1e-12:
            n_arr = np.arange(N, dtype=np.float64)
            for i in range(count):
                a = float(abs_start + i * N)
                phase = np.exp(-1j * 2.0 * np.pi * cfo_hz * (n_arr + a) / self.sample_rate).astype(np.complex64)
                segs[i] *= phase

        de = segs * dechirp[np.newaxis, :]
        de_r = de[:, :M * spc].reshape(count, M, spc)
        X_all = np.fft.fft(de_r, n=M, axis=1)
        energy = np.sum(np.abs(X_all) ** 2, axis=2)
        mag = np.sqrt(energy)
        raw_peaks = np.argmax(mag, axis=1)

        syms = []
        confs = []
        spectra = []
        for i in range(count):
            k = int(raw_peaks[i])
            peak = float(mag[i, k])
            alpha = float(mag[i, (k - 1) % M])
            beta = peak
            gamma = float(mag[i, (k + 1) % M])
            denom = alpha - 2.0 * beta + gamma
            if abs(denom) > 1e-12:
                delta = 0.5 * (alpha - gamma) / denom
                k = int(round(k + delta)) % M

            mag_copy = mag[i].copy()
            for off in (-2, -1, 0, 1, 2):
                mag_copy[(k + off) % M] = 0.0
            remaining = mag_copy[mag_copy > 0]
            if len(remaining) > 2:
                noise_rms = float(np.sqrt(np.mean(remaining ** 2)))
                ratio = peak / noise_rms if noise_rms > 1e-12 else 100.0
            else:
                ratio = 100.0
            conf = max(0.05, min(1.0, 1.0 - 1.0 / ratio))

            idx = (-k) % M if self._symbol_direction < 0 else k % M
            syms.append(idx)
            confs.append(conf)

            if self._symbol_direction < 0:
                spec = np.zeros(M, dtype=np.float32)
                for b in range(M):
                    spec[(-b) % M] = float(mag[i, b])
                spectra.append(spec)
            else:
                spectra.append(mag[i].astype(np.float32))

        return syms, confs, spectra

    def _preamble_ref(self, rx_freq_hz: float) -> np.ndarray:
        return self._up_chirp * self._carrier_local_cached(rx_freq_hz)

    def _corr_energy(self, rx_seg: np.ndarray, ref: np.ndarray) -> tuple[complex, float]:
        c = np.vdot(ref, np.asarray(rx_seg, dtype=np.complex64))
        return c, float(np.abs(c) ** 2)

    def _find_preamble_candidates_fft(
        self, RX_F: np.ndarray, M_fft: int, L: int, hop: int, rx_freq_hz: float,
        max_candidates: int = 4, min_peak_ratio: float = 0.0,
    ) -> List[int]:
        """FFT-based candidate search reusing precomputed RX_F.

        When *min_peak_ratio* > 1 the candidates are filtered so that only
        those whose multi-chirp energy exceeds ``min_peak_ratio * median``
        are kept.  This suppresses noise-induced false candidates without
        affecting genuine preamble peaks which sit well above the median.
        """
        N = self.samples_per_symbol
        K = self._acq_multi_chirp_k
        need = K * N
        if L < need:
            if L < N:
                return []
            K = 1
            need = N
        ref = self._preamble_ref(rx_freq_hz)
        REF_F = np.conj(np.fft.fft(ref, n=M_fft))
        corr_full = np.fft.ifft(RX_F * REF_F)

        H = max(1, int(hop))
        positions = np.arange(0, L - need + 1, H)
        if len(positions) == 0:
            return []
        energy = np.zeros(len(positions), dtype=np.float64)
        for k in range(K):
            energy += np.abs(corr_full[positions + k * N]) ** 2

        top_count = max(1, int(max_candidates))
        # Two grid points closer together than the refinement span refine to
        # the SAME start, so on the fine grid v76 introduced the shortlist
        # would otherwise fill up with neighbours of one peak - more work for
        # less information.  Keep only the strongest position within each
        # span.  At the old hop of N//8 the span is one grid step and this
        # reduces to the previous plain top-N.
        suppress = max(1, (N // self._acq_refine_span_div) // H)
        if len(positions) <= top_count and suppress <= 1:
            top_idx = np.argsort(energy)[::-1]
        elif suppress <= 1:
            top_idx = np.argpartition(energy, -top_count)[-top_count:]
            top_idx = top_idx[np.argsort(energy[top_idx])[::-1]]
        else:
            picked: List[int] = []
            for i in np.argsort(energy)[::-1]:
                if len(picked) >= top_count:
                    break
                idx = int(i)
                if all(abs(idx - p) >= suppress for p in picked):
                    picked.append(idx)
            top_idx = np.asarray(picked, dtype=np.intp)

        if min_peak_ratio > 1.0 and len(energy) > 1:
            median_e = float(np.median(energy))
            if median_e > 0:
                threshold_e = min_peak_ratio * median_e
                filtered = [i for i in top_idx if energy[i] >= threshold_e]
                if filtered:
                    top_idx = np.array(filtered, dtype=top_idx.dtype)

        out = [int(positions[i]) for i in top_idx]
        for n in (0, N):
            if n <= L - need and n not in out:
                out.append(n)
        return out

    def _refine_start(self, rx: np.ndarray, n0: int, span: int, rx_freq_hz: float) -> tuple[int, float]:
        N = self.samples_per_symbol
        ref = self._preamble_ref(rx_freq_hz)
        n_min = max(0, int(n0) - int(span))
        n_max = min(len(rx) - N, int(n0) + int(span))
        if n_max < n_min:
            return int(n0), 0.0
        seg = np.asarray(rx[n_min : n_max + N], dtype=np.complex64)
        seg_len = len(seg)
        M_fft = 1
        while M_fft < seg_len + N:
            M_fft <<= 1
        SEG_F = np.fft.fft(seg, n=M_fft)
        # The reference transform depends only on the frequency and the FFT
        # length, and refinement runs once per shortlist entry per frequency
        # offset - recomputing it was a third of the refinement cost.
        key = (round(float(rx_freq_hz), 3), M_fft)
        REF_F = self._refine_ref_fft.get(key)
        if REF_F is None:
            REF_F = np.conj(np.fft.fft(ref, n=M_fft))
            self._refine_ref_fft.clear()
            self._refine_ref_fft[key] = REF_F
        corr = np.fft.ifft(SEG_F * REF_F)
        num_pos = n_max - n_min + 1
        energy = np.abs(corr[:num_pos]) ** 2
        best_idx = int(np.argmax(energy))
        return n_min + best_idx, float(energy[best_idx])

    def _estimate_cfo_from_preamble(self, rx: np.ndarray, start: int, K: int, rx_freq_hz: float) -> float:
        N = self.samples_per_symbol
        ref = self._preamble_ref(rx_freq_hz).astype(np.complex64)
        K_int = max(1, int(K))
        L = len(rx)
        s = int(start)

        valid = 0
        for i in range(K_int):
            if s + i * N + N > L:
                break
            valid += 1
        if valid < 2:
            return 0.0

        segs = np.empty((valid, N), dtype=np.complex64)
        for i in range(valid):
            segs[i] = rx[s + i * N:s + i * N + N]

        cc = np.sum(segs * np.conj(ref)[np.newaxis, :], axis=1).astype(np.complex128)
        prod = np.sum(cc[1:] * np.conj(cc[:-1]))
        dphi = float(np.angle(prod))
        f = dphi / (2.0 * np.pi * self.symbol_duration)
        if not np.isfinite(f):
            return 0.0
        return float(max(-self._max_cfo_hz, min(self._max_cfo_hz, f)))

    def _estimate_sfo_from_preamble(self, rx: np.ndarray, start: int, P: int,
                                    rx_freq_hz: float, cfo_hz: float) -> float:
        """v133: the sample-clock mismatch, in ppm, measured on the preamble.

        The P preamble slots are identical up-chirps (symbol 0), so their
        dechirped peak sits at bin 0 - and with a sample-clock offset between
        the two sound cards it drifts linearly, ppm*1e-6*M bins per symbol
        (230 ppm = 0.029 bin at SF7). A straight-line fit through the P
        fractional peak positions (Jacobsen, see _peak_frac_jacobsen) gives
        that slope; positive = the received symbols are SHORTER than the
        N-sample window (the recording lost samples). Returns 0.0 when fewer
        than 4 whole slots are available; clamped to +-CSS_SFO_MAX_PPM.

        v134: the fit is made TWICE. Jacobsen's reading is not linear in the
        peak's true fractional position on the chip-decimated rectangular
        window (ideal signal: true 0.10 / 0.20 / 0.30 / 0.40 /
        0.50 bin read 0.127 / 0.272 / 0.310 / 0.450 / 0.523), so the 0.035-
        bin drift of a 25 ppm preamble is stretched or even REVERSED by where
        the acquisition happened to leave the peak: on the noise-free signal
        the single pass read +47 ppm at 0.3 bin and -40 at 0.4-0.5 bin for a
        true +25. On the air (CODEC pair, true +-25 ppm) 4 of 42
        frames acquired with the peak at +0.3..+0.47 bin, read -8..-59 ppm,
        misread their tail symbols (30 ppm over 166 symbols = 0.64 chip) and
        were rescued by the CRC-fail retry. The first pass therefore only
        measures the MEAN position; the window is moved by
        -round(mean * samples_per_chip) samples (one chip = one bin) so the
        peak sits near bin 0, where the reading is close to linear, and the
        slope comes from the second pass (ideal signal: +22..+29 ppm at every
        offset for a true +25). The multipath gate is applied to both passes.
        CSS_SFO_RECENTRE = False keeps the single v133 pass.
        """
        N = self.samples_per_symbol
        M = self.symbol_count
        spc = self.samples_per_chip

        def _fit(s0: int):
            ks: list[float] = []
            fr: list[float] = []
            for k in range(int(P)):
                s = s0 + k * N
                if s < 0 or s + N > len(rx):
                    continue
                X = self._dechirp_spectrum(rx[s:s + N], rx_freq_hz, cfo_hz,
                                           self._rx_buffer_abs_start + s)
                kb, d = self._peak_frac_jacobsen(X)
                f = float(kb) + d
                if f > M / 2.0:
                    f -= float(M)
                ks.append(float(k))
                fr.append(float(f))
            if len(ks) < 4:
                return None
            ka = np.asarray(ks)
            fa = np.asarray(fr)
            coef = np.polyfit(ka, fa, 1)
            slope = float(coef[0])                               # bins per symbol
            resid = fa - np.polyval(coef, ka)
            rms = float(np.sqrt(np.mean(resid * resid)))
            # A peak that climbs by s bins per symbol means the window starts
            # s * samples_per_chip samples later on each symbol, i.e. the
            # symbols are that much shorter than N:
            # ppm = s * spc / N * 1e6 = s * 1e6 / M.
            return fr, slope, rms, slope * 1e6 / float(M)

        res = _fit(int(start))
        if res is None:
            return 0.0
        fr, slope, rms, ppm = res
        peaks = " ".join(f"{v:+.3f}" for v in fr)
        # Multipath guard: under Watterson fading the preamble peak jumps
        # between the paths (poor/16 dB, seed 1: -1.0 .. +0.5 bin from slot
        # to slot, rms 0.5) and a line through that is a fiction - +110..+265
        # ppm read on a 0 ppm signal. A genuine clock mismatch is a straight
        # line (rms <= 0.04 bin at 230 ppm, ~0.1 at 500). No fit, no
        # correction - the pre-v133 behaviour.
        if rms > self._sfo_fit_max_rms:
            self._log("SFO", f"preamble peaks {peaks} -> {ppm:+.0f} ppm REJECTED "
                      f"(fit rms {rms:.3f} bin > {self._sfo_fit_max_rms:.2f}: "
                      f"multipath, correction off)")
            return 0.0
        if self._sfo_recentre:
            mean = float(np.mean(fr))
            shift = int(round(mean * spc))
            res2 = _fit(int(start) - shift) if shift != 0 else None
            if res2 is not None:
                fr2, slope2, rms2, ppm2 = res2
                peaks2 = " ".join(f"{v:+.3f}" for v in fr2)
                if rms2 > self._sfo_fit_max_rms:
                    self._log("SFO", f"preamble peaks {peaks} -> {ppm:+.0f} ppm, window "
                              f"re-centred by {-shift:+d} samples -> {ppm2:+.0f} ppm "
                              f"REJECTED (fit rms {rms2:.3f} bin > "
                              f"{self._sfo_fit_max_rms:.2f}: multipath, correction off)")
                    return 0.0
                self._log("SFO", f"preamble peaks {peaks} -> {ppm:+.0f} ppm (fit rms "
                          f"{rms:.3f} bin, mean {mean:+.3f} bin): window re-centred by "
                          f"{-shift:+d} samples")
                self._log("SFO", f"preamble peaks {peaks2} -> {slope2:+.4f} bin/sym = "
                          f"{ppm2:+.0f} ppm (fit rms {rms2:.3f} bin)")
                return float(max(-self._sfo_max_ppm, min(self._sfo_max_ppm, ppm2)))
        self._log("SFO", f"preamble peaks {peaks} -> {slope:+.4f} bin/sym = "
                  f"{ppm:+.0f} ppm (fit rms {rms:.3f} bin)")
        return float(max(-self._sfo_max_ppm, min(self._sfo_max_ppm, ppm)))

    def _preamble_coherence(self, rx: np.ndarray, start: int, count: int,
                            rx_freq_hz: float, cfo_hz: float = 0.0) -> float:
        """Ratio of coherent to incoherent correlation magnitude over *count*
        consecutive preamble chirps.

        Returns a value in [0, 1].  A genuine preamble with correct CFO
        yields ~1.0; uncorrelated noise yields ~1/sqrt(count).
        """
        N = self.samples_per_symbol
        L = len(rx)
        s = int(start)
        cnt = int(count)

        if s < 0:
            cnt += s // N
            s -= (s // N) * N
        valid = min(cnt, max(0, (L - s) // N))
        if valid < 2:
            return 0.0

        end = s + valid * N
        flat = np.asarray(rx[s:end], dtype=np.complex64)
        segs = flat.reshape(valid, N)

        ref_conj = np.conj(self._preamble_ref(rx_freq_hz).astype(np.complex64))

        if abs(cfo_hz) > 1e-12:
            # exp(j*b*(offset_i + n_j)) factors into exp(j*b*offset_i) *
            # exp(j*b*n_j), so the ramp costs N exponentials instead of
            # valid*N.  Acquisition calls this once per shortlist entry per
            # frequency offset, where the full matrix was the single largest
            # cost in the whole search.
            n_base = np.arange(N, dtype=np.float64)
            abs0 = float(self._rx_buffer_abs_start + s)
            offsets = abs0 + np.arange(valid, dtype=np.float64) * N
            phase_base = -2.0 * np.pi * cfo_hz / self.sample_rate
            ramp = np.exp(1j * phase_base * n_base).astype(np.complex64)
            row = np.exp(1j * phase_base * offsets).astype(np.complex64)
            corrs = np.dot(segs * ramp[np.newaxis, :], ref_conj) * row
        else:
            corrs = np.dot(segs, ref_conj)
        coherent_mag = float(np.abs(np.sum(corrs)))
        incoherent_mag = float(np.sum(np.abs(corrs)))
        if incoherent_mag < 1e-30:
            return 0.0
        return coherent_mag / incoherent_mag

    def _verify_sync_word(self, rx: np.ndarray, start_after_preamble: int, f_cfo_hz: float, rx_freq_hz: float) -> bool:
        N = self.samples_per_symbol
        M = self.symbol_count
        for i, expected in enumerate(self.sync_word):
            off = int(start_after_preamble) + i * N
            seg = rx[off : off + N]
            if len(seg) < N:
                return False
            m = self._demod_symbol(seg, rx_freq_hz, cfo_hz=f_cfo_hz, abs_start=self._rx_buffer_abs_start + off)
            exp = int(expected) % M
            got = int(m) % M
            d = min((got - exp) % M, (exp - got) % M)
            if d > self._sync_symbol_tol:
                return False
        return True

    def _try_acquire(self, excludes: Optional[list] = None) -> Optional[dict]:
        """v158: the preamble search on the complex baseband around _rx_freq,
        decimated by CSS_ACQ_DECIMATION (12: 48 kHz -> 4 kHz, 8 samples per
        chip).  _search_preamble runs unchanged on a shallow copy of this
        modem whose rate-dependent attributes are the decimated ones, so
        every per-sample step (candidate FFT, refine, CFO, coherence,
        sync-word batch demod, fine search) costs 12x less.  The decimated
        anchor is exact to +-D/2 samples; the matched filter at the full rate
        then settles the frame start.  The clock mismatch (v133/v134 fit) is
        taken from the decimated preamble too: one sample per chip of the
        lowpassed baseband reads the peak positions with less noise than one
        sample per chip of the raw real signal (a recording from a -230 ppm
        sound-card pair: -178 ppm vs -162 at the full rate, the frame decodes from -160
        down), and the fit's window is the same M-chip rectangle at either
        rate.  excludes are (payload_start, freq) in full-rate samples and
        absolute Hz, as process_buffer keeps them."""
        D = self._acq_decimation
        if D <= 1:
            return self._search_preamble(excludes)
        t0 = time.perf_counter()
        fs = self.sample_rate
        n = np.arange(len(self.rx_buffer), dtype=np.float64)
        bb = self.rx_buffer * np.exp(-2j * np.pi * float(self._rx_freq) * n / fs)
        v = copy.copy(self)
        v.rx_buffer = resample_poly(bb.astype(np.complex64), 1, D).astype(np.complex64)
        v._rx_buffer_abs_start = self._rx_buffer_abs_start // D
        v._rx_freq = 0.0
        v.sample_rate = fs / D
        v.samples_per_chip = self.samples_per_chip // D
        v.samples_per_symbol = self.samples_per_symbol // D
        v._t = self._t[::D]
        v._up_chirp = self._up_chirp[::D]
        v._use_analytic = False
        v._carrier_cache = {}
        v._dechirp_cache = {}
        v._refine_ref_fft = {}
        v._log = lambda tag, msg: self._log(tag, f"/{D} {msg}")
        ex = None
        if excludes:
            ex = [(int(ps) // D, float(f) - float(self._rx_freq)) for ps, f in excludes]
        res = v._search_preamble(ex)
        if res is None:
            return None
        freq = float(self._rx_freq) + float(res["rx_freq_hz"])
        f_cfo = float(res["f_cfo_hz"])
        start, _ = self._refine_start(self.rx_buffer, int(res["start"]) * D, span=D, rx_freq_hz=freq)
        payload_start = start + (int(res["payload_start"]) - int(res["start"])) * D
        self._log("ACQ", f"decimated /{D}: start={start} payload_start={payload_start} "
                  f"freq={freq:.2f} cfo={f_cfo:+.2f} clock={res['sfo_ppm']:+.0f}ppm "
                  f"({time.perf_counter() - t0:.2f} s)")
        return {
            "start": int(start),
            "payload_start": int(payload_start),
            "f_cfo_hz": f_cfo,
            "rx_freq_hz": freq,
            "sfo_ppm": float(res["sfo_ppm"]),
        }

    def _search_preamble(self, excludes: Optional[list] = None) -> Optional[dict]:
        N = self.samples_per_symbol
        M = self.symbol_count
        R = self._acq_sync_search_range
        K = self._acq_multi_chirp_k
        P = self.preamble_len
        sw_syms = len(self.sync_word)
        need_syms = P + R + sw_syms + self._len_header_symbols + 1
        L = len(self.rx_buffer)
        if L < need_syms * N:
            return None

        # The matched filter for one chirp has a peak only
        # sample_rate / bandwidth_hz samples wide - 96 samples at 48 kHz and
        # 500 Hz, measured -3 dB width 86.  Until v76 the candidate grid was
        # N // 8 = 1536 samples, so it stepped straight over that peak: the
        # preamble reached the shortlist only when the frame happened to
        # start near a grid point.  The grid phase never changes during a
        # run either - the RX buffer is trimmed to whole symbols and the old
        # hop divided N - so an unlucky frame start could never be acquired,
        # no matter how many blocks arrived.  Sample the peak at least twice.
        hop = max(1, int(self.sample_rate / self.bandwidth_hz) // 2)
        refine_span = max(1, N // self._acq_refine_span_div)
        sw_off_min = max(1, K - R)
        sw_off_max = P + R

        rx_c = np.asarray(self.rx_buffer, dtype=np.complex64)
        M_fft = 1
        while M_fft < L + N:
            M_fft <<= 1
        RX_F = np.fft.fft(rx_c, n=M_fft)
        # v158: the analytic signal once per attempt (see _demod_symbols_batch)
        rx_a = hilbert(self.rx_buffer).astype(np.complex64) if self._use_analytic else None

        best_result: Optional[dict] = None
        best_score = float("inf")
        # v158: config CSS_ACQ_EARLY_EXIT_DIST, default 0 = the search runs to
        # the end (was the constant 0.002, which never fired on the air).
        # 0.25 cut a successful acquisition from 13 s to 0.5 s but broke
        # +400 ppm in the clock-drift test - see config.py.
        _EARLY_EXIT_DIST = float(getattr(self.config, "CSS_ACQ_EARLY_EXIT_DIST", 0.0) or 0.0)
        # v158: the decimated search (see _try_acquire) hands this method a
        # complex baseband buffer - already analytic, no hilbert.
        if rx_a is None and np.iscomplexobj(self.rx_buffer):
            rx_a = self.rx_buffer

        for f_off in self._acq_freq_offsets_hz:
            if _EARLY_EXIT_DIST > 0.0 and best_score < _EARLY_EXIT_DIST:
                break
            rx_freq_hz = float(self._rx_freq + f_off)
            cands = self._find_preamble_candidates_fft(
                RX_F, M_fft, L,
                hop=hop,
                rx_freq_hz=rx_freq_hz,
                max_candidates=self._acq_max_candidates,
                min_peak_ratio=self._acq_min_peak_ratio,
            )
            if not cands:
                continue

            for n0 in cands:
                if _EARLY_EXIT_DIST > 0.0 and best_score < _EARLY_EXIT_DIST:
                    break
                start, _score = self._refine_start(self.rx_buffer, n0, span=refine_span, rx_freq_hz=rx_freq_hz)
                f_est = self._estimate_cfo_from_preamble(self.rx_buffer, start, P, rx_freq_hz=rx_freq_hz)

                if self._acq_min_preamble_coherence > 0.0:
                    coh = self._preamble_coherence(
                        self.rx_buffer, start, P, rx_freq_hz, cfo_hz=f_est,
                    )
                    if coh < self._acq_min_preamble_coherence:
                        continue

                cfo_try = [f_est, 0.0]
                if abs(f_est) > 0.5:
                    cfo_try.append(-f_est)
                seen: set[float] = set()
                cfo_sorted: list[float] = []
                for f in cfo_try:
                    fv = round(float(max(-self._max_cfo_hz, min(self._max_cfo_hz, f))), 3)
                    if fv not in seen:
                        seen.add(fv)
                        cfo_sorted.append(fv)

                sap_list: list[int] = []
                for sw_off in range(sw_off_min, sw_off_max + 1):
                    sap = start + sw_off * N
                    if sap < 0 or sap + sw_syms * N > L:
                        continue
                    sap_list.append(sap)

                if not sap_list:
                    continue

                for f_cfo in cfo_sorted:
                    # Sync-word + tail check on _demod_symbols_batch: one
                    # vectorized integrating demod of every slot the sap
                    # sweep needs. The batch demod matches _demod_symbol
                    # exactly (incl. hilbert; measured
                    # in CPU/batch tests) at 3.2x less cost than the per-call
                    # integrating check, which cost seconds per
                    # _try_acquire call against a 128 ms live budget. The
                    # old decimated check (1 sample per chip) misread
                    # intact sync words on off-air signal (2026-08-28C).
                    off_lo = sw_off_min - 2
                    lo_pos = start + off_lo * N
                    if lo_pos < 0:
                        off_lo += (N - 1 - lo_pos) // N
                    off_hi = min(sw_off_max + sw_syms - 1,
                                 (L - start) // N - 1)
                    if off_hi < off_lo:
                        continue
                    pos0 = start + off_lo * N
                    n_slots = off_hi - off_lo + 1
                    slot_syms, _slot_confs = self._demod_symbols_batch(
                        self.rx_buffer[pos0:pos0 + n_slots * N],
                        rx_freq_hz, cfo_hz=f_cfo,
                        abs_start=self._rx_buffer_abs_start + pos0,
                        count=n_slots,
                        analytic=None if rx_a is None else rx_a[pos0:pos0 + n_slots * N])
                    for sap in sap_list:
                        sw_off_b = (sap - start) // N
                        sync_ok = True
                        for i_sw, expected in enumerate(self.sync_word):
                            oi = sw_off_b + i_sw - off_lo
                            if oi < 0 or oi >= n_slots:
                                sync_ok = False
                                break
                            exp = int(expected) % M
                            got = int(slot_syms[oi]) % M
                            d = min((got - exp) % M, (exp - got) % M)
                            if d > self._sync_symbol_tol:
                                sync_ok = False
                                break
                        if not sync_ok:
                            continue
                        # Tail: the last two preamble slots should read ~0,
                        # but 1-of-2 suffices - requiring both meant one
                        # corrupted slot (b-capture preamble slot 10 read
                        # 51) rejected 100% of genuine acquisitions at
                        # that anchor. Noise that slips through 1-of-2 is
                        # rejected by the tightened fine-dist gate below
                        # (1-of-2 alone: 17 false syncs per 60 s of noise).
                        tail_good = 0
                        tail_seen = 0
                        for t in (1, 2):
                            oi = sw_off_b - t - off_lo
                            if oi < 0 or oi >= n_slots:
                                continue
                            tail_seen += 1
                            sym_t = int(slot_syms[oi])
                            d_t = min(sym_t % M, M - sym_t % M)
                            if d_t <= self._sync_symbol_tol:
                                tail_good += 1
                        if tail_seen and tail_good < 1:
                            continue
                        # Fine frequency search with analytical timing
                        # correction.  Evaluate sync-word fractional
                        # distance at each fine step and pick the best.
                        _best_freq = rx_freq_hz
                        _best_start = start
                        _best_sap = sap
                        _best_dist = float("inf")
                        halfM = float(M) / 2.0
                        sw_off_used = (sap - start) // N
                        half_bin_hz = self.bandwidth_hz / (2.0 * M)
                        one_bin_hz = half_bin_hz
                        tol_hz = float(self._sync_symbol_tol) * self.bandwidth_hz / M
                        coarse_half = min(tol_hz, abs(self._acq_freq_offsets_hz[1])
                                          if len(self._acq_freq_offsets_hz) > 1 else 3.0)
                        n_half = max(3, int(coarse_half / one_bin_hz) + 1)
                        n_half = min(n_half, 128)
                        samples_per_hz = float(N) / self.bandwidth_hz
                        for step_i in range(2 * n_half + 1):
                            di = 0 if step_i == 0 else (
                                ((step_i + 1) // 2) * (1 if step_i % 2 else -1))
                            delta_hz = di * one_bin_hz
                            fq = rx_freq_hz + delta_hz
                            tcorr = int(round(delta_hz * samples_per_hz))
                            s2 = start + tcorr
                            if s2 < 0:
                                continue
                            sap2 = s2 + sw_off_used * N
                            if sap2 + sw_syms * N > L:
                                continue
                            dist = 0.0
                            for si in range(sw_syms):
                                sw_pos = sap2 + si * N
                                if sw_pos + N > L:
                                    dist = float("inf")
                                    break
                                sw_frac = self._demod_symbol_frac(
                                    self.rx_buffer[sw_pos:sw_pos + N],
                                    fq, cfo_hz=f_cfo,
                                    abs_start=self._rx_buffer_abs_start + sw_pos,
                                )
                                exp_sym = float(int(self.sync_word[si]) % M)
                                d = sw_frac - exp_sym
                                if d > halfM:
                                    d -= float(M)
                                elif d < -halfM:
                                    d += float(M)
                                dist += abs(d)
                            if dist < _best_dist:
                                _best_dist = dist
                                _best_freq = fq
                                _best_start = s2
                                _best_sap = sap2
                        # Measured on a control pair of recordings:
                        # true anchor 0.06-0.12 per 2 sync symbols,
                        # noise 2.3-4.0; the old 4.0/sym gate let
                        # noise through, 0.5/sym separates cleanly.
                        max_fine_dist = float(sw_syms) * 0.5
                        if _best_dist > max_fine_dist:
                            continue
                        score = _best_dist
                        payload_start = _best_sap + sw_syms * N
                        if excludes:
                            one_bin_hz_ex = self.bandwidth_hz / M
                            skip = False
                            for (ex_ps, ex_freq) in excludes:
                                pos_close = abs(int(payload_start) - ex_ps) < N
                                freq_close = abs(float(_best_freq) - ex_freq) < one_bin_hz_ex * 2.0
                                if pos_close and freq_close:
                                    skip = True
                                    break
                            if skip:
                                self._log("ACQ", f"f_off={f_off:+.1f} n0={n0} sw_off={sw_off_used} "
                                          f"dist={_best_dist:.4f} freq={_best_freq:.2f} EXCLUDED")
                                continue
                        self._log("ACQ", f"f_off={f_off:+.1f} n0={n0} sw_off={sw_off_used} "
                                  f"dist={_best_dist:.4f} freq={_best_freq:.2f}")
                        if score < best_score:
                            best_score = score
                            best_result = {
                                "start": int(_best_start),
                                "payload_start": int(payload_start),
                                "f_cfo_hz": float(f_cfo),
                                "rx_freq_hz": float(_best_freq),
                                # v133: clock mismatch measured on the P
                                # preamble slots that END at the sync word
                                # (the candidate 'start' may sit anywhere
                                # inside the preamble - sw_off tells where).
                                "sfo_ppm": self._estimate_sfo_from_preamble(
                                    self.rx_buffer, _best_sap - P * N, P, _best_freq, f_cfo),
                            }
        return best_result

    def _trim_rx_prefix(self, n: int) -> None:
        if n <= 0:
            return
        take = min(int(n), len(self.rx_buffer))
        if take <= 0:
            return
        self.rx_buffer = self.rx_buffer[take:]
        self._rx_buffer_abs_start += int(take)

    def set_sync_callback(self, cb):
        self._sync_callback = cb

    def rx_paused_for_tx(self) -> None:
        """v158: the station pauses the input while it transmits.  The
        activity gate's hang counter counts samples, so without this a gate
        opened before the transmission would still be open afterwards and
        the sender's screen would show SIGNAL through its own transmission.
        Only the pre-lock state is dropped; a frame being collected is
        impossible here (the station never transmits while collecting)."""
        if not self._rx_collecting:
            self._acq_activity_left = 0
            if self._signal_shown:
                self._signal_shown = False
                self._emit_sync(False, 0.0)

    def _emit_sync(self, synced: bool, score: float = 0.0, info: str = "") -> None:
        if self._sync_callback is None:
            return
        proto = getattr(self.sync_system, "display_name", f"CSS/SF{self.spreading_factor}")
        if info:
            proto = f"{proto} {info}"
        # While synced the indicator carries the measured lock frequency and
        # CFO - the old in-window "Sync acquired @ ... CFO=..." notice moved
        # up here. The CRC-fail notice (info starts with the \u2716 marker)
        # keeps its own text without a CFO tail.
        freq = self._rx_freq
        if synced:
            freq = self._rx_locked_freq
            if not info.startswith("\u2716"):
                proto = f"{proto} CFO={self._rx_cfo_hz:+.2f} Hz"
        try:
            self._sync_callback(bool(synced), float(score), proto, freq)
        except Exception:
            pass

    def _log(self, tag: str, msg: str) -> None:
        if self.debug:
            print(f"[CSS:{tag}] {msg}")

    # ---- live preview (v160) ----

    def set_preview_callback(self, cb) -> None:
        """cb(kind, text), called on the RX thread: "preview" carries a text
        delta to append (tentative, not CRC-checked); "end" means the frame
        is over without a CRC-checked decode (keep what was shown, close it).
        A CRC-checked decode arrives through process_buffer() as before and
        replaces the preview."""
        self._preview_cb = cb

    def _emit_preview(self, kind: str, text: str = "") -> None:
        cb = self._preview_cb
        if cb is None:
            return
        try:
            cb(kind, text)
        except Exception:
            pass

    def _preview_frame_over(self) -> None:
        """The frame whose preview is on the screen will not be decoded (CRC
        or header failure, retries exhausted or abandoned, retune, stop):
        keep the blue text, close it.  The CRC-OK path zeroes the count
        before its reset - there the decoded text itself replaces the
        preview."""
        if getattr(self, "_rx_preview_bytes", 0) > 0:
            self._rx_preview_bytes = 0
            self._emit_preview("end")

    def _try_emit_preview(self, n_got: int, n_total: int) -> None:
        """Decode the payload prefix collected so far and hand out the NEW
        bytes.  Called after every complete outer-interleave group, so the
        prefix deinterleaves exactly; only the bytes preview_byte_count()
        vouches for are used (the decoder pads the rest)."""
        ss = self.sync_system
        n_valid = int(ss.preview_byte_count(n_got))
        if n_valid <= 2 + self._rx_preview_bytes:
            return
        t0 = time.monotonic()
        spectra = (self._rx_payload_spectra
                   if len(self._rx_payload_spectra) == n_got else None)
        plen, payload = self.proto.decode_prefix(
            self._rx_payload_syms,
            conf=self._rx_payload_confs if self._use_soft_conf else None,
            spectra=spectra, n_valid=n_valid)
        # The 2-byte length header is not CRC-protected either: a reading
        # the frame cannot hold means the first group is damaged - show
        # nothing rather than a random slice.
        if plen <= 0 or 2 + plen + 2 > int(ss.preview_byte_count(n_total)):
            self._log("PREVIEW", f"{n_got}/{n_total} symbols: length header "
                      f"{plen} is not credible for this frame, no preview")
            return
        new = payload[self._rx_preview_bytes:]
        if not new:
            return
        text = new.decode("latin-1", errors="replace")
        if self._end_mark:
            text = text.replace(self._end_mark, "")
        # Control characters (C0 and C1 - a damaged byte on the air showed
        # '\x95NDE ME\x97') print as '?'; newline stays.
        text = "".join(c if ((c >= " " and not "\x7f" <= c <= "\x9f") or c == "\n") else "?"
                       for c in text)
        self._rx_preview_bytes = len(payload)
        self._emit_preview("preview", text)
        self._log("PREVIEW", f"{n_got}/{n_total} symbols -> payload bytes "
                  f"{len(payload)}/{plen} (+{len(new)}) in "
                  f"{time.monotonic() - t0:.3f}s")

    def set_center_freq(self, freq_hz: float) -> None:
        f = float(freq_hz)
        self.center_freq = f
        self._log("FREQ", f"set_center_freq -> {f:.1f} Hz")
        if self._tx_freq is None:
            self._rx_freq = f

    def set_tx_freq(self, tx_freq_hz: Optional[float]) -> None:
        self._tx_freq = None if tx_freq_hz is None else float(tx_freq_hz)

    def effective_tx_freq(self) -> float:
        """Frequency this modem actually transmits data at (TX follows the centre
        unless an explicit TX freq was set). The RSID MUST be generated at this same
        frequency so the RSID and the data are never announced on different centres."""
        return self._tx_freq if self._tx_freq is not None else self.center_freq

    def set_rx_freq(self, rx_freq_hz: float) -> None:
        self._rx_freq = float(rx_freq_hz)
        self._log("FREQ", f"set_rx_freq -> {self._rx_freq:.1f} Hz")

    def fec_from_name(self, name: str):
        _ = name
        return "RS"

    def _apply_bpf_offline(self, audio: np.ndarray, center_hz: float) -> np.ndarray:
        """Apply bandpass filter to a complete audio buffer (non-streaming)."""
        margin = self._rx_bpf_margin_hz
        lo = max(30.0, center_hz - self.bandwidth_hz / 2.0 - margin)
        hi = min(self.sample_rate / 2.0 - 30.0, center_hz + self.bandwidth_hz / 2.0 + margin)
        nyq = self.sample_rate / 2.0
        sos = butter(self._rx_bpf_order, [lo / nyq, hi / nyq], btype='band', output='sos')
        return sosfilt(sos, audio.astype(np.float64)).astype(np.float32)

    def _try_decode_buf(self, buf: np.ndarray, payload_start: int,
                        abs_start: int, rx_freq_hz: float, cfo_hz: float,
                        payload_target: int) -> str:
        """Try timing/freq offsets on a single audio buffer."""
        N = self.samples_per_symbol
        header_len = self._len_header_symbols
        bin_hz = self.bandwidth_hz / float(self.symbol_count)
        t_steps = self._rx_retry_timing_steps
        f_steps = self._rx_retry_freq_steps
        best_text = ""
        best_conf = 0.0

        freq_deltas = [0.0]
        for fi in range(1, f_steps + 1):
            freq_deltas.append(fi * bin_hz * 0.25)
            freq_deltas.append(-fi * bin_hz * 0.25)

        for f_delta in freq_deltas:
            fq = rx_freq_hz + f_delta
            for ti in range(t_steps + 1):
                dt = 0 if ti == 0 else (((ti + 1) // 2) * (1 if ti % 2 else -1)) * (N // (2 * t_steps))
                ps = payload_start + dt
                if ps < 0:
                    continue
                hdr_end = ps + header_len * N
                payload_end = hdr_end + payload_target * N
                if payload_end > len(buf):
                    continue

                hdr_audio = buf[ps:hdr_end]
                h_syms, h_confs = self._demod_symbols_batch(
                    hdr_audio, fq, cfo_hz=cfo_hz, abs_start=abs_start + ps,
                    count=header_len)
                hr = self.sync_system.decode_header(h_syms, h_confs)
                if hr <= 0 or hr > self.max_payload_symbols:
                    continue
                if abs(hr - payload_target) > max(20, payload_target // 4):
                    continue

                actual_target = hr
                p_end = hdr_end + actual_target * N
                if p_end > len(buf):
                    continue

                p_audio = buf[hdr_end:p_end]
                p_syms, p_confs, p_spectra = self._demod_symbols_batch_spectra(
                    p_audio, fq, cfo_hz=cfo_hz, abs_start=abs_start + hdr_end,
                    count=actual_target)

                decoded = self.proto.decode(
                    p_syms, mode="RS",
                    conf=p_confs if self._use_soft_conf else None,
                    spectra=p_spectra if p_spectra else None)
                if decoded:
                    avg_c = float(np.mean(p_confs))
                    if avg_c > best_conf:
                        best_conf = avg_c
                        best_text = decoded
                    if avg_c > 0.7:
                        return best_text

        return best_text

    def _retry_decode_with_offsets(self, saved_buf: np.ndarray, payload_start: int,
                                     abs_start: int, rx_freq_hz: float, cfo_hz: float,
                                     payload_target: int) -> str:
        """On CRC failure, retry with timing/freq offsets, then with bandpass filter."""
        result = self._try_decode_buf(saved_buf, payload_start, abs_start,
                                      rx_freq_hz, cfo_hz, payload_target)
        if result:
            return result

        filtered = self._apply_bpf_offline(saved_buf, rx_freq_hz)
        rms = float(np.sqrt(np.mean(filtered * filtered))) if filtered.size else 0.0
        if rms > 1e-7:
            target_rms = float(getattr(self.config, "CSS_RX_AGC_TARGET_RMS", 0.12) or 0.12)
            gain = min(40.0, max(0.25, target_rms / rms))
            filtered = (filtered * gain).astype(np.float32)
        result = self._try_decode_buf(filtered, payload_start, abs_start,
                                      rx_freq_hz, cfo_hz, payload_target)

        return result or ""

    def _retry_header_with_offsets(self, buf: np.ndarray, payload_start: int,
                                     abs_start: int, rx_freq_hz: float,
                                     cfo_hz: float) -> Tuple[int, float, float, int]:
        """Try timing/freq offsets to recover a valid header.

        Uses structural constraints (outer interleave group multiples) and
        vote counting across all timing/freq combos to pick the most likely
        header value.

        Returns (payload_symbol_count, best_freq, best_cfo, best_ps) or
        (-1, rx_freq_hz, cfo_hz, payload_start) on failure.
        """
        N = self.samples_per_symbol
        header_len = self._len_header_symbols
        bin_hz = self.bandwidth_hz / float(self.symbol_count)
        t_steps = max(4, self._rx_retry_timing_steps // 2)
        f_steps = max(5, self._rx_retry_freq_steps + 2)

        outer_group = int(getattr(self.sync_system, '_OUTER_INTERLEAVE_DEPTH', 4)
                         * getattr(self.sync_system, '_inner_block_size',
                                   lambda: self.spreading_factor)()
                         if callable(getattr(self.sync_system, '_inner_block_size', None))
                         else 4 * self.spreading_factor)

        freq_deltas = [0.0]
        for fi in range(1, f_steps + 1):
            freq_deltas.append(fi * bin_hz * 0.25)
            freq_deltas.append(-fi * bin_hz * 0.25)
        for extra in self._acq_freq_offsets_hz:
            d = extra - (rx_freq_hz - self._rx_freq)
            if abs(d) > 0.1 and d not in freq_deltas:
                freq_deltas.append(d)

        vote_counts: dict[int, float] = {}

        for f_delta in freq_deltas:
            fq = rx_freq_hz + f_delta
            for ti in range(t_steps + 1):
                dt = 0 if ti == 0 else (
                    ((ti + 1) // 2) * (1 if ti % 2 else -1)
                ) * max(1, N // (2 * t_steps))
                ps = payload_start + dt
                if ps < 0:
                    continue
                hdr_end = ps + header_len * N
                if hdr_end > len(buf):
                    continue

                hdr_audio = buf[ps:hdr_end]
                h_syms, h_confs = self._demod_symbols_batch(
                    hdr_audio, fq, cfo_hz=cfo_hz,
                    abs_start=abs_start + ps, count=header_len)
                hr = self.sync_system.decode_header(h_syms, h_confs)
                if hr <= 0 or hr > self.max_payload_symbols:
                    continue
                if outer_group > 1 and (hr % outer_group) != 0:
                    continue
                conf_sum = sum(h_confs)
                vote_counts[hr] = vote_counts.get(hr, 0.0) + conf_sum

        if not vote_counts:
            return -1, rx_freq_hz, cfo_hz, payload_start

        best_count = max(vote_counts, key=lambda k: vote_counts[k])

        best_freq = rx_freq_hz
        best_cfo = cfo_hz
        best_ps = payload_start
        best_conf_sum = -1.0

        for f_delta in freq_deltas:
            fq = rx_freq_hz + f_delta
            for ti in range(t_steps + 1):
                dt = 0 if ti == 0 else (
                    ((ti + 1) // 2) * (1 if ti % 2 else -1)
                ) * max(1, N // (2 * t_steps))
                ps = payload_start + dt
                if ps < 0:
                    continue
                hdr_end = ps + header_len * N
                if hdr_end > len(buf):
                    continue

                hdr_audio = buf[ps:hdr_end]
                h_syms, h_confs = self._demod_symbols_batch(
                    hdr_audio, fq, cfo_hz=cfo_hz,
                    abs_start=abs_start + ps, count=header_len)
                hr = self.sync_system.decode_header(h_syms, h_confs)
                if hr != best_count:
                    continue
                conf_sum = sum(h_confs)
                if conf_sum > best_conf_sum:
                    best_conf_sum = conf_sum
                    best_freq = fq
                    best_ps = ps

        return best_count, best_freq, best_cfo, best_ps

    def _reset_rx_state(self, clear_sync: bool = False) -> None:
        self._preview_frame_over()
        self._rx_collecting = False
        self._rx_cfo_hz = 0.0
        self._rx_sfo_ppm = 0.0
        self._rx_sfo_cursor_acc = 0.0

        self._rx_locked_freq = self._rx_freq

        self._rx_len_syms = []
        self._rx_len_confs = []
        self._rx_payload_syms = []
        self._rx_payload_confs = []
        self._rx_payload_spectra = []
        self._rx_payload_target = None
        if clear_sync and self._synced:
            self._synced = False
            self._emit_sync(False, 0.0)

    def _reset(self) -> None:
        self._log("STATE", f"_reset() collecting={getattr(self, '_rx_collecting', '?')}")
        self.rx_buffer = np.zeros(0, dtype=np.float32)
        self._rx_buffer_abs_start = 0
        self._acq_excludes: list = []
        self._acq_saved_buffer: Optional[np.ndarray] = None
        self._acq_saved_abs_start: int = 0
        self._acq_current_payload_start: int = -1
        self._acq_current_freq: float = 0.0
        self._reset_rx_state(clear_sync=True)

    def modulate(self, payload, fec_type: str = "RS") -> np.ndarray:
        tx_freq = self._tx_freq if self._tx_freq is not None else self.center_freq
        payload_symbols = self.proto.encode(payload, mode=fec_type or "RS")
        if len(payload_symbols) > 0xFFFF:
            payload_symbols = payload_symbols[:0xFFFF]
        plen = len(payload_symbols)
        header_syms = self.sync_system.encode_header(plen)

        frame_symbols: List[int] = []
        frame_symbols.extend([0] * self.preamble_len)
        frame_symbols.extend([int(s) % self.symbol_count for s in self.sync_word])
        frame_symbols.extend(int(s) % self.symbol_count for s in header_syms)
        frame_symbols.extend(int(s) % self.symbol_count for s in payload_symbols)

        out = np.zeros(len(frame_symbols) * self.samples_per_symbol, dtype=np.float32)
        off = 0
        for s in frame_symbols:
            y = self._symbol_to_samples(int(s), tx_freq, n_offset=off)
            out[off : off + self.samples_per_symbol] = y
            off += self.samples_per_symbol

        tx_vol = float(getattr(self.config, "CSS_TX_VOLUME", getattr(self.config, "TX_VOLUME", 0.2)))
        out *= tx_vol

        # Only frame-edge fade to reduce clicks; do not shape each symbol.
        fade_n = min(len(out) // 2, max(8, int(0.005 * self.sample_rate)))
        if fade_n > 0:
            ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            out[:fade_n] *= ramp
            out[-fade_n:] *= ramp[::-1]

        self._log("TX", f"payload_symbols={plen}, frame_symbols={len(frame_symbols)}, "
                  f"audio={len(out)} samples ({len(out)/self.sample_rate:.1f}s), "
                  f"cf={tx_freq:.0f}Hz SF={self.spreading_factor}")
        return out.astype(np.float32, copy=False)

    def process_buffer(self, block: np.ndarray) -> str:
        if block is None:
            return ""
        x = np.asarray(block, dtype=np.float32).reshape(-1)
        if not np.isfinite(x).all():
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        if x.size == 0:
            return ""

        if self._rx_bpf_enable:
            bpf_center = self._rx_locked_freq if self._rx_collecting else self._rx_freq
            x = self._apply_bpf(x, bpf_center)

        # Pre-AGC level of this block: the activity gate must judge the real
        # input level, not the AGC-normalised one (the AGC lifts band noise
        # toward its target, which held the gate open on every radio block).
        pre_agc_rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
        # Pre-AGC RMS per ~64 ms slice, for the noise-floor ring below. A
        # whole-block RMS fails two ways (both reproduced from a
        # live recording at load x2.5): the RX worker drains its queue and
        # concatenates blocks, so under load one block spans seconds and its
        # single RMS paints signal level over the quiet inter-frame gaps the
        # floor estimate depends on; and the ~0.35 s gaps are shorter than
        # two 0.256 s callback blocks, so even at light load a block fully
        # inside a gap is alignment luck. 64 ms slices guarantee full-quiet
        # slices inside every gap. Computed here because the AGC scales x in
        # place right below.
        slice_n = max(1, int(0.064 * self.sample_rate))
        pre_agc_slices = [
            (float(np.sqrt(np.mean(seg * seg))), seg.size)
            for seg in (x[i:i + slice_n] for i in range(0, x.size, slice_n))
        ]

        if bool(getattr(self.config, "CSS_RX_AGC_ENABLE", True)):
            rms = pre_agc_rms
            if np.isfinite(rms) and rms > 1e-7:
                target = float(getattr(self.config, "CSS_RX_AGC_TARGET_RMS", 0.12) or 0.12)
                max_gain = float(getattr(self.config, "CSS_RX_AGC_MAX_GAIN", 40.0) or 40.0)
                gain = target / rms
                gain = max(0.25, min(max_gain, gain))
                x = (x * gain).astype(np.float32, copy=False)

        self.rx_buffer = np.concatenate((self.rx_buffer, x))
        if self._acq_saved_buffer is not None:
            self._acq_saved_buffer = np.concatenate((self._acq_saved_buffer, x))
        outputs: List[str] = []
        N = self.samples_per_symbol

        # Advance the per-second minimum ring on pre-AGC level, one slice at
        # a time (see pre_agc_slices above) — on every call, collecting or
        # not. Under load the quiet inter-frame gaps often arrive inside
        # queue-merged blocks consumed while a frame is being decoded; a ring
        # advanced only outside collecting never sees them, the floor climbs
        # to signal level and the gate latches shut with an open threshold
        # above anything in the passband. The gate itself still only consults
        # the floor outside collecting, below.
        for sl_rms, sl_n in pre_agc_slices:
            if np.isfinite(sl_rms):
                self._acq_floor_sec_min = min(self._acq_floor_sec_min, sl_rms)
            self._acq_floor_sec_left -= sl_n
            while self._acq_floor_sec_left <= 0:
                self._acq_floor_ring[self._acq_floor_ring_pos] = self._acq_floor_sec_min
                self._acq_floor_ring_pos = (self._acq_floor_ring_pos + 1) % len(self._acq_floor_ring)
                self._acq_floor_sec_min = sl_rms if np.isfinite(sl_rms) else float("inf")
                self._acq_floor_sec_left += int(self.sample_rate)

        if not self._rx_collecting:
            noise_floor = min(self._acq_floor_ring)
            if not np.isfinite(noise_floor):
                # Less than one second seen so far: absolute minimum only.
                open_thr = self._acq_min_rms_pre
            else:
                open_thr = max(self._acq_min_rms_pre, self._acq_open_factor * noise_floor)
            if np.isfinite(pre_agc_rms) and pre_agc_rms >= open_thr:
                self._acq_activity_left = self._acq_hang_samples
                # Once a second (the indicator's hold is 3 s), not per block.
                # Not before the noise-floor ring holds its first second: until
                # then open_thr is the absolute minimum and band noise opens
                # the gate (a phantom SIGNAL for the 15-s hang at every start,
                # seen in a test run with nothing on the air).
                self._signal_emit_left -= x.size
                if np.isfinite(noise_floor) and (not self._signal_shown or self._signal_emit_left <= 0):
                    self._signal_shown = True
                    self._signal_emit_left = int(self.sample_rate)
                    self._emit_sync(True, 0.0, "▸ signal")
            elif self._acq_activity_left > 0:
                self._acq_activity_left -= x.size
            self._acq_attempt_wait -= x.size

            if self._acq_activity_left <= 0:
                if self._signal_shown:
                    self._signal_shown = False
                    self._emit_sync(False, 0.0)
                # v160: a CRC-failed frame waiting for its retry acquisition
                # has gone quiet - its preview will not be replaced.
                self._preview_frame_over()
                keep_quiet = max(4 * N, len(x))
                if len(self.rx_buffer) > keep_quiet:
                    self._trim_rx_prefix(len(self.rx_buffer) - keep_quiet)
                return ""

            if self._acq_attempt_wait > 0:
                # Between rate-limited attempts: only bound the buffer, exactly
                # like a failed attempt would.
                keep = max(self._rx_acq_keep_symbols * N, 12 * N)
                if len(self.rx_buffer) > keep:
                    self._trim_rx_prefix(len(self.rx_buffer) - keep)
                return ""
            self._acq_attempt_wait = self._acq_attempt_interval

            acq = self._try_acquire(
                excludes=self._acq_excludes or None)
            if acq is None:
                if self._acq_excludes:
                    # v160: no further candidate for the CRC-failed frame -
                    # its preview stays as the last word on it.
                    self._preview_frame_over()
                self._acq_excludes = []
                keep = max(self._rx_acq_keep_symbols * N, 12 * N)
                if len(self.rx_buffer) > keep:
                    self._trim_rx_prefix(len(self.rx_buffer) - keep)
                return ""

            self._acq_saved_buffer = self.rx_buffer.copy()
            self._acq_saved_abs_start = self._rx_buffer_abs_start
            self._acq_current_payload_start = int(acq["payload_start"])
            self._acq_current_freq = float(acq.get("rx_freq_hz", self._rx_freq))
            self._trim_rx_prefix(acq["payload_start"])
            self._rx_collecting = True
            self._rx_cfo_hz = float(acq["f_cfo_hz"])
            # v133: the clock mismatch measured on the preamble steers the
            # read cursor from the first header symbol on.
            self._rx_sfo_ppm = float(acq.get("sfo_ppm", 0.0))
            self._rx_sfo_cursor_acc = 0.0
            self._rx_locked_freq = float(acq.get("rx_freq_hz", self._rx_freq))

            self._rx_len_syms = []
            self._rx_len_confs = []
            self._rx_payload_syms = []
            self._rx_payload_confs = []
            self._rx_payload_target = None
            self._acq_activity_left = self._acq_hang_samples
            self._synced = True
            self._log("SYNC", f"ACQUIRED freq={self._rx_locked_freq:.1f}Hz "
                      f"CFO={self._rx_cfo_hz:+.2f}Hz clock={self._rx_sfo_ppm:+.0f}ppm")
            self._emit_sync(True, 1.0, "\u25b8 sync")
            # A long text is sent as several frames back to back (see
            # CSS_TX_MAX_FRAME_CHARS); re-acquiring the next frame of the same
            # transmission must not write a separator between the text
            # chunks - the QSO trigger/accuracy matching reads the receive
            # window as one string. Indicator and debug log still fire.
            # Time-only: the lock-frequency estimate of two clean decodes of
            # the SAME station varied by up to 36 Hz live, so a
            # frequency window here re-broke the chunk join it exists to
            # protect.
            _suppress_notice = (
                self._last_decode_time > 0.0
                and (time.monotonic() - self._last_decode_time) < 60.0
            )
            if not _suppress_notice and not self._last_message_complete:
                # Bare newline: still separates transmissions in the window.
                # The old "[mode] Sync acquired @ ... CFO=..." text moved to
                # the sync indicator (see _emit_sync).  v159: not when the
                # previous message ended with the end-of-message mark - that
                # line was ended at the decode.
                outputs.append("\n")

        processed = 0
        while self._rx_collecting and len(self.rx_buffer) >= N and processed < self._max_symbols_per_call:
            seg = self.rx_buffer[:N]
            abs_seg = self._rx_buffer_abs_start
            sym, sym_conf = self._demod_symbol_conf(seg, self._rx_locked_freq, cfo_hz=self._rx_cfo_hz, abs_start=abs_seg)
            # v133: the received symbols are ppm*1e-6*N samples shorter (+)
            # or longer (-) than the window, so the cursor advances by that
            # much less or more - whole samples, the fraction carried over -
            # and the window stays on the symbols (header and payload alike).
            self._rx_sfo_cursor_acc += self._rx_sfo_ppm * 1e-6 * N
            step = int(round(self._rx_sfo_cursor_acc))
            self._rx_sfo_cursor_acc -= step
            self._trim_rx_prefix(N - step)
            processed += 1

            if self._rx_payload_target is None:
                self._rx_len_syms.append(sym)
                self._rx_len_confs.append(sym_conf)
                if len(self._rx_len_syms) < self._len_header_symbols:
                    continue
                self._rx_payload_target = self.sync_system.decode_header(
                    self._rx_len_syms, self._rx_len_confs)
                if self._rx_payload_target <= 0 or self._rx_payload_target > self.max_payload_symbols:
                    if self._acq_saved_buffer is not None:
                        hr2, fq2, cfo2, ps2 = self._retry_header_with_offsets(
                            self._acq_saved_buffer,
                            self._acq_current_payload_start,
                            self._acq_saved_abs_start,
                            self._rx_locked_freq,
                            self._rx_cfo_hz,
                        )
                        if hr2 > 0 and hr2 <= self.max_payload_symbols:
                            self._log("HDR_RETRY", f"recovered header={hr2} "
                                      f"freq={fq2:.2f} ps={ps2}")
                            self._rx_payload_target = hr2
                            self._rx_locked_freq = fq2
                            self._rx_cfo_hz = cfo2
                            # v133: the clock mismatch stays (a property of
                            # the cards); the fractional carry restarts.
                            self._rx_sfo_cursor_acc = 0.0
                            if ps2 != self._acq_current_payload_start:
                                delta = ps2 - self._acq_current_payload_start
                                new_buf_start = max(0, len(self.rx_buffer) - (N * self._len_header_symbols) + delta)
                                self._trim_rx_prefix(new_buf_start)
                                self._acq_current_payload_start = ps2
                            if self._synced:
                                self._emit_sync(True, 1.0, f"\u25b8 receiving 0/{self._rx_payload_target}")
                            continue
                    if (self._acq_saved_buffer is not None
                            and len(self._acq_excludes) < 8):
                        failed_ps = self._acq_current_payload_start
                        failed_freq = self._acq_current_freq
                        self._acq_excludes.append((failed_ps, failed_freq))
                        self._log("ACQ", f"bad header at ps={failed_ps} freq={failed_freq:.1f}, "
                                  f"retrying (excluded={len(self._acq_excludes)})")
                        # Silent-retry visibility: stall
                        # forensics need retries on the indicator, not only
                        # in the debug log.
                        self._emit_sync(True, 0.0,
                                        "✖ Invalid header, retrying"
                                        f" ({len(self._acq_excludes)}/8)")
                        self.rx_buffer = self._acq_saved_buffer
                        self._rx_buffer_abs_start = self._acq_saved_abs_start
                        self._acq_saved_buffer = None
                        self._rx_collecting = False
                        self._rx_len_syms = []
                        self._rx_len_confs = []
                        self._rx_payload_syms = []
                        self._rx_payload_confs = []
                        self._rx_payload_target = None
                    else:
                        # Was fully silent to the GUI (silent-retry
                        # visibility).
                        self._emit_sync(True, 0.0,
                                        "✖ Decode failed (header)")
                        self._acq_excludes = []
                        self._acq_saved_buffer = None
                        self._reset_rx_state(clear_sync=False)
                    break
                if self._synced:
                    self._emit_sync(True, 1.0, f"\u25b8 receiving 0/{self._rx_payload_target}")
                continue

            self._rx_payload_syms.append(sym)
            self._rx_payload_confs.append(sym_conf)
            if self._last_demod_mag is not None:
                self._rx_payload_spectra.append(self._last_demod_mag)
            n_got = len(self._rx_payload_syms)
            n_total = int(self._rx_payload_target)

            if (self._cfo_track_enable and
                    n_got > 0 and n_got % self._cfo_track_interval == 0 and
                    sym_conf > 0.3):
                try:
                    residual_hz = self._estimate_residual_cfo(
                        seg, self._rx_locked_freq, self._rx_cfo_hz, abs_seg, sym)
                    max_step = self.bandwidth_hz / float(self.symbol_count) * 0.3
                    residual_hz = max(-max_step, min(max_step, residual_hz))
                    old_cfo = self._rx_cfo_hz
                    self._rx_cfo_hz += self._cfo_track_alpha * residual_hz
                    self._rx_cfo_hz = max(-self._max_cfo_hz,
                                          min(self._max_cfo_hz, self._rx_cfo_hz))
                    self._log("CFO", f"n={n_got} res={residual_hz:+.3f}Hz "
                              f"cfo: {old_cfo:+.3f} -> {self._rx_cfo_hz:+.3f} "
                              f"clock={self._rx_sfo_ppm:+.0f}ppm")
                    # NOTE: a cursor-slew loop that folded the
                    # tracked CFO back into the read cursor was tried here and
                    # measurably HURT: replaying the live recording, pure
                    # frequency tracking decoded a 33 s frame at 24 ppm clock
                    # drift perfectly, while every slew variant garbled the
                    # frame tail. Frames are kept short instead
                    # (CSS_TX_MAX_FRAME_CHARS), which is what actually bounds
                    # the drift a frame must survive.
                except Exception as _cfo_exc:
                    self._log("CFO", f"ERR n={n_got} {_cfo_exc}")
                    pass

            if self._synced and n_got % 4 == 0:
                pct = min(99, int(n_got * 100 / n_total)) if n_total > 0 else 0
                self._emit_sync(True, 1.0, f"\u25b8 receiving {n_got}/{n_total} ({pct}%)")
                self._log("RX", f"collecting {n_got}/{n_total} ({pct}%)")

            if n_got < n_total:
                if (self._preview_cb is not None and self._preview_group > 0
                        and not self._acq_excludes
                        and n_got % self._preview_group == 0):
                    try:
                        self._try_emit_preview(n_got, n_total)
                    except Exception as _pv_exc:
                        self._log("PREVIEW", f"ERR n={n_got} {_pv_exc}")
                continue

            if self._synced:
                self._emit_sync(True, 1.0, "\u25b8 decoding...")

            spectra_arg = self._rx_payload_spectra if len(self._rx_payload_spectra) == n_total else None
            decoded = self.proto.decode(
                self._rx_payload_syms, mode="RS",
                conf=self._rx_payload_confs if self._use_soft_conf else None,
                spectra=spectra_arg)

            if not decoded and self._rx_retry_timing_enable and self._acq_saved_buffer is not None:
                self._log("RETRY", "CRC fail, trying timing/freq offsets...")
                decoded = self._retry_decode_with_offsets(
                    self._acq_saved_buffer,
                    self._acq_current_payload_start,
                    self._acq_saved_abs_start,
                    self._rx_locked_freq,
                    self._rx_cfo_hz,
                    n_total,
                )

            if decoded:
                # v159: the sender's last frame ends with the end-of-message
                # mark (config CSS_END_OF_MESSAGE_MARK); strip it, tell the
                # operator, and end the line in the receive window below.
                complete = bool(self._end_mark) and decoded.endswith(self._end_mark)
                if complete:
                    decoded = decoded[:-len(self._end_mark)]
                self._log("DECODE", f"CRC OK: {len(decoded)} chars"
                          + (", end of message" if complete else ""))
                # v158: the GUI holds "decoding..." until the modem reports
                # the outcome; this is the outcome (the ✖ notices below are
                # the other two).
                self._emit_sync(True, 1.0, f"✔ received {len(decoded)} chars"
                                + (" - message complete" if complete else ""))
                self._last_decode_time = time.monotonic()
                self._last_decode_freq = float(self._rx_locked_freq)
                _dn = getattr(self.sync_system, "display_name", f"CSS/SF{self.spreading_factor}")
                # No newline wrapping (v108): a long text arrives as several
                # 48-char frames (CSS_TX_MAX_FRAME_CHARS) and the old
                # "\n{decoded}\n" broke it into short lines - mid-WORD, since
                # the TX slicer cuts at exactly 48 chars ("...TI" / "LBAKE").
                # Emitting the bare text joins the chunks seamlessly. The
                # separator newline above still separates transmissions: it is
                # printed exactly when the 60 s notice window has passed
                # (a new transmission).
                outputs.append(decoded)
                if complete:
                    # The line ends here; the next transmission's separator
                    # newline (above) is then skipped so no blank line appears.
                    outputs.append("\n")
                self._last_message_complete = complete
                self._acq_excludes = []
                self._acq_saved_buffer = None
                # v160: the station replaces the preview with this text.
                self._rx_preview_bytes = 0
                self._reset_rx_state(clear_sync=False)
                break
            if (self._acq_saved_buffer is not None
                    and len(self._acq_excludes) < 8):
                failed_ps = self._acq_current_payload_start
                failed_freq = self._acq_current_freq
                self._acq_excludes.append((failed_ps, failed_freq))
                self._log("ACQ", f"CRC fail at ps={failed_ps} freq={failed_freq:.1f}, "
                          f"retrying (excluded={len(self._acq_excludes)})")
                # v160: the frame is collected again from the saved audio at
                # the next-best acquisition candidate.  The preview of the
                # first attempt stays on the screen and no preview is made
                # for the retries (gate in the collect loop): a later
                # candidate is a worse fit, and its text would be too.  The
                # CRC-checked text of a retry that succeeds replaces the
                # preview; the final failure keeps it (_reset_rx_state).
                # Silent-retry visibility: see header branch.
                self._emit_sync(True, 0.0,
                                "✖ CRC error, retrying"
                                f" ({len(self._acq_excludes)}/8)")
                self.rx_buffer = self._acq_saved_buffer
                self._rx_buffer_abs_start = self._acq_saved_abs_start
                self._acq_saved_buffer = None
                self._rx_collecting = False
                self._rx_cfo_hz = 0.0
                self._rx_sfo_ppm = 0.0
                self._rx_sfo_cursor_acc = 0.0
                self._rx_locked_freq = self._rx_freq
                self._rx_len_syms = []
                self._rx_len_confs = []
                self._rx_payload_syms = []
                self._rx_payload_confs = []
                self._rx_payload_target = None
                break
            self._log("DECODE", "CRC FAIL")
            # Notice moved out of the receive window: shown red in the sync
            # indicator instead (GUI splits on the \u2716 marker).
            self._emit_sync(True, 0.0, "\u2716 Decode failed (CRC)")
            self._acq_excludes = []
            self._acq_saved_buffer = None
            self._reset_rx_state(clear_sync=False)
            break

        if outputs:
            return "".join(outputs)
        return ""
