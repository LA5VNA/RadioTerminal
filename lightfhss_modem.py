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
LightFHSSModem – audio I/O orchestration layer for LightFHSS mode.

Imports from lightfhss_sync and lightfhss_protocol (one-way dependency:
those modules do NOT import from each other or from this module).

Public interface (mirrors the pattern used by other RadioTerminal modems):
  LightFHSSModem(center_freq, sample_rate, debug)
  .set_sync_callback(fn)     fn(synced, score, protocol, freq_hz)
  .set_rx_callback(fn)       fn(text, crc_ok, fec_mode)
  .set_dbg_callback(fn)      fn(msg_str)
  .process_audio_block(block) – feed a 1-D float32 audio block
  .modulate(text)            – returns (audio_f32, n_syms, n_blocks, fec_name)
  .set_cfo_hint(cfo_hz)      – RSID-measured dial offset; shifts the RX grid
  ._reset()                  – full state reset (call after TX)
  .is_transmitting           – bool flag; set True during TX to mute RX
  .center_freq               – Hz (read-only after init)
  .sample_rate               – Hz (read-only after init)
"""

import time
import numpy as np

from lightfhss_sync     import LightFHSSSyncDetector, _PILOT_HZ_TOL
from lightfhss_protocol import LightFHSSProtocol

_ANALYSIS_LEN    = 4096    # samples ≈ 93 ms at 44100 Hz → ≈ 10.8 Hz FFT resolution
_NOISE_EMA_ALPHA = 0.08    # ≈ 12-frame exponential moving average


class LightFHSSModem:
    """
    Orchestrates LightFHSSSyncDetector and LightFHSSProtocol.

    Audio is fed block-by-block via process_audio_block().
    Decoded text arrives through the rx_callback.
    Sync state changes arrive through the sync_callback.
    Debug lines arrive through the dbg_callback (when debug=True).
    """

    def __init__(self, center_freq=1500.0, sample_rate=44100, debug=False):
        self.center_freq  = float(center_freq)
        self.sample_rate  = int(sample_rate)
        self.debug        = debug

        # Peak TX amplitude (matches the per-mode *_TX_VOLUME convention).
        # Previously LIGHTFHSS_TX_VOLUME was never applied, so make_tone's
        # full-scale (±1.0) tones reached the soundcard and clipped (~1.7 %
        # of samples at 0 dBFS). Read it here and peak-normalise in modulate()
        # exactly like the other modems.
        try:
            import config as _cfg
            self._tx_volume = float(getattr(_cfg, "LIGHTFHSS_TX_VOLUME", 0.8))
        except Exception:
            self._tx_volume = 0.8

        self._sync  = LightFHSSSyncDetector(center_freq=center_freq, debug=debug)
        self._proto = LightFHSSProtocol(center_freq=center_freq,
                                        sample_rate=sample_rate)

        # Wire internal sync events to modem-level handlers
        self._sync.on_pilot_start      = self._on_pilot_start
        self._sync.on_start_marker     = self._on_start_marker
        self._sync.on_calibration_ok   = self._on_calibration_ok
        self._sync.on_calibration_fail = self._on_calibration_fail
        self._sync.on_symbol           = self._on_symbol
        self._sync.on_eom              = self._on_eom
        self._sync.on_block_sep        = self._on_block_sep

        # User-supplied callbacks (set via set_* methods)
        self._sync_cb = None   # fn(synced: bool, score: float, protocol: str, freq_hz: float|None)
        self._rx_cb   = None   # fn(text: str, crc_ok: bool, fec_mode: str)
        self._dbg_cb  = None   # fn(msg: str)

        # Audio analysis state
        self._sample_buf  = np.zeros(_ANALYSIS_LEN, dtype=np.float32)
        self._noise_ema   = 0.0
        self._stream_time = 0.0   # audio-stream clock fed to the sync debounce

        # TX / mute flag – set externally by radioterminal.py during TX
        self.is_transmitting = False

        # RSID CFO hint (set_cfo_hint); 0.0 = no hint = nominal grid
        self._cfo_hint         = 0.0
        self._cfo_hint_pending = False

    # ── Public API ─────────────────────────────────────────────────────────────

    def set_sync_callback(self, fn):
        """Register sync-status callback: fn(synced, score, protocol, freq_hz)."""
        self._sync_cb = fn

    def set_rx_callback(self, fn):
        """Register text-received callback: fn(text, crc_ok, fec_mode)."""
        self._rx_cb = fn

    def set_dbg_callback(self, fn):
        """Register debug output callback: fn(msg_str)."""
        self._dbg_cb = fn

    def _reset(self):
        """Full state reset. Call after TX ends or on stop."""
        self._sync.reset()
        if self._sync.freq_shift != self._cfo_hint:
            self._sync.set_freq_shift(self._cfo_hint)   # apply deferred hint
        self._cfo_hint_pending = False
        self._sample_buf[:] = 0.0
        self._noise_ema     = 0.0
        self.is_transmitting = False

    def set_cfo_hint(self, cfo_hz):
        """Centre the whole RX grid on an RSID-measured dial offset.

        Same contract as FHSSModem.set_cfo_hint (v118): fed by
        radioterminal._apply_rsid_detected_freq on the retune-off path,
        TX snap bias already removed by the caller. LightFHSS has no CFO
        search to steer; what its acquisition needs is the grid itself
        moved: pilot/START windows are +-20/+-10 Hz around DERIVED
        frequencies, and a baseline offset sweep showed
        acquisition starving beyond ~+-12-20 Hz and dying at +-24-28 Hz.
        Hint 0.0 is bit-identical to the old grid. A 3x-pilot-window
        sanity bound (+-60 Hz) rejects wild measurements - mirrors the
        FHSS 3x rule. The hint survives _reset(): a dial offset is
        physical and outlives any single frame. If a frame is in
        progress (same guard as the LFHSS RSID-reset path) the shift is
        DEFERRED to the next _reset so a running decode is never pulled
        off its grid mid-message; TX is irrelevant (RX-only change).
        """
        hint = float(cfo_hz)
        sane = 3.0 * _PILOT_HZ_TOL
        if hint > sane:
            hint = sane
        elif hint < -sane:
            hint = -sane
        self._cfo_hint = hint
        s = self._sync
        mid_frame = s.fec_rx_active or (
            bool(getattr(s, "_pilot_sustained", False)) and bool(s.fec_rx_syms))
        if mid_frame:
            self._cfo_hint_pending = True
            self._log("CFO hint %+.1f Hz deferred (frame in progress)" % hint)
        else:
            s.set_freq_shift(hint)
            self._cfo_hint_pending = False
            self._log("CFO hint %+.1f Hz applied to RX grid" % hint)

    def modulate(self, text):
        """
        Encode text into a LightFHSS TX audio frame.
        Returns (audio_f32, n_syms, n_blocks, fec_name).

        Peak-normalises to self._tx_volume so the burst never exceeds the
        configured TX amplitude (make_tone synthesises full-scale tones).
        """
        audio, n_syms, n_blocks, fec_name = self._proto.encode_text(text)
        audio = np.asarray(audio, dtype=np.float32)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 1e-9:
            audio = (audio * (self._tx_volume / peak)).astype(np.float32)
        return audio, n_syms, n_blocks, fec_name

    def process_audio_block(self, block):
        """
        Process one audio block from the RX stream.

        block: 1-D float32 numpy array (length = audio callback blocksize).
        Internally maintains a 4096-sample ring buffer for FFT analysis.
        Calls sync callbacks / rx callback when events are detected.
        """
        if self.is_transmitting:
            return

        n_new = len(block)
        self._stream_time += n_new / float(self.sample_rate)
        self._sample_buf[:-n_new] = self._sample_buf[n_new:]
        self._sample_buf[-n_new:] = block

        rms = float(np.sqrt(np.mean(block ** 2)))

        # FFT on the full 4096-sample window → ≈ 10.8 Hz resolution
        win      = np.hanning(_ANALYSIS_LEN)
        spectrum = np.fft.rfft(self._sample_buf * win, n=self.sample_rate)
        freqs    = np.fft.rfftfreq(self.sample_rate, 1.0 / self.sample_rate)
        mag      = np.abs(spectrum)
        peak_idx = int(np.argmax(mag))

        # Sub-bin accuracy via parabolic interpolation
        if 0 < peak_idx < len(mag) - 1:
            a, bm, c = mag[peak_idx - 1], mag[peak_idx], mag[peak_idx + 1]
            denom    = a - 2 * bm + c
            delta    = 0.5 * (a - c) / denom if denom != 0 else 0.0
            peak_freq = float(freqs[peak_idx]) + delta
        else:
            peak_freq = float(freqs[peak_idx])

        # EMA-filtered noise floor (robust to transient noise bursts)
        noise_mask = np.ones(len(mag), dtype=bool)
        noise_mask[max(0, peak_idx - 30):min(len(mag), peak_idx + 31)] = False
        noise_now       = float(np.median(mag[noise_mask]))
        self._noise_ema = ((1 - _NOISE_EMA_ALPHA) * self._noise_ema
                           + _NOISE_EMA_ALPHA * noise_now)
        noise_floor = max(noise_now, self._noise_ema)
        snr         = mag[peak_idx] / max(noise_floor, 1e-9)

        self._sync.process_frame(
            peak_freq, freqs, mag, snr, noise_floor, rms,
            debug_cb=self._dbg_cb if self.debug else None,
            stream_t=self._stream_time,
        )

    # ── Internal sync event handlers ───────────────────────────────────────────

    def _on_pilot_start(self, snr, drift_hz):
        self._log(f"Pilot sustained: snr={snr:.2f} drift={drift_hz:+.2f}Hz")
        if self._sync_cb:
            self._sync_cb(True, round(snr, 2), "PILOT", self._sync._pilot_freq)

    def _on_start_marker(self, snr, drift_hz):
        self._log(f"START marker received: snr={snr:.2f} drift={drift_hz:+.2f}Hz – calibrating…")
        if self._sync_cb:
            self._sync_cb(True, round(snr, 2), "CAL", self._sync._pilot_freq)

    def _on_calibration_ok(self, band_drift, band_drift_mid, n_pts, pilot_drift):
        band_info = "  ".join(
            f"B{int(b):.0f}:({band_drift[b]:+.1f}/{band_drift_mid[b]:+.1f})"
            for b in sorted(band_drift)
        )
        self._log(f"Calibration OK: {n_pts} pts  pilot_drift={pilot_drift:+.2f}Hz  {band_info}")
        if self._sync_cb:
            self._sync_cb(True, float(n_pts), "RX", self.center_freq)

    def _on_calibration_fail(self, n_pts, needed):
        self._log(f"Calibration FAILED: {n_pts}/{needed} calibration points – aborting")
        if self._sync_cb:
            self._sync_cb(False, 0.0, "CAL_FAIL", None)

    def _on_symbol(self, sym, conf, snr, freq_hz):
        self._log(f"SYM {sym:02d}  conf={conf:.3f}  snr={snr:.2f}  "
                  f"freq={freq_hz:.2f}Hz  total={len(self._sync.fec_rx_syms)}")
        if self._sync_cb:
            self._sync_cb(True, round(conf, 3), "RX", freq_hz)

    def _on_eom(self, snr, n_syms):
        """EOM received – apply erasures, decode, and call rx_callback."""
        # Snapshot accumulated symbols before reset
        syms  = list(self._sync.fec_rx_syms)
        conf  = list(self._sync.fec_rx_conf)
        times = list(self._sync.fec_rx_times)
        stats = {k: (list(v) if isinstance(v, list) else v)
                 for k, v in self._sync.rx_stats.items()}

        # Apply timing erasures
        syms, conf, n_ins, n_skip = self._proto.apply_timing_erasures(
            syms, conf, times)
        if n_ins or n_skip:
            self._log(f"Timing erasures: inserted={n_ins}  skipped_padding={n_skip}")

        # Statistics
        snr_list  = stats.get('snr', [])
        conf_list = stats.get('conf', [])
        avg_snr   = float(np.mean(snr_list))  if snr_list  else 0.0
        min_snr   = float(np.min(snr_list))   if snr_list  else 0.0
        avg_conf  = float(np.mean(conf_list)) if conf_list else 0.0
        min_conf  = float(np.min(conf_list))  if conf_list else 0.0
        low_conf  = sum(1 for c in conf_list if c < 0.50)
        rx_dur    = (round(time.time() - stats['t_start'], 1)
                     if stats.get('t_start') else 0.0)

        self._log(
            f"EOM: snr={snr:.2f}  n_syms={n_syms}  after_erasure={len(conf)}  "
            f"avg_snr={avg_snr:.2f}  min_snr={min_snr:.2f}  "
            f"avg_conf={avg_conf:.3f}  min_conf={min_conf:.3f}  "
            f"low_conf={low_conf}  squelch_drops={stats.get('squelch_n', 0)}  "
            f"pilot_snr={stats.get('pilot_snr')}  rx_dur={rx_dur}s"
        )

        # FEC decode
        text, crc_ok, fec_mode = self._proto.decode(
            syms, conf, avg_snr=avg_snr,
            debug_cb=self._dbg_cb if self.debug else None,
        )

        if text:
            self._log(f"DECODE OK: text={repr(text)}  crc_ok={crc_ok}  fec={fec_mode}")
        else:
            self._log(f"DECODE EMPTY: n_syms={n_syms}  avg_conf={avg_conf:.3f}  "
                      f"avg_snr={avg_snr:.2f}")

        # Signal sync end to GUI (indicator will hide after timeout)
        if self._sync_cb:
            self._sync_cb(False, 0.0, "", None)

        # Deliver decoded text
        if self._rx_cb and text:
            self._rx_cb(text, crc_ok, fec_mode)

    def _on_block_sep(self, n_pad):
        self._log(f"BLOCK_SEP: n_pad={n_pad}  syms_so_far={len(self._sync.fec_rx_syms)}")

    # ── Logging helper ─────────────────────────────────────────────────────────

    def _log(self, msg):
        """Write debug message via dbg_callback when debug is enabled."""
        if self.debug and self._dbg_cb:
            self._dbg_cb(f"[LightFHSS] {msg}")
