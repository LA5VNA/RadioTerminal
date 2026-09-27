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
Frequency Hopping Spread Spectrum (FHSS) modem for RadioTerminal.

Operates in the 725-2475 Hz audio band with 8 hop channels,
8-FSK modulation per hop, and convolutional FEC (K=7, R=1/2).

Design:
  - 8 channels spaced 250 Hz (725 .. 2475 Hz)
  - 8-FSK per hop  -> 3 bits/symbol
  - Symbol length 256 samples (32 ms) at 8 kHz
  - Tone spacing 31.25 Hz (orthogonal: 1/T)
  - Convolutional code K=7 R=1/2 (NASA standard, g1=171 g2=133 octal) + block interleaver
  - Optional RS outer code (auto-detected on RX)
  - Net data rate ~46.9 bps (~5.9 chars/sec) with RS

TX frame:
  [Beacon: 12 syms across 3 channels] [Sync: 8 syms] [Header: 18 syms] [Data: N syms]

RX: batch decode -- accumulate audio, periodically search for beacon
     on all beacon channels and decode full frame.
"""

from __future__ import annotations

import numpy as np
import threading
import time as _time_mod
from typing import Optional, List, Callable

try:
    import config as _default_config
except ImportError:
    _default_config = None

from fhss_protocol import FhssProtocol
from fhss_sync import FhssSyncSystem, get_fhss_sync_system
from fec_viterbi import ViterbiK7R12
from fec_rs import rs_encode_msg, rs_correct_msg, rs_correct_msg_with_erasures

# ---------------------------------------------------------------------------
#  Hop sequence generation
# ---------------------------------------------------------------------------

def _generate_hop_sequence(num_ch: int, length: int, seed: int) -> List[int]:
    """Pseudo-random hop sequence: repeated shuffled permutations."""
    rng = np.random.RandomState(seed)
    seq: List[int] = []
    while len(seq) < length:
        seq.extend(rng.permutation(num_ch).tolist())
    return seq[:length]

# ---------------------------------------------------------------------------
#  Convolutional codec — delegates to shared ViterbiK7R12 (fec_viterbi.py)
# ---------------------------------------------------------------------------

_viterbi = ViterbiK7R12()
_CONV_TAIL = _viterbi.term_bits           # 6 for K=7
_LLR_HARD = 4.0


def _conv_encode(bits: List[int]) -> List[int]:
    return _viterbi._encode_bits(bits, terminate=True)


def _viterbi_decode(coded: List[int], n_info: int) -> List[int]:
    llr = [_LLR_HARD if b == 0 else -_LLR_HARD for b in coded]
    decoded, _ = _viterbi._decode_from_llr(llr, terminated=True)
    return list(decoded[:n_info])


def _viterbi_decode_soft(llr_values: List[float], n_info: int) -> List[int]:
    """Soft-decision Viterbi: accepts pre-computed LLR directly."""
    decoded, _ = _viterbi._decode_from_llr(llr_values, terminated=True)
    return list(decoded[:n_info])

# ---------------------------------------------------------------------------
#  Block interleaver
# ---------------------------------------------------------------------------

def _interleave(bits: List[int], cols: int) -> List[int]:
    """Write by rows, read by columns."""
    n = len(bits)
    rows = (n + cols - 1) // cols
    pad = bits + [0] * (rows * cols - n)
    out: List[int] = []
    for c in range(cols):
        for r in range(rows):
            out.append(pad[r * cols + c])
    return out[:n]


def _deinterleave(bits: List[int], cols: int) -> List[int]:
    """Inverse of _interleave."""
    n = len(bits)
    rows = (n + cols - 1) // cols
    mat = [[0] * cols for _ in range(rows)]
    idx = 0
    for c in range(cols):
        for r in range(rows):
            if idx < n:
                mat[r][c] = bits[idx]
                idx += 1
    out: List[int] = []
    for r in range(rows):
        out.extend(mat[r])
    return out[:n]


def _deinterleave_soft(data: List[float], cols: int) -> List[float]:
    """Inverse of _interleave for float LLR values (preserves soft info)."""
    n = len(data)
    rows = (n + cols - 1) // cols
    mat = [[0.0] * cols for _ in range(rows)]
    idx = 0
    for c in range(cols):
        for r in range(rows):
            if idx < n:
                mat[r][c] = data[idx]
                idx += 1
    out: List[float] = []
    for r in range(rows):
        out.extend(mat[r])
    return out[:n]

# ---------------------------------------------------------------------------
#  M-FSK Gray mapping (supports 4-FSK and 8-FSK)
# ---------------------------------------------------------------------------

def _build_gray_tables(num_tones: int):
    """Build Gray-coded symbol<->tone mapping for M-FSK."""
    if num_tones == 4:
        enc = [0, 1, 3, 2]
        dec = [0, 1, 3, 2]
    elif num_tones == 8:
        enc = [0, 1, 3, 2, 7, 6, 4, 5]
        dec = [0, 1, 3, 2, 6, 7, 5, 4]
    else:
        enc = list(range(num_tones))
        dec = list(range(num_tones))
    return enc, dec

_GRAY_ENC_4 = [0, 1, 3, 2]
_GRAY_DEC_4 = [0, 1, 3, 2]
_GRAY_ENC_8 = [0, 1, 3, 2, 7, 6, 4, 5]
_GRAY_DEC_8 = [0, 1, 3, 2, 6, 7, 5, 4]

# ---------------------------------------------------------------------------
#  Sync word  (8 bits, Barker-like)
# ---------------------------------------------------------------------------

_SYNC_WORD = [1, 1, 1, 0, 0, 1, 0, 1]

# Header: 16-bit n_data + 4-bit CRC -> 20 info bits, conv-coded R=1/2
_HDR_INFO_BITS = 20           # 16 data + 4 CRC
_HDR_CODED_BITS = (_HDR_INFO_BITS + _CONV_TAIL) * 2  # (20+6)*2 = 52

def _header_symbols_for_bps(bits_per_sym: int) -> int:
    return (_HDR_CODED_BITS + bits_per_sym - 1) // bits_per_sym

_HEADER_SYMBOLS = _HDR_CODED_BITS // 2               # default for 2 bps


def _header_crc4(bits: List[int]) -> List[int]:
    """CRC-4 over header bits. Polynomial x^4+x+1."""
    reg = 0
    for b in bits:
        fb = ((reg >> 3) & 1) ^ b
        reg = ((reg << 1) & 0xF) ^ (0x3 * fb)
    return [(reg >> (3 - i)) & 1 for i in range(4)]


def _header_encode(n_data: int) -> List[int]:
    """Encode n_data into FEC-protected header bits (52 coded bits)."""
    info = [(n_data >> (15 - b)) & 1 for b in range(16)]
    info += _header_crc4(info)
    return _conv_encode(info)

# ---------------------------------------------------------------------------
#  FHSSModem
# ---------------------------------------------------------------------------

class FHSSModem:
    """Frequency Hopping Spread Spectrum modem for RadioTerminal.

    Public API mirrors CSSModem / DSSSModem:
      modulate(payload)       → np.ndarray  (TX audio)
      process_buffer(block)   → str         (decoded text or "")
      _reset()
      set_sync_callback(cb)
      set_center_freq / set_tx_freq / set_rx_freq
    """

    # ------------------------------------------------------------------ init
    def __init__(
        self,
        protocol=None,
        config_obj=None,
        debug: bool = False,
        sync_system=None,
    ):
        cfg = config_obj or _default_config
        self.config = cfg
        self.debug = debug

        # --- core parameters (all configurable) ---
        self.sample_rate: float = float(getattr(cfg, "FHSS_SAMPLE_RATE", 48000))
        self.num_channels: int = int(getattr(cfg, "FHSS_NUM_CHANNELS", 25))
        self.channel_spacing: float = float(getattr(cfg, "FHSS_CHANNEL_SPACING", 100.0))
        self.first_channel_freq: float = float(getattr(cfg, "FHSS_FIRST_CHANNEL_FREQ", 600.0))
        self.num_tones: int = int(getattr(cfg, "FHSS_NUM_TONES", 4))
        self.symbol_len: int = int(getattr(cfg, "FHSS_SYMBOL_LEN", 3072))
        self.hop_seed: int = int(getattr(cfg, "FHSS_HOP_SEED", 0x1234))
        self.tx_volume: float = float(getattr(cfg, "FHSS_TX_VOLUME", 0.2))
        self._beacon_len: int = int(getattr(cfg, "FHSS_BEACON_LEN", 16))
        self._beacon_min_run: int = int(getattr(cfg, "FHSS_BEACON_MIN_RUN", 3))
        self._beacon_energy_thr: float = float(getattr(cfg, "FHSS_BEACON_ENERGY_THRESHOLD", 0.05))

        # derived
        self.bits_per_symbol: int = int(np.log2(self.num_tones))
        self._gray_enc, self._gray_dec = _build_gray_tables(self.num_tones)
        self.symbol_rate: float = self.sample_rate / self.symbol_len
        self.tone_spacing: float = self.symbol_rate            # orthogonal
        self.samples_per_symbol: int = self.symbol_len
        self.center_freq: float = (
            self.first_channel_freq
            + (self.num_channels - 1) * self.channel_spacing / 2.0
        )
        self._tx_freq: float = self.center_freq
        self._rx_freq: float = self.center_freq

        # channel plan
        self.channel_freqs: List[float] = [
            self.first_channel_freq + i * self.channel_spacing
            for i in range(self.num_channels)
        ]
        half = (self.num_tones - 1) / 2.0
        self.tone_offsets: List[float] = [
            (k - half) * self.tone_spacing for k in range(self.num_tones)
        ]

        # beacon channels — spread across band for robustness against
        # narrow-band interference or selective fading on a single frequency
        n_bcn = max(1, int(getattr(cfg, "FHSS_BEACON_NUM_CHANNELS", 3)))
        if n_bcn == 1:
            self._beacon_channels: List[int] = [self.num_channels // 2]
        else:
            self._beacon_channels = [
                int(round((i + 1) * self.num_channels / (n_bcn + 1)))
                for i in range(n_bcn)
            ]
        self._beacon_channel: int = self._beacon_channels[len(self._beacon_channels) // 2]

        # hop sequence (long enough for preamble + large payloads)
        self._hop_seq: List[int] = _generate_hop_sequence(
            self.num_channels, 16000, self.hop_seed
        )

        # preamble total = beacon + sync_word + header (with repetition)
        self._sync_word = list(_SYNC_WORD)
        self._header_syms_base = _header_symbols_for_bps(self.bits_per_symbol)
        self._header_syms = self._header_syms_base * max(1, int(getattr(cfg, "FHSS_HEADER_REPEAT", 2)))
        self._last_header_syms = self._header_syms
        self._last_header_reps = 0
        self._preamble_symbols = self._beacon_len + len(self._sync_word) + self._header_syms
        # Longest data field a frame can physically carry: the transmitter
        # reads one hop channel per symbol out of _hop_seq, so a header
        # announcing more than that cannot be a real frame.  The header field
        # itself is 16 bits, and the receiver used to stop at a flat 1200
        # symbols - about 117 characters - so any longer message was rejected
        # at the header and never decoded (v69).
        self._max_n_data: int = len(self._hop_seq) - self._preamble_symbols
        self._interleave_cols: int = self.num_channels

        # sync system + protocol
        if sync_system is None:
            self.sync_system = FhssSyncSystem("FHSS", cfg)
        else:
            self.sync_system = sync_system
        self.proto = protocol if protocol is not None else FhssProtocol(self.sync_system)

        # sync callback
        self._sync_callback: Optional[Callable] = None
        self._sync_lock = threading.Lock()

        # RX DSP helpers
        self._rx_window = np.hanning(self.symbol_len).astype(np.float32)
        self._fft_size: int = self.symbol_len * 2          # zero-pad 2×
        self._freq_res: float = self.sample_rate / self._fft_size
        self._mf_t = np.arange(self.symbol_len, dtype=np.float64) / self.sample_rate

        # Precomputed matched-filter reference matrix per channel (eliminates
        # repeated np.exp() in _tone_detect / _tone_soft_llr — main speedup)
        self._ref_matrix: dict = {}
        for _ch in range(self.num_channels):
            _refs = np.zeros((self.num_tones, self.symbol_len), dtype=np.complex128)
            for _k in range(self.num_tones):
                _f = self.channel_freqs[_ch] + self.tone_offsets[_k]
                _refs[_k] = np.exp(-2j * np.pi * _f * self._mf_t)
            self._ref_matrix[_ch] = _refs
        self._cfo_shift_cache: dict = {}

        # AGC
        self._agc_enable = bool(getattr(cfg, "FHSS_RX_AGC_ENABLE", True))
        self._agc_target = float(getattr(cfg, "FHSS_RX_AGC_TARGET_RMS", 0.12))
        self._agc_max = float(getattr(cfg, "FHSS_RX_AGC_MAX_GAIN", 40.0))

        # decode control
        self._decode_interval_blocks: int = int(
            getattr(cfg, "FHSS_DECODE_INTERVAL_BLOCKS", 4)
        )
        self._sig_detect_interval: int = 4
        self._max_buf_s: float = float(getattr(cfg, "FHSS_MAX_BUF_S", 25.0))
        self._sync_hold_s: float = float(getattr(cfg, "FHSS_RX_SYNC_HOLD_S", 10.0))
        self._sync_beacon_thr: float = float(getattr(cfg, "FHSS_SYNC_BEACON_THR", 0.10))
        self._decode_cooldown_s: float = float(
            getattr(cfg, "FHSS_DECODE_COOLDOWN_S", 1.5)
        )
        self._blind_sync_enable: bool = bool(
            getattr(cfg, "FHSS_BLIND_SYNC_ENABLE", True)
        )
        # Widest carrier frequency offset the receiver searches. Real rigs
        # sit farther apart than the old ±8 Hz assumption: an fhss8
        # run measured a true -10.4 Hz dial offset A→B, the ±8 Hz
        # plausibility clamp discarded the correct beacon estimate, and the
        # receiver never locked on a clean frame that decoded offline at the
        # measured CFO with avg confidence 0.79 (a failure class seen live). The
        # shared trial list covers the window in 5 Hz steps: tone spacing is
        # 15.6 Hz, sync verify tolerates roughly half of that, and every
        # accepted candidate is re-refined from the matched tones anyway.
        self._max_cfo_hz: float = float(getattr(cfg, "FHSS_RX_MAX_CFO_HZ", 16.0))
        # Externally measured dial offset (set_cfo_hint); 0.0 = no hint and
        # bit-identical behaviour to the pre-hint code. The RSID detector
        # measures the peer to ~1 Hz, but channel_plan modes never retune,
        # so the measurement used to be discarded .
        self._cfo_hint: float = 0.0
        self._cfo_trials: List[float] = self._build_cfo_trials(self._cfo_hint)
        # Absolute stream position up to which blind sync has already been
        # scanned. Re-scanning the whole buffer (17 CFO trials) every cycle
        # made a failed cycle take tens of seconds, so the decode cadence
        # fell far behind the 5 s preamble window and re-found the same
        # false candidates forever (v82).
        self._blind_scanned_abs: int = 0

        # RS outer code (concatenated with inner Viterbi)
        self._rs_outer_enable: bool = bool(
            getattr(cfg, "FHSS_RS_OUTER_ENABLE", True)
        )
        self._rs_outer_nsym: int = int(getattr(cfg, "FHSS_RS_OUTER_NSYM", 4))
        self._rs_outer_block_k: int = int(getattr(cfg, "FHSS_RS_OUTER_BLOCK_K", 16))

        # header repetition for robustness
        self._header_repeat: int = max(1, int(getattr(cfg, "FHSS_HEADER_REPEAT", 2)))

        # soft-decision LLR
        self._soft_llr_enable: bool = bool(
            getattr(cfg, "FHSS_SOFT_LLR_ENABLE", True)
        )

        # minimum confidence to accept a decode (reduces false positives)
        self._min_decode_conf: float = float(
            getattr(cfg, "FHSS_MIN_DECODE_CONFIDENCE", 0.25)
        )

        # --- interference robustness parameters ---
        self._erasure_conf_threshold: float = float(
            getattr(cfg, "FHSS_ERASURE_CONF_THRESHOLD", 0.08)
        )
        self._llr_reliability_scale: bool = bool(
            getattr(cfg, "FHSS_LLR_RELIABILITY_SCALE", True)
        )
        self._llr_nominal_conf: float = float(
            getattr(cfg, "FHSS_LLR_NOMINAL_CONF", 0.50)
        )
        self._interference_detect_enable: bool = bool(
            getattr(cfg, "FHSS_INTERFERENCE_DETECT_ENABLE", True)
        )
        self._interference_ratio_threshold: float = float(
            getattr(cfg, "FHSS_INTERFERENCE_RATIO_THRESHOLD", 3.0)
        )

        # background decode
        self._decode_running = False
        self._decode_result: Optional[str] = None
        self._decode_attempted = False
        self._last_full_decode_failed = False
        self._decode_result_lock = threading.Lock()
        # RX timeline follows the AUDIO stream (samples/sample_rate), not the
        # wall clock: when blocks are processed faster than real time (queue
        # backlog, RSID buffered-replay after a mode switch) wall-clock gating
        # of decode launches and pending-frame ages misbehaves.
        self._stream_t: float = 0.0
        self._beacon_active = False
        self._beacon_active_time: float = 0.0
        self._last_decode_time: float = 0.0
        self._beacon_diag_count: int = 0

        # dynamic buffer expansion for long frames
        self._dynamic_buf_need: float = 0.0
        # (sync_start, data_start, data_hop_off, n_data, cfo) with the two
        # positions in ABSOLUTE stream samples (buffer position + the
        # _buf_start_abs of the snapshot they were measured in). The buffer
        # front is trimmed while a decode cycle is still running on an older
        # snapshot, so a buffer-relative position saved by that cycle points
        # at the wrong audio by the time phase 2 reads it - measured live as
        # "phase-2: buffer ready ... re-refining near sync=N" followed by
        # "header invalid" on every long transmission (v82).
        self._pending_frame: Optional[tuple] = None
        self._pending_frame_time: float = 0.0
        # Absolute stream index of rx_buffer[0]: incremented by every cut
        # from the buffer front (trim, post-decode reset). Lets pending-frame
        # positions survive trims that happen mid-cycle.
        self._buf_start_abs: int = 0
        # Last time the data carrier was ACTUALLY heard - the raw beacon/hop
        # detection, never the self-sustaining _beacon_active. A pending frame
        # forces _beacon_active on so the sync indicator stays lit while the
        # receiver waits, which makes that flag useless for deciding whether
        # the transmission is still running. See the carrier check in
        # _decode_full's phase-2 wait (v70).
        self._carrier_seen_t: float = 0.0

        self._last_sync_conf: float = 0.0
        # Whether the most recent blind sync matched the sync word fully (8/8).
        # A partial-match blind sync is not allowed to commit a buffer-wait
        # (see _try_decode_from_sync) — a partial lock on noise can pass the
        # 4-bit header CRC with a bogus n_data and stall, blocking the real frame.
        self._last_sync_full_match: bool = False
        self._last_decode_used_rs: bool = False

        self._reset()

    # --------------------------------------------------------------- reset
    def _reset(self):
        # keep _buf_start_abs consistent: emptying the buffer is a front cut
        self._buf_start_abs = (getattr(self, "_buf_start_abs", 0)
                               + len(getattr(self, "rx_buffer", ())))
        self.rx_buffer = np.zeros(0, dtype=np.float32)
        self._block_count = 0
        self._synced = False
        self._decode_running = False
        self._beacon_active = False
        self._beacon_active_time: float = 0.0
        self._dynamic_buf_need = 0.0
        self._pending_frame = None
        self._pending_frame_time = 0.0
        self._carrier_seen_t = 0.0
        self._last_full_decode_failed = False
        self._last_sync_conf = 0.0
        self._blind_scanned_abs = 0
        with self._decode_result_lock:
            self._decode_result = None
            self._decode_attempted = False
        self._last_decode_time = 0.0
        self._emit_sync(False, 0.0)

    # -------------------------------------------------------- sync callback
    def set_sync_callback(self, cb):
        with self._sync_lock:
            self._sync_callback = cb

    def _rx_protocol_label(self) -> str:
        """Protocol label for sync indicator, reflecting RS detection."""
        if getattr(self, '_last_decode_used_rs', False):
            return "FHSS/Conv+RS"
        return "FHSS/Conv"

    @property
    def _erasure_stats_str(self) -> str:
        """Last erasure count for debug display."""
        return getattr(self, '_last_erasure_count', '')

    def _emit_sync(self, synced: bool, score: float, extra: str = ""):
        with self._sync_lock:
            cb = self._sync_callback
        if cb is None:
            return
        try:
            proto = self._rx_protocol_label()
            if extra:
                proto = f"{proto} {extra}"
            cb(synced, float(score), proto, self._rx_freq)
        except Exception:
            pass

    def _log(self, tag: str, msg: str) -> None:
        if self.debug:
            print(f"[FHSS:{tag}] {msg}")

    # --------------------------------------------------- freq management
    def set_center_freq(self, freq_hz):
        self.center_freq = float(freq_hz)
        self._tx_freq = self.center_freq
        self._rx_freq = self.center_freq

    def set_tx_freq(self, freq_hz):
        self._tx_freq = float(freq_hz)

    def set_rx_freq(self, freq_hz):
        self._rx_freq = float(freq_hz)

    def _build_cfo_trials(self, hint):
        """Shared CFO trial list in 5 Hz steps, centred on `hint`.

        The search WIDTH is unchanged (+/-FHSS_RX_MAX_CFO_HZ around the
        centre). With a hint set, 0.0 is appended as a stale-hint safety
        net, so a wrong hint costs one extra trial instead of deafness.
        Trial count goes 7 -> at most 8 (v82: the count drives CPU per
        failed decode cycle; a widened window would have cost 7 -> 11).
        """
        trials = [hint]
        step = 5.0
        while step <= self._max_cfo_hz:
            trials += [hint - step, hint + step]
            step += 5.0
        if not any(abs(t) < 2.5 for t in trials):
            trials.append(0.0)
        return trials

    def set_cfo_hint(self, cfo_hz):
        """Centre the CFO search on an externally measured dial offset.

        Fed by radioterminal._apply_rsid_detected_freq with the SNAP-BIAS
        corrected RSID measurement: the RSID burst is transmitted on the
        RSID FFT-bin grid (rsid._snap_center), 4.22 Hz above the 1600 Hz
        FHSS/FHSS8 data centre, while the hopping data stays on the channel
        plan - so the caller subtracts snap(nominal), computed per mode,
        before the value arrives here. Re-centres the shared trial list
        (blind-sync sweep and beacon CFO sweep) and the beacon plausibility
        window on the hint; a hint of 0.0 reproduces the old behaviour
        exactly. The hint is NOT capped to the window: the window's job is
        plausibility around the EXPECTED offset, and the measurement IS
        the expected offset - the historical deafness was precisely a
        genuine estimate beyond the window. Capping to the
        window edge was tried first and failed the guard test: the
        resulting near-miss trials pass sync verify badly and break the
        sweep early. A 3x-window sanity bound rejects wild measurements;
        the 0.0 safety trial covers a stale hint; survives _reset() - a
        dial offset is physical and outlives any single frame.
        """
        hint = float(cfo_hz)
        sane = 3.0 * self._max_cfo_hz
        if hint > sane:
            hint = sane
        elif hint < -sane:
            hint = -sane
        self._cfo_hint = hint
        self._cfo_trials = self._build_cfo_trials(hint)
        self._log("cfo", "hint %+.1f Hz -> trials %s"
                  % (hint, [round(t, 1) for t in self._cfo_trials]))

    def fec_from_name(self, name):
        return "RS"

    # =================================================================
    #  TX  —  modulate
    # =================================================================

    def _make_tone(self, freq_hz: float, n: int) -> np.ndarray:
        """Pure sine with raised-cosine ramp at edges."""
        t = np.arange(n, dtype=np.float64) / self.sample_rate
        tone = np.sin(2 * np.pi * freq_hz * t).astype(np.float32)
        ramp = max(1, n // 20)
        up = (0.5 * (1 - np.cos(np.pi * np.arange(ramp) / ramp))).astype(np.float32)
        tone[:ramp] *= up
        tone[-ramp:] *= up[::-1]
        return tone

    def _make_symbol(self, channel: int, tone_idx: int) -> np.ndarray:
        freq = self.channel_freqs[channel] + self.tone_offsets[tone_idx]
        return self._make_tone(freq, self.symbol_len)

    def modulate(self, payload, fec_type: str = "RS") -> np.ndarray:
        """Encode payload → FHSS audio waveform (float32)."""
        frame = self.proto.encode(payload)

        if self._rs_outer_enable:
            frame = self._rs_encode_frame(frame)

        info_bits: List[int] = []
        for b in frame:
            for bp in range(7, -1, -1):
                info_bits.append((b >> bp) & 1)

        coded = _conv_encode(info_bits)
        bps = self.bits_per_symbol
        pad_needed = (-len(coded)) % bps
        if pad_needed:
            coded = coded + [0] * pad_needed
        interleaved = _interleave(coded, self._interleave_cols)

        data_syms: List[int] = []
        for i in range(0, len(interleaved), bps):
            v = 0
            for j in range(bps):
                v = (v << 1) | interleaved[i + j]
            data_syms.append(v)

        parts: List[np.ndarray] = []

        # 1. Beacon — distributed across multiple channels for robustness
        n_ch = len(self._beacon_channels)
        syms_per_ch = self._beacon_len // n_ch
        remainder = self._beacon_len % n_ch
        for idx, ch in enumerate(self._beacon_channels):
            n = syms_per_ch + (1 if idx < remainder else 0)
            for _ in range(n):
                parts.append(self._make_symbol(ch, 0))

        # 2. Sync word — hopped, bit→tone mapping: 0→tone0, 1→tone2
        for i, bit in enumerate(self._sync_word):
            ch = self._hop_seq[i]
            parts.append(self._make_symbol(ch, 0 if bit == 0 else 2))

        # 3. Header — FEC-protected (CRC-4 + Viterbi R=1/2) with repetition
        n_data = len(data_syms)
        hdr_coded = _header_encode(n_data)   # 52 coded bits
        hop_off = len(self._sync_word)
        for rep in range(self._header_repeat):
            base = rep * self._header_syms_base
            for i in range(self._header_syms_base):
                bit_idx = i * self.bits_per_symbol
                v = 0
                for j in range(self.bits_per_symbol):
                    v = (v << 1) | (hdr_coded[bit_idx + j] if bit_idx + j < len(hdr_coded) else 0)
                ch = self._hop_seq[hop_off + base + i]
                parts.append(self._make_symbol(ch, self._gray_enc[v]))

        # 4. Data symbols
        data_hop = hop_off + self._header_syms
        if data_hop + len(data_syms) > len(self._hop_seq):
            # One hop channel per symbol, and the sequence is part of the wire
            # format - extending it here would put the transmitter on channels
            # the receiver never looks at.  Say so instead of an IndexError.
            raise ValueError(
                f"FHSS message too long: {len(data_syms)} data symbols, "
                f"the hop sequence carries {self._max_n_data}"
            )
        for i, sym in enumerate(data_syms):
            ch = self._hop_seq[data_hop + i]
            parts.append(self._make_symbol(ch, self._gray_enc[sym]))

        audio = np.concatenate(parts)
        tail = np.zeros(self.symbol_len * 4, dtype=np.float32)
        audio = np.concatenate([audio, tail])
        return (audio * self.tx_volume).astype(np.float32)

    # =================================================================
    #  RX  —  process_buffer  (batch decode, inline or bg-thread)
    # =================================================================

    def process_buffer(self, block: np.ndarray) -> str:
        if block is None:
            return ""
        x = np.asarray(block, dtype=np.float32).ravel()
        if not np.isfinite(x).all():
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        if x.size == 0:
            return ""

        # AGC
        if self._agc_enable:
            rms = float(np.sqrt(np.mean(x * x)))
            if np.isfinite(rms) and rms > 1e-7:
                g = max(0.25, min(self._agc_max, self._agc_target / rms))
                x = (x * g).astype(np.float32)

        self._stream_t += len(x) / float(self.sample_rate)
        self.rx_buffer = np.concatenate((self.rx_buffer, x))
        effective_buf_s = max(self._max_buf_s, self._dynamic_buf_need)
        if not self._beacon_active and self._pending_frame is None:
            effective_buf_s = min(effective_buf_s, 45.0)
        max_buf = int(self.sample_rate * effective_buf_s)
        if len(self.rx_buffer) > max_buf and self._pending_frame is None:
            self._buf_start_abs += len(self.rx_buffer) - max_buf
            self.rx_buffer = self.rx_buffer[-max_buf:]

        self._block_count += 1

        # signal detection (lightweight) — always runs to keep sync indicator stable
        if self._block_count % self._sig_detect_interval == 0:
            self._quick_signal_detect()

        # check background result
        pending = self._collect_decode_result()
        if pending:
            return pending

        # launch decode
        if (
            not self._decode_running
            and self._block_count % self._decode_interval_blocks == 0
        ):
            self._try_launch_decode()

        return ""

    # ------------------------------------------------ decode lifecycle

    def _collect_decode_result(self) -> str:
        if self._decode_running:
            return ""
        with self._decode_result_lock:
            r = self._decode_result
            self._decode_result = None
            failed = getattr(self, '_decode_attempted', False)
            self._decode_attempted = False
        if r is not None:
            self._buf_start_abs += len(self.rx_buffer)
            self.rx_buffer = np.zeros(0, dtype=np.float32)
            self._block_count = 0
            self._beacon_active = False
            self._dynamic_buf_need = 0.0
            self._pending_frame = None
            self._pending_frame_time = 0.0
            self._last_decode_time = self._stream_t + 1.5
            return r
        if failed and self._pending_frame is None and self._dynamic_buf_need <= 0:
            # No extra trim here: the idle cap in process_buffer already
            # bounds the buffer at 45 s. The old 35 s trim after every
            # failed cycle cut the preamble out of the buffer ~10 s early
            # while doomed cycles chained on false candidates (v82).
            self._last_sync_conf = 0.0
        return ""

    def _try_launch_decode(self):
        if self._decode_running:
            return
        now = self._stream_t
        if now < self._last_decode_time:
            return
        min_samp = int(self.sample_rate * 3)
        if len(self.rx_buffer) < min_samp:
            return
        snapshot = self.rx_buffer.copy()
        base = self._buf_start_abs
        self._decode_running = True
        threading.Thread(
            target=self._bg_decode, args=(snapshot, base), daemon=True
        ).start()

    def _bg_decode(self, audio: np.ndarray, base: int = 0):
        success = False
        try:
            text = self._decode_full(audio, base)
            with self._decode_result_lock:
                if text:
                    proto = self._rx_protocol_label()
                    self._decode_result = f"\n{text}\n"
                    self._synced = True
                    self._last_decode_time = self._stream_t + 1.5
                    self._beacon_active = False
                    self._emit_sync(True, 0.95)
                    success = True
                else:
                    self._decode_result = None
                    self._decode_attempted = True
            if self.debug:
                try:
                    print(f"[FHSS _bg_decode] {len(audio)} samples -> {repr(text)}")
                except Exception:
                    pass
        except Exception as exc:
            try:
                if self.debug:
                    print(f"[FHSS _bg_decode ERROR] {type(exc).__name__}")
            except Exception:
                pass
            with self._decode_result_lock:
                self._decode_result = None
                self._decode_attempted = True
        finally:
            self._decode_running = False
            if success:
                self._last_decode_time = self._stream_t + 1.5
            else:
                self._last_decode_time = self._stream_t

    # ------------------------------------------------ signal detection

    def _quick_signal_detect(self):
        """Detect FHSS activity for sync indicator.

        Three detection modes:
        1. Beacon: consecutive windows with strong, focused energy on a
           beacon channel (peakiness filter rejects broadband noise).
        2. Data-hop: any strong narrow tone inside the FHSS band — keeps
           the indicator active throughout data reception.
        3. Signal-locked: pending_frame exists (Phase 2 waiting for buffer).
        """
        need = self.symbol_len * 6
        if len(self.rx_buffer) < need:
            return
        audio = self.rx_buffer[-need:]
        n_win = 4

        fhss_lo = self.first_channel_freq - self.channel_spacing * 0.5
        fhss_hi = self.channel_freqs[-1] + self.channel_spacing * 0.5
        lo_bin = max(0, int(round(fhss_lo / self._freq_res)))
        hi_bin_limit = int(round(fhss_hi / self._freq_res)) + 1

        beacon_above = {ch: [] for ch in self._beacon_channels}
        data_hop_wins = 0

        for i in range(n_win):
            pos = i * self.symbol_len
            chunk = audio[pos: pos + self.symbol_len]
            mag = self._quick_mag(chunk)
            t_e = self._band_energy(mag, 500, 3100) + 1e-12

            for ch in self._beacon_channels:
                freq = self.channel_freqs[ch]
                b_e = self._energy_around(mag, freq, 40)
                if b_e / t_e > self._sync_beacon_thr:
                    narrow = self._energy_around(mag, freq, 20)
                    wide = self._energy_around(mag, freq, 80) + 1e-12
                    beacon_above[ch].append(narrow / wide > 0.3)
                else:
                    beacon_above[ch].append(False)

            hi_bin = min(len(mag), hi_bin_limit)
            if hi_bin > lo_bin:
                peak_bin = lo_bin + int(np.argmax(mag[lo_bin:hi_bin]))
                peak_freq = peak_bin * self._freq_res
                peak_e = self._energy_around(mag, peak_freq, 20)
                if peak_e / t_e > self._sync_beacon_thr:
                    wide_e = self._energy_around(mag, peak_freq, 80) + 1e-12
                    if peak_e / wide_e > 0.3:
                        data_hop_wins += 1

        best_run = 0
        for ch in self._beacon_channels:
            run = 0
            for above in beacon_above[ch]:
                if above:
                    run += 1
                    best_run = max(best_run, run)
                else:
                    run = 0

        beacon_found = best_run >= self._beacon_min_run
        data_hop_active = data_hop_wins >= 3
        now = self._stream_t

        # The RAW carrier state, recorded before any of the flags below start
        # sustaining themselves. This is the only thing that can tell a genuine
        # long frame still arriving from a bogus header announcing one.
        if beacon_found or data_hop_active:
            self._carrier_seen_t = now

        pf_age = (now - self._pending_frame_time
                  if self._pending_frame is not None and self._pending_frame_time > 0
                  else 999.0)
        signal_locked = ((self._pending_frame is not None
                          or self._dynamic_buf_need > 0)
                         and pf_age < self._dynamic_buf_need + 15.0)

        if beacon_found:
            self._beacon_active = True
            self._beacon_active_time = now
            self._emit_sync(True, min(best_run / float(n_win), 0.95))

        elif data_hop_active and (signal_locked or self._beacon_active
                                  or self._decode_running):
            self._beacon_active = True
            self._beacon_active_time = now
            self._emit_sync(True, 0.70, "FHSS RX")

        elif signal_locked:
            self._beacon_active = True
            self._beacon_active_time = now
            self._emit_sync(True, 0.60, "FHSS RX")

        elif self._beacon_active:
            age = now - self._beacon_active_time
            if age < self._sync_hold_s:
                self._emit_sync(True, 0.50)
            else:
                self._beacon_active = False
                self._emit_sync(False, 0.0)

        elif now < self._last_decode_time:
            self._emit_sync(True, 0.90)

        else:
            self._emit_sync(False, 0.0)

    # ------------------------------------------------ full decode

    def _try_decode_from_sync(self, audio: np.ndarray, sync_start: int,
                              cfo: float, label: str = "") -> tuple:
        """Attempt header→data→FEC decode from a verified sync position.

        Returns (text_or_None, expand_info_or_None).
        expand_info is (data_start, data_hop_off, n_data, cfo, need_s) when
        the frame is valid but the buffer is too short.
        """
        _dbg = self.debug
        audio_s = len(audio) / self.sample_rate
        tag = f" ({label})" if label else ""

        hdr_start = sync_start + len(self._sync_word) * self.symbol_len
        _MAX_N_DATA = self._max_n_data
        sweep_used = False
        n_data = self._demod_header(audio, hdr_start, cfo)
        header_ok = n_data is not None and 0 < n_data <= _MAX_N_DATA

        if not header_ok:
            re_cfo = self._estimate_cfo_from_sync(audio, sync_start)
            if abs(re_cfo - cfo) > 0.3:
                if _dbg:
                    print(f"[FHSS decode]{tag} header failed (n_data={n_data}), "
                          f"re-estimated CFO {cfo:+.1f} -> {re_cfo:+.1f} Hz")
                cfo = re_cfo
                n_data = self._demod_header(audio, hdr_start, cfo)
                header_ok = n_data is not None and 0 < n_data <= _MAX_N_DATA

        if not header_ok:
            base_cfo = cfo
            _SWEEP_MAX = _MAX_N_DATA
            sweep_candidates = []
            for delta in [-0.5, 0.5, -1.0, 1.0, -1.5, 1.5,
                          -2.0, 2.0, -3.0, 3.0, -4.0, 4.0, -5.0, 5.0]:
                try_cfo = base_cfo + delta
                n_try = self._demod_header(audio, hdr_start, try_cfo)
                if n_try is not None and 0 < n_try <= _SWEEP_MAX:
                    unanimous = (self._header_repeat >= 2 and
                                 self._last_header_syms == self._header_syms)
                    sweep_candidates.append((delta, try_cfo, n_try, unanimous))
                    if unanimous:
                        break
            if sweep_candidates:
                best = next((c for c in sweep_candidates if c[3]),
                            sweep_candidates[0])
                delta, try_cfo, n_try, unanimous = best
                if _dbg:
                    tag2 = " (unanimous)" if unanimous else ""
                    print(f"[FHSS decode]{tag} header micro-sweep: "
                          f"CFO {base_cfo:+.1f} + {delta:+.1f} = {try_cfo:+.1f} Hz "
                          f"-> n_data={n_try}{tag2}")
                cfo = try_cfo
                n_data = n_try
                header_ok = True
                sweep_used = True

        if not header_ok:
            if _dbg:
                print(f"[FHSS decode]{tag} header invalid (n_data={n_data})")
            return None, None

        actual_hdr_syms = self._last_header_syms
        if _dbg:
            reps = actual_hdr_syms // max(1, self._header_syms_base)
            print(f"[FHSS decode]{tag} header OK, n_data={n_data} symbols ({reps}-rep FEC header)")

        data_start = hdr_start + actual_hdr_syms * self.symbol_len
        data_hop_off = len(self._sync_word) + actual_hdr_syms
        need_samples = data_start + n_data * self.symbol_len

        if need_samples > len(audio):
            # A blind sync that only PARTIALLY matched the sync word must not
            # commit the modem to wait for a not-yet-buffered frame: a partial
            # blind lock on streaming noise can pass the 4-bit header CRC with a
            # bogus (large) n_data and stall here, blocking the real frame
            # (observed NONE->RS: n_data=845 from a 7/8 match held the modem in a
            # ~64 s wait). It may still decode if the frame is already fully
            # buffered (handled below). Full-match blind syncs and the beacon
            # path are unaffected.
            if label == "blind" and not getattr(self, "_last_sync_full_match", True):
                if _dbg:
                    print(f"[FHSS decode]{tag} partial-match blind sync needs "
                          f"{need_samples/self.sample_rate:.1f}s buffer — not committing wait")
                return None, None
            need_s = need_samples / self.sample_rate + 2.0
            if _dbg:
                print(f"[FHSS decode]{tag} buffer too short "
                      f"(need {need_samples/self.sample_rate:.1f}s, have {audio_s:.1f}s)")
            # A header is only trusted to buy a LONG wait when at least two
            # repetitions INDEPENDENTLY decoded to the same n_data at the
            # primary/re-estimated CFO. A 1-rep decode, or one found by the
            # micro-sweep, is CRC-4 collision territory (measured: sweep at
            # +4 Hz on noise announced 14856 symbols = a 967 s wait), and so
            # is a decode that only the SUMMED noise LLRs produced (measured
            # live in an FHSS8 run: n_data=13351 = an 864 s deaf wait,
            # counted as trusted because all three repetitions were merely
            # AVAILABLE - see _demod_header).
            hdr_trusted = (getattr(self, "_last_header_agree", 0) >= 2
                           and not sweep_used)
            expand_info = (sync_start, data_start, data_hop_off, n_data, cfo,
                           need_s, hdr_trusted)
            return None, expand_info

        result = self._demod_and_decode(audio, data_start, data_hop_off, n_data, cfo)
        return result, None

    def _phase1_decode(self, audio: np.ndarray, allow_expand: bool = True,
                       base: int = 0) -> Optional[str]:
        """Phase 1: beacon search + blind sync → header → data → FEC.

        When allow_expand=False, a frame that needs more buffer than
        available will not set _pending_frame (used when Phase 2 is
        already waiting and we just want to opportunistically decode
        a new signal in the current audio).
        """
        _dbg = self.debug

        # -- Phase 1a: beacon-based decode ------------------------------
        beacon_expand = None
        beacon_end, bcn_cfo = self._find_beacon(audio)
        if beacon_end >= 0:
            if abs(bcn_cfo - self._cfo_hint) > self._max_cfo_hz:
                # An estimate beyond the physical dial-offset window means
                # the "beacon" is data hops or noise, and header decodes at
                # such a CFO are CRC-4 collision territory (measured live:
                # CFO +12.7 produced a unanimous bogus n_data=455). The old
                # ±8 Hz limit also discarded GENUINE estimates — solo1
                # measured a true -10.4 Hz offset A→B and the receiver went
                # deaf — so the window is now FHSS_RX_MAX_CFO_HZ, centred
                # on the RSID CFO hint when one is set (0.0 otherwise, which
                # keeps the old behaviour). Let the CFO sweep below try sane
                # values instead, starting from the hint.
                if _dbg:
                    print(f"[FHSS decode] beacon CFO {bcn_cfo:+.1f} Hz "
                          f"implausible - clamping to hint "
                          f"{self._cfo_hint:+.1f}")
                bcn_cfo = self._cfo_hint
            if _dbg:
                print(f"[FHSS decode] beacon found at sample {beacon_end}, CFO={bcn_cfo:+.1f} Hz")

            sym_start = self._refine_timing(audio, beacon_end, bcn_cfo)
            if sym_start >= 0 and self._verify_sync(audio, sym_start, bcn_cfo):
                self._last_sync_conf = 5.0
                result, expand = self._try_decode_from_sync(
                    audio, sym_start, bcn_cfo, "beacon")
                if result is not None:
                    return result
                if allow_expand:
                    beacon_expand = expand
            elif sym_start >= 0 and _dbg:
                print(f"[FHSS decode] beacon sync verification FAILED at {sym_start}")

            needs_cfo_sweep = (beacon_expand is None or
                               beacon_expand[5] > self._max_buf_s * 2)
            if needs_cfo_sweep:
                tried_cfos = {round(bcn_cfo)}
                for try_cfo in self._cfo_trials:
                    if round(try_cfo) in tried_cfos:
                        continue
                    alt_start = self._refine_timing(audio, beacon_end, try_cfo)
                    if alt_start < 0:
                        continue
                    if not self._verify_sync(audio, alt_start, try_cfo):
                        continue
                    self._last_sync_conf = 4.0
                    precise_cfo = self._estimate_cfo_from_sync(audio, alt_start)
                    if _dbg:
                        print(f"[FHSS decode] beacon CFO sweep: "
                              f"trial={try_cfo:+.1f} -> refined={precise_cfo:+.1f} Hz")
                    result, expand = self._try_decode_from_sync(
                        audio, alt_start, precise_cfo, "beacon-cfo")
                    if result is not None:
                        return result
                    if allow_expand and expand is not None:
                        beacon_expand = expand
                    break

        # A TRUSTED beacon frame must commit NOW, not after the blind scan:
        # the scan below can grind for tens of seconds while the live buffer
        # rolls past the frame this cycle's snapshot holds. Measured live
        # (FHSS8 run): the peer's real n_data=431 frame was found
        # with a trusted header and 8 s of trim slack left, the blind scan
        # burned ~15 s, and phase 2 then found the frame start 23 s behind
        # the buffer front - "saved frame trimmed away", reply lost. A set
        # pending frame freezes the buffer front, so committing here keeps
        # the audio. The blind scan only exists to find frames the beacon
        # missed; this cycle already has one.
        if allow_expand and beacon_expand is not None and beacon_expand[6]:
            (sync_start, data_start, data_hop_off, n_data, cfo, need_s,
             _tr) = beacon_expand
            if _dbg:
                print(f"[FHSS decode] expanding buffer to {need_s:.0f}s "
                      f"(from beacon, trusted) - committing before blind scan")
            self._dynamic_buf_need = need_s
            self._pending_frame = (base + sync_start, base + data_start,
                                   data_hop_off, n_data, cfo)
            self._pending_frame_time = self._stream_t
            return None

        # -- Phase 1b: blind sync fallback (no beacon required) ---------
        blind_expand = None
        blind_full_decode_failed = False
        if self._blind_sync_enable:
            sync_start, blind_cfo = self._blind_sync_search(audio, base)
            if sync_start >= 0:
                if _dbg:
                    print(f"[FHSS decode] blind sync at sample {sync_start}, "
                          f"CFO={blind_cfo:+.1f} Hz")
                result, expand = self._try_decode_from_sync(
                    audio, sync_start, blind_cfo, "blind")
                if result is not None:
                    return result
                if allow_expand and expand is not None:
                    blind_expand = expand
                elif expand is None and getattr(self, '_last_full_decode_failed', False):
                    blind_full_decode_failed = True

        # -- Neither path decoded; choose best expansion request --------
        # If blind sync had enough data and attempted a full decode but
        # CRC failed, don't accept any expansion — the signal was found
        # but is too degraded.  Re-expanding (especially from a beacon
        # with a different/wrong n_data) would just keep the modem stuck.
        if blind_full_decode_failed:
            if _dbg:
                print(f"[FHSS decode] blind sync CRC failed with enough data — "
                      f"skipping all expansions")
            return None

        best_expand = blind_expand if blind_expand is not None else beacon_expand
        if best_expand is not None:
            (sync_start, data_start, data_hop_off, n_data, cfo, need_s,
             hdr_trusted) = best_expand
            # A committed wait blocks Phase 1 for up to need_s seconds, so a
            # bogus header that slipped through the 4-bit CRC steals the
            # window in which the real preamble passes through the buffer
            # (measured live: an 8/8 blind match on noise, conf 1.68,
            # announced 8128 symbols and bought a 520 s wait; genuine syncs
            # score 5+). Only commit on a confident sync.
            low_conf_commit = (blind_expand is not None
                               and self._last_sync_conf < 3.0)
            if low_conf_commit:
                if _dbg:
                    print(f"[FHSS decode] rejecting expand ({need_s:.0f}s) — "
                          f"blind sync conf {self._last_sync_conf:.2f} too low "
                          f"to commit a wait")
            elif blind_expand is None and not hdr_trusted:
                # ANY wait from the BEACON path needs an independently
                # agreeing header (hdr_trusted). A verified beacon alone is
                # not enough - noise passes the 8-symbol verify often enough
                # that a collided header then buys a blocking wait, and a
                # blind hit ELSEWHERE in the buffer must not vouch for it
                # either. All three observed live failure shapes are
                # this hole: one run committed 949 s via an unrelated 5/8 partial
                # blind match flipping the old blind_sync_found escape; another
                # committed 864 s because "trusted" merely counted available
                # repetitions; and after both were closed for LONG waits, a
                # 134 s bogus commit (n_data=2009, under the old 135 s
                # large-wait threshold, so ungated) still swallowed the
                # peer's whole 280 s reply - the reply's own carrier kept
                # the bogus wait alive, and by the time it resolved the
                # reply's preamble was trimmed out of the buffer for good.
                # A genuine header loses nothing here: if only one
                # repetition fits the buffer, the frame has just begun
                # arriving, and the next cycle decodes all repetitions and
                # commits trusted.
                if _dbg:
                    print(f"[FHSS decode] rejecting expand ({need_s:.0f}s) — "
                          f"header not trusted")
            else:
                src = "blind" if blind_expand is not None else "beacon"
                if _dbg:
                    print(f"[FHSS decode] expanding buffer to {need_s:.0f}s "
                          f"(from {src}), saving position")
                self._dynamic_buf_need = need_s
                # store ABSOLUTE positions - the buffer front may have been
                # trimmed while this cycle ran on its snapshot
                self._pending_frame = (base + sync_start, base + data_start,
                                       data_hop_off, n_data, cfo)
                self._pending_frame_time = self._stream_t

        return None

    def _decode_full(self, audio: np.ndarray, base: int = 0) -> Optional[str]:
        """Batch decode: find beacon -> sync -> header -> data -> FEC.

        base is the absolute stream index of audio[0] (the snapshot's
        _buf_start_abs), used to translate pending-frame positions.

        Strategy:
          Phase 2: If a pending frame exists from a previous cycle, try
                   to resume it.  On failure or timeout, clear it.
                   While waiting for the buffer to fill, also try Phase 1
                   on the current audio so new signals are not missed.
          Phase 1: Full beacon search + blind sync fallback.
        """
        _dbg = self.debug
        audio_s = len(audio) / self.sample_rate

        # -- Phase 2: retry with saved frame position ------------------
        pf = self._pending_frame
        if pf is not None:
            saved_sync_abs, data_start_abs, data_hop_off, n_data, cfo = pf
            # translate the saved ABSOLUTE positions into this snapshot
            saved_sync = saved_sync_abs - base
            data_start = data_start_abs - base
            if data_start < 0:
                # the frame's data start was trimmed off the buffer front
                # while the saving cycle ran - the audio is gone for good
                if _dbg:
                    print(f"[FHSS decode] phase-2: saved frame trimmed away "
                          f"(data_start {data_start_abs} < buffer start {base}) "
                          f"- dropping pending frame")
                self._pending_frame = None
                self._dynamic_buf_need = 0.0
                self._pending_frame_time = 0.0
                return None
            # Ready when the announced data field is fully in this snapshot
            # (tighter than the old _dynamic_buf_need length check, which was
            # measured relative to a snapshot whose front may since be cut).
            need_check = data_start + n_data * self.symbol_len \
                + int(self.sample_rate * 1.0)
            need_buf_s = need_check / self.sample_rate

            if len(audio) >= need_check:
                if saved_sync < 0:
                    # sync word was trimmed off but the data field is intact:
                    # decode directly from the saved position and CFO
                    if _dbg:
                        print(f"[FHSS decode] phase-2: sync trimmed off, "
                              f"decoding data directly at {data_start}")
                    result = self._demod_and_decode(
                        audio, data_start, data_hop_off, n_data, cfo)
                    self._pending_frame = None
                    self._dynamic_buf_need = 0.0
                    self._pending_frame_time = 0.0
                    return result
                # Buffer large enough — re-refine timing on full buffer
                # (original timing from a short buffer may be slightly off)
                if _dbg:
                    print(f"[FHSS decode] phase-2: buffer ready ({audio_s:.1f}s "
                          f">= {need_buf_s:.1f}s), re-refining near sync={saved_sync}")
                refined_sync = self._refine_timing(audio, saved_sync, cfo)
                if refined_sync < 0:
                    refined_sync = saved_sync
                fresh_cfo = self._estimate_cfo_from_sync(audio, refined_sync)
                if abs(fresh_cfo) < 30.0:
                    cfo = fresh_cfo

                result, expand = self._try_decode_from_sync(
                    audio, refined_sync, cfo, "phase-2-refined")
                if result is not None:
                    self._pending_frame = None
                    self._dynamic_buf_need = 0.0
                    self._pending_frame_time = 0.0
                    return result

                if expand is not None:
                    # Re-refined position valid but buffer still short
                    # (timing refinement shifted data_start) — update pending
                    # frame with accurate position and keep waiting
                    ss, ds, dho, nd, cf, ns, _tr = expand
                    self._pending_frame = (base + ss, base + ds, dho, nd, cf)
                    self._dynamic_buf_need = ns
                    if _dbg:
                        print(f"[FHSS decode] phase-2: refined needs "
                              f"{ns:.1f}s, updating pending frame")
                    return None

                # Refined position gave invalid header — try Phase 1
                if _dbg:
                    print(f"[FHSS decode] phase-2: refined failed, "
                          f"trying fresh Phase 1")
                fresh = self._phase1_decode(audio, allow_expand=False,
                                            base=base)
                if fresh is not None:
                    self._pending_frame = None
                    self._dynamic_buf_need = 0.0
                    self._pending_frame_time = 0.0
                    return fresh
                if _dbg:
                    print(f"[FHSS decode] phase-2: all failed, "
                          f"clearing pending frame")
                self._pending_frame = None
                self._dynamic_buf_need = 0.0
                self._pending_frame_time = 0.0
                return None
            else:
                # Buffer not full yet — return quickly (do NOT run expensive
                # Phase 1 while waiting; it wastes seconds per cycle)
                age = self._stream_t - self._pending_frame_time
                # The wait has to outlast the frame the header announced: a
                # flat 90 s ceiling threw away every transmission longer than
                # that while it was still arriving (611 characters take 407 s
                # on the air).  Bound it to the announced length instead, so a
                # bogus header still cannot hold the receiver forever (v69).
                pending_timeout = min(max(30.0, self._dynamic_buf_need * 1.3),
                                      self._dynamic_buf_need + 60.0)
                # ...but that bound only works if the header was honest. A
                # header read at a swept CFO can announce a frame that was
                # never sent - measured live: a 53-character transmission
                # (326 symbols) read as 9471 and then 11063 symbols, buying
                # itself a 727 s wait and stalling the QSO for eleven minutes
                # while the peer had long since stopped transmitting. The
                # announced length cannot police itself, so the carrier does:
                # once the data carrier has been gone this long, no more of
                # this frame is coming no matter what the header claimed.
                gone_s = float(getattr(self.config, "FHSS_PENDING_CARRIER_GONE_SEC",
                                       45.0))
                # If no carrier was EVER seen, fall back to the age of the
                # pending frame itself - otherwise a frame committed on pure
                # noise (carrier_seen_t still 0.0) could never be dropped by
                # this check and deafened the receiver for the full
                # announced wait (v82).
                last_seen = (self._carrier_seen_t if self._carrier_seen_t > 0.0
                             else self._pending_frame_time)
                carrier_gone = (last_seen > 0.0
                                and self._stream_t - last_seen > gone_s)
                if carrier_gone:
                    if _dbg:
                        print(f"[FHSS decode] phase-2: carrier gone for "
                              f"{self._stream_t - self._carrier_seen_t:.0f}s but the "
                              f"header still wants {need_buf_s - audio_s:.0f}s more "
                              f"— dropping the pending frame as bogus")
                    self._pending_frame = None
                    self._dynamic_buf_need = 0.0
                    self._pending_frame_time = 0.0
                    self._beacon_active = False
                    self._emit_sync(False, 0.0)
                    return None
                if self._pending_frame_time > 0 and age > pending_timeout:
                    if _dbg:
                        print(f"[FHSS decode] phase-2: timeout "
                              f"({age:.0f}s > {pending_timeout:.0f}s), "
                              f"clearing pending frame")
                    self._pending_frame = None
                    self._dynamic_buf_need = 0.0
                    self._pending_frame_time = 0.0
                    self._beacon_active = False
                    self._emit_sync(False, 0.0)
                    return None
                if _dbg:
                    print(f"[FHSS decode] phase-2 wait: need "
                          f"{need_buf_s:.1f}s, have "
                          f"{audio_s:.1f}s ({age:.0f}s elapsed)")
                return None

        # -- Phase 1: full search --------------------------------------
        return self._phase1_decode(audio, allow_expand=True, base=base)

    def _demod_at_cfo(self, audio: np.ndarray, data_start: int,
                      data_hop_off: int, n_data: int,
                      cfo: float) -> tuple:
        """Demodulate data symbols at a given CFO.

        Returns (llr_stream, avg_conf, hop_confidences) where
        hop_confidences is a list of per-hop confidence values used
        for erasure-aware RS decoding.
        """
        llr_stream: List[float] = []
        hop_confs: List[float] = []
        conf_sum = 0.0
        use_soft = self._soft_llr_enable
        erasure_thr = self._erasure_conf_threshold
        do_scale = self._llr_reliability_scale
        nominal = self._llr_nominal_conf
        do_interf = self._interference_detect_enable

        for i in range(n_data):
            pos = data_start + i * self.symbol_len
            ch = self._hop_seq[data_hop_off + i]

            is_erasure = False
            if do_interf and pos + self.symbol_len <= len(audio):
                interf = self._detect_hop_interference(audio, pos, ch, cfo)
                if interf > self._interference_ratio_threshold:
                    is_erasure = True

            if use_soft:
                llr_bits, conf = self._tone_soft_llr(audio, pos, ch, cfo)
                if conf < erasure_thr or is_erasure:
                    llr_bits = [0.0] * self.bits_per_symbol
                    hop_confs.append(0.0)
                    is_erasure = True
                elif do_scale and nominal > 0:
                    reliability = min(1.0, conf / nominal)
                    llr_bits = [v * reliability for v in llr_bits]
                    hop_confs.append(conf)
                else:
                    hop_confs.append(conf)
                llr_stream.extend(llr_bits)
            else:
                tone, conf, _ = self._tone_detect(audio, pos, ch, cfo)
                if conf < erasure_thr or is_erasure:
                    for _ in range(self.bits_per_symbol):
                        llr_stream.append(0.0)
                    hop_confs.append(0.0)
                    is_erasure = True
                else:
                    sym = self._gray_dec[tone]
                    for b_idx in range(self.bits_per_symbol - 1, -1, -1):
                        bit = (sym >> b_idx) & 1
                        weight = conf * _LLR_HARD
                        llr_stream.append(weight if bit == 0 else -weight)
                    hop_confs.append(conf)
            conf_sum += conf if not is_erasure else 0.0
        n_good = sum(1 for c in hop_confs if c > 0)
        avg_conf = conf_sum / max(n_good, 1)
        return llr_stream, avg_conf, hop_confs

    def _fec_decode(self, llr_stream: List[float],
                    hop_confs: Optional[List[float]] = None) -> Optional[str]:
        """Deinterleave + Viterbi + protocol decode with RS auto-detection.

        When hop_confs is provided, hops with zero confidence are mapped
        to byte-level erasure positions for the RS decoder, enabling
        error-and-erasure correction (2e + f <= nsym).
        """
        deint_llr = _deinterleave_soft(llr_stream, self._interleave_cols)
        n_info = len(deint_llr) // 2 - _CONV_TAIL
        if n_info <= 0:
            return None
        info_bits = _viterbi_decode_soft(deint_llr, n_info)

        frame_bytes: List[int] = []
        for i in range(0, len(info_bits), 8):
            v = 0
            for j in range(8):
                if i + j < len(info_bits):
                    v = (v << 1) | info_bits[i + j]
            frame_bytes.append(v)

        byte_erasures = self._map_hop_erasures_to_bytes(hop_confs, len(frame_bytes))

        check_crc = self.proto.crc_check_enabled

        direct_text = self.proto.decode(frame_bytes, check_crc=check_crc) or None

        k = self._rs_outer_block_k
        nsym = self._rs_outer_nsym
        block_n = k + nsym
        n_blocks = (len(frame_bytes) + block_n - 1) // block_n
        orig_len = n_blocks * k
        rs_bytes = self._rs_decode_frame(frame_bytes, orig_len, byte_erasures)
        rs_text = None
        if rs_bytes is not None:
            rs_text = self.proto.decode(rs_bytes, check_crc=check_crc) or None

        if rs_text and direct_text:
            if len(rs_text) >= len(direct_text):
                self._last_decode_used_rs = True
                return rs_text
            else:
                self._last_decode_used_rs = False
                return direct_text
        elif rs_text:
            self._last_decode_used_rs = True
            return rs_text
        elif direct_text:
            self._last_decode_used_rs = False
            return direct_text
        return None

    def _map_hop_erasures_to_bytes(self, hop_confs: Optional[List[float]],
                                    n_bytes: int) -> List[int]:
        """Map erased hops (conf==0) to byte indices in the coded frame.

        Each hop carries bits_per_symbol coded bits.  After deinterleaving
        and Viterbi decoding, erasures spread across multiple bytes.  We
        conservatively mark all bytes that overlap with erased hop bits.
        """
        if not hop_confs:
            return []
        bps = self.bits_per_symbol
        erased_bytes: set = set()
        coded_bits_per_hop = bps
        info_ratio = 0.5
        for i, c in enumerate(hop_confs):
            if c > 0:
                continue
            coded_start = i * coded_bits_per_hop
            info_start = int(coded_start * info_ratio)
            info_end = int((coded_start + coded_bits_per_hop) * info_ratio) + 1
            byte_lo = info_start // 8
            byte_hi = min(info_end // 8 + 1, n_bytes)
            for b in range(byte_lo, byte_hi):
                erased_bytes.add(b)
        return sorted(erased_bytes)

    def _cfo_refine_decode(self, audio: np.ndarray, data_start: int,
                           data_hop_off: int, n_data: int,
                           cfo_est: float) -> Optional[str]:
        """CFO refinement sweep when initial decode fails.

        Re-decodes the header at each trial CFO (the header maps tones
        to n_data, so a wrong CFO can produce the wrong symbol count).
        Tries ±6 Hz in 0.5 Hz steps around the initial estimate.
        """
        _dbg = self.debug
        actual_hdr_syms = getattr(self, '_last_header_syms', self._header_syms)
        hdr_start = data_start - actual_hdr_syms * self.symbol_len

        for delta_x10 in range(-60, 65, 5):
            if delta_x10 == 0:
                continue
            trial_cfo = cfo_est + delta_x10 / 10.0
            nd = self._demod_header(audio, hdr_start, trial_cfo)
            if nd is None or nd <= 0 or nd > 1000:
                continue
            trial_hdr_syms = self._last_header_syms
            trial_data_start = hdr_start + trial_hdr_syms * self.symbol_len
            trial_hop_off = len(self._sync_word) + trial_hdr_syms
            need = trial_data_start + nd * self.symbol_len
            if need > len(audio):
                continue
            retry_llr, retry_conf, retry_hc = self._demod_at_cfo(
                audio, trial_data_start, trial_hop_off, nd, trial_cfo)
            retry_result = self._fec_decode(retry_llr, retry_hc)
            if retry_result:
                if _dbg:
                    print(f"[FHSS decode] CFO refinement: CRC OK at "
                          f"{trial_cfo:+.1f} Hz (delta={trial_cfo-cfo_est:+.1f}), "
                          f"n_data={nd}, avg_conf={retry_conf:.3f}, "
                          f"decoded {len(retry_result)} chars")
                return retry_result

        if _dbg:
            print(f"[FHSS decode] CFO refinement exhausted (±6 Hz, 0.5 Hz steps)")
        return None

    def _demod_and_decode(self, audio: np.ndarray, data_start: int,
                          data_hop_off: int, n_data: int, cfo: float) -> Optional[str]:
        """Demodulate data symbols, run FEC, and decode protocol frame.

        Uses adaptive confidence threshold: the sync detection quality
        (stored in _last_sync_conf) lowers the threshold when sync is
        strong, allowing weaker signals to be decoded when we're confident
        we found the right position.

        Sets self._last_full_decode_failed = True when a decode was
        attempted (enough buffer, passed conf threshold) but CRC failed.
        """
        _dbg = self.debug
        self._last_full_decode_failed = False

        llr_stream, avg_conf, hop_confs = self._demod_at_cfo(
            audio, data_start, data_hop_off, n_data, cfo)

        n_erased = sum(1 for c in hop_confs if c == 0.0)
        if _dbg:
            print(f"[FHSS decode] step 5/7: demodulated {n_data} symbols, "
                  f"avg confidence={avg_conf:.2f}, erased={n_erased}/{n_data}")

        sync_conf = getattr(self, '_last_sync_conf', 0.0)
        if sync_conf >= 4.0:
            eff_threshold = self._min_decode_conf * 0.5
        elif sync_conf >= 3.0:
            eff_threshold = self._min_decode_conf * 0.65
        elif sync_conf >= 2.0:
            eff_threshold = self._min_decode_conf * 0.8
        else:
            eff_threshold = self._min_decode_conf

        if avg_conf < eff_threshold:
            if _dbg:
                print(f"[FHSS decode] REJECT: avg_conf {avg_conf:.3f} < threshold "
                      f"{eff_threshold:.3f} (sync_conf={sync_conf:.1f})")
            return None

        result = self._fec_decode(llr_stream, hop_confs)
        if result:
            if _dbg:
                print(f"[FHSS decode] step 7/7: CRC OK, decoded {len(result)} chars")
            self._pending_frame = None
            return result

        if avg_conf > 0.12:
            if _dbg:
                print(f"[FHSS decode] step 7/7: CRC failed, trying CFO refinement "
                      f"(avg_conf={avg_conf:.2f})")
            refined = self._cfo_refine_decode(
                audio, data_start, data_hop_off, n_data, cfo)
            if refined is not None:
                self._pending_frame = None
                return refined

        self._last_full_decode_failed = True
        if _dbg:
            print(f"[FHSS decode] FAIL step 7/7: CRC failed ({avg_conf:.2f} avg conf, "
                  f"CFO sweep exhausted)")
        return None

    # ========== beacon finder ==========

    def _find_beacon(self, audio: np.ndarray):
        """Find beacon across all beacon channels, return best match.

        Returns (beacon_end_sample, cfo_hz).  Tries each beacon channel
        independently and picks the one with the longest/strongest run.
        Includes spectral flatness check to reject broadband noise.
        Uses vectorized FFT and energy computation for speed."""
        step = self.symbol_len // 2
        n_win = (len(audio) - self.symbol_len) // step
        if n_win < 4:
            return -1, 0.0

        positions = np.arange(n_win, dtype=np.int64) * step

        freq_res = self._freq_res
        band_lo = max(0, int(round(500.0 / freq_res)))
        band_hi = min(self._fft_size // 2 + 1, int(round(3100.0 / freq_res)) + 1)

        mags_matrix = np.zeros((n_win, self._fft_size // 2 + 1), dtype=np.float32)
        for i in range(n_win):
            mags_matrix[i] = self._quick_mag(audio[int(positions[i]): int(positions[i]) + self.symbol_len])

        band_energies = np.sum(mags_matrix[:, band_lo:band_hi], axis=1) + 1e-12

        overall_best_end = -1
        overall_best_cfo = 0.0
        overall_best_len = 0
        overall_best_ch_idx = -1

        n_bcn = len(self._beacon_channels)
        syms_per_ch = self._beacon_len // n_bcn
        bcn_remainder = self._beacon_len % n_bcn

        _dbg = self.debug
        _bcn_diag: List[str] = []

        for ch_idx, ch in enumerate(self._beacon_channels):
            beacon_freq = self.channel_freqs[ch] + self.tone_offsets[0]

            e_lo = max(0, int(round((beacon_freq - 40) / freq_res)))
            e_hi = min(mags_matrix.shape[1], int(round((beacon_freq + 40) / freq_res)) + 1)
            energies = np.sum(mags_matrix[:, e_lo:e_hi], axis=1)

            ratios = energies / band_energies

            thr = self._beacon_energy_thr
            above_thr = ratios > thr

            n_lo = max(0, int(round((beacon_freq - 20) / freq_res)))
            n_hi = min(mags_matrix.shape[1], int(round((beacon_freq + 20) / freq_res)) + 1)
            w_lo = max(0, int(round((beacon_freq - 80) / freq_res)))
            w_hi = min(mags_matrix.shape[1], int(round((beacon_freq + 80) / freq_res)) + 1)
            narrow_e = np.sum(mags_matrix[:, n_lo:n_hi], axis=1)
            wide_e = np.sum(mags_matrix[:, w_lo:w_hi], axis=1) + 1e-12
            peakiness = narrow_e / wide_e
            is_beacon_arr = above_thr & (peakiness >= 0.25)

            best_start, best_len, cur_start, cur_len = -1, 0, -1, 0
            for i in range(n_win):
                if is_beacon_arr[i]:
                    if cur_start < 0:
                        cur_start = i
                    cur_len += 1
                else:
                    if cur_len > best_len:
                        best_len = cur_len
                        best_start = cur_start
                    cur_start, cur_len = -1, 0
            if cur_len > best_len:
                best_len, best_start = cur_len, cur_start

            if _dbg:
                max_ratio = float(np.max(ratios)) if len(ratios) > 0 else 0.0
                _bcn_diag.append(f"ch{ch_idx}({beacon_freq:.0f}Hz) max={max_ratio:.3f} run={best_len}")

            if best_len < self._beacon_min_run:
                continue

            if best_len > overall_best_len:
                overall_best_len = best_len
                end_idx = min(best_start + best_len, n_win - 1)
                overall_best_end = int(positions[end_idx])
                cfo_estimates: List[float] = []
                n_measure = min(best_len, 7)
                for mi in range(n_measure):
                    idx = best_start + int(mi * best_len / n_measure)
                    mp = int(positions[idx])
                    cfo_estimates.append(self._estimate_cfo_at(audio, mp, beacon_freq))
                if len(cfo_estimates) >= 3:
                    cfo_estimates.sort()
                    trim = max(1, len(cfo_estimates) // 4)
                    overall_best_cfo = float(np.mean(cfo_estimates[trim:-trim]))
                elif cfo_estimates:
                    overall_best_cfo = float(np.mean(cfo_estimates))
                else:
                    overall_best_cfo = 0.0
                overall_best_ch_idx = ch_idx

        if overall_best_end < 0:
            if _dbg and _bcn_diag:
                self._beacon_diag_count += 1
                if self._beacon_diag_count <= 3 or self._beacon_diag_count % 10 == 0:
                    print(f"[FHSS beacon] NOT FOUND #{self._beacon_diag_count} "
                          f"(thr={thr}, min_run={self._beacon_min_run}): "
                          + ", ".join(_bcn_diag))
            return -1, 0.0

        # Adjust beacon_end to point past ALL beacon groups.
        # If we detected group K, there are still groups K+1..N-1 after it.
        remaining_syms = 0
        for k in range(overall_best_ch_idx + 1, n_bcn):
            remaining_syms += syms_per_ch + (1 if k < bcn_remainder else 0)
        overall_best_end += remaining_syms * self.symbol_len

        return overall_best_end, overall_best_cfo

    def _estimate_cfo_at(self, audio: np.ndarray, pos: int, expected_freq: float) -> float:
        """Spectral centroid CFO estimate from one symbol."""
        chunk = audio[pos: pos + self.symbol_len]
        if len(chunk) < self.symbol_len:
            return 0.0
        mag = self._quick_mag(chunk)
        bin_c = int(round(expected_freq / self._freq_res))
        lo = max(0, bin_c - 4)
        hi = min(len(mag), bin_c + 5)
        region = mag[lo:hi].astype(np.float64)
        total = float(np.sum(region))
        if total < 1e-12:
            return 0.0
        bins = np.arange(lo, hi, dtype=np.float64)
        centroid = float(np.sum(region * bins) / total)
        actual = centroid * self._freq_res
        return actual - expected_freq

    # ========== beacon-free blind sync fallback ==========

    def _estimate_cfo_from_sync(self, audio: np.ndarray, sync_start: int) -> float:
        """Estimate CFO from sync word tones when beacon is unavailable."""
        offsets: List[float] = []
        for i, expected_bit in enumerate(self._sync_word):
            pos = sync_start + i * self.symbol_len
            if pos + self.symbol_len > len(audio):
                break
            ch = self._hop_seq[i]
            expected_tone = 0 if expected_bit == 0 else 2
            expected_freq = self.channel_freqs[ch] + self.tone_offsets[expected_tone]
            offset = self._estimate_cfo_at(audio, pos, expected_freq)
            if abs(offset) < 30.0:
                offsets.append(offset)
        if len(offsets) >= 3:
            return float(np.median(offsets))
        return 0.0

    def _blind_sync_search(self, audio: np.ndarray, base: int = 0) -> tuple:
        """Beacon-free fallback: find the sync word directly in the audio.

        Performs a coarse scan across the buffer looking for the 8-symbol
        sync pattern on known hop channels, then refines timing and
        estimates CFO from the matched tones.  Tries multiple CFO offsets
        to handle frequency drift that the beacon would normally correct.

        Only audio that has not been blind-scanned by an earlier cycle is
        searched (tracked in absolute stream samples via base): the old
        audio cannot produce a new answer, and re-scanning it at 17 CFOs
        made failed cycles take tens of seconds.

        Returns (sync_start_sample, cfo_hz) or (-1, 0.0).
        """
        _dbg = self.debug
        sw_len = len(self._sync_word)
        need = (sw_len + self._header_syms + 1) * self.symbol_len
        n_samples = len(audio)
        if n_samples < need:
            return -1, 0.0

        # Overlap covers sync word + header, so a sync whose header had not
        # yet arrived at the previous scan is revisited once it has. It must
        # NOT track a found candidate (an early version resumed AT the found
        # sync; a refused false candidate then pinned the scan window and
        # the rescans grew unbounded again).
        overlap = (sw_len + self._header_syms + 2) * self.symbol_len
        scan_from = max(0, self._blind_scanned_abs - base - overlap)
        max_start = n_samples - sw_len * self.symbol_len
        # Hard cap on the region one cycle may scan: the scan costs more
        # wall time than the audio lasts, so an uncapped catch-up (e.g.
        # after the buffer front overtook _blind_scanned_abs) makes the
        # cycle slower than real time and the cadence collapses. Audio
        # skipped here is still covered by the beacon scan, which sweeps
        # the whole buffer cheaply every cycle.
        max_scan = int(self.sample_rate
                       * float(getattr(self.config, "FHSS_BLIND_SCAN_MAX_S",
                                       20.0)))
        scan_from = max(scan_from, max_start - max_scan)

        # The shared trial list covers ±FHSS_RX_MAX_CFO_HZ (same window as
        # the beacon sweep and the plausibility clamp) in 5 Hz steps; the
        # per-candidate refine re-estimates CFO from the matched tones.
        found = (-1, 0.0)
        for cfo_try in self._cfo_trials:
            result = self._blind_sync_at_cfo(audio, cfo_try, scan_from)
            if result[0] >= 0:
                found = result
                break

        self._blind_scanned_abs = max(self._blind_scanned_abs,
                                      base + max_start)
        if found[0] < 0 and _dbg:
            print(f"[FHSS blind_sync] no sync found after {len(self._cfo_trials)} CFO trials")
        return found

    def _blind_sync_at_cfo(self, audio: np.ndarray, cfo_try: float,
                           scan_from: int = 0) -> tuple:
        """Search for the sync word at a specific trial CFO.
        Returns (sync_start_sample, refined_cfo_hz) or (-1, 0.0)."""
        _dbg = self.debug
        sw_len = len(self._sync_word)
        n_samples = len(audio)

        coarse_step = self.symbol_len // 2
        fine_step = self.symbol_len // 4
        max_start = n_samples - sw_len * self.symbol_len
        if max_start <= 0 or scan_from >= max_start:
            return -1, 0.0

        min_conf = 0.08
        candidates: List[tuple] = []

        coarse_hits: List[int] = []
        for pos in range(scan_from, max_start, coarse_step):
            quick_matches = 0
            for i in range(min(4, sw_len)):
                sp = pos + i * self.symbol_len
                ch = self._hop_seq[i]
                tone, conf, _ = self._tone_detect(audio, sp, ch, cfo_try)
                bit = 0 if tone <= 1 else 1
                if bit == self._sync_word[i] and conf > min_conf:
                    quick_matches += 1
            if quick_matches >= 2:
                coarse_hits.append(pos)

        fine_positions: set = set()
        for cp in coarse_hits:
            for offset in range(-coarse_step, coarse_step + 1, fine_step):
                fp = cp + offset
                if 0 <= fp <= max_start:
                    fine_positions.add(fp)

        for pos in fine_positions:
            quick_matches = 0
            for i in range(min(4, sw_len)):
                sp = pos + i * self.symbol_len
                ch = self._hop_seq[i]
                tone, conf, _ = self._tone_detect(audio, sp, ch, cfo_try)
                bit = 0 if tone <= 1 else 1
                if bit == self._sync_word[i] and conf > min_conf:
                    quick_matches += 1
            if quick_matches < 2:
                continue

            full_matches = 0
            full_conf = 0.0
            for i in range(sw_len):
                sp = pos + i * self.symbol_len
                if sp + self.symbol_len > n_samples:
                    break
                ch = self._hop_seq[i]
                tone, conf, _ = self._tone_detect(audio, sp, ch, cfo_try)
                bit = 0 if tone <= 1 else 1
                if bit == self._sync_word[i]:
                    full_matches += 1
                    full_conf += conf

            if full_matches >= 5 and full_conf > 1.2:
                candidates.append((pos, full_matches, full_conf))

        if not candidates:
            return -1, 0.0

        candidates.sort(key=lambda c: (c[1], c[2]), reverse=True)

        max_tries = min(len(candidates), 8)
        for ci in range(max_tries):
            cand_pos, cand_match, cand_conf = candidates[ci]

            refined = self._refine_timing(audio, cand_pos, cfo_try)
            if refined < 0:
                continue

            cfo = self._estimate_cfo_from_sync(audio, refined)

            if self._verify_sync(audio, refined, cfo):
                hdr_start = refined + sw_len * self.symbol_len
                n_data = self._demod_header(audio, hdr_start, cfo)
                if n_data is not None and 0 < n_data <= self._max_n_data:
                    self._last_sync_conf = cand_conf
                    self._last_sync_full_match = (cand_match == sw_len)
                    if _dbg:
                        print(f"[FHSS blind_sync] found sync at sample {refined}, "
                              f"CFO={cfo:+.1f} Hz (trial={cfo_try:+.0f}), "
                              f"match={cand_match}/8, conf={cand_conf:.2f}, "
                              f"n_data={n_data}")
                    return refined, cfo

        return -1, 0.0

    # ========== timing refinement ==========

    def _refine_timing(self, audio: np.ndarray, beacon_end: int, cfo: float) -> int:
        """Find sync word start by correlating the known sync pattern.
        Returns sample position where sync word starts, or -1."""
        sw_len = len(self._sync_word)
        need = sw_len * self.symbol_len
        search = self.symbol_len * 4
        grain = max(1, self.symbol_len // 16)
        best_score, best_pos = -1.0, beacon_end

        for off in range(-search, search, grain):
            p = beacon_end + off
            if p < 0 or p + need > len(audio):
                continue
            score = 0.0
            for i, expected in enumerate(self._sync_word):
                pos = p + i * self.symbol_len
                ch = self._hop_seq[i]
                tone, conf, _ = self._tone_detect(audio, pos, ch, cfo)
                bit = 0 if tone <= 1 else 1
                if bit == expected:
                    score += 1.0 + conf
            if score > best_score:
                best_score, best_pos = score, p

        if best_pos < 0 or best_pos >= len(audio):
            return -1
        return best_pos

    # ========== sync word verification ==========

    def _verify_sync(self, audio: np.ndarray, start: int, cfo: float) -> bool:
        errors = 0
        total_conf = 0.0
        for i, expected in enumerate(self._sync_word):
            pos = start + i * self.symbol_len
            if pos + self.symbol_len > len(audio):
                return False
            ch = self._hop_seq[i]
            tone, conf, _ = self._tone_detect(audio, pos, ch, cfo)
            bit = 0 if tone <= 1 else 1
            if bit != expected:
                errors += 1
            total_conf += conf
        if errors > 2:
            return False
        return total_conf > 0.8

    # ========== header ==========

    def _demod_header(self, audio: np.ndarray, start: int, cfo: float,
                      require_unanimous: bool = False) -> Optional[int]:
        """Decode FEC-protected header using soft-decision LLR combining.

        Each repetition produces 26 symbols (52 coded bits via LLR).
        LLRs from available repetitions are summed, then Viterbi-decoded
        to recover 16-bit n_data + 4-bit CRC-4.
        Sets self._last_header_syms to the total header symbols used.
        """
        hop_off = len(self._sync_word)
        self._last_header_syms = self._header_syms
        self._last_header_reps = 0
        self._last_header_agree = 0

        combined_llr = [0.0] * _HDR_CODED_BITS
        rep_llrs: List[List[float]] = []

        for rep in range(self._header_repeat):
            base = rep * self._header_syms_base
            rep_llr: List[float] = []
            valid = True
            for i in range(self._header_syms_base):
                pos = start + (base + i) * self.symbol_len
                if pos + self.symbol_len > len(audio):
                    valid = False
                    break
                ch = self._hop_seq[hop_off + base + i]
                llr_pair, _ = self._tone_soft_llr(audio, pos, ch, cfo)
                rep_llr.extend(llr_pair)
            if not valid or len(rep_llr) < _HDR_CODED_BITS:
                continue
            for k in range(_HDR_CODED_BITS):
                combined_llr[k] += rep_llr[k]
            rep_llrs.append(rep_llr)

        reps_used = len(rep_llrs)
        if reps_used == 0:
            return None

        self._last_header_reps = reps_used
        if reps_used == 1:
            self._last_header_syms = self._header_syms_base

        n = self._header_llr_to_n(combined_llr)
        if n is None:
            return None

        # How many repetitions INDEPENDENTLY decode to the same n_data. The
        # summed-LLR decode above is protected only by CRC-4 (1/16 collision
        # odds per candidate), and _last_header_reps merely counts how many
        # repetitions were available for summing - on a full noise buffer
        # that is always all of them. Measured live (FHSS8 run): a noise
        # candidate decoded n_data=13351 from summed noise LLRs, counted as
        # "trusted", and bought an 864 s deaf wait. Genuine headers decode
        # identically per repetition; colliding twice on the same 16-bit
        # value does not happen by chance.
        agree = 0
        for rep_llr in rep_llrs:
            if self._header_llr_to_n(rep_llr) == n:
                agree += 1
        self._last_header_agree = agree
        return n

    def _header_llr_to_n(self, llr: List[float]) -> Optional[int]:
        """Viterbi-decode one header LLR set; CRC-4 and range checked."""
        decoded = _viterbi_decode_soft(llr, _HDR_INFO_BITS)
        if len(decoded) < _HDR_INFO_BITS:
            return None

        data_bits = decoded[:16]
        crc_rx = decoded[16:20]
        crc_exp = _header_crc4(data_bits)
        if crc_rx != crc_exp:
            return None

        n = 0
        for b in data_bits:
            n = (n << 1) | b
        if n <= 0 or n > 15984:
            return None
        return n

    # ========== FFT helpers ==========

    def _quick_mag(self, chunk: np.ndarray) -> np.ndarray:
        """Windowed FFT magnitude with zero-padding."""
        w = chunk[: self.symbol_len].astype(np.float32) * self._rx_window
        x = np.zeros(self._fft_size, dtype=np.float32)
        x[: self.symbol_len] = w
        return np.abs(np.fft.rfft(x)).astype(np.float32)

    def _energy_around(self, mag: np.ndarray, freq_hz: float, margin_hz: float) -> float:
        lo = max(0, int(round((freq_hz - margin_hz) / self._freq_res)))
        hi = min(len(mag), int(round((freq_hz + margin_hz) / self._freq_res)) + 1)
        return float(np.sum(mag[lo:hi]))

    def _band_energy(self, mag: np.ndarray, lo_hz: float, hi_hz: float) -> float:
        lo = max(0, int(round(lo_hz / self._freq_res)))
        hi = min(len(mag), int(round(hi_hz / self._freq_res)) + 1)
        return float(np.sum(mag[lo:hi]))

    # ========== Per-hop interference detection ==========

    def _detect_hop_interference(self, audio: np.ndarray, pos: int,
                                  channel: int, cfo: float = 0.0) -> float:
        """Measure out-of-tone-set energy ratio for a single hop.

        Returns the ratio of energy outside expected tones to energy on
        expected tones.  A high ratio (> threshold) indicates interference
        from signals not belonging to this FSK alphabet.
        """
        chunk = audio[pos: pos + self.symbol_len]
        if len(chunk) < self.symbol_len:
            return 0.0
        mag = self._quick_mag(chunk)
        ch_freq = self.channel_freqs[channel] + cfo
        half_span = (self.num_tones * self.tone_spacing) * 0.6
        total_e = self._energy_around(mag, ch_freq, half_span) + 1e-12
        tone_e = 0.0
        for off in self.tone_offsets:
            tone_e += self._energy_around(mag, ch_freq + off + cfo, self.tone_spacing * 0.35)
        tone_e = max(tone_e, 1e-12)
        return (total_e - tone_e) / tone_e

    # ========== RS outer code helpers ==========

    def _rs_encode_frame(self, frame_bytes: List[int]) -> List[int]:
        """RS outer encoding: split frame into blocks, add parity per block."""
        k = self._rs_outer_block_k
        nsym = self._rs_outer_nsym
        data = list(frame_bytes)
        out: List[int] = []
        for i in range(0, len(data), k):
            block = data[i:i + k]
            if len(block) < k:
                block = block + [0] * (k - len(block))
            encoded = rs_encode_msg(block, nsym)
            out.extend(encoded)
        return out

    def _rs_decode_frame(self, frame_bytes: List[int], orig_len: int,
                         byte_erasures: Optional[List[int]] = None) -> Optional[List[int]]:
        """RS outer decoding with erasure-aware correction.

        When byte_erasures is provided, erasure positions within each RS
        block are passed to rs_correct_msg_with_erasures() which can
        correct twice as many erasures as errors (2e + f <= nsym).
        Falls back to standard correction if erasure decode fails.
        """
        k = self._rs_outer_block_k
        nsym = self._rs_outer_nsym
        block_n = k + nsym
        data = list(frame_bytes)
        erase_set = set(byte_erasures) if byte_erasures else set()
        out: List[int] = []
        n_blocks = 0
        n_ok = 0
        for i in range(0, len(data), block_n):
            block = data[i:i + block_n]
            if len(block) < block_n:
                block = block + [0] * (block_n - len(block))
            n_blocks += 1

            block_erase = [p - i for p in erase_set
                           if i <= p < i + block_n]
            block_erase = [p for p in block_erase if 0 <= p < block_n]

            corrected = None
            if block_erase and len(block_erase) <= nsym:
                try:
                    corrected = rs_correct_msg_with_erasures(
                        block, nsym, block_erase)
                except Exception:
                    corrected = None

            if corrected is None:
                try:
                    corrected = rs_correct_msg(block, nsym)
                except Exception:
                    corrected = None

            if corrected is not None:
                out.extend(corrected[:k])
                n_ok += 1
            else:
                out.extend(block[:k])

        if n_blocks > 0 and n_ok < (n_blocks + 1) // 2:
            return None
        return out[:orig_len] if out else None

    # ========== Soft-decision LLR from M-FSK ==========

    def _tone_soft_llr(
        self, audio: np.ndarray, pos: int, channel: int, cfo: float = 0.0
    ) -> tuple:
        """Compute per-bit soft LLR from M-FSK matched filter scores.

        Returns (llr_list, confidence) where llr_list has bits_per_symbol
        entries (MSB first).  Positive LLR = bit more likely 0.
        """
        chunk = audio[pos: pos + self.symbol_len]
        if len(chunk) < self.symbol_len:
            return [0.0] * self.bits_per_symbol, 0.0

        x = chunk.astype(np.float64)
        refs = self._ref_matrix[channel]
        if abs(cfo) > 0.01:
            scores = np.abs(refs @ (x * self._get_cfo_shift(cfo)))
        else:
            scores = np.abs(refs @ x)

        s2 = scores ** 2
        total = float(np.sum(s2)) + 1e-12
        probs = s2 / total

        llr_bits: List[float] = []
        for b_idx in range(self.bits_per_symbol - 1, -1, -1):
            p0 = 0.0
            p1 = 0.0
            for tone_idx in range(self.num_tones):
                sym_val = self._gray_dec[tone_idx]
                bit = (sym_val >> b_idx) & 1
                if bit == 0:
                    p0 += probs[tone_idx]
                else:
                    p1 += probs[tone_idx]
            llr = float(np.log((p0 + 1e-10) / (p1 + 1e-10)))
            llr_clamp = max(-8.0, min(8.0, llr))
            llr_bits.append(llr_clamp)

        best = float(np.max(scores))
        second = float(np.partition(scores, -2)[-2]) if len(scores) > 1 else 0.0
        conf = (best - second) / (best + second + 1e-12)
        return llr_bits, float(conf)

    def _get_cfo_shift(self, cfo: float) -> np.ndarray:
        """Cached CFO frequency-shift vector (quantised to 0.1 Hz)."""
        key = round(cfo * 10)
        cached = self._cfo_shift_cache.get(key)
        if cached is not None:
            return cached
        if len(self._cfo_shift_cache) >= 64:
            self._cfo_shift_cache.clear()
        shift = np.exp(-2j * np.pi * (key / 10.0) * self._mf_t)
        self._cfo_shift_cache[key] = shift
        return shift

    def _tone_detect(
        self, audio: np.ndarray, pos: int, channel: int, cfo: float = 0.0
    ) -> tuple:
        """Detect M-FSK tone via precomputed reference matrix.
        Returns (tone_idx, conf, peak_ratio)."""
        chunk = audio[pos: pos + self.symbol_len]
        if len(chunk) < self.symbol_len:
            return 0, 0.0, 0.0
        x = chunk.astype(np.float64)
        refs = self._ref_matrix[channel]
        if abs(cfo) > 0.01:
            scores = np.abs(refs @ (x * self._get_cfo_shift(cfo)))
        else:
            scores = np.abs(refs @ x)
        ti = int(np.argmax(scores))
        best = scores[ti]
        second = float(np.partition(scores, -2)[-2]) if len(scores) > 1 else 0.0
        mean = float(np.mean(scores)) + 1e-12
        conf = (best - second) / (best + second + 1e-12)
        return ti, float(conf), float(best / mean)
