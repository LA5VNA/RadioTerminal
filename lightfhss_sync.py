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
LightFHSS synchronization and signal detection state machine.

Self-contained: no imports from other lightfhss_* modules.
Handles pilot detection, per-band calibration, control marker
debouncing, and symbol accumulation.
"""

import time
import numpy as np

# ── Relative frequency offsets from center_freq ───────────────────────────────
_PILOT_OFFSET  = -550.0   # center - 550 Hz
_START_OFFSET  = -650.0   # center - 650 Hz
_END_OFFSET    = -500.0   # center - 500 Hz
_EOM_OFFSET    = -750.0   # center - 750 Hz
_BSEP_OFFSET   = -450.0   # center - 450 Hz
_BAND_OFFSETS  = [-400.0, 0.0, 400.0]  # three hop bands around center

_BANDWIDTH     = 350.0
_FEC_BITS      = 5
_FEC_SYMS      = 1 << _FEC_BITS            # 32
_FREQ_STEP     = _BANDWIDTH / (_FEC_SYMS - 1)   # ≈ 11.29 Hz
_MID_OFFSET    = (_FEC_SYMS // 2) * _FREQ_STEP  # ≈ 181 Hz  (symbol 16 of 32)

# ── Detection thresholds ──────────────────────────────────────────────────────
_SNR_MIN           = 6.0   # ≈ 15 dB
_PILOT_MIN_FRAMES  = 30    # ≈ 345 ms of sustained pilot detections
_PILOT_SNR_MIN     = 6.0
_PILOT_HZ_TOL      = 20.0  # ±Hz window around pilot frequency
_PILOT_DECAY_AFTER = 15    # frames without pilot before counter decays
_CTRL_MIN_FRAMES   = 4     # ≈ 46 ms for control marker debounce
_MIN_CAL_PTS       = 15    # minimum calibration points required
_MIN_DETECT_COUNT  = 12    # consecutive same-symbol frames before acceptance
_TONE_DURATION     = 0.35  # seconds – matches TX tone duration
_GAP_DURATION      = 0.20  # seconds – matches TX gap duration
# Burst-end finalize: seconds of sustained CARRIER SILENCE after which a message with
# collected FEC symbols is decoded even if the EOM end-marker was never cleanly detected.
# Keyed off real silence (not "no accepted symbol": acceptance can stall mid-burst under
# backlog while the carrier is still present). The longest mid-burst silence is one
# inter-tone gap (≈ 0.20 s), so 1.0 s never fires mid-message.
_BURST_END_SILENCE = 1.0   # seconds of continuous silence (audio-stream clock)
# Tolerant EOM detection. The 0.2 s EOM tone smears under processing backlog (its peak
# scatters in frequency / drops in SNR), so the old "_CTRL_MIN_FRAMES strictly-consecutive
# hits in ±10 Hz" test missed it. Use a WIDER window and ACCUMULATE hits, resetting only
# when a real data symbol is accepted (= still mid-message), so it cannot false-fire during
# the message yet tolerates the scatter/interruptions at the end.
_EOM_HZ_TOL        = 25.0  # ±Hz window around the EOM frequency (was 10)
_EOM_MIN_HITS      = 6     # accumulated EOM-frequency hits to accept (not consecutive)


class LightFHSSSyncDetector:
    """
    State machine for LightFHSS signal detection.

    Call process_frame() for each audio analysis frame.
    Events are reported via the on_* callback attributes.
    All state is encapsulated – no global variables.
    """

    def __init__(self, center_freq=1500.0, debug=False):
        self.center_freq = float(center_freq)
        self.debug       = debug

        # Derived absolute frequencies
        self._pilot_freq  = center_freq + _PILOT_OFFSET
        self._start_freq  = center_freq + _START_OFFSET
        self._end_freq    = center_freq + _END_OFFSET
        self._eom_freq    = center_freq + _EOM_OFFSET
        self._bsep_freq   = center_freq + _BSEP_OFFSET
        self._hop_bands   = [center_freq + off for off in _BAND_OFFSETS]
        self.freq_shift   = 0.0   # RSID CFO hint (set_freq_shift)

        # ── Callbacks (set by modem layer) ─────────────────────────────────
        # on_pilot_start(snr, drift_hz)
        self.on_pilot_start      = None
        # on_start_marker(snr, drift_hz)
        self.on_start_marker     = None
        # on_calibration_ok(band_drift, band_drift_mid, n_pts, pilot_drift_hz)
        self.on_calibration_ok   = None
        # on_calibration_fail(n_pts, needed)
        self.on_calibration_fail = None
        # on_symbol(sym, conf, snr, freq_hz)
        self.on_symbol           = None
        # on_eom(snr, n_syms_collected)
        self.on_eom              = None
        # on_block_sep(n_pad_inserted)
        self.on_block_sep        = None

        self.reset()

    # ── Public interface ───────────────────────────────────────────────────────

    def reset(self):
        """Full state reset – call on stop or new session."""
        self.frequency_drift = 0.0
        self._pilot_drift_snap = 0.0   # drift measured at PILOT_OK (v120)
        self.band_drift      = {b: 0.0 for b in self._hop_bands}
        self.band_drift_mid  = {b: 0.0 for b in self._hop_bands}
        self.is_calibrating  = False
        self.fec_rx_active   = False
        self.signal_on       = False

        self._cal_buf      = {b: [] for b in self._hop_bands}
        self._cal_mid_buf  = {b: [] for b in self._hop_bands}

        self._candidate_sym   = None
        self._candidate_count = 0
        self._last_sym        = None
        self._last_sym_time   = 0.0
        self._stream_now      = 0.0
        self._quiet_start     = None   # stream-time the carrier last went silent

        self._pilot_frames      = 0
        self._pilot_miss_streak = 0
        self._pilot_sustained   = False
        self._ctrl_pending      = None
        self._ctrl_count        = 0
        self._eom_hits          = 0     # accumulated EOM-frequency hits (tolerant detect)

        # Accumulated RX data – read by modem on EOM
        self.fec_rx_syms  = []
        self.fec_rx_conf  = []
        self.fec_rx_times = []

        # Per-session statistics
        self.rx_stats = {
            'snr':       [],
            'conf':      [],
            'squelch_n': 0,
            't_start':   None,
            'pilot_snr': None,
        }
        self._last_squelch_log = 0.0

    def set_freq_shift(self, shift_hz):
        """Re-centre every derived RX frequency on center_freq + shift_hz.

        shift_hz is the RSID-measured dial offset (CFO-hint path:
        radioterminal._apply_rsid_detected_freq -> modem.set_cfo_hint).
        Every acquisition window in this detector is anchored on the
        DERIVED frequencies (pilot +-_PILOT_HZ_TOL, markers +-10), so a
        dial offset beyond ~10-20 Hz starves acquisition; shifting the
        grid restores the nominal-window geometry. Shift 0.0 reproduces
        the __init__ layout exactly. The per-band drift/calibration
        tables are keyed by the band frequencies, so they are re-keyed
        (and cleared - their content belongs to the old grid)."""
        base = self.center_freq + float(shift_hz)
        self.freq_shift   = float(shift_hz)
        self._pilot_freq  = base + _PILOT_OFFSET
        self._start_freq  = base + _START_OFFSET
        self._end_freq    = base + _END_OFFSET
        self._eom_freq    = base + _EOM_OFFSET
        self._bsep_freq   = base + _BSEP_OFFSET
        self._hop_bands   = [base + off for off in _BAND_OFFSETS]
        self.band_drift     = {b: 0.0 for b in self._hop_bands}
        self.band_drift_mid = {b: 0.0 for b in self._hop_bands}
        self._cal_buf     = {b: [] for b in self._hop_bands}
        self._cal_mid_buf = {b: [] for b in self._hop_bands}
        self._pilot_drift_snap = 0.0   # belongs to the old grid too

    def process_frame(self, peak_freq, freqs, mag, snr, noise_floor, rms,
                      debug_cb=None, stream_t=None):
        """
        Feed one audio analysis frame into the state machine.

        peak_freq   : Hz of strongest spectral peak (parabolic-interpolated)
        freqs       : FFT frequency axis array (length = len(mag))
        mag         : FFT magnitude array
        snr         : global peak SNR (peak_magnitude / noise_floor)
        noise_floor : current noise floor estimate
        rms         : audio block RMS power
        debug_cb    : optional callable(str) receiving debug lines
        stream_t    : audio-stream time (s) of this frame. Symbol debounce must
                      follow the AUDIO clock, not the wall clock: when blocks
                      are processed faster than real time (queue backlog, RSID
                      buffered-replay after a mode switch) wall-clock debounce
                      swallows legitimate repeated symbols and the RS block
                      misaligns. Falls back to time.time() if not provided.
        """
        self._stream_now = stream_t if stream_t is not None else time.time()
        def _dbg(msg):
            if self.debug and debug_cb:
                debug_cb(f"[LightFHSS SYNC] {msg}")

        # ── Burst-end finalize (robustness) ──────────────────────────────────
        # Decode the collected FEC symbols once the CARRIER has clearly stopped
        # (sustained silence past _BURST_END_SILENCE), even if the EOM end-marker was
        # never cleanly detected: the EOM is a short 0.2 s tone the FFT can smear under
        # processing backlog, so it scatters in frequency / low SNR and never accumulates
        # _CTRL_MIN_FRAMES consecutive hits — yet all the data symbols are already in hand.
        # Key off real silence, NOT "no accepted symbol", because acceptance can stall
        # mid-burst under backlog while the carrier is still present. An inter-tone gap
        # (≈ 0.2 s) is far shorter than the threshold and the next tone resets the timer,
        # so this never fires mid-message. Audio-stream clock = real elapsed signal time.
        # (Runs before the signal gates so it also fires during the trailing silence.)
        _quiet = (rms < 0.005) or (snr < _SNR_MIN)
        if not _quiet:
            self._quiet_start = None
        elif self.fec_rx_active and self.fec_rx_syms:
            if self._quiet_start is None:
                self._quiet_start = self._stream_now
            elif (self._stream_now - self._quiet_start) > _BURST_END_SILENCE:
                n_syms = len(self.fec_rx_syms)
                _dbg(f"BURST-END finalize (EOM not seen): n_syms={n_syms} "
                     f"silence={self._stream_now - self._quiet_start:.2f}s")
                self.signal_on        = False
                self._pilot_frames    = 0
                self._pilot_sustained = False
                self._quiet_start     = None
                if self.on_eom:
                    self.on_eom(snr, n_syms)
                self.fec_rx_active    = False
                self.fec_rx_syms      = []
                self.fec_rx_conf      = []
                self.fec_rx_times     = []
                self._candidate_sym   = None
                self._candidate_count = 0
                return

        # ── Low-signal gate ──────────────────────────────────────────────────
        if rms < 0.005:
            self._candidate_sym   = None
            self._candidate_count = 0
            return

        # ── SNR squelch ──────────────────────────────────────────────────────
        if snr < _SNR_MIN:
            self._candidate_sym   = None
            self._candidate_count = 0
            if self.fec_rx_active:
                self.rx_stats['squelch_n'] += 1
                now = time.time()
                if now - self._last_squelch_log >= 2.0:
                    _dbg(f"SQUELCH snr={snr:.2f} < {_SNR_MIN}  "
                         f"peak={peak_freq:.1f}Hz  syms_so_far={len(self.fec_rx_syms)}")
                    self._last_squelch_log = now
            return

        # ── Pilot detection ──────────────────────────────────────────────────
        # SKIP pilot detection entirely while calibrating. After START_MARKER
        # is accepted _pilot_sustained is reset to False; without this guard
        # the LOCAL_SNR fallback (line below) re-triggers on residual energy
        # near pilot_freq during the CAL window, returns early, and starves
        # the CAL detector (observed: CAL_FAIL with 0/15 points
        # despite TX sending CAL tones at the correct frequencies).
        if self.is_calibrating:
            _pilot_det = False
        else:
            _pilot_det = abs(peak_freq - self._pilot_freq) <= _PILOT_HZ_TOL
            if not _pilot_det and not self._pilot_sustained:
                _pilot_det = self._local_snr(mag, self._pilot_freq, noise_floor) >= _PILOT_SNR_MIN

        # Pilot-acquisition diagnostic (debug only, rate-limited): why does the
        # pilot fail to sustain?  Shows where the global peak sits vs the pilot
        # tone, and the local SNR actually present at the pilot frequency.
        if self.debug and not self._pilot_sustained:
            _now_d = time.time()
            if _now_d - getattr(self, "_last_pilot_diag", 0.0) >= 0.5:
                self._last_pilot_diag = _now_d
                _psnr = self._local_snr(mag, self._pilot_freq, noise_floor)
                _ssnr = self._local_snr(mag, self._start_freq, noise_floor)
                _dbg(f"PILOT_DIAG: peak={peak_freq:.1f}Hz pilot={self._pilot_freq:.1f}Hz "
                     f"snr@pilot={_psnr:.2f} snr@start={_ssnr:.2f} det={_pilot_det} "
                     f"global_snr={snr:.1f} frames={self._pilot_frames}")

        if _pilot_det:
            lo = max(0, int(self._pilot_freq - 20))
            hi = min(len(mag) - 1, int(self._pilot_freq + 20))
            pilot_bin             = lo + int(np.argmax(mag[lo:hi + 1]))
            self.frequency_drift  = float(freqs[pilot_bin]) - self._pilot_freq
            self._ctrl_pending    = None
            self._ctrl_count      = 0
            self._pilot_miss_streak = 0
            self._pilot_frames   += 1

            if self._pilot_frames >= _PILOT_MIN_FRAMES:
                self._pilot_sustained = True
                if not self.signal_on:
                    self.signal_on              = True
                    # v120: snapshot the drift measured while the pilot tone
                    # is verifiably ON. In the pilot->START gap the argmax
                    # path (no magnitude floor) can overwrite frequency_drift
                    # from a weak noise ripple; CAL_FAIL_SOFT restores this
                    # snapshot so the glitch is never latched as the band
                    # correction (found in a live-run root-cause analysis).
                    self._pilot_drift_snap      = self.frequency_drift
                    self.rx_stats['pilot_snr']  = round(snr, 2)
                    _dbg(f"PILOT_OK: snr={snr:.2f} drift={self.frequency_drift:+.2f}Hz "
                         f"frames={self._pilot_frames}")
                    if self.on_pilot_start:
                        self.on_pilot_start(snr, self.frequency_drift)
            else:
                _dbg(f"PILOT accumulating: frames={self._pilot_frames}/{_PILOT_MIN_FRAMES} "
                     f"drift={self.frequency_drift:+.2f}Hz snr={snr:.2f}")
            return

        # Pilot missed – decay counter to avoid stale accumulation
        if self._pilot_frames > 0 and not self._pilot_sustained:
            self._pilot_miss_streak += 1
            if self._pilot_miss_streak > _PILOT_DECAY_AFTER:
                self._pilot_frames      = max(0, self._pilot_frames - 1)
                self._pilot_miss_streak = 0
                _dbg(f"PILOT decay: frames now={self._pilot_frames}")

        # ── START marker ─────────────────────────────────────────────────────
        if (abs(peak_freq - self._start_freq) <= 10 or
                abs(peak_freq - (self._start_freq + self.frequency_drift)) <= 10):
            if not self._pilot_sustained:
                return
            if self._ctrl_pending == 'START':
                self._ctrl_count += 1
            else:
                self._ctrl_pending = 'START'
                self._ctrl_count   = 1
            _dbg(f"START accumulating: {self._ctrl_count}/{_CTRL_MIN_FRAMES} "
                 f"peak={peak_freq:.1f}Hz snr={snr:.2f}")
            if self._ctrl_count != _CTRL_MIN_FRAMES:
                return
            # ── Accepted START ─────────────────────────────────────────────
            self._pilot_frames      = 0
            self._pilot_miss_streak = 0
            self._pilot_sustained   = False
            self._ctrl_pending      = None
            for b in self._hop_bands:
                self._cal_buf[b].clear()
                self._cal_mid_buf[b].clear()
            self.is_calibrating = True
            self.fec_rx_active  = False
            self.fec_rx_syms    = []
            self.fec_rx_conf    = []
            self.fec_rx_times   = []
            self.signal_on      = False
            self._eom_hits      = 0
            self._quiet_start   = None
            self.rx_stats = {'snr': [], 'conf': [], 'squelch_n': 0,
                             't_start': None, 'pilot_snr': None}
            _dbg(f"START_MARKER: snr={snr:.2f} drift={self.frequency_drift:+.2f}Hz")
            if self.on_start_marker:
                self.on_start_marker(snr, self.frequency_drift)
            return

        # ── END marker (finalise calibration) ────────────────────────────────
        if ((abs(peak_freq - self._end_freq) <= 10 or
                abs(peak_freq - (self._end_freq + self.frequency_drift)) <= 10)
                and self.is_calibrating):
            if self._ctrl_pending == 'END':
                self._ctrl_count += 1
            else:
                self._ctrl_pending = 'END'
                self._ctrl_count   = 1
            _dbg(f"END accumulating: {self._ctrl_count}/{_CTRL_MIN_FRAMES} "
                 f"peak={peak_freq:.1f}Hz")
            if self._ctrl_count != _CTRL_MIN_FRAMES:
                return
            self._ctrl_pending = None

            n_pts = sum(len(self._cal_buf[b]) + len(self._cal_mid_buf[b])
                        for b in self._hop_bands)
            if n_pts < _MIN_CAL_PTS:
                # Soft-fail recovery: continue with the PILOT-derived drift
                # for ALL bands rather than abort. Observed over the air:
                # the receiver consistently sees the END marker frequency
                # during the CAL window (CAL tones at 1100/1281/1500/1681/
                # 1900/2081 Hz never become the peak), so 0/15 CAL points is
                # the norm in this setup. Falling through with band_drift
                # set to the pilot drift lets data decoding still work when
                # the TX/RX clocks are well-matched (typical USB CODEC pair).
                self.frequency_drift = self._pilot_drift_snap   # v120: un-latch gap glitch
                _dbg(f"CAL_FAIL_SOFT: only {n_pts}/{_MIN_CAL_PTS} calibration "
                     f"points - falling through with PILOT_OK snapshot "
                     f"drift={self.frequency_drift:+.2f}Hz applied to all bands")
                for b in self._hop_bands:
                    self.band_drift[b]     = self.frequency_drift
                    self.band_drift_mid[b] = self.frequency_drift
                self.is_calibrating = False
                self.fec_rx_active  = True
                self.signal_on      = True
                self._ctrl_pending  = None
                self._ctrl_count    = 0
                if self.on_calibration_ok:
                    self.on_calibration_ok(
                        self.band_drift, self.band_drift_mid,
                        n_pts, self.frequency_drift,
                    )
                return

            for b in self._hop_bands:
                if self._cal_buf[b]:
                    self.band_drift[b] = float(np.median(self._cal_buf[b]))
                if self._cal_mid_buf[b]:
                    self.band_drift_mid[b] = float(np.median(self._cal_mid_buf[b]))

            # Consistency validation – clamp outliers to global median
            all_vals   = ([self.band_drift[b]     for b in self._hop_bands] +
                          [self.band_drift_mid[b]  for b in self._hop_bands])
            global_med = float(np.median(all_vals))
            for b in self._hop_bands:
                if abs(self.band_drift[b] - global_med) > 20:
                    self.band_drift[b] = global_med
                if abs(self.band_drift_mid[b] - global_med) > 20:
                    self.band_drift_mid[b] = global_med

            self.is_calibrating  = False
            self.fec_rx_active   = True
            self.fec_rx_syms     = []
            self.fec_rx_conf     = []
            self.fec_rx_times    = []
            self._candidate_sym   = None
            self._candidate_count = 0
            self._last_sym        = None

            cal_info = "  ".join(
                f"B{int(b):.0f}:({self.band_drift[b]:+.1f}/{self.band_drift_mid[b]:+.1f})"
                for b in self._hop_bands
            )
            _dbg(f"CAL_OK: {n_pts} pts  pilot_drift={self.frequency_drift:+.2f}Hz  {cal_info}")
            if self.on_calibration_ok:
                self.on_calibration_ok(dict(self.band_drift),
                                       dict(self.band_drift_mid),
                                       n_pts,
                                       self.frequency_drift)
            return

        # ── EOM marker (tolerant accumulator) ─────────────────────────────────
        # Accumulate EOM-frequency hits in a wide window; fire once enough have landed.
        # _eom_hits is reset only when a real data symbol is accepted (see the FEC block),
        # so it stays ~0 during the message (data tones are at 1100-1900 Hz, EOM at 750 Hz)
        # and accumulates freely once the data tones stop — robust to the frequency scatter
        # and data-band churn that defeated the old strictly-consecutive test.
        _eom_det = (abs(peak_freq - self._eom_freq) <= _EOM_HZ_TOL or
                    abs(peak_freq - (self._eom_freq + self.frequency_drift)) <= _EOM_HZ_TOL)

        if _eom_det and self.fec_rx_active and self.fec_rx_syms:
            self._eom_hits += 1
            _dbg(f"EOM accumulating: {self._eom_hits}/{_EOM_MIN_HITS} "
                 f"peak={peak_freq:.1f}Hz snr={snr:.2f}")
            if self._eom_hits < _EOM_MIN_HITS:
                return

            n_syms = len(self.fec_rx_syms)
            _dbg(f"EOM accepted: snr={snr:.2f} n_syms={n_syms} hits={self._eom_hits}")
            self.signal_on        = False
            self._pilot_frames    = 0
            self._pilot_sustained = False
            self._eom_hits        = 0
            self._quiet_start     = None
            if self.on_eom:
                self.on_eom(snr, n_syms)
            self.fec_rx_active    = False
            self.fec_rx_syms      = []
            self.fec_rx_conf      = []
            self.fec_rx_times     = []
            self._candidate_sym   = None
            self._candidate_count = 0
            return

        # ── Block separator ───────────────────────────────────────────────────
        if (abs(peak_freq - self._bsep_freq) <= 10 or
                abs(peak_freq - (self._bsep_freq + self.frequency_drift)) <= 10):
            if self._ctrl_pending == 'SEP':
                self._ctrl_count += 1
            else:
                self._ctrl_pending = 'SEP'
                self._ctrl_count   = 1
            if self._ctrl_count != _CTRL_MIN_FRAMES:
                return
            self._ctrl_pending = None

            n_pad = 0
            if self.fec_rx_active:
                spb  = 20   # RS(12,4) with 5 bits/sym → 20 sym/block
                rest = len(self.fec_rx_syms) % spb
                if rest > 0:
                    n_pad = spb - rest
                    t_pad = self.fec_rx_times[-1] if self.fec_rx_times else self._stream_now
                    self.fec_rx_syms.extend([0] * n_pad)
                    self.fec_rx_conf.extend([0.0] * n_pad)
                    self.fec_rx_times.extend([t_pad] * n_pad)
            _dbg(f"BLOCK_SEP: n_pad={n_pad} total_syms={len(self.fec_rx_syms)}")
            if self.on_block_sep:
                self.on_block_sep(n_pad)
            return

        # ── Per-band calibration data collection ──────────────────────────────
        if self.is_calibrating:
            if rms < 0.10:
                return
            for b in self._hop_bands:
                if abs(peak_freq - b) <= _FREQ_STEP * 2:
                    drift = peak_freq - b
                    self._cal_buf[b].append(drift)
                    _dbg(f"CAL sample band={b:.0f}Hz  peak={peak_freq:.2f}Hz  "
                         f"drift={drift:+.2f}Hz  n={len(self._cal_buf[b])}")
                    return
                exp_mid = b + _MID_OFFSET
                if abs(peak_freq - exp_mid) <= _FREQ_STEP * 2:
                    drift = peak_freq - exp_mid
                    self._cal_mid_buf[b].append(drift)
                    _dbg(f"CAL mid  band={b:.0f}Hz  peak={peak_freq:.2f}Hz  "
                         f"drift={drift:+.2f}Hz  n={len(self._cal_mid_buf[b])}")
                    return
            return

        # ── FEC symbol detection ──────────────────────────────────────────────
        if not self.fec_rx_active:
            return

        sym, conf = self._get_closest_sym(peak_freq, snr=snr)

        # If global peak is outside data bands (QRM etc.), search band-by-band
        if sym is None:
            best_ls = 0.0
            best_lf = None
            for band in self._hop_bands:
                lo = max(0, int(band - _FREQ_STEP))
                hi = min(len(mag) - 1, int(band + _BANDWIDTH + _FREQ_STEP))
                if lo >= hi:
                    continue
                bi  = lo + int(np.argmax(mag[lo:hi + 1]))
                ls  = float(mag[bi]) / max(noise_floor, 1e-9)
                if ls > best_ls:
                    best_ls = ls
                    if 0 < bi < len(mag) - 1:
                        a, bm, c = mag[bi - 1], mag[bi], mag[bi + 1]
                        d = a - 2 * bm + c
                        best_lf = float(freqs[bi]) + (0.5 * (a - c) / d if d != 0 else 0.0)
                    else:
                        best_lf = float(freqs[bi])
            if best_lf is not None and best_ls >= _SNR_MIN:
                sym, conf = self._get_closest_sym(best_lf, snr=best_ls)
                if sym is not None:
                    _dbg(f"FALLBACK detect: band_peak={best_lf:.2f}Hz ls={best_ls:.2f}")

        if sym is not None:
            self._ctrl_pending = None
            now = self._stream_now

            if sym == self._candidate_sym:
                self._candidate_count += 1
            else:
                self._candidate_sym   = sym
                self._candidate_count = 1
                _dbg(f"CANDIDATE new sym={sym:02d} freq={peak_freq:.2f}Hz "
                     f"snr={snr:.2f} conf={conf:.3f}")

            if self._candidate_count >= _MIN_DETECT_COUNT:
                debounce = (_TONE_DURATION + _GAP_DURATION) * 0.6
                if sym != self._last_sym or (now - self._last_sym_time) > debounce:
                    self.fec_rx_syms.append(sym)
                    self.fec_rx_conf.append(conf)
                    self.fec_rx_times.append(now)
                    self._eom_hits = 0   # a real data symbol → still mid-message
                    self.rx_stats['snr'].append(round(snr, 2))
                    self.rx_stats['conf'].append(round(conf, 3))
                    if self.rx_stats['t_start'] is None:
                        self.rx_stats['t_start'] = now
                    _dbg(f"SYM accepted: sym={sym:02d} conf={conf:.3f} snr={snr:.2f} "
                         f"freq={peak_freq:.2f}Hz  total={len(self.fec_rx_syms)}")
                    if self.on_symbol:
                        self.on_symbol(sym, conf, snr, peak_freq)
                    self._last_sym        = sym
                    self._last_sym_time   = now
                    self._candidate_count = 0
                else:
                    _dbg(f"SYM debounced: sym={sym:02d} dt={now - self._last_sym_time:.3f}s")
        else:
            if self._candidate_sym is not None:
                _dbg(f"SYM reject: peak={peak_freq:.2f}Hz outside bands snr={snr:.2f}")
            self._candidate_sym   = None
            self._candidate_count = 0

    # ── Private helpers ────────────────────────────────────────────────────────

    def _local_snr(self, mag, target_hz, noise_floor, tol=15):
        """SNR in ±tol Hz window around target_hz, relative to local ±150 Hz context."""
        lo   = max(0, int(target_hz - tol))
        hi   = min(len(mag) - 1, int(target_hz + tol))
        peak = float(np.max(mag[lo:hi + 1]))

        ctx    = 150
        ctx_lo = max(0, int(target_hz - ctx))
        ctx_hi = min(len(mag) - 1, int(target_hz + ctx))
        left   = mag[ctx_lo:lo]
        right  = mag[hi + 1:ctx_hi + 1]
        ctx_arr = np.concatenate([left, right])
        local_floor = (float(np.median(ctx_arr))
                       if len(ctx_arr) >= 8 else max(noise_floor, 1e-9))
        local_floor = max(local_floor, 1e-9)
        return peak / local_floor

    def _get_closest_sym(self, peak_freq, snr=None):
        """Map peak_freq to (symbol, confidence) using calibrated band drift."""
        closest_band = None
        best_dist    = float("inf")
        for band in self._hop_bands:
            mid  = band + _BANDWIDTH / 2
            dist = abs(peak_freq - mid)
            if (dist < best_dist and
                    band - _FREQ_STEP <= peak_freq <= band + _BANDWIDTH + _FREQ_STEP):
                best_dist    = dist
                closest_band = band
        if closest_band is None:
            return None, 0.0

        drift_start = (self.band_drift[closest_band]
                       if self.band_drift[closest_band] != 0.0 else self.frequency_drift)
        drift_mid   = (self.band_drift_mid[closest_band]
                       if self.band_drift_mid[closest_band] != 0.0 else self.frequency_drift)
        rough     = peak_freq - closest_band
        t         = max(0.0, min(1.0, rough / _MID_OFFSET)) if _MID_OFFSET > 0 else 0.0
        corrected = peak_freq - (drift_start + t * (drift_mid - drift_start))
        offset    = corrected - closest_band

        sym    = int(round(offset / _FREQ_STEP))
        sym    = max(0, min(_FEC_SYMS - 1, sym))
        err_hz = abs(offset - sym * _FREQ_STEP)
        if err_hz > _FREQ_STEP * 0.75:
            return None, 0.0

        conf_base = max(0.0, 1.0 - err_hz / (_FREQ_STEP * 0.5))
        if snr is not None and snr > 0:
            snr_factor = min(snr / (_SNR_MIN * 2), 1.5)
            conf = max(0.0, min(1.0, 0.5 + (conf_base - 0.5) * snr_factor))
        else:
            conf = conf_base
        return sym, conf
