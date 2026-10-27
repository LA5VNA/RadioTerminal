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
RTTY modem — Baudot FSK with AM-FEC (RS / Viterbi / DUAL modes).

Operates at 44100 Hz sample rate, 45.45 baud, MARK 1585 Hz / SPACE 1415 Hz.
FEC modes: RS(8,4), Viterbi K=7 R=1/2, DUAL RS(12,4) with coherent AM detection.
Wiener filter for noise reduction, Hilbert discriminator for ISI mitigation.

Net data rate ~3.5 char/s (RS), ~1.4 char/s (Viterbi), ~1.9 char/s (DUAL).

Public API (mirrors VGR4FSKModem / FHSSModem):
  modulate(text)          → np.ndarray  (TX audio)
  process_buffer(block)   → str         (decoded text or "")
  _reset()
  set_sync_callback(cb)
  set_center_freq / set_rx_freq
  set_progress_callback(cb)

Independent of all other modems (VGR4FSK, FHSS, CSS, Olivia, SCAMP, etc.).
Ported from open-source RTTY-AM-FEC code by LA5VNA.
"""

from __future__ import annotations

import math
import numpy as np
import threading
import time as _time_mod
import os
from typing import Optional, List, Callable, Tuple



# v158: scipy.signal on first use, not at module load (2.8 s of start-up;
# radioterminal.py pre-loads it on a background thread - see css_modem.py).
def butter(*a, **k):
    from scipy.signal import butter as f
    return f(*a, **k)


def sosfilt(*a, **k):
    from scipy.signal import sosfilt as f
    return f(*a, **k)


def sosfilt_zi(*a, **k):
    from scipy.signal import sosfilt_zi as f
    return f(*a, **k)


def scipy_hilbert(*a, **k):
    from scipy.signal import hilbert as f
    return f(*a, **k)


try:
    import config as _default_config
except ImportError:
    _default_config = None

from rtty_protocol import (
    RTTYProtocol, LTRS_SHIFT, FIGS_SHIFT, DUMMY_CHAR,
    CHAR_MAP_LTRS, CHAR_MAP_FIGS, INV_LTRS, INV_FIGS,
    build_interleaver, interleave_bits64, deinterleave_bits64,
    get_fec_block_params,
)
from fec_rs import ReedSolomon84Enhanced, ReedSolomon124Enhanced

try:
    from fec_viterbi import ViterbiK7R12
except ImportError:
    ViterbiK7R12 = None


# ---------------------------------------------------------------------------
#  Goertzel energy measurement (single-bin DFT)
# ---------------------------------------------------------------------------

_REF_CACHE = {}

def _get_refs(n: int, freq: float, fs: float):
    key = (int(n), float(freq), float(fs))
    refs = _REF_CACHE.get(key)
    if refs is None:
        t = np.arange(n) / fs
        refs = (np.sin(2 * np.pi * freq * t).astype(np.float64),
                np.cos(2 * np.pi * freq * t).astype(np.float64))
        _REF_CACHE[key] = refs
    return refs


def _get_energy(signal: np.ndarray, freq: float, fs: float) -> float:
    n = signal.size
    if n == 0:
        return 0.0
    s, c = _get_refs(n, freq, fs)
    sig = signal.astype(np.float64, copy=False)
    return float(sig @ s) ** 2 + float(sig @ c) ** 2


# ===========================================================================
#  RTTYModem
# ===========================================================================

class RTTYModem:
    """RTTY modem with AM-FEC (RS / Viterbi / DUAL).

    Public API mirrors VGR4FSKModem:
      modulate(text)          → np.ndarray  (TX audio)
      process_buffer(block)   → str         (decoded text or "")
      _reset()
      set_sync_callback(cb)
      set_center_freq / set_rx_freq
    """

    def __init__(self, protocol: Optional[RTTYProtocol] = None, config_obj=None, debug: bool = False):
        cfg = config_obj or _default_config
        self.config = cfg
        self.debug = debug

        # --- core parameters ---
        self.sample_rate: float = float(getattr(cfg, "RTTY_SAMPLE_RATE", 44100))
        self.baud: float = float(getattr(cfg, "RTTY_BAUD", 45.45))
        self.bit_time: float = 1.0 / self.baud
        self.mark_freq: float = float(getattr(cfg, "RTTY_MARK_FREQ", 1585.0))
        self.space_freq: float = float(getattr(cfg, "RTTY_SPACE_FREQ", 1415.0))
        # TX stays anchored on the configured pair; set_center_freq moves only
        # the RX side (mark_freq/space_freq). See the note in set_center_freq.
        self._tx_mark_freq: float = self.mark_freq
        self._tx_space_freq: float = self.space_freq
        self.tx_volume: float = float(getattr(cfg, "RTTY_TX_VOLUME", 0.05))
        self.fec_mode: str = str(getattr(cfg, "RTTY_FEC_MODE", "DUAL")).upper()
        self.am_depth: float = float(getattr(cfg, "RTTY_AM_DEPTH", 0.25))
        self.am_depth_dual: float = float(getattr(cfg, "RTTY_AM_DEPTH_DUAL", 0.25))
        self.tx_preamble_s: float = float(getattr(cfg, "RTTY_TX_PREAMBLE_S", 1.2))
        self.tx_postamble_s: float = float(getattr(cfg, "RTTY_TX_POSTAMBLE_S", 0.4))
        # FIGS again after a space in figures, for unshift-on-space receivers (fldigi); VITERBI has its own switch
        self.tx_figs_after_space: bool = bool(getattr(cfg, "RTTY_TX_FIGS_AFTER_SPACE", False))
        self.tx_figs_after_space_viterbi: bool = bool(getattr(cfg, "RTTY_TX_FIGS_AFTER_SPACE_VITERBI", False))

        # RX state machine
        self.lock_valid_needed: int = int(getattr(cfg, "RTTY_LOCK_VALID_NEEDED", 3))
        self.unlock_invalid_needed: int = int(getattr(cfg, "RTTY_UNLOCK_INVALID_NEEDED", 6))
        self.no_char_timeout_steps: int = int(getattr(cfg, "RTTY_NO_CHAR_TIMEOUT_STEPS", 80))
        self.lockout_after_decode_s: float = float(getattr(cfg, "RTTY_LOCKOUT_AFTER_DECODE_S", 1.0))
        self.lockout_min_chars: int = int(getattr(cfg, "RTTY_LOCKOUT_MIN_CHARS", 5))
        self.stop_bit_bypass_fsk_thr: float = float(getattr(cfg, "RTTY_STOP_BIT_BYPASS_FSK_THR", 0.85))
        self.stop_bit_bypass_amp_frac: float = float(getattr(cfg, "RTTY_STOP_BIT_BYPASS_AMP_FRAC", 0.20))
        self.am_adaptive_ref_window: int = int(getattr(cfg, "RTTY_AM_ADAPTIVE_REF_WINDOW", 5))
        # v138 acquisition gates (RX only, the TX signal and the FEC are untouched):
        # a relative squelch on the lock scratchpad, a one-frame spacing test on
        # the lock chain, and a post-decode lockout that follows only a message
        # that ended. See _sq_track / _sq_pass / _lock_chain_ok and _flush_decode.
        self.squelch_db: float = float(getattr(cfg, "RTTY_SQUELCH_DB", 9.0))
        self.squelch_rise_db_s: float = float(getattr(cfg, "RTTY_SQUELCH_RISE_DB_S", 3.0))
        self.lock_min_conf: float = float(getattr(cfg, "RTTY_LOCK_MIN_CONF", 0.90))
        self.lock_contig_tol_bits: float = float(getattr(cfg, "RTTY_LOCK_CONTIG_TOL_BITS", 0.35))

        # RS erasure
        self.rs_fsk_erasure_thr: float = float(getattr(cfg, "RTTY_RS_FSK_ERASURE_THR", 0.10))
        self.rs_am_erasure_thr: float = float(getattr(cfg, "RTTY_RS_AM_ERASURE_THR", 0.30))
        self.rs_max_erasures: int = int(getattr(cfg, "RTTY_RS_MAX_ERASURES", 4))
        self.fec_fsk_trust_conf: float = float(
            getattr(cfg, "RTTY_FEC_FSK_TRUST_CONF", 0.80))

        # Noise profiling
        self.noise_profile_min_samples: int = int(getattr(cfg, "RTTY_NOISE_PROFILE_MIN_SAMPLES", 5))
        self.noise_profile_percentile: int = int(getattr(cfg, "RTTY_NOISE_PROFILE_PERCENTILE", 25))

        # Wiener filter
        self.wiener_fft_size: int = int(getattr(cfg, "RTTY_WIENER_FFT_SIZE", 1024))
        self.wiener_overlap: int = int(getattr(cfg, "RTTY_WIENER_OVERLAP", 512))
        self.wiener_alpha: float = float(getattr(cfg, "RTTY_WIENER_ALPHA", 3.0))
        self.wiener_beta: float = float(getattr(cfg, "RTTY_WIENER_BETA", 0.02))

        # Interleaver (DUAL mode)
        self.dual_interleave_depth: int = int(getattr(cfg, "RTTY_DUAL_INTERLEAVE_DEPTH", 8))
        self._ilv_perm, self._ilv_inv = build_interleaver(self.dual_interleave_depth, 64)

        # Progress callback
        self._dot_every: int = int(getattr(cfg, "RTTY_DOT_EVERY_CHARS", 4))

        # Derived
        self._samples_per_bit: int = int(self.sample_rate * self.bit_time)
        self._step: int = max(1, int(self._samples_per_bit / 4))
        self._sq_ratio: float = 10.0 ** (self.squelch_db / 10.0)
        self._sq_rise: float = 10.0 ** (self.squelch_rise_db_s * (self._step / self.sample_rate) / 10.0)
        self._sq_warmup_steps: int = int(2.0 * self.sample_rate / self._step)
        self._center_freq: float = (self.mark_freq + self.space_freq) / 2.0
        self._freq_shift: float = abs(self.mark_freq - self.space_freq) / 2.0

        # FEC codecs
        self._rs_codec_84 = ReedSolomon84Enhanced()
        self._rs_codec_124 = ReedSolomon124Enhanced()
        self._rs_codec = self._rs_codec_124 if self.fec_mode == "DUAL" else self._rs_codec_84
        self._viterbi_codec = ViterbiK7R12() if ViterbiK7R12 is not None else None
        if self.fec_mode == "VITERBI" and self._viterbi_codec is None:
            self.fec_mode = "RS"
            self._rs_codec = self._rs_codec_84

        # FEC block params
        self._data_chars, self._pad_chars, self._chars_per_block = \
            get_fec_block_params(self.fec_mode)

        # Bandpass filter
        self._bp_sos = None
        self._bp_zi = None
        self._rebuild_bandpass()

        # Wiener state
        self._wiener_rfft_bins = self.wiener_fft_size // 2 + 1
        self._wiener_window = np.hanning(self.wiener_fft_size).astype(np.float64)
        self._wiener_noise_psd = None
        self._wiener_pending_psd = None
        self._wiener_enabled = False
        self._wiener_manual = False
        self._wiener_in_buf = np.array([], dtype=np.float64)
        self._wiener_overlap_buf = np.zeros(self.wiener_overlap, dtype=np.float64)

        # Protocol
        self.proto = protocol if protocol is not None else RTTYProtocol(self.fec_mode)

        # Callbacks
        self._sync_callback: Optional[Callable] = None
        self._sync_lock = threading.Lock()
        self._progress_callback: Optional[Callable] = None
        self._progress_lock = threading.Lock()

        # one_rec (b): a received LF is shown as a line break, CR is dropped
        self.show_line_breaks: bool = bool(getattr(cfg, "RTTY_SHOW_LINE_BREAKS", True))
        # a CR with no LF after it (LF lost in noise) is shown as a space
        self.lone_cr_as_space: bool = bool(getattr(cfg, "RTTY_LONE_CR_AS_SPACE", True))
        # FEC text only when the FEC proved itself: confirmed-block cover and FEC/FSK length limits
        self.fec_proven_only: bool = bool(getattr(cfg, "RTTY_FEC_PROVEN_ONLY", True))
        self.fec_proven_cover: float = float(getattr(cfg, "RTTY_FEC_PROVEN_COVER", 0.0))
        self.fec_proven_len: float = float(getattr(cfg, "RTTY_FEC_PROVEN_LEN", 0.2))
        # VITERBI: a trusted figure the ghost fix made LTRS is kept when a real LTRS follows it in the FEC text
        self.viterbi_keep_figure: bool = bool(getattr(cfg, "RTTY_VITERBI_KEEP_FIGURE", True))
        # RS: where the ghost fix changed a code the RS output stands, not the FSK code
        self.rs_ghost_to_fec: bool = bool(getattr(cfg, "RTTY_RS_GHOST_TO_FEC", True))
        # VITERBI: the same, the Viterbi output stands where the ghost fix changed a code
        self.viterbi_ghost_to_fec: bool = bool(getattr(cfg, "RTTY_VITERBI_GHOST_TO_FEC", True))
        self._ghost_made: set = set()

        self._sq_floor = None
        self._sq_steps = 0
        self._reset()

    # --------------------------------------------------------------- reset
    def _reset(self):
        self._log("STATE", f"_reset() locked={getattr(self, '_locked', '?')}")
        self._buffer = np.array([], dtype=np.float32)
        self._locked = False
        self._scratchpad: List[tuple] = []
        self._ul_gap = 0
        self._rx_fsk_chars: List[int] = []
        self._rx_am_bits: List[int] = []
        self._rx_am_conf: List[float] = []
        self._rx_fsk_conf: List[float] = []
        self._fsk_output_string = ""
        self._fsk_emitted_len = 0
        self._fsk_loud_len = 0
        self._current_mode = 'LTRS'
        self._invalid_run = 0
        self._no_char_steps = 0
        self._samples_to_skip = 0
        self._ref_amp_history: List[float] = []
        self._cr_waiting = False     # a CR is waiting for the next character (lone_cr_as_space)
        self._noise_e_mark: List[float] = []
        self._noise_e_space: List[float] = []
        self._noise_floor = None
        self._noise_profiling = True
        self._dots_count = 0
        self._char_count_since_lock = 0
        self._lock_time = 0.0
        self._auto_wiener_buf: List[np.ndarray] = []
        self._auto_wiener_samples = 0
        # The squelch floor (_sq_floor/_sq_steps) is NOT cleared here: _reset()
        # also runs after every own transmission, and the channel's idle level
        # is the same before and after; clearing it reopened the two-second
        # warm-up bypass on every turn (a test run showed junk locks at
        # conf 0.500 / 0.951 right after TX). It is set once in __init__.
        self._steps_since_char = 0
        self._flush_reason = ""
        self._fec_ind_reset()
        self._reset_bp_state()
        self._wiener_apply_pending()
        self._wiener_reset()
        self._emit_sync(False, 0.0)

    # --------------------------------------------------------------- bandpass
    def _rebuild_bandpass(self):
        try:
            bp_lo = max(50.0, min(self.mark_freq, self.space_freq) - 150.0)
            bp_hi = min(self.sample_rate / 2.0 - 50.0,
                        max(self.mark_freq, self.space_freq) + 150.0)
            nyq = self.sample_rate / 2.0
            lo_n = max(0.001, min(bp_lo / nyq, 0.999))
            hi_n = max(lo_n + 0.001, min(bp_hi / nyq, 0.999))
            self._bp_sos = butter(4, [lo_n, hi_n], btype='band', output='sos')
            self._bp_zi = sosfilt_zi(self._bp_sos).astype(np.float32) * 0.0
        except Exception:
            self._bp_sos = None
            self._bp_zi = None

    def _reset_bp_state(self):
        if self._bp_sos is not None:
            self._bp_zi = sosfilt_zi(self._bp_sos).astype(np.float32) * 0.0

    def _bandpass_chunk(self, chunk: np.ndarray) -> np.ndarray:
        if self._bp_sos is None or self._bp_zi is None or chunk.size == 0:
            return chunk
        y, self._bp_zi = sosfilt(self._bp_sos, chunk.astype(np.float64), zi=self._bp_zi)
        return y.astype(np.float32)

    # --------------------------------------------------------------- Wiener filter
    def _wiener_reset(self):
        self._wiener_in_buf = np.array([], dtype=np.float64)
        self._wiener_overlap_buf = np.zeros(self.wiener_overlap, dtype=np.float64)

    def _wiener_auto_calibrate(self, audio: np.ndarray) -> bool:
        fft_size = self.wiener_fft_size
        hop = self.wiener_overlap
        n_frames = max(1, (len(audio) - fft_size) // hop + 1)
        if n_frames < 3:
            return False
        power_frames = np.zeros((n_frames, self._wiener_rfft_bins))
        for i in range(n_frames):
            frame = audio[i * hop: i * hop + fft_size]
            if len(frame) < fft_size:
                frame = np.pad(frame, (0, fft_size - len(frame)))
            spectrum = np.fft.rfft(frame * self._wiener_window)
            power_frames[i] = np.abs(spectrum) ** 2
        psd_est = np.percentile(power_frames, 25, axis=0)

        bp_lo = max(50.0, min(self.mark_freq, self.space_freq) - 150.0)
        bp_hi = min(self.sample_rate / 2.0 - 50.0,
                    max(self.mark_freq, self.space_freq) + 150.0)
        bin_lo = max(0, int(bp_lo * fft_size / self.sample_rate))
        bin_hi = min(self._wiener_rfft_bins, int(bp_hi * fft_size / self.sample_rate) + 1)
        passband_psd = psd_est[bin_lo:bin_hi]
        if len(passband_psd) > 2:
            median_pb = np.median(passband_psd) + 1e-30
            peak_pb = np.max(passband_psd)
            if peak_pb / median_pb > 100.0:
                return False

        # Defer applying the new PSD to the message boundary. Applying it HERE
        # (this runs at LOCK) enables or re-calibrates the filter mid-stream:
        # _wiener_reset() then drops the held streaming remainder - up to 1023
        # samples, a whole bit time at 45.45 baud - right between the
        # scratchpad chars and the next char. Measured live: the
        # first char after every LOCKED line decoded wrong ("HEILMOTTAR" /
        # "HEIPMOTTAR", the first space read one bit late, bit confidences
        # collapsed to 0.28-0.45 in an otherwise 0.99 stream). Reproduced
        # offline 13/20 with the filter pre-enabled from earlier noise;
        # 0/20 once the cut was moved out of the message.
        # _wiener_apply_pending() runs at _flush_decode and _reset, where the
        # buffer reset falls into inter-message noise.
        self._wiener_pending_psd = psd_est
        return True

    def _wiener_apply_pending(self):
        """Apply a PSD calibrated at lock time, at a message boundary."""
        if self._wiener_pending_psd is None:
            return
        self._wiener_noise_psd = self._wiener_pending_psd
        self._wiener_pending_psd = None
        self._wiener_enabled = True
        self._wiener_manual = False
        self._wiener_reset()

    def _wiener_filter(self, chunk: np.ndarray) -> np.ndarray:
        if not self._wiener_enabled or self._wiener_noise_psd is None:
            return chunk
        psd = self._wiener_noise_psd
        alpha = self.wiener_alpha
        beta = self.wiener_beta
        fft_size = self.wiener_fft_size
        hop = self.wiener_overlap

        inp = np.concatenate((self._wiener_in_buf, chunk.astype(np.float64)))
        out_parts = []
        while len(inp) >= fft_size:
            X = np.fft.rfft(inp[:fft_size] * self._wiener_window)
            Xp = np.abs(X) ** 2
            gain = np.maximum(beta, 1.0 - alpha * psd / np.maximum(Xp, 1e-30))
            y = np.fft.irfft(X * gain, n=fft_size)
            out_parts.append(y[:hop] + self._wiener_overlap_buf)
            self._wiener_overlap_buf = y[hop:].copy()
            inp = inp[hop:]
        self._wiener_in_buf = inp
        if out_parts:
            return np.concatenate(out_parts).astype(np.float32)
        return np.array([], dtype=np.float32)

    # --------------------------------------------------------------- callbacks
    def set_sync_callback(self, cb):
        with self._sync_lock:
            self._sync_callback = cb

    def _emit_sync(self, synced: bool, score: float = 0.0, extra: str = ""):
        with self._sync_lock:
            cb = self._sync_callback
        if cb is None:
            return
        try:
            proto = f"RTTY/{self.fec_mode}"
            if synced and getattr(self, "_fec_ind_on", False):
                extra = f"{extra} FEC".strip()
            if extra:
                proto = f"{proto} {extra}"
            cb(synced, float(score), proto, self._center_freq)
        except Exception:
            pass

    def set_progress_callback(self, cb):
        with self._progress_lock:
            self._progress_callback = cb

    def _emit_progress(self, event: str, data: str = ""):
        with self._progress_lock:
            cb = self._progress_callback
        if cb is None:
            return
        try:
            cb(event, data)
        except Exception:
            pass

    # --------------------------------------------------------------- freq management
    def _log(self, tag: str, msg: str) -> None:
        if self.debug:
            print(f"[RTTY:{tag}] {msg}")

    def set_center_freq(self, freq_hz: float):
        old = self._center_freq
        shift = freq_hz - self._center_freq
        # RX-only: the demodulator follows the detected station, while
        # modulate() transmits on the anchored _tx_mark_freq/_tx_space_freq
        # pair. Both stations transmitting on the configured nominal is what
        # the RSID snap-bias compensation in radioterminal assumes ("Assumes
        # both stations run near the configured nominal"). Before this split a
        # retuned station ALSO moved its TX - measured live: B
        # replied on 1492.6 Hz, A's snap-bias anchor then missed by up to a
        # bin and A decoded marginal characters ("JEGLMOTTAR"); on the next
        # exchange B re-retuned to 1503.3 Hz chasing A's shifted TX, so the
        # two stations walked each other off nominal on every turn.
        self.mark_freq += shift
        self.space_freq += shift
        self._center_freq = freq_hz
        self._freq_shift = abs(self.mark_freq - self.space_freq) / 2.0
        self._rebuild_bandpass()
        _REF_CACHE.clear()
        self._log("FREQ", f"set_center_freq {old:.1f} -> {freq_hz:.1f} Hz "
                  f"(M:{self.mark_freq:.1f}/S:{self.space_freq:.1f})")

    def set_rx_freq(self, freq_hz: float):
        self.set_center_freq(freq_hz)

    def set_tx_freq(self, freq_hz: float):
        pass

    def fec_from_name(self, name: str) -> str:
        return self.fec_mode

    # ===================================================================
    #  TX — modulate
    # ===================================================================

    def modulate(self, text: str, fec_type: str = "") -> np.ndarray:
        """Generate RTTY audio signal from text."""
        baudot_payload = self._tx_payload(text)

        tx_fsk_chars: List[int] = []
        tx_am_bits: List[int] = []
        current_tx_mode = 'LTRS'

        for i in range(0, len(baudot_payload), self._data_chars):
            chunk = baudot_payload[i:i + self._data_chars]
            for c in chunk:
                if c == LTRS_SHIFT:
                    current_tx_mode = 'LTRS'
                elif c == FIGS_SHIFT:
                    current_tx_mode = 'FIGS'

            pad_char = LTRS_SHIFT if current_tx_mode == 'LTRS' else FIGS_SHIFT

            if self.fec_mode == "DUAL":
                tx_am_bits.extend(self._encode_dual_am(chunk))
            elif self.fec_mode == "VITERBI" and self._viterbi_codec is not None:
                coded_bytes = self._viterbi_codec.encode(list(chunk))
                for p in coded_bytes:
                    for bit in range(7, -1, -1):
                        tx_am_bits.append((p >> bit) & 1)
                tx_am_bits.append(0)
            else:
                encoded = self._rs_codec.encode_block(chunk)
                parity_bytes = encoded[4:8]
                for p in parity_bytes:
                    for bit in range(7, -1, -1):
                        tx_am_bits.append((p >> bit) & 1)
                tx_am_bits.extend([0, 0, 0])

            tx_fsk_chars.extend(chunk)
            tx_fsk_chars.extend([pad_char] * self._pad_chars)

        parts: List[np.ndarray] = []
        phase = 0.0
        _accum = [0.0]
        fs = self.sample_rate
        bt = self.bit_time

        def _gen_tone(freq, duration, ph, amp=1.0):
            exact = fs * duration + _accum[0]
            samples = int(round(exact))
            _accum[0] = exact - samples
            t = np.arange(samples) / fs
            wave = amp * np.sin(2 * np.pi * freq * t + ph)
            new_ph = (ph + 2 * np.pi * freq * samples / fs) % (2 * np.pi)
            return wave, new_ph

        wave, phase = _gen_tone(self._tx_mark_freq, self.tx_preamble_s, phase)
        parts.append(wave)

        rs_idx = 0
        am_depth_eff = self.am_depth_dual if self.fec_mode == "DUAL" else self.am_depth
        for code in tx_fsk_chars:
            wave, phase = _gen_tone(self._tx_space_freq, bt, phase)
            parts.append(wave)
            for b_idx in range(5):
                b = (code >> b_idx) & 1
                am_bit = tx_am_bits[rs_idx] if rs_idx < len(tx_am_bits) else 0
                amp = 1.0 - (am_depth_eff if am_bit == 1 else 0.0)
                rs_idx += 1
                f = self._tx_mark_freq if b == 1 else self._tx_space_freq
                wave, phase = _gen_tone(f, bt, phase, amp=amp)
                parts.append(wave)
            wave, phase = _gen_tone(self._tx_mark_freq, bt * 1.5, phase)
            parts.append(wave)

        wave, phase = _gen_tone(self._tx_mark_freq, self.tx_postamble_s, phase)
        parts.append(wave)
        audio_signal = np.concatenate(parts)
        if len(audio_signal) >= 100:
            audio_signal[-100:] *= np.linspace(1, 0, 100)

        audio_signal *= self.tx_volume
        self._log("TX", f"text={len(text)} chars, fec={self.fec_mode}, "
                  f"audio={len(audio_signal)} samples ({len(audio_signal)/self.sample_rate:.1f}s), "
                  f"M:{self._tx_mark_freq:.0f}/S:{self._tx_space_freq:.0f} Hz, vol={self.tx_volume}")
        return audio_signal.astype(np.float32)

    def _tx_payload(self, text: str) -> List[int]:
        """proto.text_to_baudot, with FIGS again before a figure that follows a space in figures
        (unshift-on-space receivers fall back to letters on a space), as data inside the FEC blocks.
        Off for VITERBI unless RTTY_TX_FIGS_AFTER_SPACE_VITERBI: more character errors there on the channel bench
        (analysis_ny/s2v, 25.10.2026)."""
        payload = self.proto.text_to_baudot(text)
        if not self.tx_figs_after_space or (self.fec_mode == "VITERBI" and not self.tx_figs_after_space_viterbi):
            return payload
        # drop the block padding (shift codes after the final LF that text_to_baudot always adds); padded again below
        while payload and payload[-1] in (LTRS_SHIFT, FIGS_SHIFT):
            payload.pop()
        out: List[int] = []
        mode, after_space = 'LTRS', False
        for c in payload:
            if c == LTRS_SHIFT:
                mode, after_space = 'LTRS', False
            elif c == FIGS_SHIFT:
                mode, after_space = 'FIGS', False
            elif c == 0x04:                                   # space
                after_space = True
            elif c not in (0x08, 0x02):                       # CR / LF keep an unshift-on-space receiver's state
                if after_space and mode == 'FIGS':
                    out.append(FIGS_SHIFT)
                after_space = False
            out.append(c)
        while len(out) % self._data_chars != 0:
            out.append(LTRS_SHIFT if mode == 'LTRS' else FIGS_SHIFT)
        return out

    def _encode_dual_am(self, chunk4: List[int]) -> List[int]:
        data = [int(b) & 0xFF for b in chunk4[:4]]
        while len(data) < 4:
            data.append(0)
        rs_enc = self._rs_codec.encode_block(data)
        parity_bytes = rs_enc[4:12]
        rs_bits = []
        for p in parity_bytes:
            for bit in range(7, -1, -1):
                rs_bits.append((p >> bit) & 1)
        bits64 = interleave_bits64(rs_bits, self._ilv_perm)
        bits64.append(0)
        return bits64

    # ===================================================================
    #  RX — process_buffer
    # ===================================================================

    def process_buffer(self, block: np.ndarray) -> str:
        """Process incoming audio block. Returns decoded text or ''."""
        chunk = block.flatten().astype(np.float32)

        if self._samples_to_skip > 0:
            if len(chunk) <= self._samples_to_skip:
                self._samples_to_skip -= len(chunk)
                return ""
            chunk = chunk[self._samples_to_skip:]
            self._samples_to_skip = 0

        filtered = self._bandpass_chunk(chunk)

        if not self._locked:
            self._auto_wiener_buf.append(filtered.copy())
            self._auto_wiener_samples += len(filtered)

        if self._wiener_enabled:
            filtered = self._wiener_filter(filtered)

        self._buffer = np.concatenate((self._buffer, filtered))

        result_text = ""
        spb = self._samples_per_bit
        step = self._step

        while len(self._buffer) >= spb * 10:
            if not self._locked:
                ne_m = _get_energy(self._buffer[:step], self.mark_freq, self.sample_rate)
                ne_s = _get_energy(self._buffer[:step], self.space_freq, self.sample_rate)
                if self._noise_profiling:
                    self._noise_e_mark.append(ne_m)
                    self._noise_e_space.append(ne_s)
                self._sq_track(max(ne_m, ne_s) / step)

            ada_ref = None
            if self.am_adaptive_ref_window > 1 and len(self._ref_amp_history) >= 1:
                ada_ref = sum(self._ref_amp_history) / len(self._ref_amp_history)

            result = self._try_extract_char(ada_ref)

            if result is None:
                self._buffer = self._buffer[step:]
                self._no_char_steps += 1
                self._steps_since_char += 1
                if self._locked:
                    if self._no_char_steps >= self.no_char_timeout_steps:
                        self._log("EOS", f"no_char timeout: steps={self._no_char_steps}")
                        self._flush_reason = "no_char"
                        result_text = self._flush_decode()
                else:
                    scratchpad_age_max = int(spb * 3 / step)
                    if self._scratchpad and self._no_char_steps >= scratchpad_age_max:
                        self._scratchpad = []
                        self._ul_gap = 0
                continue

            char_bits, am_bits, am_conf, fsk_conf, stop_valid, ref_amp, end_offset, sq_level = result
            self._no_char_steps = 0
            self._buffer = self._buffer[end_offset:]
            # Lock-chain bookkeeping (v138): a character that follows the previous
            # extracted one at exactly one frame (7.5 bits start bit to start bit,
            # so end_offset lands 7.5 bits past the previous cut, no empty steps
            # between) is contiguous; anything else starts a fresh chain.
            contig = (self._steps_since_char == 0
                      and abs(end_offset - spb * 7.5) <= spb * self.lock_contig_tol_bits)
            self._steps_since_char = 0
            sq_ok = self._sq_pass(sq_level)

            if ref_amp > 0 and stop_valid:
                self._ref_amp_history.append(ref_amp)
                if len(self._ref_amp_history) > self.am_adaptive_ref_window:
                    self._ref_amp_history.pop(0)

            avg_fsk_conf = sum(fsk_conf) / max(1, len(fsk_conf))

            if stop_valid:
                self._invalid_run = 0
                if not self._locked:
                    self._ul_gap = 0
                    if not sq_ok:
                        self._scratchpad = []
                        continue
                    self._scratchpad.append((char_bits, am_bits, am_conf, avg_fsk_conf, contig))
                    if len(self._scratchpad) > self.lock_valid_needed:
                        self._scratchpad.pop(0)
                    has_data = any(c not in (LTRS_SHIFT, FIGS_SHIFT, 0x00)
                                  for c, _, _, _, _ in self._scratchpad)
                    if len(self._scratchpad) >= self.lock_valid_needed and has_data \
                            and self._lock_chain_ok():
                        self._locked = True
                        self._lock_time = _time_mod.time()
                        self._char_count_since_lock = 0
                        self._dots_count = 0
                        self._log("SYNC", f"LOCKED scratchpad={len(self._scratchpad)} "
                                  f"fsk_conf={avg_fsk_conf:.3f} "
                                  f"cf={self._center_freq:.0f}Hz fec={self.fec_mode} "
                                  f"chain={self._chain_desc()} "
                                  f"sq={sq_level:.3g}/{(self._sq_floor or 0.0):.3g}")

                        if self._noise_profiling and len(self._noise_e_space) >= self.noise_profile_min_samples:
                            ne_sorted = sorted(self._noise_e_space)
                            p_idx = max(0, len(ne_sorted) * self.noise_profile_percentile // 100 - 1)
                            nf_val = ne_sorted[p_idx] / step
                            self._noise_floor = (nf_val, nf_val)
                        self._noise_profiling = False

                        if (not self._wiener_manual
                                and self._auto_wiener_samples >= int(self.sample_rate * 0.3)):
                            auto_audio = np.concatenate(self._auto_wiener_buf)
                            self._wiener_auto_calibrate(auto_audio)
                        self._auto_wiener_buf = []
                        self._auto_wiener_samples = 0

                        self._emit_sync(True, 1.0)
                        self._emit_progress("start", f"FEC={self.fec_mode}")

                        for c, am, ac, fc, _cg in self._scratchpad:
                            self._rx_fsk_chars.append(c)
                            self._rx_am_bits.extend(am)
                            self._rx_am_conf.extend(ac)
                            self._rx_fsk_conf.append(fc)
                            self._char_count_since_lock += 1
                            ch, self._current_mode = self.proto.decode_char(c, self._current_mode)
                            self._add_shown(ch)
                        self._scratchpad = []
                else:
                    self._rx_fsk_chars.append(char_bits)
                    self._rx_am_bits.extend(am_bits)
                    self._rx_am_conf.extend(am_conf)
                    self._rx_fsk_conf.append(avg_fsk_conf)
                    self._char_count_since_lock += 1
                    if self._char_count_since_lock % 10 == 0:
                        self._log("RX", f"chars={self._char_count_since_lock} "
                                  f"fsk_conf={avg_fsk_conf:.3f} "
                                  f"fsk_string_len={len(self._fsk_output_string)}")
                    ch, self._current_mode = self.proto.decode_char(char_bits, self._current_mode)
                    self._add_shown(ch, sq_ok)
                    self._fec_ind_update()
                    self._emit_sync(True, avg_fsk_conf)

                    if self._dot_every > 0 and self._char_count_since_lock % self._dot_every == 0:
                        new_chars = self._fsk_output_string[self._fsk_emitted_len:]
                        if new_chars:
                            self._emit_progress("text", new_chars)
                            self._fsk_emitted_len = len(self._fsk_output_string)
                        else:
                            self._emit_progress("dot", ".")
                        self._dots_count += 1
            else:
                measured = any(c > 0 for c in fsk_conf)
                if self._locked:
                    bypass_ok = True
                    if measured and avg_fsk_conf >= self.stop_bit_bypass_fsk_thr:
                        if self._ref_amp_history:
                            bypass_min = (sum(self._ref_amp_history) / len(self._ref_amp_history)
                                          * self.stop_bit_bypass_amp_frac)
                            bypass_ok = ref_amp >= bypass_min
                    if measured and avg_fsk_conf >= self.stop_bit_bypass_fsk_thr and bypass_ok:
                        if ref_amp > 0:
                            self._ref_amp_history.append(ref_amp)
                            if len(self._ref_amp_history) > self.am_adaptive_ref_window:
                                self._ref_amp_history.pop(0)
                        self._rx_fsk_chars.append(char_bits)
                        self._rx_am_bits.extend(am_bits)
                        self._rx_am_conf.extend(am_conf)
                        self._rx_fsk_conf.append(avg_fsk_conf)
                        self._char_count_since_lock += 1
                        ch, self._current_mode = self.proto.decode_char(char_bits, self._current_mode)
                        self._add_shown(ch, sq_ok)
                        self._invalid_run = 0

                        if self._dot_every > 0 and self._char_count_since_lock % self._dot_every == 0:
                            new_chars = self._fsk_output_string[self._fsk_emitted_len:]
                            if new_chars:
                                self._emit_progress("text", new_chars)
                                self._fsk_emitted_len = len(self._fsk_output_string)
                            else:
                                self._emit_progress("dot", ".")
                            self._dots_count += 1
                    elif measured:
                        self._rx_fsk_chars.append(char_bits)
                        self._rx_am_bits.extend(am_bits)
                        self._rx_am_conf.extend([c * 0.5 for c in am_conf])
                        self._rx_fsk_conf.append(avg_fsk_conf * 0.5)
                        self._invalid_run += 1
                    else:
                        self._invalid_run += 1
                    if self._invalid_run >= self.unlock_invalid_needed:
                        self._log("EOS", f"invalid run: count={self._invalid_run}")
                        self._flush_reason = "invalid_run"
                        result_text = self._flush_decode()
                    else:
                        self._fec_ind_update()
                else:
                    ul_bypass = (measured and avg_fsk_conf >= self.stop_bit_bypass_fsk_thr)
                    if ul_bypass and self._ref_amp_history:
                        ul_min = (sum(self._ref_amp_history) / len(self._ref_amp_history)
                                  * self.stop_bit_bypass_amp_frac)
                        if ref_amp < ul_min:
                            ul_bypass = False
                    if ul_bypass and not sq_ok:
                        self._scratchpad = []
                    elif ul_bypass:
                        self._ul_gap = 0
                        self._scratchpad.append((char_bits, am_bits, am_conf, avg_fsk_conf, contig))
                        if len(self._scratchpad) > self.lock_valid_needed:
                            self._scratchpad.pop(0)
                    else:
                        self._ul_gap += 1
                        if self._ul_gap >= 2:
                            self._scratchpad = []
                            self._ul_gap = 0

        return result_text or ""

    def _add_shown(self, ch: str, loud: bool = True) -> None:
        """Add a decoded character to the shown text. CR / LF never reach the FEC
        path (it reads _rx_fsk_chars); with show_line_breaks LF is a line break and
        CR is dropped, as on a plain RTTY terminal, none at the start of the text.
        loud: the character's start bit passed the squelch."""
        if ch in ('\r', '\n'):
            if ch == '\n' and self.show_line_breaks and self._fsk_output_string:
                self._fsk_output_string += '\n'
        elif ch:
            # the CR before this character had no LF after it - show it as a space
            if (self.lone_cr_as_space and self._cr_waiting and self._fsk_output_string
                    and not self._fsk_output_string[-1].isspace() and not ch.isspace()):
                self._fsk_output_string += ' '
            self._fsk_output_string += ch
        if ch:
            self._cr_waiting = ch == '\r'
        if loud:
            self._fsk_loud_len = len(self._fsk_output_string)

    # --------------------------------------------------------------- v138 acquisition gates
    def _sq_track(self, level: float) -> None:
        """Follow the channel's per-step tone level while unlocked: down fast,
        up at most squelch_rise_db_s, so a 1.2 s mark preamble or a 2.8 s RSID
        lifts the floor by a few dB only while idle noise sets it. Not updated
        while locked (the message must not become its own floor)."""
        if self._sq_floor is None:
            self._sq_floor = max(level, 1e-12)
        elif level > self._sq_floor:
            self._sq_floor = min(level, self._sq_floor * self._sq_rise)
        else:
            self._sq_floor = max(1e-12, self._sq_floor + (level - self._sq_floor) * 0.1)
        self._sq_steps += 1

    def _sq_pass(self, level: float) -> bool:
        """True when a candidate start bit sits squelch_db above the floor.
        Bypassed for the first two seconds after a reset, so a transmission
        already in progress when the receiver starts can still lock."""
        if self._sq_floor is None or self._sq_steps < self._sq_warmup_steps:
            return True
        return level >= self._sq_floor * self._sq_ratio

    def _lock_chain_ok(self) -> bool:
        """Lock on characters spaced exactly one frame apart (a real stream,
        RTTY_LOCK_CONTIG_TOL_BITS), or on a scratchpad whose every character
        reads at lock_min_conf or better (a hand-typed stream with idle mark
        between characters). Noise and RSID tones give framed-looking
        characters at random spacing and middling confidence: neither."""
        sp = self._scratchpad
        if all(e[4] for e in sp[1:]):
            return True
        return all(e[3] >= self.lock_min_conf for e in sp)

    def _chain_desc(self) -> str:
        return "".join("c" if e[4] else "-" for e in self._scratchpad)

    # --------------------------------------------------------------- char extraction
    def _try_extract_char(self, adaptive_ref_amp=None):
        """Try to extract one RTTY character from the start of buffer."""
        buf = self._buffer
        spb = self._samples_per_bit
        step = self._step
        fs = self.sample_rate
        nf = self._noise_floor

        if len(buf) < spb * 8:
            return None

        transition_offset = -1
        max_search = min(spb * 5, len(buf) - 2 * step)
        prev_net = None
        for offset in range(0, max_search, step):
            cur_m = _get_energy(buf[offset:offset + step], self.mark_freq, fs)
            cur_s = _get_energy(buf[offset:offset + step], self.space_freq, fs)
            cur_net = cur_m - cur_s
            if prev_net is not None and prev_net > 0 and cur_net < 0:
                transition_offset = offset
                break
            prev_net = cur_net

        if transition_offset < 0:
            return None

        half_step = max(1, step // 2)
        refine_lo = max(0, transition_offset - step)
        refine_hi = min(max_search, transition_offset + half_step)
        prev_ref = None
        for ref_off in range(refine_lo, refine_hi, half_step):
            win_end = ref_off + step
            if win_end > len(buf):
                break
            rm = _get_energy(buf[ref_off:win_end], self.mark_freq, fs)
            rs = _get_energy(buf[ref_off:win_end], self.space_freq, fs)
            ref_net = rm - rs
            if prev_ref is not None and prev_ref > 0 and ref_net < 0:
                transition_offset = ref_off
                break
            prev_ref = ref_net

        start_idx = transition_offset + spb // 2
        if start_idx + spb * 7 > len(buf):
            return None

        am_half = max(int(step / 2), spb * 2 // 5)
        ref_lo = max(0, start_idx - am_half)
        ref_hi = start_idx + am_half
        ref_sig = buf[ref_lo:ref_hi]
        if len(ref_sig) == 0:
            return None

        start_m = _get_energy(ref_sig, self.mark_freq, fs)
        start_s = _get_energy(ref_sig, self.space_freq, fs)

        _nf_m, _nf_s = nf if nf else (0.0, 0.0)
        _nf_n = len(ref_sig)
        # v138 squelch measure: the character's tone level, energy per sample
        # (Goertzel energy / window length) of the stronger tone, averaged over
        # the start bit and the five data bits (windows of 0.7-0.8 bit). White
        # noise gives the same energy per sample at any window length, a tone
        # gives more the longer the window, so a bit-long window reads a weak
        # tone about 5 dB further above the step-tracked idle floor than the
        # step window did - the first cut measured one step and lost ~5 dB of
        # threshold against v137 (offline S/N sweep).
        sq_lvls = [max(start_m, start_s) / max(1, _nf_n)]
        start_m_c = max(0.0, start_m - _nf_m * _nf_n)
        start_s_c = max(0.0, start_s - _nf_s * _nf_n)

        ref_amp = math.sqrt(start_s_c) if start_s_c > 0 else 0.0
        _ref_amp_am = math.sqrt(max(0.0, start_s - max(_nf_s * _nf_n, start_m)))

        if start_s_c <= start_m_c * 4.0:
            return (0, [0, 0, 0, 0, 0], [0.0]*5, [0.0]*5, False, ref_amp, transition_offset + step,
                    sq_lvls[0])

        char_bits = 0
        am_bits = []
        am_conf = []
        fsk_conf = []
        _dual = (self.fec_mode == "DUAL")
        _am_d = self.am_depth_dual if _dual else self.am_depth
        _am_ref = adaptive_ref_amp if adaptive_ref_amp is not None else _ref_amp_am
        am_threshold = _am_ref * (1.0 - _am_d / 2.0)
        am_denom = max(_am_ref * _am_d / 2.0, 1e-9)
        fsk_half = max(int(step / 2), int(spb * 0.35))

        for b in range(5):
            idx = start_idx + spb * (b + 1)
            fsk_sig = buf[max(0, idx - fsk_half):idx + fsk_half]
            e_mark_raw = _get_energy(fsk_sig, self.mark_freq, fs)
            e_space_raw = _get_energy(fsk_sig, self.space_freq, fs)
            _fsk_n = len(fsk_sig)
            sq_lvls.append(max(e_mark_raw, e_space_raw) / max(1, _fsk_n))
            e_mark = max(0.0, e_mark_raw - _nf_m * _fsk_n)
            e_space = max(0.0, e_space_raw - _nf_s * _fsk_n)
            if e_mark > e_space:
                char_bits |= (1 << b)
            fsk_margin = abs(e_mark - e_space)
            fsk_denom_val = max(e_mark, e_space, 1e-12)
            fsk_conf.append(min(1.0, fsk_margin / fsk_denom_val))

            # Measure the AM depth the same way for every FEC, and in the SAME UNITS as
            # am_threshold, which comes from _ref_amp_am = sqrt(_get_energy(...)).
            # _get_energy is |sum(x*sin)|^2 + |sum(x*cos)|^2, so its square root scales
            # with the window LENGTH (amplitude * n / 2), while a plain mean(abs(signal))
            # does not. The old non-DUAL branch compared the two: on a unit tone over the
            # 776-sample window that is 389 against 0.638, a factor of 610, so am_amp
            # could never reach the threshold and EVERY AM bit was read as 1. RS and
            # VITERBI therefore ran with no working parity channel at all - RS survived
            # because it falls back to the raw FSK characters, VITERBI did not, because
            # it replaces them with what it decoded from the dead channel.
            am_sig = buf[max(0, idx - am_half):idx + am_half]
            active_freq = self.mark_freq if e_mark > e_space else self.space_freq
            inactive_freq = self.space_freq if e_mark > e_space else self.mark_freq
            am_e_active = _get_energy(am_sig, active_freq, fs)
            am_e_inactive = _get_energy(am_sig, inactive_freq, fs)
            am_e_clean = max(0.0, am_e_active - am_e_inactive)
            am_amp = math.sqrt(am_e_clean)

            if am_amp >= am_threshold:
                am_bits.append(0)
                margin = am_amp - am_threshold
            else:
                am_bits.append(1)
                margin = am_threshold - am_amp
            am_conf.append(min(1.0, margin / am_denom))

        sq_level = sum(sq_lvls) / len(sq_lvls)

        # Hilbert discriminator for ISI mitigation
        h_result = self._hilbert_fsk_bits(buf, start_idx, spb, step)
        if h_result is not None:
            h_bits, h_conf = h_result
        else:
            h_bits, h_conf = 0, [0.0] * 5

        # ISI mitigation
        _dbg_fsk_only = char_bits   # FSK-only bits before ISI/Hilbert/ghost (diagnostics)
        _ISI_CONF_THR = 0.85
        isi_narrow_half = max(int(step / 2), int(spb * 0.25))
        isi_shift_amt = max(1, int(spb * 0.20))
        for b in range(5):
            if fsk_conf[b] >= _ISI_CONF_THR:
                continue
            cur_mark = bool(char_bits & (1 << b))
            isi_left = b > 0 and bool(char_bits & (1 << (b - 1))) != cur_mark
            isi_right = b < 4 and bool(char_bits & (1 << (b + 1))) != cur_mark
            if not isi_left and not isi_right:
                continue
            bit_idx = start_idx + spb * (b + 1)
            best_mark = cur_mark
            best_conf = fsk_conf[b]

            ns = buf[max(0, bit_idx - isi_narrow_half):bit_idx + isi_narrow_half]
            em_n = max(0.0, _get_energy(ns, self.mark_freq, fs) - _nf_m * len(ns))
            es_n = max(0.0, _get_energy(ns, self.space_freq, fs) - _nf_s * len(ns))
            n_mark = em_n > es_n
            n_conf = min(1.0, abs(em_n - es_n) / max(em_n, es_n, 1e-12))
            if n_mark != cur_mark and n_conf > best_conf:
                best_mark = n_mark
                best_conf = n_conf

            if isi_left and not isi_right:
                sh_center = bit_idx if b == 4 else bit_idx + isi_shift_amt
            elif isi_right and not isi_left:
                sh_center = bit_idx if b == 0 else bit_idx - isi_shift_amt
            else:
                sh_center = bit_idx
            if sh_center != bit_idx:
                sh = buf[max(0, sh_center - fsk_half):min(len(buf), sh_center + fsk_half)]
                em_sh = max(0.0, _get_energy(sh, self.mark_freq, fs) - _nf_m * len(sh))
                es_sh = max(0.0, _get_energy(sh, self.space_freq, fs) - _nf_s * len(sh))
                sh_mark = em_sh > es_sh
                sh_conf = min(1.0, abs(em_sh - es_sh) / max(em_sh, es_sh, 1e-12))
                if sh_mark != cur_mark and sh_conf > best_conf:
                    best_mark = sh_mark
                    best_conf = sh_conf

            h_mark_b = bool(h_bits & (1 << b))
            if h_mark_b != cur_mark and h_conf[b] > best_conf:
                best_mark = h_mark_b
                best_conf = h_conf[b]

            if best_mark != cur_mark:
                if best_mark:
                    char_bits |= (1 << b)
                else:
                    char_bits &= ~(1 << b)
                fsk_conf[b] = best_conf

        char_bits = self.proto.ghost_correct(char_bits, fsk_conf)

        stop_idx = start_idx + int(spb * 6.25)
        stop_half = max(int(step / 2), int(spb * 0.30))
        stop_lo = max(0, stop_idx - stop_half)
        stop_hi = min(len(buf), stop_idx + stop_half)
        stop_sig = buf[stop_lo:stop_hi]
        if len(stop_sig) == 0:
            return None
        stop_m_raw = _get_energy(stop_sig, self.mark_freq, fs)
        stop_s_raw = _get_energy(stop_sig, self.space_freq, fs)
        _stop_n = len(stop_sig)
        stop_m = max(0.0, stop_m_raw - _nf_m * _stop_n)
        stop_s = max(0.0, stop_s_raw - _nf_s * _stop_n)
        stop_amp = math.sqrt(stop_m) if stop_m > 0 else 0.0

        stop_valid = (stop_m > stop_s * 2.5 and stop_amp > ref_amp * 0.45 and stop_amp > 0.0)

        end_offset = start_idx + int(spb * 5.1)
        if self.debug:
            try:
                _fc = ",".join(f"{c:.2f}" for c in fsk_conf)
                _am = "".join(str(int(x)) for x in am_bits)
                print(f"[RTTY:CHARDIAG] trans={transition_offset} fsk_only={_dbg_fsk_only:05b} "
                      f"am={_am} hil={h_bits:05b} final={char_bits:05b} "
                      f"conf=[{_fc}] stop_valid={stop_valid} sq={sq_level:.3g}")
            except Exception:
                pass
        # Framing-error re-sync (v58): a char whose stop bit is invalid AND whose bits are
        # low-confidence is almost always a mis-located start-bit transition (a spurious edge),
        # not a real marginal char. Emitting it inserts a spurious symbol that breaks the FEC
        # block alignment (one extra symbol -> the whole RS/Viterbi block mis-frames -> total
        # decode failure, even when the surrounding chars are clean). Returning None makes the
        # caller advance one step and re-acquire the true start bit instead. High-confidence
        # stop-invalid chars are still returned, so the caller's stop-bit bypass can accept a
        # genuine char with a marginal stop bit. Standard RTTY framing behaviour; RX-only, the
        # transmitted signal is unchanged (full interop with normal RTTY).
        if (not stop_valid) and fsk_conf and \
                (sum(fsk_conf) / len(fsk_conf)) < self.stop_bit_bypass_fsk_thr:
            return None
        return (char_bits, am_bits, am_conf, fsk_conf, stop_valid, ref_amp, end_offset, sq_level)

    def _hilbert_fsk_bits(self, buffer, start_idx, spb, step):
        seg_lo = max(0, start_idx - spb // 2)
        seg_hi = min(len(buffer), start_idx + int(spb * 6.5))
        if seg_hi - seg_lo < spb * 6:
            return None
        segment = buffer[seg_lo:seg_hi].astype(np.float64)
        z = scipy_hilbert(segment)
        conj_prod = z[1:] * np.conj(z[:-1])
        char_bits = 0
        fsk_conf = []
        el_delta = max(1, int(spb * 0.12))
        fsk_half = max(int(step / 2), int(spb * 0.35))
        center_freq = self._center_freq
        freq_shift = self._freq_shift

        for b in range(5):
            nominal = start_idx + spb * (b + 1) - seg_lo
            best_abs_norm = 0.0
            best_is_mark = False
            for trial_off in (-el_delta, 0, el_delta):
                center = nominal + trial_off
                lo = max(0, center - fsk_half)
                hi = min(len(conj_prod), center + fsk_half)
                if hi - lo < max(4, step // 4):
                    continue
                avg_cp = np.mean(conj_prod[lo:hi])
                freq = np.angle(avg_cp) * self.sample_rate / (2.0 * np.pi)
                norm = (freq - center_freq) / freq_shift
                a = abs(norm)
                if a > best_abs_norm:
                    best_abs_norm = a
                    best_is_mark = (norm > 0)
            if best_is_mark:
                char_bits |= (1 << b)
            fsk_conf.append(min(1.0, best_abs_norm))

        return (char_bits, fsk_conf)

    # --------------------------------------------------------------- FEC indicator
    # Read-only: shows "FEC" in the sync label while the AM parity channel carries
    # this modem's own FEC. It never changes a character, the text or the decode.
    # _rs_probe_at_offset cannot be used for this: plain RTTY reads every parity bit
    # as 0, and RS(12,4) and Viterbi still "decode" such a block (offline:
    # DUAL 33/33 and VITERBI 44/44 blocks on plain RTTY). A block counts here only
    # when its parity reproduces the received characters.
    def _fec_ind_reset(self) -> None:
        self._fec_ind_on = False
        self._fec_ind_checked = 0
        self._fec_ind_last_ok = None

    def _fec_block_confirms(self, bi: int) -> bool:
        cpb = self._chars_per_block
        dc = self._data_chars
        payload = self._rx_fsk_chars[bi:bi + dc]
        am_raw = self._rx_am_bits[bi * 5:bi * 5 + cpb * 5]
        if not any(payload):
            return False
        if self.fec_mode == "VITERBI" and self._viterbi_codec is not None:
            if len(am_raw) < 64:
                return False
            am_cs = self._rx_am_conf[bi * 5:bi * 5 + cpb * 5]
            coded, confs = [], []
            for b in range(8):
                val = 0
                for bit in range(8):
                    val = (val << 1) | am_raw[b * 8 + bit]
                coded.append(val)
                confs.append(sum(am_cs[b * 8:(b + 1) * 8]) / 8.0)
            dec = self._viterbi_codec.decode(coded, conf=confs)
            return bool(dec) and len(dec) >= dc and [d & 0x1F for d in dec[:dc]] == list(payload)
        if self.fec_mode == "DUAL":
            if len(am_raw) < 64:
                return False
            bits = deinterleave_bits64(list(am_raw[:64]), self._ilv_inv)
            n_par = 8
        else:
            if len(am_raw) < 32:
                return False
            bits = list(am_raw[:32])
            n_par = 4
        par = []
        for rb in range(n_par):
            val = 0
            for bit in range(8):
                val = (val << 1) | bits[rb * 8 + bit]
            par.append(val)
        blk = list(payload[:4]) + [0] * (4 - len(payload[:4])) + par
        dec = self._rs_codec.decode_block(blk)
        if not dec or not any(dec):
            return False
        # At most nsym // 4 corrected bytes (DUAL 2 of 12, RS 1 of 8): with 2 in RS,
        # one block of a plain-RTTY air recording passed.
        enc = self._rs_codec.encode_block(dec)
        return sum(a != b for a, b in zip(enc, blk)) <= self._rs_codec.nsym // 4

    def _fec_ind_update(self) -> None:
        """Test every block start not tested yet (all alignments, so no block sync
        is needed). On after two confirming blocks exactly one block apart; off
        when two block lengths pass without one; always off at flush/reset."""
        try:
            cpb = self._chars_per_block
            n = len(self._rx_fsk_chars)
            for bi in range(self._fec_ind_checked, n - cpb + 1):
                self._fec_ind_checked = bi + 1
                if not self._fec_block_confirms(bi):
                    continue
                if not self._fec_ind_on and self._fec_ind_last_ok == bi - cpb:
                    self._fec_ind_on = True
                    self._log("FECIND", f"ON at block start {bi} (chars={n})")
                self._fec_ind_last_ok = bi
            if self._fec_ind_on and self._fec_ind_last_ok is not None \
                    and n - (self._fec_ind_last_ok + cpb) >= 2 * cpb:
                self._fec_ind_on = False
                self._log("FECIND", f"OFF: no confirming block since start "
                          f"{self._fec_ind_last_ok} (chars={n})")
        except Exception as e:
            self._fec_ind_on = False
            self._log("FECIND", f"check failed, indicator off: {e}")

    # --------------------------------------------------------------- flush decode
    def _flush_decode(self) -> str:
        """Close squelch, run FEC decode, return decoded text, reset state."""
        reason = self._flush_reason
        self._flush_reason = ""
        fsk_string = self._fsk_output_string
        self._log("FLUSH", f"chars={len(self._rx_fsk_chars)} am_bits={len(self._rx_am_bits)} "
                  f"fsk_string={len(fsk_string)} chars, fec={self.fec_mode}")

        keep_fig = self.viterbi_keep_figure and self.fec_mode == "VITERBI"
        ghost_to_fec = self.rs_ghost_to_fec or self.viterbi_ghost_to_fec
        before = list(self._rx_fsk_chars) if keep_fig or ghost_to_fec else None
        self._ghost_padding_correction()
        # rx indices the ghost fix changed, read by _decode_rs_blocks and _decode_viterbi_blocks
        self._ghost_made = ({i for i, c in enumerate(before) if c != self._rx_fsk_chars[i]}
                            if ghost_to_fec else set())
        # Trusted characters the ghost fix turned into LTRS (the '1' in 'LA1YYY' between LTRS pads)
        ghost = ({i: c for i, c in enumerate(before) if c != LTRS_SHIFT and self._rx_fsk_chars[i] == LTRS_SHIFT
                  and self._rx_fsk_conf[i] >= self.fec_fsk_trust_conf} if keep_fig else {})

        decoded_text = ""
        if len(self._rx_fsk_chars) >= self._chars_per_block:
            decoded_text = self._fec_decode_blocks()
            self._log("FEC", f"decoded={len(decoded_text)} chars: {decoded_text[:60]!r}")

        # v138: the post-decode lockout skips a second of audio. That second held
        # the first word of the next message whenever a junk lock (noise or RSID
        # tones in the gap before a transmission) was flushed by the preamble's
        # mark tone through the no_char timeout - measured live ('AI'
        # then 'MOTTAR' for 'JEG MOTTAR'). The lockout now follows only a message
        # that ENDED (invalid run in the noise after the postamble) with a block
        # decode and at least lockout_min_chars characters.
        had_real = (reason == "invalid_run" and bool(decoded_text)
                    and len(self._rx_fsk_chars) >= self.lockout_min_chars)

        # The FEC text replaces the FSK text only when its confirmed blocks cover enough of the message and it
        # is not much shorter than the FSK text: in fading one false block (all-LTRS pad, the AM bits read as
        # all ones) replaced good text with a few characters of garbage (bench pchk, 21.10.2026)
        if decoded_text and self.fec_proven_only:
            fsk_text = (fsk_string[:self._fsk_loud_len] if self.show_line_breaks else fsk_string).strip()
            cover = self._fec_n_conf * self._chars_per_block / max(1, len(self._rx_fsk_chars))
            if cover < self.fec_proven_cover or len(decoded_text) < self.fec_proven_len * len(fsk_text):
                self._log("FEC", f"FEC text not proven (confirmed blocks {self._fec_n_conf}, cover {cover:.2f}, "
                                 f"{len(decoded_text)} vs {len(fsk_text)} FSK chars): FSK text kept")
                decoded_text = ""

        # Only after the proven-only test kept the FEC text; the decode is not re-run (no new block split)
        if decoded_text and ghost:
            decoded_text = self._keep_figures_before_ltrs(ghost) or decoded_text

        if not decoded_text:
            # show_line_breaks: drop the characters read after the carrier fell below
            # the squelch (bench 19.10.2026: a FIGS '.' read as the carrier stopped)
            decoded_text = fsk_string[:self._fsk_loud_len] if self.show_line_breaks else fsk_string
            if len(decoded_text) < len(fsk_string):
                self._log("FEC", f"dropped {len(fsk_string) - len(decoded_text)} chars read below "
                                 f"the squelch at the end: {fsk_string[len(decoded_text):]!r}")
            self._log("FEC", f"FEC empty, using FSK fallback: {len(decoded_text)} chars")

        if decoded_text:
            self._log("DECODE", f"final text: {len(decoded_text)} chars")
        else:
            self._log("DECODE", "no decoded text")

        self._emit_progress("done", decoded_text)
        self._emit_sync(False, 0.0)

        # Reset state
        self._locked = False
        self._scratchpad = []
        self._ul_gap = 0
        self._rx_fsk_chars = []
        self._rx_am_bits = []
        self._rx_am_conf = []
        self._rx_fsk_conf = []
        self._fsk_output_string = ""
        self._fsk_emitted_len = 0
        self._fsk_loud_len = 0
        self._current_mode = 'LTRS'
        self._invalid_run = 0
        self._ref_amp_history.clear()
        self._cr_waiting = False
        self._dots_count = 0
        self._char_count_since_lock = 0
        self._fec_ind_reset()
        if had_real:
            self._samples_to_skip = int(self.sample_rate * self.lockout_after_decode_s)

        self._wiener_apply_pending()
        self._auto_wiener_buf = []
        self._auto_wiener_samples = 0
        self._noise_e_mark = []
        self._noise_e_space = []
        self._noise_floor = None
        self._noise_profiling = True

        return decoded_text

    def _keep_figures_before_ltrs(self, ghost) -> str:
        """A trusted character the ghost fix made LTRS gets its code back in the FEC text, but only when the
        next FEC code is a real LTRS (not one the ghost fix made). Without that LTRS (lost in a slip) the kept
        figure left FIGS on and the following letters were shown as figures (bench v2dec, 22.10.2026).
        Returns the new text, or "" when nothing is kept."""
        cpb, dc, n = self._chars_per_block, self._data_chars, len(self._rx_fsk_chars)
        codes, src = list(self._fec_codes), []
        for s, e in self._fec_parts:         # rx index of every decoded code, as _fec_decode_blocks built them
            full = s + (e - s) // cpb * cpb
            src += [b + j for b in range(s, full, cpb) for j in range(dc)]
            if e < n:
                src += list(range(full, min(full + dc, e)))
        if len(src) != len(codes):
            return ""
        kept = [k for k in range(len(codes) - 1) if src[k] in ghost and codes[k] == LTRS_SHIFT
                and codes[k + 1] == LTRS_SHIFT and src[k + 1] not in ghost]
        for k in kept:
            codes[k] = ghost[src[k]]
        if not kept:
            return ""
        self._log("FEC", f"kept {len(kept)} trusted characters before LTRS at rx {[src[k] for k in kept]}")
        return self.proto.baudot_to_string(codes).strip()

    def _ghost_padding_correction(self):
        """Post-decode ghost correction for padding runs."""
        LTRS_GHOSTS = {0x1E, 0x1D, 0x17, 0x0F}
        FIGS_GHOSTS = {0x1A, 0x19, 0x13, 0x0B}
        W = 3
        MIN_N = 5
        for i in range(len(self._rx_fsk_chars)):
            gc = self._rx_fsk_chars[i]
            shift = None
            if gc in LTRS_GHOSTS:
                shift = LTRS_SHIFT
            elif gc in FIGS_GHOSTS:
                shift = FIGS_SHIFT
            if shift is None:
                continue
            ns = 0
            nt = 0
            for j in range(max(0, i - W), min(len(self._rx_fsk_chars), i + W + 1)):
                if j == i:
                    continue
                nt += 1
                if self._rx_fsk_chars[j] == shift:
                    ns += 1
            if nt >= MIN_N and ns >= MIN_N:
                self._rx_fsk_chars[i] = shift

    def _fec_decode_blocks(self) -> str:
        """Run block synchronization and FEC decode, return decoded text."""
        rx_chars = self._rx_fsk_chars
        rx_am = self._rx_am_bits
        rx_am_c = self._rx_am_conf
        rx_fsk_c = self._rx_fsk_conf
        cpb = self._chars_per_block
        dc = self._data_chars

        # Block synchronization: try all offsets. A block counts only when its parity
        # reproduces the received characters (_fec_block_confirms, the FEC indicator's
        # test); the probe score breaks ties. The probe alone passes plain RTTY in DUAL
        # and VITERBI (every parity bit reads 0 and still "decodes"): a VITERBI receiver
        # kept 3 of 13 characters of a real plain-RTTY recording, and DUAL replaced exact text with garbage.
        conf = [bi for bi in range(len(rx_chars) - (cpb - 1)) if self._fec_block_confirms(bi)]
        self._fec_n_conf = len(conf)     # read by the proven-only test in _flush_decode
        best_offset = 0
        best_score = -1
        best_key = (-1, -1)
        for off in range(cpb):
            n_conf = sum(1 for bi in conf if bi % cpb == off)
            n_ok = self._rs_probe_at_offset(off, rx_chars, rx_am, rx_am_c, rx_fsk_c)
            if (n_conf, n_ok) > best_key:
                best_key = (n_conf, n_ok)
                best_score = n_conf
                best_offset = off
        self._log("FEC", f"block sync: offset={best_offset} confirmed={best_key[0]} "
                  f"probe={best_key[1]}")

        # No block whose parity reproduces its characters means no AM-FEC on this
        # signal (plain RTTY from another station): return "" so the FSK text is kept.
        # Short transmissions (under two blocks) used to skip this check and were block
        # decoded anyway, keeping 4 of every 13 characters - 'CQ' for a whole call.
        # One confirmed block is enough: plain RTTY confirmed none in 473 flushes
        # (synthetic -3 dB to clean and a real recording), while asking
        # for two failed a one-block own-FEC message ('TEST') whenever noise read after
        # the postamble made the flush two blocks long, and showed that noise as text.
        _MIN_RS_OK = 1
        am_unusable = best_score < _MIN_RS_OK

        if am_unusable:
            return ""

        if len(rx_chars) < cpb:
            return ""

        # Block re-sync. One lost or extra character moves every later block off the
        # alignment, and one alignment for the whole message decoded the rest as
        # garbage (air test 05.10.2026: one character lost, 423 of 549 right). A new
        # part starts where the confirmed blocks change alignment, and each part is
        # decoded on its own. A part keeps its last confirmed block when the next
        # part's first block starts inside that block's pad characters.
        parts = []
        start, last = conf[0] % cpb, conf[0]
        for bi in conf[1:]:
            if (bi - last) % cpb:
                cut = bi - max(0, bi - last - cpb) // cpb * cpb
                parts.append((start, max(cut, last + cpb) if bi >= last + dc else cut))
                start = cut
            last = bi
        parts.append((start, len(rx_chars)))
        if len(parts) > 1:
            self._log("FEC", f"block re-sync: {len(parts)} parts (start, end) {parts}")

        all_decoded: List[int] = []
        for s, e in parts:
            part = (rx_chars[s:e], rx_am[s * 5:e * 5], rx_am_c[s * 5:e * 5], rx_fsk_c[s:e])
            if self.fec_mode == "DUAL":
                all_decoded += self._decode_dual_blocks(*part)
            elif self.fec_mode == "VITERBI" and self._viterbi_codec is not None:
                all_decoded += self._decode_viterbi_blocks(*part, s)
            else:
                all_decoded += self._decode_rs_blocks(*part, s)
            # The characters after a part's last whole block (the block with the
            # slip) are kept as received, as a failed block is, so a shift code
            # among them still sets LTRS/FIGS for the next part.
            if e < len(rx_chars):
                full = s + (e - s) // cpb * cpb
                all_decoded += rx_chars[full:min(full + dc, e)]

        self._fec_parts, self._fec_codes = parts, all_decoded    # read by _keep_figures_before_ltrs
        return self.proto.baudot_to_string(all_decoded).strip()

    def _rs_probe_at_offset(self, off, rx_chars, rx_am, rx_am_c, rx_fsk_c) -> int:
        cpb = self._chars_per_block
        dc = self._data_chars
        n_ok = 0
        for bi in range(off, len(rx_chars) - (cpb - 1), cpb):
            payload = rx_chars[bi:bi + dc]
            am_start = bi * 5
            am_raw = rx_am[am_start:am_start + cpb * 5]

            if self.fec_mode == "DUAL":
                if len(am_raw) < 64:
                    continue
                bits64 = deinterleave_bits64(list(am_raw[:64]), self._ilv_inv)
                p_bytes = []
                for rb in range(8):
                    val = 0
                    for bit in range(8):
                        idx = rb * 8 + bit
                        val = (val << 1) | (bits64[idx] if idx < 64 else 0)
                    p_bytes.append(val)
                rs_blk = list(payload[:4])
                while len(rs_blk) < 4:
                    rs_blk.append(0)
                rs_blk = rs_blk + p_bytes
                r = self._rs_codec.decode_block(rs_blk)
                if r and len(r) >= 4:
                    n_ok += 1
            elif self.fec_mode == "VITERBI" and self._viterbi_codec is not None:
                if len(am_raw) < 64:
                    continue
                coded_bytes = []
                for b in range(8):
                    val = 0
                    for bit in range(8):
                        val = (val << 1) | (am_raw[b * 8 + bit] if b * 8 + bit < len(am_raw) else 0)
                    coded_bytes.append(val)
                am_cs = rx_am_c[am_start:am_start + cpb * 5]
                am_byte_confs = []
                for b in range(8):
                    if len(am_cs) >= (b + 1) * 8:
                        am_byte_confs.append(sum(am_cs[b * 8:(b + 1) * 8]) / 8.0)
                    else:
                        am_byte_confs.append(0.0)
                dec = self._viterbi_codec.decode(coded_bytes, conf=am_byte_confs)
                if dec and len(dec) >= dc:
                    n_ok += 1
            else:
                if len(am_raw) < 32:
                    continue
                p_bytes = []
                for b in range(4):
                    val = 0
                    for bit in range(8):
                        val = (val << 1) | (am_raw[b * 8 + bit] if b * 8 + bit < len(am_raw) else 0)
                    p_bytes.append(val)
                rs_blk = list(payload[:4])
                while len(rs_blk) < 4:
                    rs_blk.append(0)
                rs_blk = rs_blk + p_bytes
                r = self._rs_codec.decode_block(rs_blk)
                if r and len(r) >= 4:
                    n_ok += 1
        return n_ok

    def _decode_dual_blocks(self, rx_chars, rx_am, rx_am_c, rx_fsk_c) -> List[int]:
        cpb = self._chars_per_block
        dc = self._data_chars
        all_decoded: List[int] = []

        for i in range(0, len(rx_chars) - (cpb - 1), cpb):
            payload = rx_chars[i:i + dc]
            am_raw = rx_am[i * 5: i * 5 + cpb * 5]
            am_cs = rx_am_c[i * 5: i * 5 + cpb * 5]
            fsk_cs = rx_fsk_c[i:i + dc]

            if len(am_raw) < 64:
                all_decoded.extend(payload[:dc])
                continue

            bits64 = deinterleave_bits64(list(am_raw[:64]), self._ilv_inv)
            p_bytes = []
            for rb in range(8):
                val = 0
                for bit in range(8):
                    idx_b = rb * 8 + bit
                    val = (val << 1) | (bits64[idx_b] if idx_b < 64 else 0)
                p_bytes.append(val)

            byte_confs = list(fsk_cs) if fsk_cs else [0.5] * 4
            while len(byte_confs) < 4:
                byte_confs.append(0.5)
            for rb in range(8):
                base_idx = rb * 8
                bit_indices = list(range(base_idx, min(base_idx + 8, 64)))
                if bit_indices and am_cs:
                    ilv_indices = [self._ilv_perm[j] if j < 64 else j for j in bit_indices]
                    conf_vals = [am_cs[j] for j in ilv_indices if j < len(am_cs)]
                    byte_confs.append(sum(conf_vals) / max(1, len(conf_vals)))
                else:
                    byte_confs.append(0.0)

            weak_pairs = []
            for idx_bc, c in enumerate(byte_confs):
                thr = self.rs_fsk_erasure_thr if idx_bc < 4 else self.rs_am_erasure_thr
                if c < thr:
                    weak_pairs.append((idx_bc, c))
            weak_pairs.sort(key=lambda x: x[1])
            erase_pos = [idx_bc for idx_bc, _ in weak_pairs[:self.rs_max_erasures]]

            rs_block = list(payload[:4])
            while len(rs_block) < 4:
                rs_block.append(0)
            rs_block = rs_block + p_bytes

            rs_result = self._rs_codec.decode_block(rs_block, erase_pos=erase_pos)
            if rs_result and len(rs_result) >= 4:
                all_decoded.extend(rs_result[:4])
            else:
                all_decoded.extend(payload[:dc])

        return all_decoded

    def _decode_viterbi_blocks(self, rx_chars, rx_am, rx_am_c, rx_fsk_c=None, start=0) -> List[int]:
        cpb = self._chars_per_block
        dc = self._data_chars
        all_decoded: List[int] = []

        for i in range(0, len(rx_chars) - (cpb - 1), cpb):
            payload = rx_chars[i:i + dc]
            am_bs = rx_am[i * 5: i * 5 + cpb * 5]
            am_cs = rx_am_c[i * 5: i * 5 + cpb * 5]

            if len(am_bs) < 64:
                all_decoded.extend(payload[:dc])
                continue

            coded_bytes = []
            am_byte_confs = []
            for b in range(8):
                val = 0
                for bit in range(8):
                    val = (val << 1) | (am_bs[b * 8 + bit] if b * 8 + bit < len(am_bs) else 0)
                coded_bytes.append(val)
                if len(am_cs) >= (b + 1) * 8:
                    am_byte_confs.append(sum(am_cs[b * 8:(b + 1) * 8]) / 8.0)
                else:
                    am_byte_confs.append(0.0)

            decoded = self._viterbi_codec.decode(coded_bytes, conf=am_byte_confs)
            if decoded and len(decoded) >= dc:
                fsk_cs = list(rx_fsk_c[i:i + dc]) if rx_fsk_c else []
                vit = [d & 0x1F for d in decoded[:dc]]
                kept = self._keep_trusted_fsk(vit, payload[:dc], fsk_cs)
                # As in _decode_rs_blocks: a code the ghost fix made is no FSK reading, the Viterbi output stands
                # (a last K/Q/V/X or 2/? was lost, bench gh, 27.10.2026)
                all_decoded.extend(d if self.viterbi_ghost_to_fec and start + i + j in self._ghost_made else k
                                   for j, (d, k) in enumerate(zip(vit, kept)))
            else:
                all_decoded.extend(payload[:dc])

        return all_decoded

    def _keep_trusted_fsk(self, decoded, payload, fsk_confs) -> List[int]:
        """Do not let the parity channel overrule a character the FSK channel is sure of.

        The two channels are not equals here. FSK decides between two tones 170 Hz
        apart; the FEC rides on a 25 % amplitude wiggle on the same tones, and it is
        the AM side that fails first - measured over a noisy transmission, the FSK
        characters came through intact while 11 AM bits were wrong AND reported
        confidence 1.000, all in the same direction, so neither the Viterbi metric nor
        the RS erasure list could see they were bad. That miscorrection turned a
        perfectly received 'RSID' into 'SID'. Where FSK confidence for a character is
        at or above RTTY_FEC_FSK_TRUST_CONF, the received character wins; below it,
        the FEC's correction stands, which is the case the FEC exists for.
        """
        out: List[int] = []
        for j, d in enumerate(decoded):
            if j < len(payload) and j < len(fsk_confs) \
                    and d != payload[j] and fsk_confs[j] >= self.fec_fsk_trust_conf:
                out.append(payload[j])
            else:
                out.append(d)
        return out

    def _decode_rs_blocks(self, rx_chars, rx_am, rx_am_c, rx_fsk_c, start=0) -> List[int]:
        all_decoded: List[int] = []

        for i in range(0, len(rx_chars) - 6, 7):
            payload = rx_chars[i:i + 4]
            am_bs = rx_am[i * 5: i * 5 + 35]
            am_cs = rx_am_c[i * 5: i * 5 + 35]
            fsk_cs = rx_fsk_c[i:i + 4]

            if len(am_bs) < 32 or len(fsk_cs) < 4:
                all_decoded.extend(payload)
                continue

            p_bytes = []
            byte_confs = list(fsk_cs)
            for b in range(4):
                val = 0
                for bit in range(8):
                    val = (val << 1) | (am_bs[b * 8 + bit] if b * 8 + bit < len(am_bs) else 0)
                p_bytes.append(val)
                if len(am_cs) >= (b + 1) * 8:
                    byte_confs.append(sum(am_cs[b * 8:(b + 1) * 8]) / 8.0)
                else:
                    byte_confs.append(0.0)

            weak_pairs = []
            for idx_bc, c in enumerate(byte_confs):
                thr = self.rs_fsk_erasure_thr if idx_bc < 4 else self.rs_am_erasure_thr
                if c < thr:
                    weak_pairs.append((idx_bc, c))
            weak_pairs.sort(key=lambda x: x[1])
            erase_pos = [idx_bc for idx_bc, _ in weak_pairs[:self.rs_max_erasures]]

            rs_block = list(payload) + p_bytes
            decoded = self._rs_codec.decode_block(rs_block, erase_pos=erase_pos)
            if decoded:
                kept = self._keep_trusted_fsk(decoded, payload, fsk_cs)
                # A code the ghost fix made is no FSK reading: the RS output stands there. Else a last K/Q/V/X or
                # 2/? before the LF and pad codes became the shift code and was lost (bench s2rs, 27.10.2026)
                all_decoded.extend(d if self.rs_ghost_to_fec and start + i + j in self._ghost_made else k
                                   for j, (d, k) in enumerate(zip(decoded, kept)))
            else:
                # Keep what the FSK channel gave us, the way the VITERBI path does.
                # RS failing means the PARITY could not confirm the block, not that the
                # characters are wrong - the AM channel is weakest over the first
                # characters of a transmission, before the reference amplitude has
                # settled. Substituting a single LTRS threw away four good characters
                # and shortened the text: a clean 'RSID TEST DE LA1XXX' came out as
                # 'TEST DE LA1XXX'.
                all_decoded.extend(payload)

        return all_decoded
