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
RTTY modem — Baudot FSK, plain (FEC NONE) or with the frame FEC in the sign of both tones (FEC VITERBI).

Operates at 44100 Hz sample rate, 45.45 baud, MARK 1585 Hz / SPACE 1415 Hz.
The AM-parity FECs (RS, the old VITERBI, DUAL) and the stop bit edition of the frame FEC (STOPP) were removed 28.11.2026.
Receive: rtty_rx18.py (RTTY_RX18, the default). The start-stop receiver in this file (Wiener filter for noise
reduction, Hilbert discriminator for ISI mitigation) runs only with RTTY_RX18 = False.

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
from typing import Optional, List, Callable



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
    RTTYProtocol, LTRS_SHIFT, FIGS_SHIFT,
    fill_multiple, INV_LTRS, INV_FIGS,
)
from rtty_rx18 import Rx18Stream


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
    """RTTY modem: plain RTTY (FEC NONE) or the frame FEC in the sign of both tones (FEC VITERBI).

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
        # RTTY_FEC_MODE holds the FEC choice: NONE (plain RTTY, shown as none; the hidden FEC field holds ORDINARY) or VITERBI, the frame FEC (_vp_*)
        # that carries its bits in the sign of both tones (named FASE 28.11.2026). Every other name is read as NONE:
        # RS, STOPP and DUAL were removed 28.11.2026 and may still sit in a script (FASE too since 29.11.2026)
        self.fec_name: str = str(getattr(cfg, "RTTY_FEC_MODE", "NONE")).upper()
        if self.fec_name != "VITERBI":
            self.fec_name = "NONE"
        self.fec_mode: str = self.fec_name
        self.tx_preamble_s: float = float(getattr(cfg, "RTTY_TX_PREAMBLE_S", 1.2))
        self.tx_postamble_s: float = float(getattr(cfg, "RTTY_TX_POSTAMBLE_S", 0.4))
        # FIGS again after a space in figures, for unshift-on-space receivers (fldigi); both FEC choices
        self.tx_figs_after_space: bool = bool(getattr(cfg, "RTTY_TX_FIGS_AFTER_SPACE", False))

        # RX state machine
        self.lock_valid_needed: int = int(getattr(cfg, "RTTY_LOCK_VALID_NEEDED", 3))
        self.unlock_invalid_needed: int = int(getattr(cfg, "RTTY_UNLOCK_INVALID_NEEDED", 6))
        self.no_char_timeout_steps: int = int(getattr(cfg, "RTTY_NO_CHAR_TIMEOUT_STEPS", 80))
        self.stop_bit_bypass_fsk_thr: float = float(getattr(cfg, "RTTY_STOP_BIT_BYPASS_FSK_THR", 0.85))
        self.stop_bit_bypass_amp_frac: float = float(getattr(cfg, "RTTY_STOP_BIT_BYPASS_AMP_FRAC", 0.20))
        self.am_adaptive_ref_window: int = int(getattr(cfg, "RTTY_AM_ADAPTIVE_REF_WINDOW", 5))
        # v138 acquisition gates (RX only, the TX signal and the FEC are untouched):
        # a relative squelch on the lock scratchpad and a one-frame spacing test on
        # the lock chain. See _sq_track / _sq_pass / _lock_chain_ok.
        self.squelch_db: float = float(getattr(cfg, "RTTY_SQUELCH_DB", 9.0))
        self.squelch_rise_db_s: float = float(getattr(cfg, "RTTY_SQUELCH_RISE_DB_S", 3.0))
        self.lock_min_conf: float = float(getattr(cfg, "RTTY_LOCK_MIN_CONF", 0.90))
        self.lock_contig_tol_bits: float = float(getattr(cfg, "RTTY_LOCK_CONTIG_TOL_BITS", 0.35))

        # Noise profiling
        self.noise_profile_min_samples: int = int(getattr(cfg, "RTTY_NOISE_PROFILE_MIN_SAMPLES", 5))
        self.noise_profile_percentile: int = int(getattr(cfg, "RTTY_NOISE_PROFILE_PERCENTILE", 25))

        # Wiener filter
        self.wiener_fft_size: int = int(getattr(cfg, "RTTY_WIENER_FFT_SIZE", 1024))
        self.wiener_overlap: int = int(getattr(cfg, "RTTY_WIENER_OVERLAP", 512))
        self.wiener_alpha: float = float(getattr(cfg, "RTTY_WIENER_ALPHA", 3.0))
        self.wiener_beta: float = float(getattr(cfg, "RTTY_WIENER_BETA", 0.02))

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

        # How many codes a text is filled up to (VITERBI 3, NONE 4), see RTTYProtocol.text_to_baudot
        self._fill: int = fill_multiple(self.fec_mode)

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
        # RTTY_RX18: plain RTTY (FEC NONE) and the live text under VITERBI are read by the receive chain in
        # rtty_rx18.py; off = the start-stop receiver below
        # VITERBI: the sign of both tones, turned at a start edge, carries the frame FEC's bits (stop bit fixed 1.5).
        # The corrected display: a frame replaces only its own live text, a frame whose CRC fails is never shown
        self._own_on: bool = self.fec_name == "VITERBI"
        self._n_in = 0               # input samples the start-stop path / rtty_rx18 have been given
        self._live: list = []        # (start sample, character) of the last characters on screen, line breaks included
        self._fsk_pos: list = []     # start sample of every character of _fsk_output_string
        self._ch_pos = 0.0           # start sample of the character being added
        self._rx18_pos: list = []    # start samples of the rtty_rx18 text being emitted
        self._rx18_t0 = 0
        self._own_until = -1.0       # live characters that start before this belong to a frame already shown
        self._rx18_on: bool = bool(getattr(cfg, "RTTY_RX18", False))
        self._rx18_gate: float = float(getattr(cfg, "RTTY_RX18_GATE", 0.16))
        self._rx18_own: float = float(getattr(cfg, "RTTY_RX18_OWN", 0.30))
        self._rx18_idle_s: float = float(getattr(cfg, "RTTY_RX18_IDLE_S", 2.0))
        # 18b: a character is not shown when the power between the two tones is over this share of the on-power
        # (the ID tones before a transmission were shown as characters); 0 = the check is off
        self._rx18_mid: float = float(getattr(cfg, "RTTY_RX18_MID", 0.25))
        # 18b: nor when the band power fills less than this share of the 1 s window (a click in silence); 0 = off
        self._rx18_dense: float = float(getattr(cfg, "RTTY_RX18_DENSE", 0.10))

        self._sq_floor = None
        self._sq_steps = 0
        self._reset()

    # --------------------------------------------------------------- reset
    def _reset(self):
        self._log("STATE", f"_reset() locked={getattr(self, '_locked', '?')}")
        if self.fec_mode == "VITERBI":
            self._vp = None
        self._buffer = np.array([], dtype=np.float32)
        self._rx18 = None            # built on the first block, so a new centre frequency or a reset starts it afresh
        self._rx18_text = ""
        self._rx18_idle = 0
        self._locked = False
        self._scratchpad: List[tuple] = []
        self._ul_gap = 0
        self._rx_fsk_chars: List[int] = []
        self._fsk_output_string = ""
        self._fsk_emitted_len = 0
        self._fsk_loud_len = 0
        self._current_mode = 'LTRS'
        self._invalid_run = 0
        self._no_char_steps = 0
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
            proto = "RTTY/" + ("none" if self.fec_name == "NONE" else "conv K=7, R=1/2 punctured")   # the Protocol menu's FEC text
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
        if self.fec_mode == "VITERBI" and self._vp_hold_event(event, data):
            return
        if self._own_on and event == "text":             # the screen's live characters, with where each one started
            pos = self._rx18_pos if self._rx18_on else self._fsk_pos[self._fsk_emitted_len:]
            self._live += list(zip((list(pos) + [self._ch_pos] * len(data))[:len(data)], data))
        elif self._own_on and event == "start":          # the screen shows a line break there
            self._live.append((self._live[-1][0] if self._live else 0.0, "\n"))
        elif self._own_on and event == "done":
            data = ""                                    # the live text stands as shown: only a frame replaces text
        del self._live[:-4000]                           # a frame takes characters away counted from the screen's end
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
        self._rx18 = None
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
        """Generate RTTY audio signal from text. NONE: _vp_modulate with no frame = plain RTTY."""
        return self._vp_modulate(text)

    def _tx_payload(self, text: str) -> List[int]:
        """proto.text_to_baudot, with FIGS again before a figure that follows a space in figures
        (unshift-on-space receivers fall back to letters on a space). The same for both FEC choices."""
        payload = self.proto.text_to_baudot(text)
        if not self.tx_figs_after_space:
            return payload
        # drop the fill (shift codes after the final LF that text_to_baudot always adds); filled again below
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
        while len(out) % self._fill != 0:
            out.append(LTRS_SHIFT if mode == 'LTRS' else FIGS_SHIFT)
        return out

    # ===================================================================
    #  RX — rtty_rx18.py (RTTY_RX18): plain RTTY (FEC NONE) and the live text under VITERBI
    # ===================================================================

    def _rx18_process(self, block: np.ndarray) -> str:
        """One audio block through Rx18Stream. A message opens with the first shown character ("start") and
        closes when the gate shuts or nothing was shown for _rx18_idle_s ("done" with the whole text)."""
        if self._rx18 is None:
            self._rx18 = Rx18Stream(self.sample_rate, self._center_freq, INV_LTRS, INV_FIGS,
                                    shift=abs(self.mark_freq - self.space_freq), baud=self.baud, gate=self._rx18_gate,
                                    own=self._rx18_own, mid=self._rx18_mid or None,
                                    dense=self._rx18_dense or None)
            self._rx18_t0 = self._n_in - int(np.size(block))
        rx = self._rx18
        seen = len(rx.chars)
        new = rx.feed(block)
        pos = [self._rx18_t0 + p - self._OWN_LAG_RX18 for p in rx.shown]     # each character's start, input samples
        del rx.shown[:]
        keep = [i for i, ch in enumerate(new) if ch != "\r" and (ch != "\n" or self.show_line_breaks)
                and not (self._own_on and pos[i] < self._own_until)]         # not the text of a frame already shown
        new, self._rx18_pos = "".join(new[i] for i in keep), [pos[i] for i in keep]
        for code, q, edge, shown in rx.chars[seen:]:
            self._log("RX18", f"code=0x{code:02X} eye={q:.2f} at={edge:.0f} offset={rx.offset:+.1f} Hz "
                              f"{'shown' if shown else 'NOT shown (gate ' + format(self._rx18_gate, '.2f') + ', own ' + format(self._rx18_own, '.2f') + ')'}")
        del rx.chars[:]
        if new:
            if not self._locked:
                self._locked = True
                self._rx18_text = ""
                self._emit_progress("start", f"FEC={self.fec_mode}")
            self._rx18_idle = 0
            self._rx18_text += new
            self._emit_sync(True, min(1.0, rx.quality))     # the gate measure is a power ratio, not 0..1
            self._emit_progress("text", new)
            return ""
        if not self._locked:
            return ""
        self._rx18_idle += len(block)
        if rx.open and self._rx18_idle < self._rx18_idle_s * self.sample_rate:
            return ""
        self._log("EOS", f"rx18: {'gate shut' if not rx.open else 'idle'}, gate measure {rx.quality:.2f}, "
                         f"{len(self._rx18_text)} chars")
        text, self._rx18_text, self._locked = self._rx18_text, "", False
        self._emit_progress("done", text)
        self._emit_sync(False, 0.0)
        return text

    # ===================================================================
    #  RX — process_buffer
    # ===================================================================

    def process_buffer(self, block: np.ndarray) -> str:
        """Process incoming audio block. Returns decoded text or ''."""
        if self.fec_mode == "VITERBI" and not self._vp_busy:
            return self._vp_process(block)
        self._n_in += int(np.size(block))
        if self._rx18_on:
            return self._rx18_process(block)
        chunk = block.flatten().astype(np.float32)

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

            result = self._try_extract_char()

            if result is None:
                self._buffer = self._buffer[step:]
                self._no_char_steps += 1
                self._steps_since_char += 1
                if self._locked:
                    if self._no_char_steps >= self.no_char_timeout_steps:
                        self._log("EOS", f"no_char timeout: steps={self._no_char_steps}")
                        result_text = self._flush_decode()
                else:
                    scratchpad_age_max = int(spb * 3 / step)
                    if self._scratchpad and self._no_char_steps >= scratchpad_age_max:
                        self._scratchpad = []
                        self._ul_gap = 0
                continue

            char_bits, fsk_conf, stop_valid, ref_amp, end_offset, sq_level = result
            self._no_char_steps = 0
            self._buffer = self._buffer[end_offset:]
            self._ch_pos = self._n_in - len(self._buffer) - 7.5 * spb - self._OWN_LAG_FSK   # this character's start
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
                    self._scratchpad.append((char_bits, avg_fsk_conf, contig))
                    if len(self._scratchpad) > self.lock_valid_needed:
                        self._scratchpad.pop(0)
                    has_data = any(c not in (LTRS_SHIFT, FIGS_SHIFT, 0x00)
                                  for c, _, _ in self._scratchpad)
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

                        last = self._ch_pos
                        for i, (c, _fc, _cg) in enumerate(self._scratchpad):
                            self._ch_pos = last - (len(self._scratchpad) - 1 - i) * 7.5 * spb
                            self._rx_fsk_chars.append(c)
                            self._char_count_since_lock += 1
                            ch, self._current_mode = self.proto.decode_char(c, self._current_mode)
                            self._add_shown(ch)
                        self._scratchpad = []
                else:
                    self._rx_fsk_chars.append(char_bits)
                    self._char_count_since_lock += 1
                    if self._char_count_since_lock % 10 == 0:
                        self._log("RX", f"chars={self._char_count_since_lock} "
                                  f"fsk_conf={avg_fsk_conf:.3f} "
                                  f"fsk_string_len={len(self._fsk_output_string)}")
                    ch, self._current_mode = self.proto.decode_char(char_bits, self._current_mode)
                    self._add_shown(ch, sq_ok)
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
                        self._invalid_run += 1
                    else:
                        self._invalid_run += 1
                    if self._invalid_run >= self.unlock_invalid_needed:
                        self._log("EOS", f"invalid run: count={self._invalid_run}")
                        result_text = self._flush_decode()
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
                        self._scratchpad.append((char_bits, avg_fsk_conf, contig))
                        if len(self._scratchpad) > self.lock_valid_needed:
                            self._scratchpad.pop(0)
                    else:
                        self._ul_gap += 1
                        if self._ul_gap >= 2:
                            self._scratchpad = []
                            self._ul_gap = 0

        return result_text or ""

    def _add_shown(self, ch: str, loud: bool = True) -> None:
        """Add a decoded character to the shown text. With show_line_breaks LF is a line break and
        CR is dropped, as on a plain RTTY terminal, none at the start of the text.
        loud: the character's start bit passed the squelch."""
        if self._own_on and self._ch_pos < self._own_until:
            return                                       # the text of a frame already shown
        n0 = len(self._fsk_output_string)
        del self._fsk_pos[n0:]
        self._add_shown0(ch, loud)
        self._fsk_pos += [self._ch_pos] * (len(self._fsk_output_string) - n0)

    def _add_shown0(self, ch: str, loud: bool = True) -> None:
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
        if all(e[2] for e in sp[1:]):
            return True
        return all(e[1] >= self.lock_min_conf for e in sp)

    def _chain_desc(self) -> str:
        return "".join("c" if e[2] else "-" for e in self._scratchpad)

    # --------------------------------------------------------------- char extraction
    def _try_extract_char(self):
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

        if start_s_c <= start_m_c * 4.0:
            return (0, [0.0]*5, False, ref_amp, transition_offset + step, sq_lvls[0])

        char_bits = 0
        fsk_conf = []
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
                print(f"[RTTY:CHARDIAG] trans={transition_offset} fsk_only={_dbg_fsk_only:05b} "
                      f"hil={h_bits:05b} final={char_bits:05b} "
                      f"conf=[{_fc}] stop_valid={stop_valid} sq={sq_level:.3g}")
            except Exception:
                pass
        # Framing-error re-sync (v58): a char whose stop bit is invalid AND whose bits are
        # low-confidence is almost always a mis-located start-bit transition (a spurious edge),
        # not a real marginal char. Emitting it inserts a spurious symbol. Returning None makes the
        # caller advance one step and re-acquire the true start bit instead. High-confidence
        # stop-invalid chars are still returned, so the caller's stop-bit bypass can accept a
        # genuine char with a marginal stop bit. Standard RTTY framing behaviour; RX-only, the
        # transmitted signal is unchanged (full interop with normal RTTY).
        if (not stop_valid) and fsk_conf and \
                (sum(fsk_conf) / len(fsk_conf)) < self.stop_bit_bypass_fsk_thr:
            return None
        return (char_bits, fsk_conf, stop_valid, ref_amp, end_offset, sq_level)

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
    # Read-only: shows "FEC" in the sync label while a VITERBI frame is being received (set in _vp_step,
    # cleared in _vp_close). It never changes a character, the text or the decode.
    def _fec_ind_reset(self) -> None:
        self._fec_ind_on = False

    # --------------------------------------------------------------- flush decode
    def _flush_decode(self) -> str:
        """Close squelch, return the start-stop text, reset state. (The post-decode lockout of v138 followed
        only a block decode of the FECs removed 28.11.2026 and went out with them.)"""
        fsk_string = self._fsk_output_string
        self._log("FLUSH", f"chars={len(self._rx_fsk_chars)} fsk_string={len(fsk_string)} chars, fec={self.fec_mode}")

        # show_line_breaks: drop the characters read after the carrier fell below
        # the squelch (bench 19.10.2026: a FIGS '.' read as the carrier stopped)
        decoded_text = fsk_string[:self._fsk_loud_len] if self.show_line_breaks else fsk_string
        if len(decoded_text) < len(fsk_string):
            self._log("FEC", f"dropped {len(fsk_string) - len(decoded_text)} chars read below "
                             f"the squelch at the end: {fsk_string[len(decoded_text):]!r}")

        if decoded_text:
            self._log("DECODE", f"final text: {len(decoded_text)} chars")
        else:
            self._log("DECODE", "no decoded text")

        if self._own_on and fsk_string[self._fsk_emitted_len:]:
            self._emit_progress("text", fsk_string[self._fsk_emitted_len:])   # a 'done' may come without its text
        self._emit_progress("done", decoded_text)
        self._emit_sync(False, 0.0)

        # Reset state
        self._locked = False
        self._scratchpad = []
        self._ul_gap = 0
        self._rx_fsk_chars = []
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

        self._wiener_apply_pending()
        self._auto_wiener_buf = []
        self._auto_wiener_samples = 0
        self._noise_e_mark = []
        self._noise_e_space = []
        self._noise_floor = None
        self._noise_profiling = True

        return decoded_text

    # ===================================================================
    #  VITERBI: the frame FEC, its bits ride in the sign of both tones (the stop bit edition, STOPP, was removed 28.11.2026)
    # ===================================================================
    # On the air the text goes as ordinary RTTY characters (start bit, 5 bits, stop bit 1.5 bits), mark and space
    # tone, and not one character more than the text. A "step" is the edge from one character to the next: its
    # bit turns both tones (sign + / -) at that start edge, with a raised-cosine dip (_pp_gain).
    #   steps 0 .. _VP_HDR-1: a fixed pseudo-random pattern _vp_const()['pn'] (finds the first character)
    #   the next _VP_LEN:     the frame length three times (8 bits + 4 check bits)
    #   the rest:             payload, one bit each
    # Payload = 16 CRC bits (the low 16 bits of CRC-32) + 6 tail bits + the parity bits of a recursive systematic K=7 code (1, 171/133) whose
    # systematic bits are the message characters themselves (the tones); spread over the whole frame.
    # Receiver: one complex sum per tone and slot against a clock that never stops; _pp_steps gives one soft sign
    # value per start edge. Soft tone values + soft sign values go to one Viterbi decode. The CRC decides: a frame
    # whose CRC fails is never shown.
    # The live text (rtty_rx18.py, or the start-stop path) runs beside it; a frame that decodes replaces only its
    # own live text. A signal with no pattern (plain RTTY) is never held.
    # The frame search shows its own 'start' and lights sync only when the pattern AND the length field agree.
    # shortcut: a frame is found only from its start (no mid-frame entry), add one if air needs it.
    _vp = None
    _vp_busy = False
    _VP_SUB = 49                 # samples per sub-bin, about 1/20 bit
    _VP_KEEP = 48000             # sub-bins of history kept (about 53 s; the longest frame is 42 s)
    _VP_MAXN = 255
    # 83 = 1 + _VP_HDR + _VP_LEN + _VP_X: the smallest frame with room for the CRC and tail bits (attempt 7c; 60 made
    # the transmitter raise for frames of 60-82 characters, and the receiver accept such a length)
    _VP_MINN = 83                # a shorter text goes out as plain RTTY with no FEC; a short last frame is filled with LTRS
    _VP_X = 22                   # 16 CRC bits + 6 tail bits
    _VP_LEN = 36                 # symbols that carry the length field (after the pattern), one bit each
    _VP_DET = 24                 # characters in the framing detector
    _VP_THR = 0.33               # framing detector (start bits on space, stop bits on mark)
    _VP_PRE = 4                  # the first character is searched from this many characters before the detector's
    _VP_SRCH = 28                # place to this many after it (the detector fires before the whole window is in)
    _VP_HDR = 24                 # steps in the pattern check (each sends one bit: every second bit of _vp_const()['pn'])
    _VP_PN_THR = 0.6             # normalised agreement with the pattern
    _VP_EARLY = 16             # steps in the early pattern check
    _VP_EARLY_THR = 0.8
    _VP_PASSES = 3             # decode passes
    _VP_PAR = [bin(i).count("1") & 1 for i in range(128)]
    _PP_RAMP_MS = 10.0    # the raised-cosine turn of both tones at a start edge (B10 of attempt 8)
    _PP_K = 1.0           # weight of a sign value against a tone value (attempt 9)
    _OWN_LAG_FSK = -1820      # samples the start-stop path's character starts come late (measured, attempt 13)
    _OWN_LAG_RX18 = 1465     # the same for rtty_rx18 (its tone filters' delay)

    def _vp_const(self) -> dict:
        c = self.__dict__.get("_vpc")
        if c is None:
            bps = self.sample_rate / self.baud / self._VP_SUB            # sub-bins per bit
            par = np.array(self._VP_PAR)
            reg = np.arange(64)[:, None] | (np.arange(2)[None, :] << 6)  # (next state, older bit) -> 7-bit register
            r, pn = 0x1FF, []
            for _ in range(self._VP_MAXN):                               # 9-bit shift register sequence
                pn.append(r & 1)
                r = (r >> 1) | (((r ^ (r >> 4)) & 1) << 8)
            w = int(round(bps))
            chars = np.round(np.arange(self._VP_DET) * 7.5 * bps).astype(int)
            c = self._vpc = dict(
                bps=bps, W=w, W15=int(round(1.5 * bps)), stop=int(round(6 * bps)),
                prev=reg >> 1, u=par[reg & 0o133], us=2.0 * par[reg & 0o133] - 1.0, ps=2.0 * par[reg & 0o171] - 1.0,
                pn=np.array(pn), soff=np.round(np.arange(7) * bps).astype(int), dchars=chars,
                dspan=int(chars[-1]) + int(round(7.5 * bps)) + w,
                dfs=2 * np.pi * np.arange(-26.0, 26.01, 0.5) * self._VP_SUB / self.sample_rate,
                lay={})
        return c

    def _vp_layout(self, n: int) -> dict:
        """Where the CRC / tail bits and the parity bits of an n-character frame sit in its payload slots.
        Payload slot j: j < 5n is data slot j % 5 of character j // 5, the rest are the start slots from 36 on."""
        c = self._vp_const()
        lay = c["lay"].get(n)
        if lay is None:
            x = self._VP_X
            nbits = 5 * n + x                                            # trellis steps = parity bits made
            m = n - 1 - self._VP_HDR - self._VP_LEN                      # payload steps, one bit each
            nk = min(m - x, nbits)                                     # parity bits sent
            k = max(1, int(round(0.618 * m)))
            while math.gcd(k, m) != 1:
                k += 1
            perm = (np.arange(m) * k) % m
            lay = c["lay"][n] = dict(L=nbits, M=m, sx=perm[:x], keep=(np.arange(nk) * nbits) // nk,
                                     sp=perm[x:x + nk])
        return lay

    def _vp_encode(self, bits) -> tuple:
        """-> (6 tail bits, parity bits) of the terminated recursive systematic code."""
        par, s, tail, out = self._VP_PAR, 0, [], []
        for k in range(len(bits) + 6):
            fb = par[(s << 1) & 0o133]
            u = int(bits[k]) if k < len(bits) else fb                    # tail: brings the register to zero
            v = (s << 1) | (u ^ fb)
            out.append(par[v & 0o171])
            if k >= len(bits):
                tail.append(u)
            s = v & 63
        return tail, out

    @staticmethod
    def _vp_crc(info) -> List[int]:
        import zlib
        crc = zlib.crc32(np.packbits(np.array(info, dtype=np.uint8)).tobytes()) & 0xFFFF
        return [(crc >> (15 - k)) & 1 for k in range(16)]

    def _vp_frame(self, chunk: List[int]) -> tuple:
        """-> (the frame's characters, its step bits [n - 1, 2]: column 0 is sent, one bit per start edge)."""
        chunk = list(chunk) + [LTRS_SHIFT] * (self._VP_MINN - len(chunk))
        n = len(chunk)
        lay, c = self._vp_layout(n), self._vp_const()
        chk = (n >> 4) ^ (n & 15) ^ 5
        lenbits = [(n >> (7 - k)) & 1 for k in range(8)] + [(chk >> (3 - k)) & 1 for k in range(4)]
        info = [(code >> b) & 1 for code in chunk for b in range(5)]
        crc = self._vp_crc(info)
        tail, parity = self._vp_encode(info + crc)
        flat = np.ones(lay["M"], dtype=int)
        flat[lay["sx"]] = crc + tail
        flat[lay["sp"]] = np.array(parity)[lay["keep"]]
        # column 1 is never sent; it stays because the pattern on the air is every second bit of pn (column 0)
        return chunk, np.vstack((c["pn"][:2 * self._VP_HDR].reshape(-1, 2),
                                 np.stack((lenbits * 3, [1] * self._VP_LEN), axis=1),
                                 np.stack((flat, np.ones_like(flat)), axis=1)))

    def _vp_modulate(self, text: str) -> np.ndarray:
        payload = self._tx_payload(text.replace("\r\n", "\n").replace("\n", "\r\n"))
        codes, turns, mode, i = [], [], 'LTRS', 0
        # a text too long for one frame goes out in frames of equal size (one place kept for the FIGS restated at a
        # frame start): full frames + the rest left a last frame too short to carry its CRC (attempt 7c)
        n = len(payload)
        take = n if n <= self._VP_MAXN else -(-n // -(-n // (self._VP_MAXN - 1)))
        while i < len(payload):
            head = [FIGS_SHIFT] if mode == 'FIGS' else []            # every frame starts in letters: restate FIGS
            chunk = head + payload[i:i + take]
            i += take
            for code in chunk:
                mode = {LTRS_SHIFT: 'LTRS', FIGS_SHIFT: 'FIGS'}.get(code, mode)
            # a text of 60-82 codes goes out as one frame, filled to _VP_MINN by _vp_frame
            if len(payload) < 60 or self.fec_mode == "NONE":                 # plain RTTY, no FEC
                turn_ = np.zeros(len(chunk), dtype=int)
            else:
                chunk, sym = self._vp_frame(chunk)
                # the symbol's bit 0 turns both tones at the next start edge
                turn_ = np.concatenate(([0], sym[:, 0]))
            codes += chunk
            turns.append(turn_)
        if not codes:
            return np.zeros(0, dtype=np.float32)
        fs = self.sample_rate
        bits = np.array([[0] + [(code >> b) & 1 for b in range(5)] + [1] for code in codes])
        # Plain continuous-phase FSK, every character on the 7.5-bit grid; the frame FEC only turns the sign below
        dur = np.tile([1.0] * 6 + [1.5], len(codes))
        edges = np.round(np.concatenate(([0.0], np.cumsum(dur))) * fs / self.baud).astype(int)
        reps = np.diff(edges)
        pre, post = int(round(self.tx_preamble_s * fs)), int(round(self.tx_postamble_s * fs))
        f = np.concatenate((np.full(pre, self._tx_mark_freq),
                            np.repeat(np.where(bits.ravel() == 1, self._tx_mark_freq, self._tx_space_freq), reps),
                            np.full(post, self._tx_mark_freq)))
        audio = np.sin(2 * np.pi * np.cumsum(f) / fs)
        if np.any(np.concatenate(turns)):
            audio *= self._pp_gain(np.cumsum(np.concatenate(turns)) % 2, edges[::7], pre, post)
        audio[-100:] *= np.linspace(1, 0, 100)
        self._log("TX", f"vp text={len(text)} chars, {len(payload)} codes, {len(codes)} on the air, "
                        f"{len(audio) / fs:.1f}s")
        return (audio * self.tx_volume).astype(np.float32)

    def _pp_gain(self, c, starts, pre: int, post: int) -> np.ndarray:
        """The sign (+1 / -1) per sample for the sign state c[k] of every character; starts = the
        characters' start samples after the preamble (one more than characters). The turn at a start edge is a
        raised cosine: over _PP_RAMP_MS centred on the edge the level dips to zero."""
        g = 1.0 - 2.0 * np.concatenate((np.zeros(pre), np.repeat(c, np.diff(starts)), np.full(post, c[-1])))
        h = int(round(self._PP_RAMP_MS * 1e-3 * self.sample_rate / 2))
        if h:
            ramp = np.cos(np.pi * (np.arange(2 * h) + 0.5) / (2 * h))
            for e in np.flatnonzero(np.diff(g)) + 1:
                g[e - h:e + h] = g[e - h - 1] * ramp
        return g

    def _pp_steps(self, zr, sgn, df, amp) -> np.ndarray:
        """One soft value per start edge, > 0 = both tones were turned there. Value j = the edge between
        character j and j + 1. zr [n, 8] = the slot sums turned back to their character's
        start edge and to its frequency offset df [n] (rad per sub-bin). Read over the shortest reach (T5 of
        attempt 9): the first mark slot after the edge against the stop bit before it (zr[:, 7], which still has
        the sign of the character before), and the start bit against the last space slot of the character before.
        The space tone's phase moves only while the mark tone is on: by k per bit, 7.5 - S bits from one start edge
        to the next (S = the space bits of the character before, start bit included, as decided)."""
        c = self._vp_const()
        kb = 2 * np.pi * (self.mark_freq - self.space_freq) / self.baud          # rad per bit
        spc = sgn[:, :6] < 0
        n = len(zr)
        to_s = np.exp(1j * kb * (7.5 - spc.sum(axis=1)[:-1])) * np.exp(1j * df[1:] * 7.5 * c["bps"])
        first_m = 1 + np.argmax(sgn[1:, 1:7] > 0, axis=1)                        # slot 6 (stop bit) is always mark
        last_s = 5 - np.argmax(spc[:-1, ::-1], axis=1)                           # slot 0 (start bit) is always space
        v = (zr[np.arange(1, n), first_m] * np.conj(zr[1:, 7])
             + zr[1:, 0] * np.conj(zr[np.arange(n - 1), last_s] * to_s))
        return -v.real / np.maximum(amp[1:], 1e-12) * self._PP_K

    def _vp_hold_event(self, event: str, data: str) -> bool:
        """True = a 'start' / 'done' of the start-stop path is held because a verified frame is open."""
        st = self._vp
        if not self._vp_busy or st is None:
            return False
        if event == "start":
            st["fsk_open"] = True
        elif event == "done":
            st["fsk_open"] = False
        op = st["open"]
        if op is None or not op["ok"] or event not in ("start", "done"):
            return False
        if event == "start" and op["own"] and not op["start"]:
            op["own"] = False                            # the frame search has shown no 'start' yet: this one opens the message
            return False
        st["held"].append((event, data))
        return True

    def _vp_env(self, st: dict, i, w: int):
        """Mark and space envelopes of the windows of w sub-bins that start at the absolute sub-bins i."""
        j = np.clip(np.asarray(i) - st["base"], 0, st["fill"] - 1 - w)
        return np.abs(st["cm"][j + w] - st["cm"][j]), np.abs(st["cs"][j + w] - st["cs"][j])

    def _vp_process(self, block: np.ndarray) -> str:
        block = np.asarray(block).ravel()
        if len(block) > self.sample_rate:                                # keep one call well inside the history
            return "".join(self._vp_process(block[i:i + self.sample_rate])
                           for i in range(0, len(block), self.sample_rate))
        st = self._vp
        if st is None:
            st = self._vp = dict(carry=np.zeros(0), n=0, cm=np.zeros(1 << 16, complex), cs=np.zeros(1 << 16, complex),
                                 base=0, fill=1, scan=0, open=None, fsk_open=False, held=[], t0=self._n_in)
        sub = self._VP_SUB
        x = np.concatenate((st["carry"], block.astype(np.float64)))
        nb = len(x) // sub
        st["carry"] = x[nb * sub:]
        if nb:
            if st["fill"] + nb > len(st["cm"]):
                drop = st["fill"] - self._VP_KEEP
                for key in ("cm", "cs"):
                    st[key][:st["fill"] - drop] = st[key][drop:st["fill"]]
                st["base"] += drop
                st["fill"] -= drop
            ph = -2j * np.pi / self.sample_rate * (st["n"] + np.arange(nb * sub))
            f0 = st["fill"]
            for key, f in (("cm", self.mark_freq), ("cs", self.space_freq)):
                acc = (x[:nb * sub] * np.exp(ph * f)).reshape(nb, sub).sum(axis=1)
                st[key][f0:f0 + nb] = st[key][f0 - 1] + np.cumsum(acc)
            st["fill"] += nb
            st["n"] += nb * sub
        self._vp_busy = True
        if st["open"] is not None and st["open"]["N"] is not None:
            self._fec_ind_on = True                      # FEC tag on the sync label while a verified frame is open
        try:
            txt = self._vp_plain(block)
        finally:
            self._vp_busy = False
        if self._vp is not st:                                           # reset from outside while it ran
            return txt
        was_held = st["open"] is not None and st["open"]["ok"]
        out = self._vp_step(st)
        if out is not None:
            return out
        return "" if was_held or (st["open"] is not None and st["open"]["ok"]) else txt

    def _vp_step(self, st: dict):
        """Framing detector, pattern and length check, frame decode. -> the text a closed frame gives, or None."""
        c = self._vp_const()
        w, bps = c["W"], c["bps"]
        r = w // 2
        total = st["base"] + st["fill"] - 1                              # sub-bins received (absolute count)
        op = st["open"]
        if op is None:
            hi = min(total - c["dspan"], st["scan"] + 4096)
            if hi - r < st["scan"]:
                return None
            a = np.arange(max(st["base"], st["scan"] - r), hi + 1)
            g = a[:, None] + c["dchars"][None, :]
            m0, s0 = self._vp_env(st, g, w)
            m1, s1 = self._vp_env(st, g + c["stop"], c["W15"])
            rho = (s0 - m0 + m1 - s1).sum(axis=1) / np.maximum((s0 + m0 + m1 + s1).sum(axis=1), 1e-12)
            k0 = max(0, st["scan"] - a[0])
            st["scan"] = hi - r + 1
            for k in k0 + np.flatnonzero(rho[k0:len(a) - r] >= self._VP_THR):
                if rho[k] >= rho[max(0, k - r):k + r + 1].max():
                    op = st["open"] = dict(a0=int(a[k]), det=int(a[k]), rho=float(rho[k]), N=None, ok=False)
                    st["scan"] = int(a[k]) + 1
                    break
            if op is None:
                return None
        if op["N"] is None:
            pre, srch, hdr, ln = self._VP_PRE, self._VP_SRCH, self._VP_HDR, self._VP_LEN
            char, early = 7.5 * bps, self._VP_EARLY
            pnpm = 2.0 * c["pn"] - 1.0

            def pattern(d, cand, cnt):
                """Best (first character, agreement) for the pattern's first cnt steps."""
                win = self._vp_bits(d)[cand[:, None] + np.arange(cnt)[None, :]].reshape(len(cand), 2 * cnt)
                corr = (win @ pnpm[:2 * cnt]) / np.maximum(np.abs(win).sum(axis=1), 1e-12)
                k = int(np.argmax(corr))
                return (int(cand[k]), float(corr[k])) if corr[k] > -1.0 else (int(cand[0]), -1.0)
            if not op["ok"]:
                # early check, tried again every 4 characters: the sooner the frame is known, the fewer stray
                # start-stop messages get out before the events are held
                k = op.setdefault("k", 4)
                last = k > srch                  # no early hit (fading at the frame start): the long check decides
                k, cnt, thr = (srch, hdr, self._VP_PN_THR) if last else (k, early, self._VP_EARLY_THR)
                if total < op["a0"] + int(round((k + cnt + 1) * char)) + 2 * w:
                    return None
                pos, _main, d = self._vp_soft(st, op["a0"], -pre, pre + k + cnt + 1)
                g0, corr = pattern(d, np.arange(pre + k + 1), cnt)
                if corr < thr:
                    op["k"] = k + 4
                    if last:
                        st["open"] = None
                        st["scan"] = op["a0"] + int(round(srch * char))
                    return None
                op.update(a0=int(pos[g0]), ok=True, own=not st["fsk_open"], start=False,
                          end=int(pos[g0]) + int(round((hdr + ln) * char)))
                # A pattern hit alone only holds the start-stop events: plain RTTY gives such hits too (false in
                # 141 of 990 bench runs), so nothing is shown until the length field agrees as well.
            if total < op["a0"] + int(round((hdr + ln + pre + 1) * char)) + 2 * w:
                return None
            pos, _main, d = self._vp_soft(st, op["a0"], -pre, 2 * pre + hdr + ln + 1)
            g0, corr = pattern(d, np.arange(pre - 2, pre + 3), hdr)
            yl = self._vp_bits(d[g0 + hdr:g0 + hdr + ln])[:, 0].reshape(3, 12)
            b = yl.sum(axis=0) > 0
            agree = int(((yl > 0) == b[None, :]).sum())
            n = sum(int(v) << (7 - k) for k, v in enumerate(b[:8]))
            chk = sum(int(v) << (3 - k) for k, v in enumerate(b[8:]))
            ok = corr >= self._VP_PN_THR and n >= self._VP_MINN and chk == (n >> 4) ^ (n & 15) ^ 5 and agree >= 31
            self._log("VP", f"framing at {op['a0'] * self._VP_SUB / self.sample_rate:.2f}s rho={op['rho']:.2f}: "
                            f"pattern {corr:.2f} at char {g0 - pre:+d}, length {n} agree {agree}/36 "
                            f"{'frame' if ok else 'not a frame'}")
            if not ok:
                op["end"] = op["det"] + int(round(4 * char))     # a false early hit must not hide a frame behind it
                return self._vp_close(st, None)
            op.update(a0=int(pos[g0]), N=n, end=int(pos[g0]) + int(round((n + 1) * char)) + 2 * w)
            if op["own"]:                                # the start-stop path has opened no message of its own
                op["start"] = True
                self._emit_progress("start", f"FEC={self.fec_mode}")
            self._fec_ind_on = True                      # pattern and length field agree: the FEC tag goes on
            self._emit_sync(True, corr)
        if total < op["end"]:
            return None
        return self._vp_close(st, self._vp_decode(st, op))

    def _vp_bits(self, d):
        """Soft sign values [k] -> soft bits [k, 2]: d is the soft sign value itself, one bit per step (the second
        column is zero)."""
        d = np.asarray(d)
        return np.stack((d.real, np.zeros(d.shape)), axis=-1)

    def _vp_soft(self, st: dict, a0: int, lo: int, n: int, bits=None) -> tuple:
        """Characters lo .. lo+n-1 of the grid whose character 0 starts at sub-bin a0. bits [n, 5] (second decode
        pass): the data bits to take as sent, else the tone decisions.
        -> (start sub-bin per character, soft tone values [n, 5] (> 0: mark), soft sign values [n - 1] from
        _pp_steps: value k belongs to the edge between character k and k + 1)."""
        c = self._vp_const()
        w, bps, stop = c["W"], c["bps"], c["stop"]
        grid = np.arange(lo, lo + n) * 7.5 * bps
        if n >= 16:                               # attempt 18: the clock offset that fits these characters best
            def fit(r):
                p = a0 + np.round(grid * (1.0 + r)).astype(int)
                m0, s0 = self._vp_env(st, p, w)
                m1, s1 = self._vp_env(st, p + stop, c["W15"])
                return float((s0 - m0).sum() + (m1 - s1).sum())
            self._vp_rate = max((k * 0.0005 for k in range(-8, 9)), key=lambda r: (fit(r), -abs(r)))
            grid = grid * (1.0 + self._vp_rate)
        pos = a0 + np.round(grid).astype(int)
        d = 0
        for b in range(0, n, 24):                # timing follow on the start / stop bits (sound-card clock offset)
            p = pos[b:b + 24]

            def framing(e):
                m0, s0 = self._vp_env(st, p + d + e, w)
                m1, s1 = self._vp_env(st, p + d + e + stop, c["W15"])
                return float((s0 - m0).sum() + (m1 - s1).sum())
            d += max(range(-3, 4), key=lambda e: (framing(e), -abs(e)))
            pos[b:b + 24] += d
        sl = pos[:, None] + c["soff"][None, :]                           # slot starts: start bit, 5 data bits, stop bit
        wd = np.array([w] * 6 + [c["W15"]])
        j = np.clip(sl - st["base"], 0, st["fill"] - 1 - wd[None, :])
        zm, zs = st["cm"][j + wd] - st["cm"][j], st["cs"][j + wd] - st["cs"][j]
        m, s = np.abs(zm), np.abs(zs)
        # Each tone is judged against its own on and off level, read from the start bit (space on, mark off) and
        # the stop bit (mark on, space off) of the characters around: when one tone fades, the other still decides
        m_on, s_off = self._vp_env(st, pos + stop, w)
        ker = np.ones(min(25, n)) / min(25, n)
        m_on, m_off, s_on, s_off = (np.convolve(v, ker, mode="same")[:n, None] for v in (m_on, m[:, 0], s[:, 0], s_off))
        wm = np.maximum(m_on - m_off, 0.0) / np.maximum(m_on + m_off, 1e-12)
        ws = np.maximum(s_on - s_off, 0.0) / np.maximum(s_on + s_off, 1e-12)
        main = (m[:, 1:6] - (m_on + m_off) / 2) * wm - (s[:, 1:6] - (s_on + s_off) / 2) * ws
        # Phase. Start bit and data bits of a character are plain continuous-phase FSK, so against the centre
        # frequency the phase walks up through a mark bit and down through a space bit. Each slot's sum is turned to
        # the centre frequency and back by that walk since the character's start (start bit space, data bits as
        # decided): the six slots then show one phase, the character's own.
        if bits is None:
            bits = main > 0
            rel = 0.5 + 0.5 * np.minimum(np.abs(main) / max(float(np.median(np.abs(main))), 1e-12), 1.0)
        else:
            rel = np.ones((n, 5))
        # slot 7 = the stop bit BEFORE the character: the mark tone as it stands when the start edge comes
        sgn = np.concatenate((-np.ones((n, 1)), 2.0 * np.asarray(bits) - 1.0, np.ones((n, 2))), axis=1)
        # a wrong data bit turns every later slot of its character about a quarter turn: weigh by the trust so far
        wgt = np.concatenate((np.ones((n, 2)), np.cumprod(rel, axis=1), np.ones((n, 1))), axis=1)
        posf = a0 + grid                    # the grid without rounding or timing steps
        slp = np.concatenate((sl, sl[:, :1] - c["W15"]), axis=1)
        wdp = np.append(wd, c["W15"])
        j = np.clip(slp - st["base"], 0, st["fill"] - 1 - wdp[None, :])
        zm, zs = st["cm"][j + wdp] - st["cm"][j], st["cs"][j + wdp] - st["cs"][j]
        tc = slp + wdp / 2.0
        # Phase. The sums are taken against a clock that never stops, so a tone's phase in a slot does not depend
        # on where the window sits. In continuous-phase FSK the mark tone's phase moves only while the space tone
        # is on, and the other way round, by k radians per sub-bin (the phase between the tones). Inside one
        # character those times are whole bits, known from the data bits: every mark slot is turned back to the
        # mark phase just before the start edge, every space slot to the space phase of the start bit.
        k = 2 * np.pi * (self.mark_freq - self.space_freq) * self._VP_SUB / self.sample_rate
        mark = (sgn[:, :7] > 0).astype(float)
        nsp = np.concatenate((np.cumsum(1.0 - mark, axis=1) - (1.0 - mark), np.zeros((n, 1))), axis=1)
        nmk = np.concatenate((np.cumsum(mark, axis=1) - mark, np.zeros((n, 1))), axis=1)
        z = np.where(sgn > 0, zm * np.exp(1j * k * bps * nsp), zs * np.exp(-1j * k * bps * nmk)) * wgt

        def box(v, size):
            return np.convolve(v, np.ones(min(size, len(v))), mode="same")[:len(v)]
        # frequency offset inside the character: the one where its neighbourhood adds up best
        rot = np.exp(-1j * c["dfs"][:, None, None] * (tc - posf[:, None] - 3 * bps)[None])
        selm = sgn > 0
        selm = selm.copy()                       # the stop bit before the character has the sign of the character
        selm[:, 7] = False                       # before, so it stays out of this character's mark sum
        mk, sp = ((z[None] * rot * sel[None]).sum(axis=2) for sel in (selm, sgn < 0))
        best = np.array([box(v, 13) for v in np.abs(mk) ** 2 + np.abs(sp) ** 2]).argmax(axis=0)
        return pos, main, self._pp_steps(z * rot[best, np.arange(n)], sgn, c["dfs"][best],
                                         (m_on[:, 0] + s_on[:, 0]) / 2)

    def _vp_decode(self, st: dict, op: dict):
        """Soft values of the whole frame, Viterbi, CRC. -> text, or None when the frame does not decode."""
        c = self._vp_const()
        n, lead = op["N"], 8
        lay = self._vp_layout(n)
        hs = self._VP_HDR + self._VP_LEN
        bits = None
        for _pass in range(self._VP_PASSES):     # later passes: the phase is read with the decoded bits as the tones
            _pos, main_all, d = self._vp_soft(st, op["a0"], -lead, lead + n + 2, bits)
            main, d = main_all[lead:lead + n], d[lead:lead + n - 1]
            flat = self._vp_bits(d[hs:])[:, 0]
            ls = np.concatenate((main.ravel(), flat[lay["sx"]]))
            lp = np.zeros(lay["L"])
            lp[lay["keep"]] = flat[lay["sp"]]
            pm = np.full(64, -1e18)
            pm[0] = 0.0
            dec = np.empty((lay["L"], 64), dtype=np.int8)
            for k in range(lay["L"]):
                cand = pm[c["prev"]] + ls[k] * c["us"] + lp[k] * c["ps"]
                dec[k] = cand[:, 1] > cand[:, 0]
                pm = cand.max(axis=1)
            u, state = np.empty(lay["L"], dtype=int), 0
            for k in range(lay["L"] - 1, -1, -1):
                h = dec[k, state]
                u[k] = c["u"][state, h]
                state = c["prev"][state, h]
            info = [int(v) for v in u[:5 * n]]
            crc_ok = self._vp_crc(info) == [int(v) for v in u[5 * n:5 * n + 16]]
            if crc_ok:
                break
            bits = main_all > 0
            bits[lead:lead + n] = u[:5 * n].reshape(n, 5) > 0
        _tail, parity = self._vp_encode(u[:5 * n + 16])
        q = float(((2 * u - 1) * ls).sum() + ((2 * np.array(parity) - 1) * lp).sum()) \
            / max(float(np.abs(ls).sum() + np.abs(lp).sum()), 1e-12)
        share = float(np.abs(lp).sum() / max(np.abs(ls).sum() + np.abs(lp).sum(), 1e-12))
        ok = crc_ok                              # a frame whose CRC fails is never shown in place of the live text
        self._log("VP", f"frame n={n} crc={'ok' if crc_ok else 'FAIL'} q={q:.2f} "
                        f"phase share {share:.2f} "
                        f"{'accepted' if ok else 'rejected'}")
        if not ok:
            return None
        codes = [sum(info[5 * j + b] << b for b in range(5)) for j in range(n)]
        # no strip: a space or line break at a frame's edge belongs to the text when it goes out in several frames
        return self.proto.baudot_to_string(codes).replace("\r", "")

    def _vp_close(self, st: dict, text):
        """End of a frame. text None: give the held start-stop events back unchanged. Else one 'done' with text."""
        op, held = st["open"], st["held"]
        st["open"], st["held"] = None, []
        self._fec_ind_on = False                         # the FEC tag ends with the frame
        st["scan"] = op["end"] - 2 * self._vp_const()["W"]
        if text is None:
            if op["own"] and op["start"]:                # our 'start' stands for the first held one
                held = held[1:] if held else [("done", "")]
            for event, data in held:
                # a held 'done' comes late, its text must not replace live text shown after it
                self._emit_progress(event, "" if event == "done" else data)
            return " ".join(d for e, d in held if e == "done" and d)
        # The frame replaces only its own live text: the characters on screen that started inside its span.
        # Those shown after its end (tail) are put back behind the frame text; live characters of the span
        # that come later are not shown (_own_until). The start-stop path runs on: no reset.
        sub, char = self._VP_SUB, 7.5 * self._vp_const()["bps"] * self._VP_SUB
        lo = st["t0"] + op["a0"] * sub - char / 2
        hi = lo + op["N"] * char * (1.0 + self.__dict__.get("_vp_rate", 0.0))
        live = self._live
        k = next((i for i, (p, _c) in enumerate(live) if p >= lo), len(live))
        tail = [(p, ch) for p, ch in live[k:] if p >= hi]
        self._log("VP", f"own: frame {lo + char / 2:.0f}..{hi + char / 2:.0f}, replaces {len(live) - k - len(tail)} live "
                        f"characters (first at {live[k][0] if k < len(live) else -1:.0f}, the one before at "
                        f"{live[k - 1][0] if k else -1:.0f}), tail {len(tail)}, {len(text)} shown")
        data = (len(live) - k, text, "".join(ch for _p, ch in tail))
        self._live = live[:k] + [(lo, ch) for ch in text] + tail
        self._own_until = hi
        e = self._fsk_emitted_len                    # not yet emitted live characters of the span: dropped
        keep = [i for i in range(e, len(self._fsk_pos)) if self._fsk_pos[i] >= hi]
        self._fsk_output_string = self._fsk_output_string[:e] + "".join(self._fsk_output_string[i] for i in keep)
        self._fsk_pos = self._fsk_pos[:e] + [self._fsk_pos[i] for i in keep]
        self._fsk_loud_len = min(self._fsk_loud_len, len(self._fsk_output_string))
        with self._progress_lock:
            cb = self._progress_callback
        if cb is not None:
            cb("frame", data)
        return text


RTTYModem._vp_plain = RTTYModem.process_buffer     # the start-stop path, before any harness wraps process_buffer
