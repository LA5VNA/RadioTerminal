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

"""ifkp_modem.py - IFKP+ burst modem (incremental FSK, pluggable FEC)."""

from __future__ import annotations

import itertools
import math
import random
import time
from typing import List, Optional, Tuple

import numpy as np

from ifkp_protocol import IFKPProtocol
from ifkp_sync import get_ifkp_sync_system

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


class IFKPModem:
    def __init__(self, protocol=None, config_obj=None, debug: bool = False, sync_system=None):
        cfg = config_obj if config_obj is not None else config
        if cfg is None:
            raise RuntimeError("config object is required for IFKPModem")
        self.config = cfg
        self.debug = bool(debug)

        self.sample_rate = float(getattr(cfg, "IFKP_SAMPLE_RATE", 48000.0) or 48000.0)
        self.center_freq = float(getattr(cfg, "IFKP_CENTER_FREQ", 1500.0) or 1500.0)
        self._tx_freq: Optional[float] = None
        self._rx_freq = self.center_freq

        if sync_system is None:
            sync_system = get_ifkp_sync_system("IFKP", cfg)
        self.sync_system = sync_system

        if protocol is None:
            protocol = IFKPProtocol(sync_system=sync_system)
        self.proto = protocol

        self.num_tones = int(getattr(self.sync_system, "num_tones", 17))
        self.bits_per_symbol = int(getattr(self.sync_system, "bits_per_symbol", 4))
        self.symbol_mask = (1 << self.bits_per_symbol) - 1
        self.tone_spacing_hz = float(getattr(self.sync_system, "tone_spacing_hz", 15.625))
        self.samples_per_symbol = max(32, int(round(self.sample_rate / self.tone_spacing_hz)))
        self.tone_spacing_hz = float(self.sample_rate / self.samples_per_symbol)
        self.symbol_duration = float(self.samples_per_symbol / self.sample_rate)
        self.bandwidth_hz = float(self.tone_spacing_hz * max(1, self.num_tones - 1))

        self.preamble_tones = [int(t) % self.num_tones for t in getattr(self.sync_system, "preamble_tones", [0, 1, 2, 3])]
        self._preamble_len = len(self.preamble_tones)
        self._payload_prev_tone = int(getattr(self.sync_system, "payload_start_prev_tone", lambda: 0)())
        self._max_fec_symbols = max(128, int(getattr(cfg, "IFKP_MAX_FEC_SYMBOLS", 8192) or 8192))
        self._max_symbols_per_call = max(8, int(getattr(cfg, "IFKP_MAX_SYMBOLS_PER_CALL", 64) or 64))
        self._acq_step_div = max(2, int(getattr(cfg, "IFKP_ACQ_STEP_DIV", 8) or 8))
        self._acq_min_match = max(0.50, min(0.99, float(getattr(cfg, "IFKP_ACQ_MIN_MATCH", 0.75) or 0.75)))
        # May the fine timing refinement look past the coarse search window?
        self._acq_refine_past_edge = bool(
            getattr(cfg, "IFKP_ACQ_REFINE_PAST_EDGE", False))
        # Secondary (marginal) acquisition gate — now CONFIG-DRIVEN (was
        # hard-coded 0.40 / 1.5 in _try_acquire).  The relaxed branch only
        # ever caught noise in lab tests (real signals lock primary at
        # 0.83-0.92); the old 0.40 frac (= 0.30 effective floor) let pure
        # noise at 0.30-0.44 lock and emit garbage.  Raised so the effective
        # floor (_acq_min_match * frac) sits between noise and real signals.
        self._acq_secondary_min_score_frac = max(
            0.30, min(0.95, float(getattr(cfg, "IFKP_ACQ_SECONDARY_MIN_SCORE_FRAC", 0.67) or 0.67))
        )
        self._acq_secondary_min_e_ratio = max(
            1.0, float(getattr(cfg, "IFKP_ACQ_SECONDARY_MIN_E_RATIO", 2.0) or 2.0)
        )
        # Carrier-frequency-offset (CFO) search in acquisition. IFKP tone spacing is
        # tiny (~15.6 Hz), so the A/B sample-clock offset (~0.5 tone) shifts every tone
        # off the fixed RX grid and collapses the preamble. We estimate the offset at
        # acquisition and fold it into the RX matched filters (_build_tone_refs), so the
        # whole frame (preamble/header/data) demods on the corrected grid. TX is
        # unaffected (it uses _tone_freqs, left nominal).
        self._acq_cfo_enable = bool(getattr(cfg, "IFKP_ACQ_CFO_ENABLE", True))
        self._acq_cfo_range_tones = max(
            0.5, float(getattr(cfg, "IFKP_ACQ_CFO_RANGE_TONES", 1.5) or 1.5)
        )
        # Floor that the cheap df=0 pre-screen must clear before the expensive
        # joint timing×CFO search runs.  Must sit BELOW a CFO-depressed real
        # preamble (~0.46) yet ABOVE the pure-noise ceiling (~0.33); otherwise
        # the carrier offset depresses the df=0 score below the gate and the
        # search that would correct it never runs (see _try_acquire).
        self._acq_cfo_trigger_min_score = max(
            0.30, min(0.60, float(getattr(cfg, "IFKP_ACQ_CFO_TRIGGER_MIN_SCORE", 0.40) or 0.40))
        )
        self._cfo_hz = 0.0   # currently applied RX carrier-frequency offset (Hz)
        # Stream markers (v98) - the v96 VGR4FSK recipe.  TX inserts a known
        # 16-symbol marker after every _marker_interval-th data symbol (only
        # where more data follows); RX re-finds each marker within a
        # +/-_marker_window symbol window RELATIVE to the previous found
        # marker and corrects the symbol count AT that seam, so one lost
        # audio instant no longer displaces every later symbol.  Lost symbols
        # are refilled as floor-confidence PSEUDORANDOM erasures: measured
        # offline, the FEC survives
        # random-fill seams to 30+ symbols at every tested position but
        # zero-fill only to 13 at copy-aligned ones, because the LLR conf
        # floor of 0.05 keeps a little weight on erased bits and an all-zero
        # run biases the decoder systematically.  The marker symbols are a
        # fixed max-entropy sequence; the tone mapping is differential, so
        # the same marker lands on different tones at every position and can
        # never systematically imitate the acquisition preamble.
        self._markers_enabled = bool(
            getattr(cfg, "IFKP_STREAM_MARKERS_ENABLED", True))
        self._marker_interval = max(
            64, int(getattr(cfg, "IFKP_MARKER_INTERVAL_SYMBOLS", 500) or 500))
        self._marker_window = max(
            1, int(getattr(cfg, "IFKP_MARKER_SEARCH_WINDOW", 16) or 16))
        self._marker_min_match = max(
            1, int(getattr(cfg, "IFKP_MARKER_MIN_MATCH", 13) or 13))
        # Fixed 16-symbol sequence: gray-coded (5*i+3) mod 16 visits every
        # value once per 16 with no repeated runs and near-maximal steps.
        self._marker_syms: List[int] = [
            ((((5 * i + 3) % 16) >> 1) ^ ((5 * i + 3) % 16)) & 0xF
            for i in range(16)
        ]
        self._marker_len = len(self._marker_syms)
        # None = not yet decided for this frame, True/False once auto-detected.
        self._rx_markers_present: Optional[bool] = None
        self._preview_step_symbols = max(4, int(getattr(cfg, "IFKP_PREVIEW_STEP_SYMBOLS", 8) or 8))
        self._preview_min_symbols = max(8, int(getattr(cfg, "IFKP_PREVIEW_MIN_SYMBOLS", 16) or 16))
        self._preview_min_avg_conf = max(
            0.0, min(1.0, float(getattr(cfg, "IFKP_PREVIEW_MIN_AVG_CONF", 0.30) or 0.30))
        )
        # (The v73-v159 wall-clock cap on how often the preview could run,
        # IFKP_PREVIEW_MIN_INTERVAL_S, is gone in v160: a block is decoded
        # once, so there is nothing to rate-limit.)
        # A cap on how often the preview runs cannot cap how LONG one run
        # takes, and that is what actually costs audio.  The v73
        # preview re-decoded the whole run collected so far, so its cost grew
        # with the frame: measured on the lab machine, 0.055 s at 500 symbols,
        # 0.32 s at 3000, 1.007 s at the full 9225 of a 611-character message.
        # PortAudio will not hold more than about 0.100 s of input here, so
        # from roughly 900 symbols on, a single preview was long enough for the
        # sound card to throw audio away - and it did: 0.200 s went missing in
        # the middle of a live 592 s frame, displacing every symbol after it
        # and failing CRC while the tone confidence still read 0.80.
        # v160: the preview is INCREMENTAL - each FEC block is decoded once,
        # when it is complete, so one run costs one block decode whatever the
        # frame length.  The cap below is kept as a safety net: the preview
        # stops for the rest of the frame once ONE run has cost more than
        # this.  It is cosmetic - the frame is decoded again in full when it
        # ends - and a receiver that shows less text is worth more than one
        # that loses the message.
        self._preview_max_cost_s = max(
            0.0, float(getattr(cfg, "IFKP_PREVIEW_MAX_COST_S", 0.040) or 0.0)
        )
        self._preview_too_slow = False
        self._preview_enabled = bool(getattr(cfg, "IFKP_PREVIEW_ENABLE", True))
        # v160: the bytes the blocks decoded so far gave (a rejected block
        # leaves bytes_per_block zeros so the frame stays aligned) and how
        # many blocks they cover.
        self._rx_preview_bytes: List[int] = []
        self._rx_preview_blocks = 0

        self._tone_freqs = self._build_tone_freqs()
        self._tone_refs = self._build_tone_refs()
        self._window = np.kaiser(self.samples_per_symbol, 8.5).astype(np.float32)

        self._bpf, self._bpf_overlap = self._design_bpf()

        self._sync_callback = None
        self._synced = False
        self._last_sync_emit_ts = 0.0
        self._sync_emit_interval_s = 1.0

        self._last_tone_energies: Optional[np.ndarray] = None
        self._last_tone_complex: Optional[complex] = None

        # Optional DBPSK redundancy overlay. Entirely governed by config.
        # TX side is OFF by default to guarantee bit-identical output with
        # previous builds. RX side attempts PSK fallback only when MFSK
        # decode fails CRC (never replaces a successful MFSK decode).
        self._psk_tx_enabled = bool(getattr(cfg, "IFKP_PSK_OVERLAY_TX", False))
        self._psk_rx_enabled = bool(getattr(cfg, "IFKP_PSK_OVERLAY_RX", True))
        self._psk_phase_taper_ms = float(getattr(cfg, "IFKP_PSK_PHASE_TAPER_MS", 2.0) or 0.0)
        self._psk_min_tone_conf = float(getattr(cfg, "IFKP_PSK_MIN_TONE_CONF", 0.40) or 0.0)
        self._psk_min_tone_conf_fallback = float(
            getattr(cfg, "IFKP_PSK_MIN_TONE_CONF_FALLBACK", 0.15) or 0.0
        )
        # Session-wide counter of frames where the PSK overlay actually
        # produced the final output (MFSK strict path had failed CRC).
        self._psk_recovery_count = 0
        # Operator's PSK signature (callsign / handle), 1-6 ASCII chars.
        # Set externally via set_signature(); when non-empty, the PSK
        # overlay carries a repeated, CRC-protected copy of the signature
        # instead of redundant MFSK payload.  See ifkp_protocol for the
        # 8-byte frame format.
        self._signature: str = ""
        # Per-frame state captured by the modulator so the RX-side
        # signature decoder knows the per-rep coded-bit length.  In a
        # symmetric setup TX and RX use the same overlay/FEC config, so
        # RX can recompute this independently — but caching the last TX
        # value also helps when running TX and RX from the same modem
        # instance (e.g. unit tests, loopback diagnostics).
        self._last_tx_psk_rep_size: int = 0
        # Optional GUI callback invoked when an inbound frame's PSK
        # overlay yields a signature.  Signature: cb(signature, status)
        # where status is one of "ok", "corrupt", or "empty".
        self._psk_signature_callback = None
        # Optional debug logger.  Set externally via set_debug_logger() so
        # radioterminal can route IFKP+PSK diagnostics into its _debug.log.
        # When None, all _log() calls are no-ops.
        self._debug_logger = None
        # Rate-limit state for acquisition diagnostics (near-miss + heartbeat).
        # Without this, _try_acquire would flood the log every audio chunk.
        self._last_acq_log_ts = 0.0
        self._acq_log_min_interval_s = 5.0
        self._acq_best_score_window = 0.0
        self._acq_attempts_window = 0
        self._last_acq_heartbeat_ts = time.monotonic()
        self._acq_heartbeat_interval_s = 30.0
        # Adaptive backoff: when consecutive heartbeats report essentially
        # the same "nothing here" picture, double the interval (capped at
        # 10 minutes) to avoid filling the log with identical lines.  Reset
        # to 30s as soon as the best-score window changes meaningfully.
        self._acq_heartbeat_interval_max_s = 600.0
        self._acq_heartbeat_current_interval_s = 30.0
        self._acq_heartbeat_last_score = -1.0
        self._acq_heartbeat_repeat_count = 0

        self.rx_buffer = np.zeros(0, dtype=np.float32)
        self._rx_collecting = False
        # Timing-gate state (v128): the last IFKP_RX_TIMING_GATE_PROBE samples
        # consumed before the current symbol boundary (the early probe and a
        # retard read them), the smoothed early/late estimate, and the running
        # cumulative sample shift (diagnostics only).
        self._rx_prev_tail: Optional[np.ndarray] = None
        self._rx_shift_accum = 0
        self._rx_psk_phase_corr = 0.0
        self._rx_fine_align_pending = -1
        self._rx_timing_mu = 0.0
        self._rx_prev_tone = self._payload_prev_tone
        self._rx_header_syms: List[int] = []
        self._rx_header_energies: List[np.ndarray] = []
        self._rx_header_start_prev_tone = self._payload_prev_tone
        self._rx_header_complex: List[complex] = []
        self._rx_header_tone_freqs: List[float] = []
        self._rx_data_syms: List[int] = []
        self._rx_data_conf: List[float] = []
        self._rx_data_complex: List[complex] = []
        self._rx_data_tone_freqs: List[float] = []
        self._rx_data_tone_confs: List[float] = []
        self._rx_target_fec_symbols: Optional[int] = None
        # Shorter header readings still to be tried, when the soft and hard
        # header decoders disagree and only the payload CRC can settle it.
        self._rx_target_alts: List[int] = []
        self._rx_preview_text = ""
        self._rx_last_preview_symbols = 0
        self._rx_preview_started = False
        self._rx_acq_via_secondary = False
        self._rx_acq_score = 0.0
        # Strong-validation flag: set True when soft+hard headers agreed
        # exactly.  When True, the late frame-abort checkpoints (96, 256
        # symbols) are skipped — we treat agreement as conclusive evidence
        # the acquisition is real, even if individual symbol confidence is
        # marginal (e.g., weak-but-real distant signal).  Only the very
        # first checkpoint (32 symbols / 0.18 conf) still applies to catch
        # pure-noise locks.
        self._rx_header_strong = False

    def _design_bpf(self):
        """Design a FIR bandpass filter centered on the IFKP passband."""
        margin_hz = self.bandwidth_hz * 0.25
        f_lo = max(1.0, self.center_freq - self.bandwidth_hz * 0.5 - margin_hz)
        f_hi = min(self.sample_rate * 0.5 - 1.0, self.center_freq + self.bandwidth_hz * 0.5 + margin_hz)
        ntaps = 129
        mid = ntaps // 2
        n = np.arange(ntaps, dtype=np.float64) - mid
        w_lo = 2.0 * f_lo / self.sample_rate
        w_hi = 2.0 * f_hi / self.sample_rate
        h = np.zeros(ntaps, dtype=np.float64)
        for i in range(ntaps):
            if n[i] == 0:
                h[i] = w_hi - w_lo
            else:
                h[i] = (np.sin(np.pi * w_hi * n[i]) - np.sin(np.pi * w_lo * n[i])) / (np.pi * n[i])
        h *= np.kaiser(ntaps, 8.5)
        center_phase = 2.0 * np.pi * self.center_freq * np.arange(ntaps) / self.sample_rate
        gain = np.abs(np.sum(h * np.exp(-1j * center_phase)))
        if gain > 1e-12:
            h /= gain
        overlap = np.zeros(ntaps - 1, dtype=np.float32)
        return h.astype(np.float64), overlap

    def _apply_bpf(self, x: np.ndarray) -> np.ndarray:
        """Apply streaming BPF using overlap-save."""
        if self._bpf is None or len(x) == 0:
            return x
        extended = np.concatenate((self._bpf_overlap, x.astype(np.float32)))
        y = np.convolve(extended, self._bpf, mode="valid")
        M = len(self._bpf)
        self._bpf_overlap = extended[-(M - 1) :].astype(np.float32)
        return y.astype(np.float32)

    def _build_tone_freqs(self) -> np.ndarray:
        bw = self.bandwidth_hz
        first = self.center_freq - (bw * 0.5)
        return np.asarray([first + i * self.tone_spacing_hz for i in range(self.num_tones)], dtype=np.float64)

    def _build_tone_refs(self) -> np.ndarray:
        # RX matched filters. Fold in the estimated carrier-frequency offset (_cfo_hz,
        # default 0) so the whole RX frame demods on the clock-corrected grid; with
        # _cfo_hz == 0 this is bit-identical to the nominal grid. _tone_freqs (used by
        # TX in modulate()) is NOT modified here, so TX stays nominal.
        n = np.arange(self.samples_per_symbol, dtype=np.float64)
        cfo = float(getattr(self, "_cfo_hz", 0.0))
        refs = []
        for f in self._tone_freqs:
            refs.append(np.exp(1j * 2.0 * np.pi * (float(f) + cfo) * n / self.sample_rate))
        return np.asarray(refs, dtype=np.complex128)

    def _demod_tone_with_conf(self, chunk: np.ndarray) -> Tuple[int, float]:
        x = np.asarray(chunk, dtype=np.float32)
        if len(x) < self.samples_per_symbol:
            xx = np.zeros(self.samples_per_symbol, dtype=np.float32)
            xx[: len(x)] = x
            x = xx
        elif len(x) > self.samples_per_symbol:
            x = x[: self.samples_per_symbol]

        xw = x * self._window
        corr = self._tone_refs @ xw.astype(np.complex128)
        e = np.abs(corr)
        self._last_tone_energies = e
        tone = int(np.argmax(e))
        best = float(e[tone])
        try:
            self._last_tone_complex = complex(corr[tone])
        except Exception:
            self._last_tone_complex = None

        mask = np.ones(len(e), dtype=bool)
        mask[max(0, tone - 1) : min(len(e), tone + 2)] = False
        noise_bins = e[mask]

        if len(noise_bins) >= 2:
            noise_rms = float(np.sqrt(np.mean(noise_bins ** 2)))
        elif len(noise_bins) == 1:
            noise_rms = float(noise_bins[0])
        else:
            noise_rms = 1e-12

        pnr = best / (noise_rms + 1e-12)

        if len(e) > 1:
            idx = np.argpartition(e, -2)[-2:]
            s0, s1 = float(e[idx[0]]), float(e[idx[1]])
            second = min(s0, s1) if tone in idx else max(s0, s1)
        else:
            second = 0.0
        ratio = best / (second + 1e-12)

        pnr_conf = max(0.05, min(1.0, (pnr - 1.5) / 4.5))
        ratio_conf = max(0.05, min(1.0, (ratio - 1.0) / 2.0))
        # Full-spectrum dominance term: posterior energy share of the winning
        # tone over ALL bins (softmax-like on energy^2).  PNR/ratio only look
        # at the noise floor and the single runner-up; this captures the case
        # where several tones compete (decision marginal -> low conf) vs one
        # tone clearly dominant (confident).  Feeds a better-calibrated soft
        # value to the per-bit LLR builder in the Viterbi decoder.  For a flat
        # spectrum post*Nbins -> 1 (floor); for a clean tone -> Nbins (high).
        e2 = e.astype(np.float64) ** 2
        tot_e2 = float(np.sum(e2))
        if tot_e2 > 0.0:
            post = float(e2[tone]) / tot_e2
            dom = post * float(len(e))  # 1.0 = uniform, up to len(e) = pure tone
            dist_conf = max(0.05, min(1.0, (dom - 1.0) / 3.0))
        else:
            dist_conf = 0.05
        conf = max(0.05, min(1.0, 0.45 * pnr_conf + 0.30 * ratio_conf + 0.25 * dist_conf))
        return tone, conf

    def _emit_sync(self, synced: bool, score: float = 0.0, info: str = "") -> None:
        if self._sync_callback is None:
            return
        self._last_sync_emit_ts = time.monotonic()
        fec = getattr(getattr(self.proto, "fec_handler", None), "display_name", None)
        label = "IFKP+" if not fec else str(fec)
        if info:
            label = f"{label} {info}"
        try:
            self._sync_callback(bool(synced), float(score), label, self._rx_freq)
        except Exception:
            pass

    def set_sync_callback(self, cb):
        self._sync_callback = cb

    def set_signature(self, signature: str) -> None:
        """Install the operator's PSK signature (1-6 ASCII chars).

        When non-empty AND PSK_TX is enabled, every transmitted frame's
        PSK overlay carries a repeated CRC-protected copy of this
        signature.  Empty string disables PSK injection on TX.
        """
        sig = (signature or "").strip().upper()[:6]
        if sig != self._signature:
            self._log(f"signature set to {sig!r} (was {self._signature!r})")
        self._signature = sig

    def set_psk_signature_callback(self, cb) -> None:
        """Install a GUI callback ``cb(signature, status)`` invoked on
        every collected RX frame.  ``status`` is one of:
          * ``"ok"``      — CRC validated, signature is the decoded text
          * ``"corrupt"`` — bits decoded but CRC mismatched
          * ``"empty"``   — no PSK bits available / decoder failure
        Pass ``None`` to remove a previously installed callback.
        """
        self._psk_signature_callback = cb if callable(cb) else None

    def set_debug_logger(self, cb) -> None:
        """Install an external debug-log callback ``cb(str)``.

        Used by radioterminal to route IFKP+PSK diagnostics into its
        shared _debug.log.  Set to None to disable logging.

        On install we immediately log the current overlay configuration
        so the operator can see at a glance whether PSK is actually
        going to be transmitted / received this session.
        """
        self._debug_logger = cb if callable(cb) else None
        if self._debug_logger is None:
            return
        overlay = getattr(self.proto, "psk_overlay", None)
        mode = getattr(overlay, "display_name", "(none)") if overlay else "(none)"
        self._log(
            f"startup: PSK_TX={'ON' if self._psk_tx_enabled else 'OFF'}  "
            f"PSK_RX={'ON' if self._psk_rx_enabled else 'OFF'}  "
            f"overlay_mode={mode}  "
            f"min_tone_conf={self._psk_min_tone_conf:.2f}/"
            f"{self._psk_min_tone_conf_fallback:.2f}  "
            f"taper_ms={self._psk_phase_taper_ms:.1f}"
        )
        if self._psk_tx_enabled and overlay is None:
            self._log(
                "startup WARNING: PSK_TX is ON but no overlay is configured "
                "— transmitted audio will NOT carry PSK overlay (will look "
                "like legacy MFSK to receivers)"
            )
        if not self._psk_tx_enabled:
            self._log(
                "startup NOTE: PSK_TX is OFF — transmitted audio is the "
                "bit-identical legacy MFSK waveform.  Receivers (incl. "
                "this one) will never see PSK overlay bits in your TX. "
                "To enable, set IFKP_PSK_OVERLAY_TX=True in config.py."
            )

    def _log(self, msg: str) -> None:
        cb = self._debug_logger
        if cb is None:
            return
        try:
            cb(f"IFKP/PSK: {msg}")
        except Exception:
            pass

    def _debug_log(self, tag: str, msg: str) -> None:
        if self.debug:
            print(f"[IFKP:{tag}] {msg}")

    def set_center_freq(self, freq_hz: float) -> None:
        self.center_freq = float(freq_hz)
        if self._tx_freq is None:
            self._rx_freq = self.center_freq
        self._tone_freqs = self._build_tone_freqs()
        self._cfo_hz = 0.0   # new centre -> re-estimate the offset at next acquisition
        self._tone_refs = self._build_tone_refs()
        self._bpf, self._bpf_overlap = self._design_bpf()

    def set_tx_freq(self, tx_freq_hz: Optional[float]) -> None:
        self._tx_freq = None if tx_freq_hz is None else float(tx_freq_hz)

    def effective_tx_freq(self) -> float:
        """Frequency this modem actually transmits data at (TX follows the centre
        unless an explicit TX freq was set). The RSID MUST be generated at this same
        frequency so the RSID and the data are never announced on different centres."""
        return self._tx_freq if self._tx_freq is not None else self.center_freq

    def set_rx_freq(self, rx_freq_hz: float) -> None:
        self._rx_freq = float(rx_freq_hz)

    def fec_from_name(self, name: str):
        _ = name
        return getattr(self.proto, "fec_handler", None)

    def _tones_to_audio(
        self,
        tones: List[int],
        tx_freq_hz: float,
        psk_bits: Optional[List[int]] = None,
        psk_bit_start_idx: int = 0,
    ) -> np.ndarray:
        """Render tone list to audio.

        If psk_bits is provided, it carries 1 bit per tone in `tones`,
        starting at index `psk_bit_start_idx`.  A bit value of 1 adds π
        to the starting phase of that symbol (DBPSK overlay).  A short
        cosine amplitude taper smooths symbol boundaries where a phase
        flip occurs, keeping out-of-band splatter comparable to pure MFSK.

        When psk_bits is None, the output is bit-identical to the
        original MFSK-only generator.
        """
        tones_safe = [int(t) % self.num_tones for t in tones]
        if not tones_safe:
            return np.zeros(0, dtype=np.float32)

        has_psk = psk_bits is not None and len(psk_bits) > 0
        N = self.samples_per_symbol
        out = np.zeros(len(tones_safe) * N, dtype=np.float32)
        phase = 0.0
        off = 0
        n = np.arange(N, dtype=np.float64)

        taper_n = 0
        taper_ramp: Optional[np.ndarray] = None
        if has_psk and self._psk_phase_taper_ms > 0.0:
            taper_n = int(max(0, min(N // 4, round(self._psk_phase_taper_ms * 1e-3 * self.sample_rate))))
            if taper_n >= 2:
                taper_ramp = 0.5 - 0.5 * np.cos(
                    np.pi * np.arange(taper_n, dtype=np.float32) / float(taper_n - 1)
                )
            else:
                taper_n = 0

        for i, t in enumerate(tones_safe):
            f = float(tx_freq_hz + (self._tone_freqs[t] - self.center_freq))
            bit = 0
            if has_psk:
                bi = i - int(psk_bit_start_idx)
                if 0 <= bi < len(psk_bits):
                    bit = 1 if int(psk_bits[bi]) & 1 else 0
            sym_phase = phase + (np.pi if bit else 0.0)
            ph = sym_phase + 2.0 * np.pi * f * n / self.sample_rate
            y = np.sin(ph).astype(np.float32)
            if taper_n > 0 and bit == 1:
                y[:taper_n] *= taper_ramp
            if taper_n > 0 and i + 1 < len(tones_safe):
                next_bit = 0
                if has_psk:
                    nb = (i + 1) - int(psk_bit_start_idx)
                    if 0 <= nb < len(psk_bits):
                        next_bit = 1 if int(psk_bits[nb]) & 1 else 0
                if next_bit == 1:
                    y[-taper_n:] *= taper_ramp[::-1]
            out[off : off + N] = y
            phase = float((ph[-1] + (2.0 * np.pi * f / self.sample_rate)) % (2.0 * np.pi))
            off += N
        return out

    def modulate(self, payload, fec_type: str = "VITERBI") -> np.ndarray:
        _ = fec_type
        tx_freq = self._tx_freq if self._tx_freq is not None else self.center_freq
        fec_symbols = [int(s) & self.symbol_mask for s in self.proto.encode(payload, mode="VITERBI")]
        if len(fec_symbols) > self._max_fec_symbols:
            # Cutting the list here used to be silent, and it did more damage
            # than losing the tail: the FEC encoder emits whole blocks of
            # symbols_per_block symbols, and a truncated count is not a
            # multiple of that.  The receiver's soft header decoder searches
            # only multiples of the block size, so it could never land on the
            # truncated length - it settled on a much smaller one instead and
            # delivered a fraction of the message (v69).
            raise ValueError(
                f"IFKP message too long: {len(fec_symbols)} FEC symbols, "
                f"the limit is {self._max_fec_symbols} "
                f"(IFKP_MAX_FEC_SYMBOLS)"
            )
        header_syms = self.sync_system.encode_header_fec_symbol_count(len(fec_symbols))
        # Stream markers (v98): a known 16-symbol sequence after every
        # _marker_interval-th data symbol, only where more data follows.  The
        # header still carries the DATA symbol count - the marker positions
        # follow from it, and the receiver strips them before decoding (old
        # receivers cannot read a marked stream; the format changes on the
        # air, exactly as VGR4FSK v96).  Marker symbols carry no PSK bit.
        n_markers = 0
        tx_syms = list(fec_symbols)
        marker_tone_idx: List[int] = []
        if self._markers_enabled and len(fec_symbols) > self._marker_interval:
            n_markers = (len(fec_symbols) - 1) // self._marker_interval
            tx_syms = []
            for k in range(n_markers + 1):
                seg = fec_symbols[k * self._marker_interval:
                                  (k + 1) * self._marker_interval]
                tx_syms.extend(seg)
                if k < n_markers:
                    marker_tone_idx.append(len(tx_syms))
                    tx_syms.extend(self._marker_syms)
        mapped_tones = self.sync_system.symbols_to_tones(
            header_syms + tx_syms,
            prev_tone=self._payload_prev_tone,
        )
        frame_tones = list(self.preamble_tones) + mapped_tones

        # Optional DBPSK signature overlay.  Carries a repeated copy of
        # the operator's signature (callsign / handle), CRC-protected,
        # in the per-symbol phase channel.  Preamble and header carry no
        # PSK so they remain clean sync refs — injection starts at the
        # first data symbol.
        psk_bits: Optional[List[int]] = None
        psk_bit_start_idx = 0
        psk_log_tag = "PSK_TX off (legacy MFSK only)"
        self._last_tx_psk_rep_size = 0
        if (
            self._psk_tx_enabled
            and getattr(self.proto, "psk_overlay", None) is not None
            and self._signature
        ):
            try:
                n_bits = len(fec_symbols)
                bits, rep_size = self.proto.encode_psk_signature_bits(
                    self._signature, n_bits
                )
                if not bits:
                    psk_log_tag = (
                        f"PSK_TX on but signature does not fit ({n_bits} PSK "
                        f"bits available, need at least {rep_size} for "
                        f"one rep) — skipping PSK this frame"
                    )
                elif len(bits) != n_bits:
                    self._log(
                        f"modulate WARNING: PSK encoder produced {len(bits)} "
                        f"bits but {n_bits} were expected — disabling PSK for "
                        f"this frame"
                    )
                    psk_log_tag = "PSK_TX requested but encoder size mismatch"
                else:
                    psk_bits = list(bits)
                    # Marker tones carry no PSK bit: insert a 0 at each
                    # marker position so the 1:1 bit-to-tone mapping stays
                    # aligned for the data symbols around them.
                    for mpos in marker_tone_idx:
                        psk_bits[mpos:mpos] = [0] * self._marker_len
                    psk_bit_start_idx = len(self.preamble_tones) + len(header_syms)
                    self._last_tx_psk_rep_size = int(rep_size)
                    n_reps = max(1, n_bits // rep_size)
                    psk_log_tag = (
                        f"PSK_TX on, signature={self._signature!r} "
                        f"injecting {n_bits} bits "
                        f"({n_reps} repetitions × {rep_size} bits/rep)"
                    )
            except Exception as exc:
                self._log(
                    f"modulate WARNING: encode_psk_signature_bits raised "
                    f"{type(exc).__name__}: {exc} — disabling PSK for this frame"
                )
                psk_log_tag = "PSK_TX requested but encoder failed"
        elif self._psk_tx_enabled and not self._signature:
            psk_log_tag = "PSK_TX on but no signature configured (skipping PSK)"
        elif self._psk_tx_enabled:
            psk_log_tag = "PSK_TX on but no overlay configured (legacy MFSK only)"

        self._log(
            f"modulate: payload_bytes={len(self.proto._to_bytes(payload))} "
            f"fec_symbols={len(fec_symbols)} preamble={len(self.preamble_tones)} "
            f"header={len(header_syms)} markers={n_markers}"
            f"x{self._marker_len} -> {psk_log_tag}"
        )

        out = self._tones_to_audio(
            frame_tones,
            tx_freq,
            psk_bits=psk_bits,
            psk_bit_start_idx=psk_bit_start_idx,
        )

        tx_vol = float(getattr(self.config, "IFKP_TX_VOLUME", getattr(self.config, "TX_VOLUME", 0.2)))
        out *= tx_vol
        fade_n = min(len(out) // 2, max(8, int(0.005 * self.sample_rate)))
        if fade_n > 0:
            ramp = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            out[:fade_n] *= ramp
            out[-fade_n:] *= ramp[::-1]
        return out.astype(np.float32, copy=False)

    def _reset_collecting_state(self) -> None:
        self._rx_collecting = False
        self._rx_prev_tail = None
        self._rx_shift_accum = 0
        self._rx_psk_phase_corr = 0.0
        self._rx_fine_align_pending = -1
        self._rx_timing_mu = 0.0
        self._rx_prev_tone = self._payload_prev_tone
        self._rx_header_syms = []
        self._rx_header_energies = []
        self._rx_header_complex = []
        self._rx_header_tone_freqs = []
        self._rx_header_start_prev_tone = self._payload_prev_tone
        self._rx_data_syms = []
        self._rx_data_conf = []
        self._rx_data_complex = []
        self._rx_data_tone_freqs = []
        self._rx_data_tone_confs = []
        self._rx_target_fec_symbols = None
        self._rx_target_alts = []
        self._rx_markers_present = None
        self._rx_preview_text = ""
        self._rx_last_preview_symbols = 0
        self._rx_preview_started = False
        self._preview_too_slow = False
        self._rx_preview_bytes = []
        self._rx_preview_blocks = 0
        self._rx_header_strong = False

    def _try_emit_preview(self, outputs: List[str]) -> None:
        """v160 live preview: decode each FEC block ONCE, when it is complete.

        The v73 preview re-decoded the whole run collected so far on every
        step (cost grew with the frame, see __init__); this one decodes only
        the blocks that became complete since the last run and appends their
        bytes, so one run costs one block decode whatever the frame length.
        A rejected block leaves bytes_per_block zeros so the frame prefix
        stays aligned (shown as '?').  The text is tentative - no CRC - and
        the CRC-checked decode at frame end replaces it on the screen.
        """
        if self._rx_target_fec_symbols is None or not self._preview_enabled:
            return
        if self._preview_too_slow:
            return
        h = getattr(self.proto, "fec_handler", None)
        spb = int(getattr(h, "symbols_per_block", 0) or 0)
        bpb = int(getattr(h, "bytes_per_block", 0) or 0)
        if h is None or spb <= 0 or bpb <= 0:
            return
        have = len(self._rx_data_syms)
        # One look per block of RAW symbols: the marker strip below is O(n)
        # and must not run on every symbol.
        if (have - self._rx_last_preview_symbols) < spb:
            return
        self._rx_last_preview_symbols = have

        target = int(self._rx_target_fec_symbols)
        if self._rx_markers_present:
            # Marked stream: markers out, tail truncated (no erasure padding
            # for a partial view).  Blocks before the first marker are the
            # raw stream either way, so the undecided phase needs no wait.
            syms, confs, _seams, _idx = self._strip_markers_rx(
                target, pad_tail=False)
        else:
            syms, confs = self._rx_data_syms, self._rx_data_conf
        n_blocks = min(len(syms), target) // spb
        if (self._rx_markers_present is None
                and self._n_markers_for(target) > 0):
            # Marker presence is decided ~30 symbols after the first marker
            # position; until then only the blocks that end before it are
            # marker-free in either format.
            n_blocks = min(n_blocks, self._marker_interval // spb)
        if n_blocks <= self._rx_preview_blocks:
            return

        started = time.perf_counter()
        for b in range(self._rx_preview_blocks, n_blocks):
            s0 = b * spb
            try:
                out = list(h.decode_block(syms[s0:s0 + spb],
                                          conf_block=confs[s0:s0 + spb]))
            except Exception:
                out = []
            if len(out) < bpb:
                out = out + [0] * (bpb - len(out))
            self._rx_preview_bytes.extend(out[:bpb])
        self._rx_preview_blocks = n_blocks
        cost = time.perf_counter() - started
        if self._preview_max_cost_s > 0.0 and cost > self._preview_max_cost_s:
            self._preview_too_slow = True
            self._log(
                f"preview stopped for this frame: one run cost {cost:.3f} s "
                f"for {n_blocks} blocks, over the {self._preview_max_cost_s:.3f} s "
                f"budget - holding the interpreter that long makes the sound "
                f"card drop input, which displaces every later symbol"
            )

        preview = self.proto._parse_frame_prefix(self._rx_preview_bytes)
        preview = "".join(c if ((c >= " " and not "\x7f" <= c <= "\x9f") or c == "\n") else "?"
                          for c in preview)
        if not preview or len(preview) <= len(self._rx_preview_text):
            return
        if not preview.startswith(self._rx_preview_text):
            return
        delta = preview[len(self._rx_preview_text):]
        if not delta:
            return

        if not self._rx_preview_started:
            outputs.append(f"\n{delta}")
            self._rx_preview_started = True
        else:
            outputs.append(delta)
        self._rx_preview_text = preview
        delta_safe = delta.replace("\n", "\\n").replace("\r", "\\r")
        self._log(
            f"preview emit: +{len(delta)}ch '{delta_safe}' "
            f"(blocks={n_blocks} symbols={have}/{target} cost={cost:.3f}s)"
        )

    # -- Stream markers (v98) ---------------------------------------------

    def _n_markers_for(self, data_target: int) -> int:
        """Markers the transmitter inserts for a frame of data_target symbols."""
        if not self._markers_enabled or int(data_target) <= self._marker_interval:
            return 0
        return (int(data_target) - 1) // self._marker_interval

    def _rx_raw_needed(self, data_target: int) -> int:
        """Raw symbols to collect before attempting data_target symbols.

        A markerless stream (old format, auto-detected) needs exactly the
        data count; a marked stream carries the markers on top of it.
        """
        n = int(data_target)
        if self._rx_markers_present is False:
            return n
        return n + self._n_markers_for(n) * self._marker_len

    def _marker_match_at(self, q: int) -> int:
        """Hard-match score (0-16) of the marker sequence at raw position q."""
        syms = self._rx_data_syms
        score = 0
        for i, ms in enumerate(self._marker_syms):
            if syms[q + i] == ms:
                score += 1
        return score

    def _marker_best_near(self, base: int) -> Tuple[int, int]:
        """Best (offset, score) for a marker within +/-window of raw pos base."""
        have = len(self._rx_data_syms)
        best_off, best_score = 0, -1
        for off in range(-self._marker_window, self._marker_window + 1):
            q = base + off
            if q < 0 or q + self._marker_len > have:
                continue
            s = self._marker_match_at(q)
            if s > best_score:
                best_off, best_score = off, s
        return best_off, best_score

    def _detect_markers(self) -> None:
        """Decide once per frame whether the stream carries markers.

        Checked on the first marker position; a stream is declared
        markerless only after the SECOND position also misses, because a
        seam can damage one marker (the v96 recipe).  Frames no longer
        than one interval carry no markers in either format.
        """
        if self._rx_markers_present is not None or not self._markers_enabled:
            return
        target = int(self._rx_target_fec_symbols or 0)
        n_mk = self._n_markers_for(target)
        if n_mk <= 0:
            return
        have = len(self._rx_data_syms)
        L, I, W = self._marker_len, self._marker_interval, self._marker_window
        if have < I + L + W:
            return
        _off1, best1 = self._marker_best_near(I)
        if best1 >= self._marker_min_match:
            self._rx_markers_present = True
            self._log(f"marker autodetect: {best1}/{L} at marker 1 - "
                      f"markers present")
            return
        if n_mk >= 2:
            if have < 2 * I + 2 * L + W:
                return
            _off2, best2 = self._marker_best_near(2 * I + L)
            if best2 >= self._marker_min_match:
                self._rx_markers_present = True
                self._log(f"marker autodetect: {best2}/{L} at marker 2 - "
                          f"markers present (marker 1 damaged: {best1}/{L})")
                return
        else:
            best2 = -1
        self._rx_markers_present = False
        self._log(f"marker autodetect: best {best1}/{L}"
                  + (f" and {best2}/{L}" if best2 >= 0 else "")
                  + " - no stream markers (old-format reception), "
                    "decoding as-is")

    def _seam_fill(self, seed: int, count: int) -> List[int]:
        """Erasure fill for a seam: PSEUDORANDOM symbols, not zeros.

        Measured offline: the FEC survives
        random-fill erasure runs to 30+ symbols at every tested position but
        zero-fill only to 13 at copy-aligned ones - the LLR confidence floor
        of 0.05 keeps a little weight on erased bits, so an all-zero run
        biases the decoder systematically while random fill averages out.
        """
        rng = random.Random(0x1F4B ^ int(seed))
        return [rng.randrange(self.symbol_mask + 1) for _ in range(count)]

    def _strip_markers_rx(
        self, n_data: int, pad_tail: bool = True
    ) -> Tuple[List[int], List[float], List[dict], List[int]]:
        """Strip stream markers from the raw RX run; repair counts at seams.

        Each marker is searched within +/-window of the position expected
        RELATIVE to the previous found marker, so corrections accumulate.
        A marker the search cannot find (a seam can land on and damage the
        marker itself) does not end the walk: the region between the two
        nearest FOUND markers is handled as one merged segment - the missed
        marker is removed at its best-match position inside it, and the
        whole region becomes the seam's uncertainty span.  A region whose
        raw count is off by d is repaired AT its end: lost symbols are
        refilled as floor-confidence pseudorandom erasures, surplus symbols
        are trimmed (the in-region damage position is unknown - the seam
        list lets _rotate_seams try the other block-aligned placements,
        with the frame CRC as the referee).

        Returns (data_syms, data_confs, seams, idx_map); idx_map[j] is the
        raw index behind data symbol j, or -1 for a refilled erasure - the
        PSK bookkeeping arrays are re-aligned through it.  With pad_tail
        False (the live preview) the tail is truncated instead of padded.
        """
        raw_syms = self._rx_data_syms
        raw_confs = self._rx_data_conf
        n_raw = len(raw_syms)
        I, L = self._marker_interval, self._marker_len
        n_mk = self._n_markers_for(n_data)

        out_syms: List[int] = []
        out_confs: List[float] = []
        out_idx: List[int] = []
        seams: List[dict] = []
        src = 0            # raw index where the pending region starts
        pending_segs = 0   # whole segments waiting in the pending region

        def flush_region(found: Optional[int], n_segs: int,
                         data_expected: int, last_score: int) -> None:
            """Consume raw[src:...] as one region of n_segs segments.

            found is the raw start of the anchoring marker (None for the
            unanchored case: assume nominal spacing, no measurable drift).
            n_segs-1 markers are buried inside the region; each is removed
            at its best-match position.
            """
            nonlocal src
            end = found if found is not None else min(
                n_raw, src + data_expected + (n_segs - 1) * L)
            idxs = list(range(src, end))
            # Remove each missed marker at its best-match position near its
            # nominal spot inside the region (max-likelihood location; the
            # marker IS in there even when damaged below the gate).
            for j in range(n_segs - 1):
                nominal = (j + 1) * I  # position in the CURRENT idxs list
                best_q, best_s = nominal, -1
                for off in range(-self._marker_window,
                                 self._marker_window + 1):
                    q = nominal + off
                    if q < 0 or q + L > len(idxs):
                        continue
                    s = sum(1 for i2, ms in enumerate(self._marker_syms)
                            if raw_syms[idxs[q + i2]] == ms)
                    if s > best_s:
                        best_q, best_s = q, s
                if pad_tail:
                    self._log(
                        f"marker inside merged region removed at its "
                        f"best-match position (score {best_s}/{L})")
                del idxs[best_q:best_q + L]
            d = (len(idxs) - data_expected) if found is not None else 0
            o0 = len(out_syms)
            seg_syms = [raw_syms[i] for i in idxs]
            seg_confs = [raw_confs[i] for i in idxs]
            seg_idx = list(idxs)
            if d < 0:
                m = -d
                seg_syms += self._seam_fill(o0, m)
                seg_confs += [0.0] * m
                seg_idx += [-1] * m
                if pad_tail:
                    self._log(
                        f"region of {n_segs} segment(s) ending at marker "
                        f"({last_score}/{L} match): {m} lost symbol(s) "
                        f"refilled as erasures at region end")
            elif d > 0:
                seg_syms = seg_syms[:data_expected]
                seg_confs = seg_confs[:data_expected]
                seg_idx = seg_idx[:data_expected]
                if pad_tail:
                    self._log(
                        f"region of {n_segs} segment(s) ending at marker "
                        f"({last_score}/{L} match): {d} surplus symbol(s) "
                        f"trimmed at region end")
            if d != 0:
                seams.append({
                    "out_start": o0,
                    "out_len": data_expected,
                    "d": d,
                    "real_syms": [raw_syms[i] for i in idxs],
                    "real_confs": [raw_confs[i] for i in idxs],
                })
            out_syms.extend(seg_syms[:data_expected])
            out_confs.extend(seg_confs[:data_expected])
            out_idx.extend(seg_idx[:data_expected])
            src = (found + L) if found is not None else (end + L)

        for k in range(n_mk):
            pending_segs += 1
            base = src + pending_segs * I + (pending_segs - 1) * L
            if base + L > n_raw + self._marker_window:
                pending_segs -= 1
                break  # preview: marker not yet received
            off, score = self._marker_best_near(base)
            if score >= self._marker_min_match:
                flush_region(base + off, pending_segs, pending_segs * I,
                             score)
                pending_segs = 0
            elif pad_tail and pending_segs == 1:
                self._log(f"marker {k + 1} not found (best {score}/{L}) - "
                          f"merging with the next segment")

        # Whatever segments never met a found marker: nominal spacing.
        while pending_segs > 0:
            flush_region(None, 1, I, -1)
            pending_segs -= 1

        tail_need = n_data - len(out_syms)
        if tail_need > 0:
            out_syms.extend(raw_syms[src:src + tail_need])
            out_confs.extend(raw_confs[src:src + tail_need])
            out_idx.extend(range(src, min(src + tail_need, n_raw)))
            short = n_data - len(out_syms)
            if short > 0 and pad_tail:
                out_syms.extend(self._seam_fill(len(out_syms), short))
                out_confs.extend([0.0] * short)
                out_idx.extend([-1] * short)
        return (out_syms[:n_data], out_confs[:n_data], seams,
                out_idx[:n_data])

    def _score_block_range(
        self, syms: List[int], confs: List[float], b0: int, b1: int
    ) -> int:
        """How many FEC blocks in [b0, b1) decode non-empty on this stream."""
        h = getattr(self.proto, "fec_handler", None)
        spb = int(getattr(h, "symbols_per_block", 0) or 0)
        if h is None or spb <= 0:
            return 0
        ok = 0
        for b in range(max(0, b0), b1):
            s0 = b * spb
            if s0 + spb > len(syms):
                break
            try:
                if h.decode_block(syms[s0:s0 + spb],
                                  conf_block=confs[s0:s0 + spb]):
                    ok += 1
            except Exception:
                pass
        return ok

    def _rotate_seams(self, syms, confs, seams, try_decode) -> str:
        """Search block-aligned placements of each seam's repair, CRC-judged.

        The strip places a seam's repair at the region END because the
        in-region damage position is unknown (tone confidence provably does
        not dip at a live loss).  A misplaced repair leaves every symbol
        between the true damage point and the placement confidently WRONG -
        worse than an erasure - so the candidates are first RANKED by a
        cheap block-local score (how many of the region's own FEC blocks
        decode; a wrong placement kills its neighbourhood), then tried in
        that order against the frame CRC via try_decode, which is the only
        arbiter that cannot be fooled by a confidently-wrong block.
        Mutates syms/confs to the winning (or best-ranked) placement.
        Returns the CRC-validated text, or "" if no placement validates.
        Wall-clock capped: one seam is ~a dozen candidates, the cap guards
        the pathological many-seams case.
        """
        h = getattr(self.proto, "fec_handler", None)
        spb = int(getattr(h, "symbols_per_block", 0) or 0)
        if h is None or spb <= 0 or not seams:
            return ""
        budget_s = 6.0
        started = time.monotonic()

        def build(seam: dict, p: int) -> Tuple[List[int], List[float]]:
            d = int(seam["d"])
            m = abs(d)
            real_syms = seam["real_syms"]
            real_confs = seam["real_confs"]
            o0 = int(seam["out_start"])
            if d < 0:
                s = real_syms[:p] + self._seam_fill(o0, m) + real_syms[p:]
                c = real_confs[:p] + [0.0] * m + real_confs[p:]
            else:
                s = real_syms[:p] + real_syms[p + m:]
                c = real_confs[:p] + real_confs[p + m:]
            n = int(seam["out_len"])
            return s[:n], c[:n]

        ranked: List[List[int]] = []
        for seam in seams:
            o0 = int(seam["out_start"])
            out_len = int(seam["out_len"])
            d = int(seam["d"])
            m = abs(d)
            n_real = len(seam["real_syms"])
            end_p = n_real if d < 0 else n_real - m
            b0 = o0 // spb
            b1 = min((o0 + out_len + spb - 1) // spb, len(syms) // spb)
            cands = [end_p]
            p = (spb - (o0 % spb)) % spb
            while p < end_p:
                cands.append(p)
                p += spb
            scored = []
            for p in cands:
                cs, cc = build(seam, p)
                trial_s = syms[:o0] + cs + syms[o0 + out_len:]
                trial_c = confs[:o0] + cc + confs[o0 + out_len:]
                scored.append(
                    (self._score_block_range(trial_s, trial_c, b0, b1), p))
            scored.sort(key=lambda t: -t[0])
            ranked.append([p for _s, p in scored])

        def commit(placements) -> None:
            for seam, p in zip(seams, placements):
                o0 = int(seam["out_start"])
                out_len = int(seam["out_len"])
                cs, cc = build(seam, p)
                syms[o0:o0 + out_len] = cs
                confs[o0:o0 + out_len] = cc

        # Try placements in rank order against the CRC.  Seams are searched
        # jointly but rank-guided - realistic frames carry 0-2 seams, and
        # the wall clock caps the pathological case.
        tried = 0
        for combo in itertools.product(*ranked):
            if (time.monotonic() - started) > budget_s:
                self._log(f"seam rotation stopped: {budget_s:.0f} s budget "
                          f"spent after {tried} placement(s)")
                break
            commit(list(combo))
            tried += 1
            text = try_decode(syms, confs)
            if text:
                self._log(
                    f"seam rotation: placement {list(combo)} validated the "
                    f"frame CRC after {tried} attempt(s)")
                return text
        # Nothing validated: leave the best-ranked placement in the stream
        # for the relaxed best-effort path.
        commit([r[0] for r in ranked])
        return ""

    def _is_block_aligned(self, count: int) -> bool:
        """True if count could have come out of the FEC encoder.

        The encoder emits whole blocks, so an honest symbol count is always a
        multiple of symbols_per_block - and that is also the only grid
        _soft_decode_header searches.
        """
        spb = int(getattr(getattr(self.proto, "fec_handler", None), "symbols_per_block", 1) or 1)
        return spb <= 1 or (count % spb) == 0

    def _soft_decode_header(self) -> int:
        """MLE header decode using saved tone energy vectors.

        Constrains the search to multiples of the FEC symbols_per_block,
        which dramatically reduces the candidate space and improves accuracy.
        """
        if len(self._rx_header_energies) < 8:
            return -1
        prev = self._rx_header_start_prev_tone
        spb = int(getattr(getattr(self.proto, "fec_handler", None), "symbols_per_block", 1) or 1)
        step = max(1, spb)
        best_count = -1
        best_energy = -1.0
        for count in range(step, self._max_fec_symbols + 1, step):
            syms = self.sync_system.encode_header_fec_symbol_count(count)
            tones = self.sync_system.symbols_to_tones(syms, prev)
            total = 0.0
            for i in range(min(8, len(tones), len(self._rx_header_energies))):
                total += float(self._rx_header_energies[i][tones[i]])
            if total > best_energy:
                best_energy = total
                best_count = count
        return best_count

    def _reset(self) -> None:
        self.rx_buffer = np.zeros(0, dtype=np.float32)
        if self._bpf is not None:
            self._bpf_overlap = np.zeros(len(self._bpf) - 1, dtype=np.float32)
        self._reset_collecting_state()
        # Drop any applied carrier-frequency offset so the next frame re-acquires from
        # the nominal grid (and acquisition's CFO estimate stays absolute).
        if self._cfo_hz != 0.0:
            self._cfo_hz = 0.0
            self._tone_refs = self._build_tone_refs()
        if self._synced:
            self._synced = False
            self._emit_sync(False, 0.0)

    def _score_preamble_at(self, off: int, N: int) -> float:
        hits = 0
        conf_sum = 0.0
        for i, expected in enumerate(self.preamble_tones):
            s0 = off + i * N
            seg = self.rx_buffer[s0 : s0 + N]
            tone, conf = self._demod_tone_with_conf(seg)
            if tone == expected:
                hits += 1
            conf_sum += conf
        hit_ratio = float(hits) / float(self._preamble_len)
        return 0.7 * hit_ratio + 0.3 * (conf_sum / float(self._preamble_len))

    def _score_preambles_batch(self, offsets, N: int) -> Tuple[int, float]:
        """Score EVERY candidate offset of the coarse acquisition scan in one
        vectorised pass and return (best_off, best_score).

        Numerically equivalent to calling _score_preamble_at per offset (same
        matched filters, same confidence formula; only the BLAS evaluation
        order differs, verified on live captures).  The point is cost: the
        scalar scan performs offsets x preamble_len (~137) separate
        _demod_tone_with_conf calls per audio block, measured at 58.6 ms per
        64 ms block on live radio noise - the whole real-time budget - which
        is what starved the RX worker and overflowed the audio queue
        (v100).  Here the ~137 small matrix-vector products
        collapse into two real matrix products.  All segments are full-length
        by construction (off <= len(rx_buffer) - preamble_len*N), so the
        zero-pad branch of _demod_tone_with_conf can never be needed."""
        offs = np.asarray(list(offsets), dtype=np.intp)
        if offs.size == 0:
            return -1, -1.0
        P = self._preamble_len
        T = self.num_tones
        idx = (offs[:, None] + np.arange(P, dtype=np.intp)[None, :] * N).reshape(-1)
        segs = np.lib.stride_tricks.sliding_window_view(self.rx_buffer, N)[idx]
        # Same value chain as the scalar path: float32 audio * float32 window,
        # then promoted for the complex-reference correlation.
        xw = (segs * self._window).astype(np.float64)
        refs = self._tone_refs
        # .real/.imag of a complex array are STRIDED views, and matmul on a
        # strided operand silently drops from BLAS to numpy's fallback loop
        # (~21 ms vs ~1.6 ms per product here — the whole 64 ms budget).
        # Contiguous copies (~0.2 ms) keep both products on BLAS.
        rr = np.ascontiguousarray(refs.real)
        ri = np.ascontiguousarray(refs.imag)
        e = np.hypot(rr @ xw.T, ri @ xw.T)  # (T, n_off*P)
        R = e.shape[1]
        cols = np.arange(R)
        tone = np.argmax(e, axis=0)
        best = e[tone, cols]
        # Noise floor over all bins except the winner and its two neighbours
        # (the scalar path's mask), as an RMS.
        noise_mask = np.abs(np.arange(T)[:, None] - tone[None, :]) > 1
        n_noise = noise_mask.sum(axis=0)
        e2 = e ** 2
        noise_rms = np.sqrt((e2 * noise_mask).sum(axis=0) / np.maximum(n_noise, 1))
        pnr = best / (noise_rms + 1e-12)
        second = np.partition(e, T - 2, axis=0)[T - 2, :]
        ratio = best / (second + 1e-12)
        pnr_conf = np.clip((pnr - 1.5) / 4.5, 0.05, 1.0)
        ratio_conf = np.clip((ratio - 1.0) / 2.0, 0.05, 1.0)
        tot_e2 = e2.sum(axis=0)
        post = np.where(tot_e2 > 0.0, e2[tone, cols] / np.maximum(tot_e2, 1e-300), 0.0)
        dom = post * float(T)
        dist_conf = np.where(tot_e2 > 0.0,
                             np.clip((dom - 1.0) / 3.0, 0.05, 1.0), 0.05)
        conf = np.clip(0.45 * pnr_conf + 0.30 * ratio_conf + 0.25 * dist_conf,
                       0.05, 1.0)
        expected = np.asarray(self.preamble_tones, dtype=tone.dtype)
        hits = (tone.reshape(-1, P) == expected[None, :]).sum(axis=1)
        scores = (0.7 * hits / float(P)
                  + 0.3 * conf.reshape(-1, P).mean(axis=1))
        k = int(np.argmax(scores))   # first max, same tie rule as the scalar loop
        return int(offs[k]), float(scores[k])

    def _preamble_energy_score(self, off: int, N: int) -> float:
        """Fractional energy at expected preamble tone bins."""
        score_sum = 0.0
        for i, expected in enumerate(self.preamble_tones):
            s0 = off + i * N
            seg = self.rx_buffer[s0 : s0 + N]
            if len(seg) < N:
                return 0.0
            xw = seg[:N] * self._window
            e = np.abs(self._tone_refs @ xw.astype(np.complex128))
            total_e = float(np.sum(e))
            if total_e > 0:
                score_sum += float(e[expected]) / total_e
        return score_sum / float(self._preamble_len)

    def _estimate_cfo_at(self, off: int, N: int) -> Tuple[float, int]:
        """Estimate the carrier-frequency offset at this timing offset by sweeping
        candidate CFOs and picking the one with the most preamble-tone hits. Scores
        cheaply by phase-rotating the existing matched filters (refs at f+cfo, the same
        convention _build_tone_refs uses), so the chosen CFO can be folded straight into
        _tone_refs. Returns (best_cfo_hz, best_hits). Acquisition-only; assumes the
        current _tone_refs are nominal (_cfo_hz == 0, which holds after _reset)."""
        nn = np.arange(N, dtype=np.float64)
        segs = []
        for i in range(self._preamble_len):
            s0 = off + i * N
            sg = self.rx_buffer[s0 : s0 + N]
            if len(sg) < N:
                return (0.0, 0)
            segs.append(sg[:N].astype(np.complex128) * self._window)

        def _hits_at(cfo: float) -> int:
            refs_c = self._tone_refs * np.exp(1j * 2.0 * np.pi * cfo * nn / self.sample_rate)
            h = 0
            for i, exp_tone in enumerate(self.preamble_tones):
                if int(np.argmax(np.abs(refs_c @ segs[i]))) == exp_tone:
                    h += 1
            return h

        sp = self.tone_spacing_hz
        rng = self._acq_cfo_range_tones
        best_cfo, best_hits = 0.0, _hits_at(0.0)
        # coarse: +/- range tones in 0.25-tone steps
        k = 1
        while k * 0.25 <= rng + 1e-9:
            for sgn in (-1.0, 1.0):
                cfo = sgn * k * 0.25 * sp
                h = _hits_at(cfo)
                if h > best_hits:
                    best_hits, best_cfo = h, cfo
            k += 1
        # fine: +/- 0.25 tone around the coarse best, 0.05-tone steps
        c0, j = best_cfo, 1
        while j * 0.05 <= 0.25 + 1e-9:
            for sgn in (-1.0, 1.0):
                cfo = c0 + sgn * j * 0.05 * sp
                h = _hits_at(cfo)
                if h > best_hits:
                    best_hits, best_cfo = h, cfo
            j += 1
        return (best_cfo, best_hits)

    def _preamble_hits(self, off: int, N: int, refs: np.ndarray) -> int:
        """Count how many of the preamble tones the given matched-filter bank `refs`
        (already CFO-shifted) recovers at timing offset `off`. Used for cheap fine-timing
        refinement once the joint search has fixed the carrier-frequency offset."""
        h = 0
        for i, exp_tone in enumerate(self.preamble_tones):
            s0 = off + i * N
            sg = self.rx_buffer[s0 : s0 + N]
            if len(sg) < N:
                break
            xw = sg[:N].astype(np.complex128) * self._window
            if int(np.argmax(np.abs(refs @ xw))) == exp_tone:
                h += 1
        return h

    def _try_acquire(self) -> bool:
        N = self.samples_per_symbol
        need = self._preamble_len * N
        if len(self.rx_buffer) < need:
            return False

        best_off = -1
        best_score = -1.0
        step = max(1, N // self._acq_step_div)
        # Restored OLD-pre-PSK behaviour: scan the first symbol-period
        # only.  The widened (1-second) search window introduced as part
        # of the PSK-overlay rework gave noise too many chances to score
        # above marginal real signals, which empirically dropped the
        # acquisition rate for normal sound-card / virtual-cable signals
        # below the OLD baseline.  All PSK-overlay TX/RX features are
        # unaffected — they live downstream of this acquisition gate.
        max_off = min(N, len(self.rx_buffer) - need)
        # The COARSE grid stops at one symbol period, but the FINE refinement
        # below may look past it: a frame starting just outside the window
        # otherwise locks at the edge on a partial preamble.  See config.py,
        # IFKP_ACQ_REFINE_PAST_EDGE.
        refine_hi = (len(self.rx_buffer) - need
                     if self._acq_refine_past_edge else max_off)

        best_cfo = 0.0
        # Cheap df=0 pre-screen (the original coarse timing scan) — runs EVERY attempt.
        # It decides whether a preamble is plausibly present at all, WITHOUT paying for a
        # CFO sweep on every (mostly-noise) attempt: doing the full joint search every
        # time starves the RX worker and overflows the audio queue (dropped blocks).
        # v100: the scan is one vectorised pass (was ~137 scalar demod calls =
        # 58.6 ms per 64 ms block on live noise, which ALSO starved the worker).
        best_off, best_score = self._score_preambles_batch(
            range(0, max_off + 1, step), N)

        if (self._acq_cfo_enable and best_off >= 0
                and best_score >= self._acq_cfo_trigger_min_score):
            # A preamble is plausibly present (df=0 score above the noise ceiling ~0.33;
            # the trigger floor is deliberately BELOW the secondary-accept floor because a
            # real preamble carrying a ~0.5-tone carrier offset only scores ~0.46-0.48 at
            # df=0 — the offset depresses the very score that must clear this gate, so a
            # too-high floor would skip the search that corrects it). Only NOW spend a
            # JOINT (timing x CFO) search
            # across the whole symbol period — under a clock offset the df=0 peak need not
            # sit at the true offset, so scan all offsets, keep the global-best (off, cfo)
            # by preamble-tone hits, then refine timing cheaply at that fixed CFO.
            best_hits = -1
            for off in range(0, max_off + 1, step):
                cfo_o, hits_o = self._estimate_cfo_at(off, N)
                if hits_o > best_hits:
                    best_hits, best_off, best_cfo = hits_o, off, cfo_o
            if best_hits >= 1:
                nn = np.arange(N, dtype=np.float64)
                refs_c = self._tone_refs * np.exp(
                    1j * 2.0 * np.pi * best_cfo * nn / self.sample_rate)
                fstep = max(1, step // 8)
                f_lo = max(0, best_off - step)
                f_hi = min(refine_hi, best_off + step)
                for off in range(f_lo, f_hi + 1, fstep):
                    if off == best_off:
                        continue
                    hits_o = self._preamble_hits(off, N, refs_c)
                    if hits_o > best_hits:
                        best_hits, best_off = hits_o, off
            if best_hits >= 0:
                best_score = best_hits / float(self._preamble_len)
        elif (not self._acq_cfo_enable and best_off >= 0
                and best_score >= self._acq_min_match * 0.50):
            fine_lo = max(0, best_off - step)
            fine_hi = min(refine_hi, best_off + step)
            for off in range(fine_lo, fine_hi + 1):
                if off % step == 0:
                    continue
                score = self._score_preamble_at(off, N)
                if score > best_score:
                    best_score = score
                    best_off = off

        # Restored OLD-pre-PSK secondary threshold (hard-coded 0.40 ×
        # _acq_min_match = 0.30 effective floor when _acq_min_match=0.75)
        # and secondary-energy ratio (hard-coded 1.5 × per-bin chance).
        # The downstream PSK fallback can recover frames that MFSK CRC
        # rejects, so over-strict acquisition is no longer needed to
        # avoid false locks.
        accepted = False
        accept_reason = ""
        accept_via_secondary = False
        if self._acq_cfo_enable:
            # CFO path: accept only on a STRONG preamble (>= min_match fraction of the 16
            # tones) at the jointly-found timing+offset, then fold the CFO into the RX
            # matched filters for the whole frame (preamble + header + data demod). The
            # old loose secondary accept is bypassed here: it false-locked on scrambled,
            # off-frequency windows and then failed header validation.
            if best_off >= 0 and best_score >= self._acq_min_match:
                self._cfo_hz = float(best_cfo)
                self._tone_refs = self._build_tone_refs()
                accepted = True
                hits = int(round(best_score * self._preamble_len))
                accept_reason = (f"joint CFO df={best_cfo:+.1f}Hz "
                                 f"({best_cfo / self.tone_spacing_hz:+.2f} tones), "
                                 f"{hits}/{self._preamble_len} preamble tones")
                if best_cfo != 0.0:
                    self._log(
                        f"acquisition CFO-LOCK: df={best_cfo:+.1f}Hz "
                        f"({best_cfo / self.tone_spacing_hz:+.2f} tones) -> "
                        f"{hits}/{self._preamble_len} preamble tones — applying to frame demod")
        else:
            if best_off >= 0 and best_score >= self._acq_min_match:
                accepted = True
                accept_reason = "score>=threshold"
            elif best_off >= 0 and best_score >= self._acq_min_match * self._acq_secondary_min_score_frac:
                chance = 1.0 / max(2.0, float(self.num_tones))
                e_score = self._preamble_energy_score(best_off, N)
                if e_score >= chance * self._acq_secondary_min_e_ratio:
                    accepted = True
                    accept_via_secondary = True
                    accept_reason = (
                        f"score>={self._acq_min_match*self._acq_secondary_min_score_frac:.2f}"
                        f" + e_score={e_score:.2f}>={chance*self._acq_secondary_min_e_ratio:.2f}"
                    )

        # Rolling stats for the acquisition heartbeat / near-miss log.
        if best_score > self._acq_best_score_window:
            self._acq_best_score_window = best_score
        self._acq_attempts_window += 1

        if not accepted:
            now = time.monotonic()
            # Per-attempt near-miss line: only when something promising
            # was seen and we haven't logged recently.
            if best_score >= self._acq_min_match * 0.50 and (
                now - self._last_acq_log_ts
            ) >= self._acq_log_min_interval_s:
                self._last_acq_log_ts = now
                self._log(
                    f"acquisition NEAR-MISS: best_score={best_score:.2f} "
                    f"(need >={self._acq_min_match:.2f}) at offset={best_off} "
                    f"buffer={len(self.rx_buffer)} samples — signal too weak "
                    f"or misaligned"
                )
                # DIAGNOSTIC (item 8, debug-gated + rate-limited): why does the preamble
                # score cap low? Dump, at the best offset, each preamble tone's
                # expected -> demodulated tone @ confidence, plus the energy-bin score.
                # A CONSTANT shift (e.g. 0->1 1->2 2->3 3->4) means a FREQUENCY offset;
                # scattered misses mean noise/level; high hits but low conf means level.
                try:
                    _diag = []
                    for _i, _exp in enumerate(self.preamble_tones):
                        _s0 = best_off + _i * N
                        _tone, _conf = self._demod_tone_with_conf(
                            self.rx_buffer[_s0 : _s0 + N])
                        _diag.append(f"{_exp}->{_tone}@{_conf:.2f}")
                    self._log(
                        "acquisition DIAG: preamble exp->demod@conf = "
                        + " ".join(_diag)
                        + f"  energy_score={self._preamble_energy_score(best_off, N):.2f}"
                        + f"  N={N} step={step}")
                except Exception:
                    pass
                # CFO-SWEEP (item 8): does correcting a carrier-frequency offset recover
                # the preamble? IFKP tone spacing is tiny (~tone_spacing_hz), and the A/B
                # sample-clock offset (see the RSID detected freq, e.g. 1485.8 = -14 Hz)
                # can be ~1 tone. This acquisition uses a FIXED tone grid with NO CFO
                # search. If hits JUMP at some non-zero df, the fix is to add that search.
                try:
                    _fs, _sp, _nn = self.sample_rate, self.tone_spacing_hz, np.arange(N)
                    _res = {}
                    for _kt in range(-6, 7):          # -1.5 .. +1.5 tones, 0.25-tone steps
                        _df = _kt * (_sp / 4.0)
                        _rot = np.exp(-2j * np.pi * _df * _nn / _fs)
                        _h = 0
                        for _i, _exp in enumerate(self.preamble_tones):
                            _s0 = best_off + _i * N
                            _sg = self.rx_buffer[_s0 : _s0 + N]
                            if len(_sg) < N:
                                break
                            _xw = _sg[:N].astype(np.complex128) * self._window * _rot
                            if int(np.argmax(np.abs(self._tone_refs @ _xw))) == _exp:
                                _h += 1
                        _res[_df] = _h
                    _bdf = max(_res, key=_res.get)
                    self._log(
                        f"acquisition CFO-SWEEP: hits@df=0 -> {_res.get(0.0, 0)}/"
                        f"{self._preamble_len};  BEST df={_bdf:+.1f}Hz "
                        f"({_bdf / _sp:+.2f} tones) -> {_res[_bdf]}/{self._preamble_len}")
                except Exception:
                    pass
            # Periodic heartbeat with adaptive backoff: confirms the
            # receiver IS running and tells the operator how strong the
            # strongest near-preamble was over the last interval.  When
            # the picture is stable (same low score, same noisy traffic)
            # the interval doubles so we don't fill the log with copies.
            # Resets to 30s the moment the best-score window changes
            # noticeably (signal might be arriving).
            if (now - self._last_acq_heartbeat_ts) >= self._acq_heartbeat_current_interval_s:
                if self._acq_attempts_window > 0 and self._acq_best_score_window >= 0.05:
                    score_changed = (
                        self._acq_heartbeat_last_score < 0
                        or abs(self._acq_best_score_window - self._acq_heartbeat_last_score) >= 0.05
                    )
                    extra = ""
                    if not score_changed:
                        self._acq_heartbeat_repeat_count += 1
                        # Double the interval, cap at the max
                        self._acq_heartbeat_current_interval_s = min(
                            self._acq_heartbeat_interval_max_s,
                            self._acq_heartbeat_current_interval_s * 2.0,
                        )
                        extra = (
                            f" (stable; next heartbeat in "
                            f"{self._acq_heartbeat_current_interval_s:.0f}s)"
                        )
                    else:
                        # Score changed → reset cadence
                        self._acq_heartbeat_repeat_count = 0
                        self._acq_heartbeat_current_interval_s = self._acq_heartbeat_interval_s
                    self._log(
                        f"acquisition heartbeat: {self._acq_attempts_window} "
                        f"attempts in last {(now - self._last_acq_heartbeat_ts):.0f}s, "
                        f"best_score_seen={self._acq_best_score_window:.2f} "
                        f"(threshold={self._acq_min_match:.2f}) — no preamble "
                        f"detected, still listening{extra}"
                    )
                    self._acq_heartbeat_last_score = float(self._acq_best_score_window)
                self._acq_best_score_window = 0.0
                self._acq_attempts_window = 0
                self._last_acq_heartbeat_ts = now

            keep = max(2 * need, 4 * N)
            if len(self.rx_buffer) > keep:
                self.rx_buffer = self.rx_buffer[-keep:]
            return False

        start = best_off + need
        # v129: the search above lands on a coarse grid and the hand-over
        # window has measured 1150-1210 samples (37 %) EARLY on the ideal
        # signal.  The timing gate pulled that in over ~120 symbols, but the
        # DBPSK signature overlay fits ONE timing offset from the header
        # symbols - received while the window was still moving - so the
        # signature decoded 0 of 60 attempts.  Keep half a symbol of history
        # and let _rx_fine_align place the boundary once the next
        # IFKP_RX_ACQ_FINE_ALIGN_SYMBOLS symbols are buffered.
        half = N // 2 if bool(getattr(self.config, "IFKP_RX_ACQ_FINE_ALIGN", True)) else 0
        half = min(half, start)
        self.rx_buffer = self.rx_buffer[start - half:]
        self._rx_collecting = True
        self._rx_prev_tail = None
        self._rx_shift_accum = 0
        self._rx_psk_phase_corr = 0.0
        self._rx_fine_align_pending = half if half > 0 else -1
        self._rx_timing_mu = 0.0
        self._rx_prev_tone = self._payload_prev_tone
        self._rx_header_syms = []
        self._rx_header_energies = []
        self._rx_header_complex = []
        self._rx_header_tone_freqs = []
        self._rx_header_start_prev_tone = self._payload_prev_tone
        self._rx_data_syms = []
        self._rx_data_conf = []
        self._rx_data_complex = []
        self._rx_data_tone_freqs = []
        self._rx_data_tone_confs = []
        self._rx_target_fec_symbols = None
        self._rx_target_alts = []
        self._rx_markers_present = None
        self._rx_header_strong = False

        # Reset acquisition rolling stats now that we're in a frame.
        self._acq_best_score_window = 0.0
        self._acq_attempts_window = 0
        self._last_acq_heartbeat_ts = time.monotonic()
        self._acq_heartbeat_current_interval_s = self._acq_heartbeat_interval_s
        self._acq_heartbeat_last_score = -1.0
        self._acq_heartbeat_repeat_count = 0

        # Remember whether acquisition used the marginal secondary
        # criterion — header validation will be stricter in that case
        # so we don't latch onto huge bogus target values.
        self._rx_acq_via_secondary = bool(accept_via_secondary)
        self._rx_acq_score = float(best_score)

        self._synced = True
        self._log(
            f"acquisition ACCEPTED at offset={best_off} score={best_score:.2f} "
            f"({accept_reason}) — frame collection begins"
        )
        self._emit_sync(True, best_score, "synced")
        return True

    def _estimate_psk_timing_offset(self):
        """Jointly estimate per-frame timing offset τ (samples) AND the residual
        carrier-frequency phase rotation φ (radians) from the known unmodulated
        header symbols.

        During the header, PSK bit == 0 for every symbol, so the measured
        differential phase between consecutive header symbols is
            diff_k ≈ 2π·τ/sr·(f_{k+1} − f_k)  +  φ      (mod 2π)
        where the first term is timing drift (scales with the tone hop) and the
        constant φ is the rotation from a small TX/RX carrier-frequency offset.
        For each candidate τ the optimal φ is the resultant angle of
        Σ exp(j·(diff_k − 2π·τ·hop_k/sr)); we pick the τ that maximises the
        resultant magnitude and return that (τ, φ). Estimating φ here (rather
        than from the data via M-power) avoids the ±π data ambiguity and the
        coupling that made a plain τ-only fit return a wrong τ under offset.

        Returns (0.0, 0.0) when there is insufficient header data.
        """
        try:
            hc = list(self._rx_header_complex)
            hf = list(self._rx_header_tone_freqs)
        except Exception:
            return 0.0, 0.0
        if len(hc) < 2 or len(hf) != len(hc):
            return 0.0, 0.0
        import math as _m
        sr = float(self.sample_rate)

        diffs = []
        hops = []
        for k in range(1, len(hc)):
            c_c = hc[k]
            c_p = hc[k - 1]
            if abs(c_c) < 1e-12 or abs(c_p) < 1e-12:
                continue
            hop = float(hf[k] - hf[k - 1])
            if abs(hop) < 1e-6:
                continue
            prod = c_c * c_p.conjugate()
            d = _m.atan2(prod.imag, prod.real)
            diffs.append(d)
            hops.append(hop)
        if not hops:
            return 0.0, 0.0

        N = int(self.samples_per_symbol)
        # Joint grid search over a full symbol period; closed-form φ per τ.
        best_tau = 0.0
        best_phi = 0.0
        best_score = -1.0
        for tau in range(-N // 2, N // 2 + 1):
            coeff = 2.0 * _m.pi * tau / sr
            zr = 0.0
            zi = 0.0
            for d, hop in zip(diffs, hops):
                r = d - coeff * hop
                zr += _m.cos(r)
                zi += _m.sin(r)
            score = zr * zr + zi * zi
            if score > best_score:
                best_score = score
                best_tau = float(tau)
                best_phi = _m.atan2(zi, zr)
        return best_tau, best_phi

    def _build_psk_softbits(self, tau: float, min_tone_conf: float,
                            carrier_phi: float = 0.0):
        """Demodulate the captured complex correlations into a DBPSK
        bit / soft / confidence triple, applying the timing-offset
        correction τ and the given tone-confidence threshold.

        ``carrier_phi`` de-rotates every differential symbol by a constant
        phase — used to cancel the residual TX/RX carrier-frequency offset that
        otherwise rotates the phase-sensitive DBPSK overlay and corrupts it.

        Returns (bits, confs, softs, deltas).  ``deltas`` is the per-symbol
        differential phase (or None for erasures) so the caller can estimate
        carrier_phi from it.  When ``min_tone_conf`` is small, more symbols pass
        through with their actual signed soft value (cos Δ); when it is large,
        more are forced to soft=0 (erasure).
        """
        import math as _m

        n = int(self._rx_target_fec_symbols or 0)
        sr = float(self.sample_rate)
        drift_k = (lambda fc, fp: 2.0 * _m.pi * tau * (fc - fp) / sr)
        bits: List[int] = []
        confs: List[float] = []
        softs: List[float] = []
        deltas: List[Optional[float]] = []
        have_header = (
            len(self._rx_header_complex) >= 1
            and len(self._rx_header_tone_freqs) >= 1
        )
        if have_header:
            c_prev = self._rx_header_complex[-1]
            f_prev = self._rx_header_tone_freqs[-1]
        else:
            bits.append(0)
            confs.append(0.0)
            softs.append(0.0)
            deltas.append(None)
            c_prev = self._rx_data_complex[0]
            f_prev = self._rx_data_tone_freqs[0] if self._rx_data_tone_freqs else 0.0
        start_k = 0 if have_header else 1
        tone_conf_prev = (
            1.0 if have_header
            else (self._rx_data_tone_confs[0] if self._rx_data_tone_confs else 0.0)
        )
        for k in range(start_k, n):
            c_curr = self._rx_data_complex[k]
            f_curr = self._rx_data_tone_freqs[k] if k < len(self._rx_data_tone_freqs) else f_prev
            tone_conf_curr = (
                self._rx_data_tone_confs[k] if k < len(self._rx_data_tone_confs) else 0.0
            )
            if abs(c_curr) < 1e-12 or abs(c_prev) < 1e-12:
                bits.append(0)
                confs.append(0.0)
                softs.append(0.0)
                deltas.append(None)
            elif min(tone_conf_prev, tone_conf_curr) < float(min_tone_conf):
                bits.append(0)
                confs.append(0.0)
                softs.append(0.0)
                deltas.append(None)
            else:
                prod = c_curr * c_prev.conjugate()
                delta = _m.atan2(prod.imag, prod.real)
                delta -= drift_k(f_curr, f_prev)
                delta -= carrier_phi
                while delta > _m.pi:
                    delta -= 2.0 * _m.pi
                while delta <= -_m.pi:
                    delta += 2.0 * _m.pi
                c = _m.cos(delta)
                bit = 0 if c >= 0.0 else 1
                bits.append(int(bit))
                confs.append(max(0.05, min(1.0, 0.5 * (1.0 + c))))
                softs.append(float(c))
                deltas.append(float(delta))
            c_prev = c_curr
            f_prev = f_curr
            tone_conf_prev = tone_conf_curr
        return bits[:n], confs[:n], softs[:n], deltas[:n]

    def _try_decode_psk_signature(self) -> Tuple[str, str]:
        """Attempt to decode the operator's signature from the PSK overlay.

        Independent of MFSK CRC — runs once per collected frame and
        always fires the GUI signature callback (with status "ok",
        "corrupt", or "empty") so the operator sees the most recent
        result for this frame, regardless of whether the MFSK payload
        decoded.

        Returns the same ``(signature, status)`` tuple that's passed to
        the callback, mostly for tests.
        """
        result_empty: Tuple[str, str] = ("", "empty")

        if not self._psk_rx_enabled:
            self._log("psk-signature: RX overlay disabled")
            if self._psk_signature_callback:
                self._psk_signature_callback("", "empty")
            return result_empty
        overlay = getattr(self.proto, "psk_overlay", None)
        if overlay is None:
            self._log("psk-signature: no PSK overlay configured")
            if self._psk_signature_callback:
                self._psk_signature_callback("", "empty")
            return result_empty
        n = int(self._rx_target_fec_symbols or 0)
        if n <= 0 or len(self._rx_data_complex) < n:
            self._log(
                f"psk-signature: skipped (target={n} have={len(self._rx_data_complex)})"
            )
            if self._psk_signature_callback:
                self._psk_signature_callback("", "empty")
            return result_empty

        # Compute the per-rep coded-bit length so the decoder can slice
        # the deinterleaved stream.  TX and RX share the overlay config,
        # so we can recompute the expected size from a hypothetical
        # encode of the fixed-size signature frame.
        try:
            sample_frame = [0] * self.proto.SIGNATURE_FRAME_BYTES
            _, rep_size = overlay.encode_bits_repeated(sample_frame, n)
        except Exception as exc:
            self._log(
                f"psk-signature: rep_size probe failed: "
                f"{type(exc).__name__}: {exc}"
            )
            if self._psk_signature_callback:
                self._psk_signature_callback("", "empty")
            return result_empty
        # Prefer the cached value when we transmitted from this same modem
        # instance (loopback / unit tests).  Falls back to the recomputed
        # value otherwise.
        if self._last_tx_psk_rep_size > 0:
            rep_size = self._last_tx_psk_rep_size
        if rep_size <= 0 or rep_size > n:
            self._log(
                f"psk-signature: signature does not fit in {n} PSK bits "
                f"(needs {rep_size}); no decode attempt"
            )
            if self._psk_signature_callback:
                self._psk_signature_callback("", "empty")
            return result_empty

        tau, carrier_phi = self._estimate_psk_timing_offset()
        self._log(
            f"psk-signature: rep_size={rep_size} target_syms={n} "
            f"tau={tau:.1f} samples carrier_phi={carrier_phi:+.2f}rad"
        )

        thresholds = [self._psk_min_tone_conf]
        if (
            self._psk_min_tone_conf_fallback > 0.0
            and self._psk_min_tone_conf_fallback < self._psk_min_tone_conf
        ):
            thresholds.append(self._psk_min_tone_conf_fallback)

        # Carrier-phase candidates: the header-estimated rotation (cancels a
        # small TX/RX carrier-frequency offset that would otherwise corrupt the
        # phase-sensitive DBPSK overlay while the magnitude MFSK survives), 0.0
        # (legacy / no-offset path), and the +pi polarity as a safety net.
        phi_candidates = [carrier_phi, 0.0]
        if carrier_phi != 0.0:
            phi_candidates.append(carrier_phi + math.pi)

        last_status = "empty"
        last_signature = ""
        done = False
        for attempt_idx, thr in enumerate(thresholds, start=1):
            attempt_label = "primary" if attempt_idx == 1 else f"fallback-{attempt_idx}"
            for cphi in phi_candidates:
                bits, confs, softs, _d = self._build_psk_softbits(tau, thr, carrier_phi=cphi)
                try:
                    signature, status = self.proto.decode_psk_signature(
                        bits, rep_size, conf=confs, soft=softs
                    )
                except Exception as exc:
                    self._log(
                        f"psk-signature attempt[{attempt_label}] raised "
                        f"{type(exc).__name__}: {exc}"
                    )
                    signature, status = "", "corrupt"
                self._log(
                    f"psk-signature attempt[{attempt_label}] threshold={thr:.2f} "
                    f"phi={cphi:+.2f} -> status={status} signature={signature!r}"
                )
                last_status = status
                last_signature = signature
                if status == "ok":
                    done = True
                    break
            if done:
                break

        if self._psk_signature_callback:
            try:
                self._psk_signature_callback(last_signature, last_status)
            except Exception as exc:
                self._log(
                    f"psk-signature callback raised {type(exc).__name__}: {exc}"
                )
        return last_signature, last_status
        if not tx_bits:
            return None
        n_cmp = min(len(tx_bits), len(rx_hard_bits))
        if n_cmp <= 0:
            return None
        errs = sum(1 for a, b in zip(tx_bits[:n_cmp], rx_hard_bits[:n_cmp]) if int(a) != int(b))
        return (n_cmp, errs)

    def _rx_fine_align(self) -> bool:
        """One-shot symbol-boundary alignment right after acquisition (v129).

        _try_acquire left half a symbol of history in rx_buffer and put the
        nominal boundary at index _rx_fine_align_pending.  Once
        IFKP_RX_ACQ_FINE_ALIGN_SYMBOLS whole symbols are buffered past any
        candidate, the boundary b in [0, N) that maximises the summed
        dominant-tone energy of the next K windows is taken (a window that
        straddles two symbols splits its energy between two tones, so the
        aligned boundary is the maximum; coarse 32-sample grid, then +-32 in
        4s, then +-4 in 1s - about 120 matched-filter passes, once per frame).
        Returns False while waiting; True when rx_buffer starts on the boundary.
        """
        N = self.samples_per_symbol
        K = max(2, int(getattr(self.config, "IFKP_RX_ACQ_FINE_ALIGN_SYMBOLS", 12) or 12))
        if len(self.rx_buffer) < N + K * N:
            return False
        refs, win = self._tone_refs, self._window
        buf = self.rx_buffer

        def score(b: int) -> float:
            w = np.stack([buf[b + k * N : b + (k + 1) * N] for k in range(K)]) * win
            return float(np.abs(refs @ w.T.astype(np.complex128)).max(axis=0).sum())

        best = max(range(0, N, 32), key=score)
        best = max(range(max(0, best - 32), min(N, best + 33), 4), key=score)
        best = max(range(max(0, best - 4), min(N, best + 5)), key=score)
        nominal = self._rx_fine_align_pending
        self._rx_fine_align_pending = -1
        self.rx_buffer = self.rx_buffer[best:]
        self._log(
            f"acquisition fine-align: boundary {best - nominal:+d} samples from the "
            f"hand-over ({100.0 * (best - nominal) / N:+.1f} % of a symbol) over {K} symbols"
        )
        return True

    def process_buffer(self, block: np.ndarray) -> str:
        if block is None:
            return ""
        x = np.asarray(block, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return ""
        if not np.isfinite(x).all():
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        x = self._apply_bpf(x)
        self.rx_buffer = np.concatenate((self.rx_buffer, x))

        outputs: List[str] = []
        if not self._rx_collecting:
            self._try_acquire()
            if not self._rx_collecting:
                return ""

        N = self.samples_per_symbol
        processed = 0
        if self._rx_fine_align_pending >= 0 and not self._rx_fine_align():
            return ""                       # waiting for enough samples
        # Per-symbol early/late timing-gate config (read once).
        gate_enable = bool(getattr(self.config, "IFKP_RX_TIMING_GATE_ENABLE", True))
        probe = int(getattr(self.config, "IFKP_RX_TIMING_GATE_PROBE", 384) or 0)
        step = int(getattr(self.config, "IFKP_RX_TIMING_GATE_STEP", 4) or 1)
        thresh = float(getattr(self.config, "IFKP_RX_TIMING_GATE_THRESH", 0.006) or 0.0)
        probe = max(1, min(probe, N // 2))
        step = max(1, min(step, probe))
        gate_on = gate_enable and probe > 0
        # The late probe reads `probe` samples past the symbol, so a symbol is
        # demodulated only once that much is buffered (8 ms of extra latency).
        need = N + probe if gate_on else N
        win = self._window
        while self._rx_collecting and len(self.rx_buffer) >= need and processed < self._max_symbols_per_call:
            # Early/late symbol-timing gate (v128).  The previous gate probed
            # +-1 sample around the boundary and fitted a parabola through the
            # three matched-filter energies.  On a 3072-sample symbol under a
            # Kaiser(8.5) window one sample changes the dominant tone's energy
            # by nothing measurable - probe validation:
            # (e_late - e_early)/e0 = 0.00 at +-1 sample for every window
            # offset up to 600 samples - so that estimate was noise with a
            # constant +1 bias (about +0.2 sample per symbol whatever the true
            # drift; measured +204 shifts where -890 samples were needed).  It
            # therefore never tracked the clock mismatch; long frames survived
            # only while the decoder's own tolerance covered the residual, and
            # failed from about 150 ppm when the recording gained samples (the
            # test sound-card pair: +230 ppm A->B).
            # This gate probes +-IFKP_RX_TIMING_GATE_PROBE samples (N/8 =
            # 4 ms), where a window that starts early loses the tone's energy
            # on the early side and gains it on the late side by about 1 % per
            # 150 samples of offset, smooths the normalised difference with an
            # EMA, and moves the boundary by IFKP_RX_TIMING_GATE_STEP samples
            # (up to 8 x STEP while the estimate is large - the acquisition's
            # hand-over offset) whenever the smoothed estimate passes
            # IFKP_RX_TIMING_GATE_THRESH; measured on the ideal signal it pulls
            # a -1153-sample hand-over in and then holds +15 samples (0.5 %).
            # Ceiling: STEP samples per symbol = 1300 ppm at 4/3072.  Measured
            # digitally: CRC-clean at 0 and +-150/230/300 ppm on 87 and 53
            # characters and across one 40 ms dropout.  Disable via IFKP_RX_TIMING_GATE_ENABLE.
            shift = 0
            prompt_done = False
            tone0 = 0
            conf0 = 0.0
            tail = self._rx_prev_tail
            if gate_on and tail is not None and len(tail) >= probe:
                seg0 = self.rx_buffer[:N]
                tone0, conf0 = self._demod_tone_with_conf(seg0)
                prompt_done = True
                e0 = (
                    float(self._last_tone_energies[tone0])
                    if self._last_tone_energies is not None else 0.0
                )
                ref = self._tone_refs[tone0]
                x_e = np.concatenate((tail[-probe:], self.rx_buffer[: N - probe]))
                x_l = self.rx_buffer[probe : probe + N]
                e_early = abs(complex(ref @ (x_e.astype(np.complex128) * win)))
                e_late = abs(complex(ref @ (x_l.astype(np.complex128) * win)))
                d = (e_late - e_early) / max(e0, 1e-9)
                self._rx_timing_mu += 0.3 * (d - self._rx_timing_mu)
                # Acquisition hands over a window that can start a third of
                # a symbol off (measured -1153 samples on the ideal signal);
                # up to 8 x STEP per symbol while the estimate is large pulls
                # that in within ~40 symbols, STEP alone once it is small.
                mag = max(1, min(8, probe // step,
                                 int(abs(self._rx_timing_mu) / max(thresh, 1e-9))))
                if self._rx_timing_mu > thresh:
                    shift = step * mag    # window is early: skip samples
                    self._rx_timing_mu = 0.0
                elif self._rx_timing_mu < -thresh:
                    shift = -step * mag   # window is late: re-read samples
                    self._rx_timing_mu = 0.0

            if shift > 0:
                seg = self.rx_buffer[shift : shift + N]
                consumed = N + shift
            elif shift < 0:
                seg = np.concatenate((tail[shift:], self.rx_buffer[: N + shift]))
                consumed = N + shift
            else:
                seg = self.rx_buffer[:N]
                consumed = N
            if gate_on:
                # the samples just before the next boundary feed the next
                # early probe (and a retard re-reads the last of them)
                stream = (self.rx_buffer[:consumed] if tail is None
                          else np.concatenate((tail, self.rx_buffer[:consumed])))
                self._rx_prev_tail = stream[-probe:].copy()
            self.rx_buffer = self.rx_buffer[consumed:]
            self._rx_shift_accum += shift

            if shift == 0 and prompt_done:
                tone, conf = tone0, conf0
            else:
                tone, conf = self._demod_tone_with_conf(seg)
            if shift != 0:
                self._log(
                    f"timing gate @sym{len(self._rx_data_syms)}: shift {shift:+d} "
                    f"(accum={self._rx_shift_accum:+d})"
                )
            sym, conf_scale = self.sync_system.tone_to_symbol(tone, self._rx_prev_tone)
            self._rx_prev_tone = tone
            if shift != 0:
                # v129: the gate moved this symbol's window `shift` samples
                # off the N-spaced grid, so this tone's correlation phase is
                # 2*pi*f*shift/fs away from where a fixed grid would have
                # read it (refs are exp(+j*2*pi*f*n/fs): the correlation phase
                # moves by -2*pi*f*shift/fs).  The DBPSK signature overlay
                # compares consecutive symbols' phases assuming exactly N
                # between windows, so every stored per-symbol complex from
                # this symbol on is rotated back by the accumulated kick
                # (a constant angle for all later symbols: their own
                # differentials stay untouched).  Measured: without
                # this the signature decoded 0 of 60 attempts after v128's
                # 4-32-sample steps.
                self._rx_psk_phase_corr += (2.0 * math.pi * float(self._tone_freqs[tone])
                                            * shift / self.sample_rate)
            psk_rot = complex(math.cos(self._rx_psk_phase_corr), math.sin(self._rx_psk_phase_corr))
            sconf = max(0.05, min(1.0, conf * conf_scale))
            processed += 1

            if self._synced and (time.monotonic() - self._last_sync_emit_ts) >= self._sync_emit_interval_s:
                self._emit_sync(True, conf)

            if self._rx_target_fec_symbols is None:
                self._rx_header_syms.append(sym & 0x0F)
                if self._last_tone_energies is not None:
                    self._rx_header_energies.append(self._last_tone_energies.copy())
                c_tone_h = self._last_tone_complex
                self._rx_header_complex.append(
                    complex(c_tone_h) * psk_rot if c_tone_h is not None else 0j
                )
                try:
                    self._rx_header_tone_freqs.append(float(self._tone_freqs[tone]))
                except Exception:
                    self._rx_header_tone_freqs.append(0.0)
                if len(self._rx_header_syms) < 8:
                    continue
                soft_target = self._soft_decode_header()
                hard_target = self.sync_system.decode_header_fec_symbol_count(self._rx_header_syms[:8])
                # When acquisition used the marginal secondary criterion
                # (low preamble score), require that soft and hard header
                # decoders agree — a lone soft_target on a false lock
                # produces huge bogus values (e.g. 2460) that block the
                # receiver for minutes.  For primary-accepted frames we
                # trust the soft (MLE) decoder alone as before.
                if self._rx_acq_via_secondary:
                    soft_ok = (soft_target > 0 and soft_target <= self._max_fec_symbols)
                    hard_ok = (hard_target > 0 and hard_target <= self._max_fec_symbols)
                    if soft_ok and hard_ok:
                        if abs(soft_target - hard_target) <= max(30, int(soft_target * 0.15)):
                            target = soft_target
                        else:
                            target = -1
                    elif soft_ok and hard_ok is False:
                        target = -1
                    else:
                        target = -1
                else:
                    # The two decoders can disagree, and NOTHING IN THE HEADER
                    # SAYS WHICH IS RIGHT - there is no CRC on it.  v69 picked
                    # one in advance: the soft decoder can only return a
                    # multiple of the FEC block size, so a valid hard answer
                    # off that grid was taken to be the true length, which is
                    # how a genuinely truncated frame stopped being misread as
                    # a longer one.  The hole in that rule is that a MISREAD
                    # hard header is also off the grid, so it points at exactly
                    # the wrong decoder - and it did.  Measured: 4 of 64
                    # sub-symbol phases, all in a narrow band just under half a
                    # symbol, made a marginal lock read 120 where the soft
                    # decoder read 360, and a 20-character line was truncated
                    # to its first four characters.
                    #
                    # So stop choosing. Both readings are CANDIDATES, the
                    # payload CRC is the only thing here that can tell them
                    # apart, and it costs nothing to ask it: collect to the
                    # longest candidate and attempt a strict decode as each
                    # shorter one is reached. A frame that really is short
                    # validates at its own length and finishes there, exactly
                    # as it did before; only a frame whose CRC does NOT
                    # validate keeps collecting.  What that costs is the
                    # difference between the two lengths - 240 symbols, 15 s,
                    # for the 120-against-360 case - and it is only ever paid
                    # by a frame that was going to be thrown away anyway.
                    cands = sorted({
                        t for t in (soft_target, hard_target)
                        if 0 < t <= self._max_fec_symbols
                    })
                    target = cands[-1] if cands else -1
                    self._rx_target_alts = cands[:-1]

                if target <= 0 or target > self._max_fec_symbols:
                    self._log(
                        f"header VALIDATION FAILED: soft_target={soft_target} "
                        f"hard_target={hard_target} — both invalid — "
                        f"frame aborted, returning to acquisition"
                    )
                    self._reset_collecting_state()
                    if self._synced:
                        self._synced = False
                        self._emit_sync(False, 0.0, "header-fail")
                    break
                self._rx_header_strong = (soft_target == hard_target and soft_target > 0)
                self._log(
                    f"header VALIDATED: soft_target={soft_target} "
                    f"hard_target={hard_target} -> using target={target} "
                    f"data symbols ({(target * self.bits_per_symbol)//8} info bytes "
                    f"after Viterbi, ~{int(target * self.symbol_duration)}s frame)"
                    f"{' [strong: soft==hard]' if self._rx_header_strong else ''}"
                )
                self._rx_target_fec_symbols = int(target)
                continue

            self._rx_data_syms.append(sym & self.symbol_mask)
            self._rx_data_conf.append(sconf)
            # Per-symbol bookkeeping used by the optional DBPSK overlay.
            # Always captured (cheap); only consumed when PSK RX is enabled.
            c_tone = self._last_tone_complex
            self._rx_data_complex.append(complex(c_tone) * psk_rot if c_tone is not None else 0j)
            try:
                self._rx_data_tone_freqs.append(float(self._tone_freqs[tone]))
            except Exception:
                self._rx_data_tone_freqs.append(0.0)
            self._rx_data_tone_confs.append(float(conf))
            # Early-abort safety net REMOVED — restored OLD-pre-PSK
            # behaviour where every frame collects to completion and is
            # judged purely by FEC + CRC.  The checkpoints (avg_conf
            # below 0.13/0.18/0.22 at sym32/96/256) were intended to free
            # the receiver from minutes-long false locks, but in
            # practice they killed real frames whose per-symbol
            # confidence is naturally low (e.g. ~0.06 on a normal
            # virtual-cable loopback).  The downstream PSK fallback path
            # still recovers frames whose strict MFSK CRC fails, so the
            # safety net is not needed.
            # Live preview: removed in v99 (the v73 one re-decoded the whole
            # run at every step, cost the audio, and the cost guard capped it
            # at ~7-10 characters - fragments like "H.ER .KOM." and then
            # silence), back in v160 as an INCREMENTAL block decode: each
            # 45-symbol FEC block is decoded once, when complete, and its 3
            # chars go to the receive window in blue.  The whole frame is
            # still decoded and shown at frame end exactly as before; that
            # text replaces the blue preview.  IFKP_PREVIEW_ENABLE = False
            # restores the dots-only reception.
            self._try_emit_preview(outputs)
            # A shorter candidate length from a disagreeing header gets its
            # turn as it is reached; the last attempt is always the full
            # target, and only that one may fall through to relaxed.
            n_have = len(self._rx_data_syms)
            # Stream markers (v98): decide marker presence as soon as the
            # first marker position has been received; a marked stream needs
            # the markers collected on top of the data count.
            self._detect_markers()
            if (self._rx_target_alts
                    and n_have >= self._rx_raw_needed(self._rx_target_alts[0])):
                attempt = int(self._rx_target_alts.pop(0))
            elif n_have >= self._rx_raw_needed(int(self._rx_target_fec_symbols)):
                attempt = int(self._rx_target_fec_symbols)
            else:
                continue

            # 1) Strict MFSK decode (CRC must validate).  A marked stream is
            #    stripped first: markers out, symbol count repaired at each
            #    seam (v98).
            att_seams: List[dict] = []
            att_idx: Optional[List[int]] = None
            if self._rx_markers_present:
                att_syms, att_confs, att_seams, att_idx = \
                    self._strip_markers_rx(attempt)
            else:
                att_syms = self._rx_data_syms[:attempt]
                att_confs = self._rx_data_conf[:attempt]
            text = self.proto.decode_strict(
                att_syms,
                mode="VITERBI",
                conf=att_confs,
            )
            if not text and att_seams:
                # CRC failed with seams present: the end-placed repairs may
                # sit at the wrong spot inside their regions - rank the
                # block-aligned placements and let the frame CRC judge.
                text = self._rotate_seams(
                    att_syms, att_confs, att_seams,
                    lambda s, c: self.proto.decode_strict(
                        s, mode="VITERBI", conf=c))
            decode_source = ""
            if text:
                decode_source = "MFSK-strict"
                self._log(
                    f"decode-pipeline: MFSK strict CRC OK "
                    f"(target={attempt} symbols)"
                    + ("" if attempt == int(self._rx_target_fec_symbols) else
                       f" - the SHORTER of two disagreeing header readings "
                       f"(the other said {self._rx_target_fec_symbols})")
                )
            elif attempt != int(self._rx_target_fec_symbols):
                # Not this length. Keep collecting to the longer candidate
                # rather than committing to a truncated frame.
                self._log(
                    f"decode-pipeline: MFSK strict CRC failed at the shorter "
                    f"header reading ({attempt} symbols) - still collecting to "
                    f"{self._rx_target_fec_symbols}"
                )
                continue
            else:
                self._log(
                    f"decode-pipeline: MFSK strict CRC failed "
                    f"(target={self._rx_target_fec_symbols} symbols), "
                    f"trying MFSK-relaxed extraction"
                )
            # 2) Last resort: MFSK relaxed extraction (printable run, etc.)
            relaxed_used = False
            if not text:
                text = self.proto.decode_relaxed(
                    att_syms,
                    mode="VITERBI",
                    conf=att_confs,
                )
                if text:
                    decode_source = "MFSK-relaxed"
                    relaxed_used = True
                    n_total = len(text)
                    n_print = sum(1 for c in text if 32 <= ord(c) <= 126)
                    longest_run = 0
                    cur_run = 0
                    for c in text:
                        if 32 <= ord(c) <= 126:
                            cur_run += 1
                            if cur_run > longest_run:
                                longest_run = cur_run
                        else:
                            cur_run = 0
                    print_ratio = (n_print / n_total) if n_total else 0.0
                    txt_prev = text[:64].replace("\n", "\\n").replace("\r", "\\r")
                    self._log(
                        f"decode-pipeline: MFSK-relaxed extracted "
                        f"text_len={n_total} printable={n_print} "
                        f"({100*print_ratio:.0f}%) longest_printable_run="
                        f"{longest_run} (NOT CRC-validated) "
                        f"-> {txt_prev!r}"
                    )
            # 3) Independently of MFSK success, try to decode the PSK
            #    signature.  This is metadata (callsign / handle), not a
            #    redundant message copy — so it runs every frame and
            #    fires the GUI callback regardless of MFSK outcome.
            if self._rx_markers_present and att_idx is not None:
                # Re-align the per-symbol PSK bookkeeping to the stripped
                # data stream (markers out, refilled erasures neutral) so
                # the signature decoder indexes data symbols only.  The
                # frame ends right after this attempt, so replacing the
                # arrays in place is safe.
                cpx, tfr, tcf = (self._rx_data_complex,
                                 self._rx_data_tone_freqs,
                                 self._rx_data_tone_confs)
                self._rx_data_complex = [
                    cpx[i] if 0 <= i < len(cpx) else 0j for i in att_idx]
                self._rx_data_tone_freqs = [
                    tfr[i] if 0 <= i < len(tfr) else 0.0 for i in att_idx]
                self._rx_data_tone_confs = [
                    tcf[i] if 0 <= i < len(tcf) else 0.0 for i in att_idx]
                self._rx_data_syms = list(att_syms)
                self._rx_data_conf = list(att_confs)
            self._try_decode_psk_signature()
            psk_used = False  # kept for the sync-emit logic below
            self._log(
                f"decode-pipeline: final source={decode_source or 'NONE'} "
                f"text_len={len(text) if text else 0}"
            )
            if text:
                # Emit the full CRC-validated text as the authoritative final frame
                # so the GUI shows the whole message. The original "emit only the
                # tail when the live preview matches" path showed only the trailing
                # char(s) (e.g. "3" of "...73") whenever the throttled preview lagged
                # the final decode, because the GUI's replace-preview branch treats a
                # non-empty final as the whole message.
                outputs.append(f"{text}\n")
            self._reset_collecting_state()
            # Signal final decode source to the GUI via a sync event with
            # a dedicated label.  When MFSK strict succeeded (the typical
            # path), behaviour is bit-identical to the pre-overlay build
            # (single "done" event).  PSK recovery and MFSK-relaxed each
            # carry their own marker so the GUI can flag the level of
            # trust appropriate for the displayed text.
            if psk_used:
                self._emit_sync(
                    True, 1.0,
                    f"psk-recovered #{self._psk_recovery_count}",
                )
                if self._synced:
                    self._synced = False
            elif relaxed_used:
                self._emit_sync(True, 0.5, "mfsk-relaxed")
                if self._synced:
                    self._synced = False
            elif self._synced:
                self._synced = False
                self._emit_sync(False, 0.0, "done")
            break

        if outputs:
            return "".join(outputs)
        return ""
