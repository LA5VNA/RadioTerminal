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
olivia_modem.py - fldigi-compatible Olivia 8/250 modem (TX/RX)

Goal: a bit/symbol chain compatible with fldigi's Olivia 8/250:
- 8 tones (BitsPerSymbol=3)
- 250 Hz bandwidth (tone spacing = 31.25 Hz)
- 31.25 baud (SymbolSepar=256 @ 8 kHz internal rate)
- Symbol window 512 samples, 50% overlap
- Gray coding + random ±90° phase shift per symbol (as fldigi/pj_mfsk)
- Walsh/FEC + scrambling in `olivia_fec.py`

Note:
- This Python implementation is a practical port of the critical parts
  (TX wave + FEC). RX here is a simple FFT-tuned detector; it is not as
  robust as fldigi's full block sync / CFO correction, but it uses the right
  tone plan and symbol parameters.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, List, Iterator

import numpy as np
import random
import math
import zlib
from collections import deque
import time
import copy

import config
from olivia_sync import OliviaSyncSystem, get_olivia_sync_system
from olivia_sync_tones import build_tx_pilot_8k, tx_pilot_duration_s, tx_pilot_enabled
from olivia_protocol import OliviaProtocol as _OliviaProtocol


def gray_encode(n: int) -> int:
    return (n ^ (n >> 1)) & 0xFF


def gray_decode(gray: int) -> int:
    b = gray & 0xFF
    b ^= (b >> 1)
    b ^= (b >> 2)
    b ^= (b >> 4)
    return b & 0xFF


@dataclass
class OliviaModeParams:
    tones: int = 8
    bandwidth_hz: float = 250.0
    internal_sr: float = 8000.0

    @property
    def bits_per_symbol(self) -> int:
        # tones is power of 2 (8 -> 3)
        return int(np.log2(self.tones))

    @property
    def symbol_len(self) -> int:
        # From fldigi pj_mfsk:
        # SymbolLen = 1 << (BitsPerSymbol + 7 - log2(BW/125))
        bw_div = int(round(self.bandwidth_hz / 125.0))
        bw_div = max(1, bw_div)
        bw_pow2 = 1 << int(np.floor(np.log2(bw_div)))
        log2_bw = int(np.log2(bw_pow2))
        return 1 << (self.bits_per_symbol + 7 - log2_bw)

    @property
    def symbol_separ(self) -> int:
        return self.symbol_len // 2

    @property
    def baud(self) -> float:
        return float(self.internal_sr) / float(self.symbol_separ)


class MFSKModulator:
    """
    Port of `MFSK_Modulator` from fldigi's `pj_mfsk.h` (for float output).
    """

    CARRIER_SEPAR = 2

    def __init__(self, symbol_len: int, first_carrier: int, bits_per_symbol: int, reverse: bool = False):
        self.SymbolLen = int(symbol_len)
        self.FirstCarrier = int(first_carrier)
        self.BitsPerSymbol = int(bits_per_symbol)
        self.Reverse = 1 if reverse else 0
        self.UseGrayCode = 1

        self.Carriers = 1 << self.BitsPerSymbol
        self.SymbolSepar = self.SymbolLen // 2
        self.WrapMask = self.SymbolLen - 1
        self.SymbolPhase = 0

        # Precompute cosine table
        n = np.arange(self.SymbolLen, dtype=np.float32)
        self.CosineTable = np.cos((2.0 * np.pi * n) / float(self.SymbolLen)).astype(np.float32)
        # Precompute the symbol shaping window used by fldigi: shape[t] = 1 - cos(2πt/N)
        self.ShapeTable = (1.0 - self.CosineTable).astype(np.float32, copy=False)
        # Time index for vectorized symbol synthesis
        self._t = np.arange(self.SymbolLen, dtype=np.int32)

        # Output ring buffer
        self.OutTap = np.zeros(self.SymbolLen, dtype=np.float32)
        self.TapPtr = 0

    def reset(self) -> None:
        self.OutTap.fill(0.0)
        self.TapPtr = 0
        self.SymbolPhase = 0

    def _add_symbol(self, freq: int, phase: int) -> None:
        # Vectorized equivalent of the fldigi overlap-add inner loop.
        #
        # Original loop:
        #   for t in range(SymbolLen):
        #       OutTap[TapPtr] += CosineTable[phase] * (1 - CosineTable[t])
        #       phase = (phase + freq) & WrapMask
        #       TapPtr = (TapPtr + 1) & WrapMask
        #
        # Note: after SymbolLen steps, TapPtr returns to its original position (power-of-two length),
        # so we do not need to update TapPtr here.
        t = self._t
        wrap = int(self.WrapMask)
        ph = int(phase)
        fr = int(freq)
        idx = (ph + fr * t) & wrap
        vals = (self.CosineTable[idx] * self.ShapeTable).astype(np.float32, copy=False)

        tp = int(self.TapPtr)
        n1 = int(self.SymbolLen - tp)
        if n1 >= int(self.SymbolLen):
            # tp == 0, contiguous
            self.OutTap += vals
        else:
            self.OutTap[tp:] += vals[:n1]
            self.OutTap[:tp] += vals[n1:]

    def send(self, symbol: int) -> None:
        s = int(symbol) & (self.Carriers - 1)
        if self.UseGrayCode:
            s = gray_encode(s) & (self.Carriers - 1)

        if self.Reverse == 1:
            rev_first = self.FirstCarrier - 2
            sym_freq = int(rev_first - self.CARRIER_SEPAR * s)
        else:
            sym_freq = int(self.FirstCarrier + self.CARRIER_SEPAR * s)

        # time shift for overlap-add
        ts = (self.SymbolSepar // 2) - (self.SymbolLen // 2)
        self.SymbolPhase = (self.SymbolPhase + sym_freq * ts) & self.WrapMask

        self._add_symbol(sym_freq, self.SymbolPhase)

        ts = (self.SymbolSepar // 2) + (self.SymbolLen // 2)
        self.SymbolPhase = (self.SymbolPhase + sym_freq * ts) & self.WrapMask

        # random ±90° phase shift per symbol
        phase_differ = self.SymbolLen // 4
        if random.getrandbits(1):
            phase_differ = -phase_differ
        self.SymbolPhase = (self.SymbolPhase + phase_differ) & self.WrapMask

    def output(self) -> np.ndarray:
        """
        Returns the next batch (SymbolSepar samples) and zeroes them in the ring.
        """
        out = np.empty(self.SymbolSepar, dtype=np.float32)
        for i in range(self.SymbolSepar):
            out[i] = self.OutTap[self.TapPtr]
            self.OutTap[self.TapPtr] = 0.0
            self.TapPtr = (self.TapPtr + 1) & self.WrapMask
        return out


class _StreamingPolyphaseUpsampler:
    """
    Streaming upsampler for the common Olivia TX path: 8 kHz -> 48 kHz (integer upsample).

    This avoids generating a huge full TX buffer before playback starts (which can add
    ~10-20 seconds of perceived "TX start" latency for longer Olivia texts).

    Implementation: causal polyphase FIR upsampler with preserved input state across chunks.
    """

    def __init__(self, in_sr: float, out_sr: float, taps_per_phase: int = 24) -> None:
        in_sr = float(in_sr)
        out_sr = float(out_sr)
        if in_sr <= 0 or out_sr <= 0:
            raise ValueError("in_sr/out_sr must be > 0")

        ratio = out_sr / in_sr
        up = int(round(ratio))
        if up <= 1 or abs(ratio - float(up)) > 1e-9:
            raise ValueError("Streaming upsampler requires integer upsample ratio > 1")

        self.in_sr = in_sr
        self.out_sr = out_sr
        self.up = up

        max_rate = up
        cutoff = 0.5 / float(max_rate)

        tpp = int(taps_per_phase)
        tpp = max(8, min(64, tpp))
        num_taps = tpp * max_rate * 2 + 1  # odd length
        half = num_taps // 2

        n = np.arange(-half, half + 1, dtype=np.float32)
        h = (2.0 * cutoff) * np.sinc(2.0 * cutoff * n)
        w = 0.5 - 0.5 * np.cos(
            2.0
            * np.pi
            * (np.arange(num_taps, dtype=np.float32) / float(num_taps - 1))
        )
        h = (h * w).astype(np.float32)
        h /= float(np.sum(h) + 1e-12)

        self._phases: list[np.ndarray] = []
        max_phase_len = 0
        for r in range(up):
            hr = h[r::up].astype(np.float32, copy=False)
            self._phases.append(hr)
            if hr.shape[0] > max_phase_len:
                max_phase_len = int(hr.shape[0])

        self._state_len = max(0, int(max_phase_len) - 1)
        self._state = np.zeros(self._state_len, dtype=np.float32)

    def reset(self) -> None:
        if self._state_len > 0:
            self._state.fill(0.0)

    def process(self, x: np.ndarray) -> np.ndarray:
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)

        if self._state_len > 0:
            x_ext = np.concatenate((self._state, x)).astype(np.float32, copy=False)
        else:
            x_ext = x

        out = np.zeros(int(x.shape[0]) * int(self.up), dtype=np.float32)
        base = int(self._state_len)
        end = base + int(x.shape[0])

        for r, hr in enumerate(self._phases):
            y_full = np.convolve(x_ext, hr, mode="full").astype(np.float32, copy=False)
            yr = y_full[base:end]  # aligned to input-sample timeline (causal)
            out[r:: self.up] = yr

        if self._state_len > 0:
            self._state = x_ext[-self._state_len :].astype(np.float32, copy=False)

        return out


class OliviaModem:
    _PRELOCK_LOOKAHEAD = 2  # later block windows compared before a pre-lock block is taken

    def __init__(self, protocol=None, config_obj=None, debug: bool = False, sync_system: Optional[OliviaSyncSystem] = None):
        if config_obj is None:
            raise ValueError("config_obj must be provided")
        if protocol is None:
            protocol = _OliviaProtocol()
        self.proto = protocol
        self.config = config_obj
        self.debug = bool(debug)

        self.ext_sr = float(config_obj.SAMPLE_RATE)
        self.int_sr = 8000.0  # fldigi internal

        self.mode = OliviaModeParams(
            tones=int(config_obj.OLIVIA_NUM_TONES),
            bandwidth_hz=float(
                config_obj.OLIVIA_BANDWIDTH_HZ
            ),
            internal_sr=self.int_sr,
        )

        if sync_system is None:
            sync_system = get_olivia_sync_system("Olivia", config_obj)
        self.sync_system = sync_system
        self.sync_system.sample_rate = self.int_sr
        self.sync_system.num_tones = self.mode.tones
        self.sync_system.bandwidth_hz = self.mode.bandwidth_hz

        self.symbol_len = int(self.mode.symbol_len)
        self.symbol_hop = int(self.mode.symbol_separ)
        self.bits_per_symbol = int(self.mode.bits_per_symbol)

        self.center_freq = float(config_obj.OLIVIA_CENTER_FREQ)
        self.reverse = bool(config_obj.OLIVIA_REVERSE)
        self.first_carrier_bin = 0
        # RX tone offset from the bin grid (Hz): set by an RSID retune (set_rx_freq
        # alone), 0 after set_center_freq(). See set_rx_freq.
        self._rx_tune_offset_hz = 0.0
        # TX side (v140): own centre and own copy of the tone plan; both are set in
        # set_tx_freq() (set_center_freq() at the end of __init__).
        self.tx_center_freq = self.center_freq
        self._tx_sync = self.sync_system

        # TX
        self.tx = None  # type: ignore[assignment]
        self._init_tx()

        # RX
        self.rx_window = np.hanning(self.symbol_len).astype(np.float32)
        self.rx_buffer = np.zeros(0, dtype=np.float32)
        self.rx_playhead = 0
        self.rx_sym_queue: List[int] = []
        self.rx_conf_queue: List[float] = []

        # RX robustness (CFO + timing)
        self.rx_cfo_hz = 0.0
        self._cfo_hist = deque(maxlen=int(config_obj.OLIVIA_RX_CFO_HISTORY))
        self._cfo_update_every = int(config_obj.OLIVIA_RX_CFO_UPDATE_EVERY)
        self._cfo_counter = 0

        self._timing_enable = bool(config_obj.OLIVIA_RX_TIMING_ENABLE)
        self._timing_search = int(config_obj.OLIVIA_RX_TIMING_SEARCH_SAMPLES)

        # Thresholds for block acceptance
        self._min_block_avg_conf = float(config_obj.OLIVIA_RX_MIN_BLOCK_AVG_CONF)
        self._min_block_printable_ratio = float(config_obj.OLIVIA_RX_MIN_BLOCK_PRINTABLE_RATIO)
        self._min_symbol_peak_ratio = float(config_obj.OLIVIA_RX_MIN_SYMBOL_PEAK_RATIO)
        # Walsh/FHT sync metric threshold (critical to avoid false locks on repetitive text)
        self._min_block_walsh_metric = float(config_obj.OLIVIA_RX_MIN_WALSH_METRIC)

        # FFT config (for demod + CFO estimation)
        self._rx_fft_size = int(config_obj.OLIVIA_RX_FFT_SIZE)
        self._rx_fft_size = max(self.symbol_len, self._rx_fft_size)
        self._rx_fft_freqs = np.fft.rfftfreq(self._rx_fft_size, d=1.0 / self.int_sr).astype(np.float32)

        # Sync callback (GUI indicator)
        self.sync_callback = None
        self._synced = False
        self.last_sync_score = 0.0
        self.last_sync_center_freq: float | None = None
        self._last_good_block_ts = 0.0
        self._last_sync_cb_ts = 0.0
        self._sync_hold_s = float(config_obj.OLIVIA_RX_SYNC_HOLD_S)
        self._sync_cb_min_interval_s = float(config_obj.OLIVIA_RX_SYNC_CB_MIN_INTERVAL_S)
        # "edge" = only on lock/unlock (default, least spam)
        # "periodic" = keep updating while locked as well (rate limited)
        self._sync_cb_mode = str(config_obj.OLIVIA_RX_SYNC_CB_MODE).strip().lower()
        # hysteresis: require several good blocks before locking
        self._sync_lock_blocks = max(1, int(config_obj.OLIVIA_RX_SYNC_LOCK_BLOCKS))
        self._sync_good_block_streak = 0
        self._phase_acquired = False
        self._pilot_snapped = False
        self._prelock_lookahead_wait = False  # a pre-lock block waits for later symbols
        self._prelock_emit_bytes: List[int] = []
        self._rx_pad_blocks_seen = 0
        self._rx_text_started = False
        self._rx_last_active_ts = 0.0
        # Audio time fed to RX (s); the RX timers use it, so a stalled thread cannot age a block.
        self._rx_clock_s = 0.0
        self._rx_decim_factor = 1
        self._rx_decim_taps = None
        self._rx_decim_state = None
        self._rx_decim_count = 0

        # 8-bit escape (fldigi style)
        self._esc_pending = False
        self.olivia_8bit = bool(config_obj.OLIVIA_8BIT_ENABLE)
        self._frame_rx_buf = bytearray()
        self._walsh_repair_prev: Optional[str] = None

        self._init_rx_resampler_state()
        self.set_center_freq(self.center_freq)

    def get_protocol(self):
        return self.proto

    @staticmethod
    def _trim_short_noise_prefix(data: List[int]) -> List[int]:
        if not data:
            return data
        sp = -1
        for i, b in enumerate(data[:12]):
            if (int(b) & 0xFF) == 32:
                sp = i
                break
        if not (0 < sp <= 10):
            return data
        tok = [int(x) & 0xFF for x in data[:sp]]
        tok_ascii = [t for t in tok if t < 128]
        has_upper = any(65 <= t <= 90 for t in tok_ascii)
        has_lower = any(97 <= t <= 122 for t in tok_ascii)
        has_punct = any((33 <= t <= 47) or (58 <= t <= 64) for t in tok_ascii)
        has_high = any(t >= 128 for t in tok)
        has_ctrl = any((t < 32) and (t not in (9, 10, 13, 32)) for t in tok)
        only_upper_digit_punct_or_high = all(
            ((65 <= t <= 90) or (48 <= t <= 57) or (33 <= t <= 47) or (58 <= t <= 64) or (t >= 128))
            for t in tok
        )
        noisy_token = (has_upper and (not has_lower) and has_punct and only_upper_digit_punct_or_high) or ((has_high or has_ctrl) and has_punct)
        if noisy_token:
            return data[sp + 1 :]
        return data

    @staticmethod
    def _merge_with_overlap(left: List[int], right: List[int], max_overlap: int = 64) -> List[int]:
        """
        Merge two byte lists and remove duplicated boundary caused by lock-transition
        (pre-lock buffered bytes + first locked block).
        """
        a = [int(x) & 0xFF for x in (left or [])]
        b = [int(x) & 0xFF for x in (right or [])]
        if not a:
            return b
        if not b:
            return a
        # Case 1: left is an exact prefix of right → right already contains left
        if len(a) <= len(b) and b[: len(a)] == a:
            return b
        # Case 2: left is a near-prefix of right (≥75% match within first len(a) bytes)
        if len(a) <= len(b):
            match_count = sum(1 for x, y in zip(a, b[: len(a)]) if x == y)
            if match_count >= max(1, int(len(a) * 0.75)):
                return b
        # Case 3: exact suffix-prefix overlap
        lim = min(len(a), len(b), max(1, int(max_overlap)))
        best = 0
        for k in range(lim, 0, -1):
            if a[-k:] == b[:k]:
                best = k
                break
        if best > 0:
            return a + b[best:]
        return a + b

    def _is_non_walsh_fec(self) -> bool:
        fec = getattr(self.proto, "fec_handler", None)
        return not getattr(fec, "is_walsh", False)

    def _non_walsh_frame_enabled(self) -> bool:
        # Hardcoded: non-Walsh frame wrapper is disabled regardless of config.
        return False

    @staticmethod
    def _wrap_non_walsh_frame(data_bytes: List[int]) -> List[int]:
        payload = bytes([int(b) & 0xFF for b in (data_bytes or [])])
        ln = f"{len(payload):05d}".encode("ascii")
        hex_payload = payload.hex().upper().encode("ascii")
        crc = f"{(zlib.crc32(payload) & 0xFFFF):04X}".encode("ascii")
        framed = b"~O~" + ln + b"|" + hex_payload + b"|" + crc + b"~E~"
        return [int(b) & 0xFF for b in framed]

    def _extract_non_walsh_frames(self, data_bytes: List[int]) -> List[int]:
        out: List[int] = []
        if data_bytes:
            self._frame_rx_buf.extend([(int(b) & 0xFF) for b in data_bytes])

        prefix = b"~O~"
        suffix = b"~E~"
        min_head = len(prefix) + 5 + 1

        while True:
            if len(self._frame_rx_buf) < min_head:
                break
            i = self._frame_rx_buf.find(prefix)
            if i < 0:
                # Keep tail in case prefix spans boundary.
                if len(self._frame_rx_buf) > (len(prefix) - 1):
                    self._frame_rx_buf = self._frame_rx_buf[-(len(prefix) - 1) :]
                break
            if i > 0:
                del self._frame_rx_buf[:i]
            if len(self._frame_rx_buf) < min_head:
                break
            ln_txt = bytes(self._frame_rx_buf[len(prefix) : len(prefix) + 5])
            if not ln_txt.isdigit():
                del self._frame_rx_buf[0]
                continue
            plen = int(ln_txt.decode("ascii"))
            sep1 = self._frame_rx_buf[len(prefix) + 5]
            payload_start = len(prefix) + 5 + 1
            payload_hex_len = int(plen * 2)
            total = len(prefix) + 5 + 1 + payload_hex_len + 1 + 4 + len(suffix)
            if len(self._frame_rx_buf) < total:
                break
            sep2 = self._frame_rx_buf[payload_start + payload_hex_len]
            suf = bytes(self._frame_rx_buf[total - len(suffix) : total])
            if sep1 != ord("|") or sep2 != ord("|") or suf != suffix:
                del self._frame_rx_buf[0]
                continue
            payload_hex = bytes(self._frame_rx_buf[payload_start : payload_start + payload_hex_len])
            try:
                payload = bytes.fromhex(payload_hex.decode("ascii"))
            except Exception:
                del self._frame_rx_buf[0]
                continue
            crc_txt = bytes(
                self._frame_rx_buf[
                    payload_start + payload_hex_len + 1 : payload_start + payload_hex_len + 1 + 4
                ]
            )
            try:
                got_crc = int(crc_txt.decode("ascii"), 16)
            except Exception:
                del self._frame_rx_buf[0]
                continue
            exp_crc = int(zlib.crc32(payload) & 0xFFFF)
            if got_crc != exp_crc:
                del self._frame_rx_buf[0]
                continue
            out.extend([int(b) & 0xFF for b in payload])
            del self._frame_rx_buf[:total]

        return out

    def _tx_pilot_enabled_for_fec(self) -> bool:
        """Pilot is global and FEC-independent."""
        return tx_pilot_enabled(self.config)

    def _build_tx_pilot_8k(self) -> np.ndarray:
        """
        Build fldigi-like 2-tone TX lead-in (low + high) at internal 8 kHz rate.

        This is prepended before actual Olivia symbols so it does not change the
        encoded symbol stream, only the transmitted audio start.
        """
        return build_tx_pilot_8k(
            config_obj=self.config,
            sync_system=self._tx_sync,
            center_freq=self.tx_center_freq,
            int_sr=self.int_sr,
        )

    @staticmethod
    def _resample_poly_fir(x: np.ndarray, in_sr: float, out_sr: float) -> np.ndarray:
        """
        Polyphase-like FIR resampler (windowed-sinc), dependency-free.

        Why: fldigi uses a proper rate converter with a low-pass filter.
        Linear interpolation produces spectral images and poorer tone orthogonality,
        which in turn causes systematic bit errors in some Olivia blocks.
        """
        x = np.asarray(x, dtype=np.float32)
        if x.size == 0:
            return x
        in_sr = float(in_sr)
        out_sr = float(out_sr)
        if in_sr <= 0 or out_sr <= 0:
            return x
        if abs(in_sr - out_sr) < 1e-9:
            return x

        # Rational approximation of sample-rate ratio
        # Keep denominators modest to avoid huge upsampling factors.
        # Typical cases are 48000<->8000 (ratio 6) or 44100<->8000 (~5.5125).
        from fractions import Fraction

        frac = Fraction(out_sr / in_sr).limit_denominator(640)
        up = int(frac.numerator)
        down = int(frac.denominator)
        if up <= 0 or down <= 0:
            return x

        # Reduce by gcd
        g = math.gcd(up, down)
        up //= g
        down //= g

        # Design low-pass FIR
        max_rate = max(up, down)
        # cutoff at Nyquist of the slower side (normalized to in_sr*up)
        # Equivalent to scipy.signal.resample_poly default-ish behavior.
        cutoff = 0.5 / float(max_rate)

        # Tap length: tradeoff quality vs CPU. Increase if you need even cleaner.
        taps_per_phase = int(config.OLIVIA_RESAMPLER_TAPS_PER_PHASE)
        taps_per_phase = max(8, min(64, taps_per_phase))
        num_taps = taps_per_phase * max_rate * 2 + 1  # odd length
        half = num_taps // 2

        n = np.arange(-half, half + 1, dtype=np.float32)
        # Windowed sinc lowpass
        h = (2.0 * cutoff) * np.sinc(2.0 * cutoff * n)
        # Hann window
        w = 0.5 - 0.5 * np.cos(2.0 * np.pi * (np.arange(num_taps, dtype=np.float32) / float(num_taps - 1)))
        h = (h * w).astype(np.float32)
        # Normalize for unity DC gain after upsampling
        h /= float(np.sum(h) + 1e-12)

        # Upsample by inserting zeros, then FIR, then downsample.
        # Note: This is not the most CPU-efficient polyphase implementation,
        # but it's robust and dependency-free for HF-rate streams.
        x_up = np.zeros(int(x.size) * up, dtype=np.float32)
        x_up[::up] = x
        y = np.convolve(x_up, h, mode="same").astype(np.float32)
        return y[::down].astype(np.float32)

    def _init_rx_resampler_state(self) -> None:
        """Initialize stateful RX resampler for common integer-decimation path."""
        self._rx_decim_factor = 1
        self._rx_decim_taps = None
        self._rx_decim_state = None
        self._rx_decim_count = 0

        if self.ext_sr <= self.int_sr:
            return
        ratio = float(self.ext_sr) / float(self.int_sr)
        if abs(ratio - round(ratio)) > 1e-9:
            return
        q = int(round(ratio))
        if q <= 1:
            return
        taps_per_phase = int(config.OLIVIA_RESAMPLER_TAPS_PER_PHASE)
        taps_per_phase = max(8, min(64, taps_per_phase))
        num_taps = taps_per_phase * q * 2 + 1
        half = num_taps // 2
        n = np.arange(-half, half + 1, dtype=np.float32)
        cutoff = 0.5 / float(q)
        h = (2.0 * cutoff) * np.sinc(2.0 * cutoff * n)
        w = 0.5 - 0.5 * np.cos(2.0 * np.pi * (np.arange(num_taps, dtype=np.float32) / float(num_taps - 1)))
        h = (h * w).astype(np.float32)
        h /= float(np.sum(h) + 1e-12)
        self._rx_decim_factor = int(q)
        self._rx_decim_taps = h
        self._rx_decim_state = np.zeros(int(num_taps - 1), dtype=np.float32)
        self._rx_decim_count = 0

    def _resample_rx_block(self, block: np.ndarray) -> np.ndarray:
        """
        Stateful RX resampling (ext_sr -> int_sr).
        Prevents chunk-boundary artifacts that break symbol timing/framing.
        """
        x = np.asarray(block, dtype=np.float32)
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)
        if self.ext_sr == self.int_sr:
            return x
        q = int(getattr(self, "_rx_decim_factor", 1) or 1)
        h = getattr(self, "_rx_decim_taps", None)
        st = getattr(self, "_rx_decim_state", None)
        if q > 1 and h is not None and st is not None and self.ext_sr > self.int_sr:
            x_ext = np.concatenate((st, x)).astype(np.float32, copy=False)
            y_full = np.convolve(x_ext, h, mode="valid").astype(np.float32, copy=False)
            start_mod = int(self._rx_decim_count % q)
            start = (-start_mod) % q
            y = y_full[start::q].astype(np.float32, copy=False)
            self._rx_decim_state = x_ext[-(len(h) - 1) :].astype(np.float32, copy=False)
            self._rx_decim_count += int(x.shape[0])
            return y
        # Fallback for non-integer or unusual sample-rate ratios.
        return self._resample(x, in_sr=self.ext_sr, out_sr=self.int_sr).astype(np.float32, copy=False)

    def _resample(self, x: np.ndarray, in_sr: float, out_sr: float) -> np.ndarray:
        """
        Wrapper to choose resampler implementation.
        """
        mode = str(self.config.OLIVIA_RESAMPLER).strip().lower()
        if mode in ("linear", "interp"):
            dur = len(x) / float(in_sr)
            out_len = int(round(dur * float(out_sr)))
            if out_len <= 0:
                return np.zeros(0, dtype=np.float32)
            x_old = np.linspace(0.0, dur, len(x), endpoint=False)
            x_new = np.linspace(0.0, dur, out_len, endpoint=False)
            return np.interp(x_new, x_old, x.astype(np.float32)).astype(np.float32)

        # Fast path: integer upsample (typically 8k -> 48k, ratio 6).
        # The old full-buffer FIR resampler (zero-stuff + large convolve) can take 10–20s
        # on longer Olivia texts and adds "TX start" latency if we have to fall back to
        # full-buffer playback. Here a streaming polyphase upsampler is used as well, for
        # the offline path, but it processes in chunks and returns one contiguous array.
        try:
            in_sr_f = float(in_sr)
            out_sr_f = float(out_sr)
            if in_sr_f > 0 and out_sr_f > in_sr_f:
                ratio = out_sr_f / in_sr_f
                if abs(ratio - round(ratio)) < 1e-9 and float(ratio) > 1.0:
                    up = int(round(ratio))
                    tpp = int(config.OLIVIA_RESAMPLER_TAPS_PER_PHASE)
                    upsampler = _StreamingPolyphaseUpsampler(in_sr_f, out_sr_f, taps_per_phase=tpp)
                    chunk_n = int(config.OLIVIA_RESAMPLE_CHUNK_8K)
                    if chunk_n < 256:
                        chunk_n = 256
                    parts: list[np.ndarray] = []
                    for i in range(0, int(x.shape[0]), int(chunk_n)):
                        parts.append(upsampler.process(x[i : i + chunk_n]))
                    if parts:
                        return np.concatenate(parts).astype(np.float32, copy=False)
                    return np.zeros(0, dtype=np.float32)
        except Exception:
            # fall back to robust FIR path
            pass

        # default: FIR-based resample
        return self._resample_poly_fir(x, in_sr=float(in_sr), out_sr=float(out_sr))

    def _init_tx(self) -> None:
        # first carrier computed in set_center_freq()
        self.tx = MFSKModulator(
            symbol_len=self.symbol_len,
            first_carrier=32,  # placeholder until set_center_freq()
            bits_per_symbol=self.bits_per_symbol,
            reverse=self.reverse,
        )

    def _log(self, tag: str, msg: str) -> None:
        if self.debug:
            print(f"[Olivia:{tag}] {msg}")

    def set_center_freq(self, freq_hz: float) -> None:
        """Move the receiver and the transmitter together (start-up, waterfall
        click, TX unlock). An RSID retune uses set_rx_freq alone (v140).
        The receiver stays on the TX bin grid here: no RX tone offset."""
        self.set_rx_freq(freq_hz)
        self._rx_tune_offset_hz = 0.0
        self.set_tx_freq(freq_hz)

    def set_rx_freq(self, f: float) -> None:
        """RX only: the receiver's expected-tone bin follows f; the TX bin stays.
        v140: the RSID retune path calls this, so a retune can never move the
        sender's tones away from the centre its own RSID announces.
        Step 13: the expected tones follow f exactly, not the nearest whole bin.
        The sender's tones sit at its canonical centre (effective_tx_freq) plus
        its dial offset, and the RSID estimate is good to ~1 Hz, so the receiver
        keeps f minus the canonical centre of its bin and adds it to every tone
        (_expected_tone_freqs). Snapping to the bin left up to half a bin
        (7.8 Hz at 8/250, 15.6 Hz at 16/1000) between the two."""
        self.center_freq = float(f)
        self.sync_system.center_freq = self.center_freq
        self.sync_system.reverse = self.reverse
        self.first_carrier_bin = int(self._calc_first_carrier_bin())
        bin_hz = float(self.int_sr) / float(self.symbol_len)
        tone_off = float(self.sync_system.get_first_tone_hz()) - self.center_freq
        canonical = (float(self.first_carrier_bin) - 0.5) * bin_hz - tone_off
        self._rx_tune_offset_hz = self.center_freq - canonical

        if self.debug:
            spacing = self.sync_system.get_tone_spacing_hz()
            first_tone = self.sync_system.get_first_tone_hz()
            baud = self.mode.baud
            self._log("FREQ", f"center={self.center_freq:.2f}Hz first_tone={first_tone:.2f}Hz "
                      f"spacing={spacing:.5f}Hz sym_len={self.symbol_len} hop={self.symbol_hop} baud={baud:.5f} "
                      f"first_carrier_bin={self.first_carrier_bin}")

    def set_tx_freq(self, f: float) -> None:
        """TX only: the modulator's FirstCarrier bin follows f; the receiver stays.
        The TX keeps its own copy of the tone plan (same tones and bandwidth,
        own centre) so the pilot and the bin come from the TX centre."""
        self.tx_center_freq = float(f)
        self._tx_sync = copy.copy(self.sync_system)
        self._tx_sync.center_freq = self.tx_center_freq
        self._tx_sync.reverse = self.reverse
        self.tx.FirstCarrier = int(self._calc_first_carrier_bin(self._tx_sync))
        self.tx.Reverse = 1 if self.reverse else 0
        self.tx.reset()
        if self.debug:
            self._log("FREQ", f"tx_center={self.tx_center_freq:.2f}Hz "
                      f"tx_first_carrier_bin={self.tx.FirstCarrier} "
                      f"effective_tx_freq={self.effective_tx_freq():.4f}Hz")

    def effective_tx_freq(self) -> float:
        """The centre the RSID announces: the canonical centre of the TX bin.

        The data tones sit on the 8000/symbol_len (15.625 Hz) FirstCarrier bin
        grid whatever centre variable produced them (int truncation, as fldigi).
        Announcing the variable itself put the RSID up to one bin away from the
        tones once an RSID retune had moved the variable (v140 grid defect).
        The canonical centre is the middle of the centre interval that
        truncates to tx.FirstCarrier: exactly 1500.0 for bin 89 at 8/250.
        """
        bin_hz = float(self.int_sr) / float(self.symbol_len)
        ft_mid = (float(self.tx.FirstCarrier) - 0.5) * bin_hz
        tone_off = float(self._tx_sync.get_first_tone_hz()) - float(self.tx_center_freq)
        return float(ft_mid - tone_off)

    def set_sync_callback(self, _cb):
        """
        Set the callback for sync status.

        For compatibility with the rest of RadioTerminal the signature is:
          callback(synced: bool, score: float, protocol: str, freq_hz: float|None)
        """
        self.sync_callback = _cb

    def _emit_sync(self, synced: bool, score: float, freq_hz: float | None) -> None:
        cb = self.sync_callback
        if cb is None:
            return
        now = time.time()
        # rate limit for periodic updates
        if self._sync_cb_mode == "periodic":
            if synced and (now - self._last_sync_cb_ts) < self._sync_cb_min_interval_s:
                return
        try:
            proto_name = self._current_rx_protocol_label() if synced else ""
            cb(bool(synced), float(score), proto_name, (None if freq_hz is None else float(freq_hz)))
        except Exception:
            pass
        self._last_sync_cb_ts = now

    def _current_rx_protocol_label(self) -> str:
        """Return label used by GUI sync indicator, e.g. 'Olivia 16/1000 WALSH'."""
        mode_tag = f"{self.mode.tones}/{int(self.mode.bandwidth_hz)}"
        fec = getattr(self.proto, "fec_handler", None)
        fec_name = str(getattr(fec, "name", "")).strip().upper() if fec else ""
        if fec_name:
            return f"Olivia {mode_tag}/{fec_name}"
        return f"Olivia {mode_tag}"

    def set_rx_lock(self, _l):
        pass

    def _calc_first_carrier_bin(self, sync_system=None) -> int:
        """
        Compute the fldigi-compatible FirstCarrier FFT bin.

        fldigi/pj_mfsk:
          FirstCarrier = ((SymbolLen/16) * FirstCarrierMultiplier) + 1
          FirstCarrierMultiplier = first_tone_hz / 500.0

        Some older or other `OliviaSyncSystem` variants lack the helper method,
        so this falls back to computing it directly.

        sync_system: the tone plan to read - the RX one by default, the TX's
        own copy when set_tx_freq() asks (v140 RX/TX split).
        """
        sym_len = int(self.symbol_len)
        ss = self.sync_system if sync_system is None else sync_system

        # 1) preferred: sync_system helper
        try:
            fn = getattr(ss, "firstcarrier_bin_index", None)
            if callable(fn):
                return int(fn(sym_len))
        except Exception:
            pass

        # 2) take the first tone frequency from sync_system when possible
        first_tone_hz: float | None = None
        try:
            fn = getattr(ss, "get_first_tone_hz", None)
            if callable(fn):
                first_tone_hz = float(fn())
        except Exception:
            first_tone_hz = None

        if first_tone_hz is None:
            try:
                fn = getattr(ss, "get_freqs", None)
                if callable(fn):
                    freqs = fn()
                    if freqs is not None and len(freqs) > 0:
                        first_tone_hz = float(freqs[0])
            except Exception:
                first_tone_hz = None

        # 3) Calculate tone plan locally if sync-system helpers are unavailable.
        if first_tone_hz is None:
            tones = float(self.mode.tones)
            bw = float(self.mode.bandwidth_hz)
            fc_offset = bw * (1.0 - 0.5 / tones) / 2.0
            centre = float(getattr(ss, "center_freq", self.center_freq))
            first_tone_hz = float(centre + fc_offset) if self.reverse else float(centre - fc_offset)

        return int((sym_len / 16.0) * (float(first_tone_hz) / 500.0) + 1.0)

    def _escape_encode_bytes(self, data_bytes: List[int]) -> List[int]:
        if self._is_non_walsh_fec():
            return [b & 0xFF for b in data_bytes]
        if not self.olivia_8bit:
            return [b & 0x7F for b in data_bytes]  # 7-bit (Walsh/fldigi compat)
        if not bool(self.config.OLIVIA_8BIT_USE_ESCAPE):
            return [b & 0xFF for b in data_bytes]
        out: List[int] = []
        for b in data_bytes:
            b &= 0xFF
            if b <= 0x7F:
                out.append(b)
            else:
                out.append(0x7F)
                out.append(b & 0x7F)
        return out

    def _escape_decode_byte(self, b: int) -> List[int]:
        b &= 0xFF
        if self._is_non_walsh_fec():
            return [b & 0xFF]
        if not self.olivia_8bit:
            return [b]
        if not bool(self.config.OLIVIA_8BIT_USE_ESCAPE):
            return [b & 0xFF]
        if self._esc_pending:
            self._esc_pending = False
            return [(b & 0x7F) | 0x80]
        if b == 0x7F:
            self._esc_pending = True
            return []
        return [b]

    def modulate(self, payload, fec_type: str = "") -> np.ndarray:
        # 1) input -> bytes
        if isinstance(payload, str):
            data_bytes = [ord(c) & 0xFF for c in payload]
        elif isinstance(payload, (bytes, bytearray)):
            data_bytes = [int(b) & 0xFF for b in payload]
        elif isinstance(payload, list):
            data_bytes = [int(b) & 0xFF for b in payload]
        else:
            data_bytes = []

        data_bytes = self._escape_encode_bytes(data_bytes)
        if self._non_walsh_frame_enabled():
            data_bytes = self._wrap_non_walsh_frame(data_bytes)

        fec = getattr(self.proto, "fec_handler", None)
        pad_blocks = int(getattr(fec, "tx_pad_blocks", 0))
        if pad_blocks > 0 and data_bytes:
            bpb = int(getattr(fec, "bytes_per_block", 3) or 3)
            pad_byte = int(getattr(fec, "tx_pad_byte", 0x00)) & 0xFF
            data_bytes = [pad_byte] * (pad_blocks * bpb) + data_bytes

        # 2) bytes -> symbols (0..7) via OliviaProtocol/FEC
        symbols = self.proto.encode(data_bytes)
        if not symbols:
            return np.zeros(0, dtype=np.float32)

        # 3) symbols -> audio @ 8k
        #
        # Important: the chosen FEC can expand a lot, so
        # building a Python list of "one chunk per symbol" and then np.concatenate()
        # gets slow and memory hungry. Preallocate a buffer and fill it as we go.
        hop = int(self.symbol_hop)  # SymbolSepar
        total_syms = int(len(symbols))
        total_hops = total_syms + 2  # +2 for overlap-add flush
        out_len_8k = int(total_hops) * int(hop)
        audio_8k = np.empty(out_len_8k, dtype=np.float32)
        w = 0
        for s in symbols:
            self.tx.send(int(s))
            chunk = self.tx.output()
            audio_8k[w : w + hop] = chunk
            w += hop

        # Flush the overlap-add tail (2 * SymbolSepar = SymbolLen)
        for _ in range(2):
            chunk = self.tx.output()
            audio_8k[w : w + hop] = chunk
            w += hop

        if w != out_len_8k:
            audio_8k = audio_8k[:w].astype(np.float32, copy=False)

        # Prepend fldigi-like 2-tone pilot lead-in (TX only)
        pilot_8k = self._build_tx_pilot_8k()
        if pilot_8k.size:
            audio_8k = np.concatenate((pilot_8k, audio_8k)).astype(np.float32, copy=False)

        # A short tail of silence lets RX catch the last block(s) before unlocking.
        post_s = float(self.config.OLIVIA_TX_POST_SILENCE_S)
        post_n = int(round(max(0.0, post_s) * float(self.int_sr)))
        if post_n > 0:
            audio_8k = np.concatenate((audio_8k, np.zeros(post_n, dtype=np.float32))).astype(np.float32, copy=False)

        # 4) volume + resampling to external sample rate
        tx_vol = float(self.config.OLIVIA_TX_VOLUME)
        audio_8k *= tx_vol

        if self.ext_sr == self.int_sr:
            return audio_8k

        audio_out = self._resample(audio_8k, in_sr=self.int_sr, out_sr=self.ext_sr)

        # Mild fade-in/out to reduce clicks and help some decoders lock faster
        fade_s = float(self.config.OLIVIA_TX_FADE_S)
        fade_n = int(round(fade_s * float(self.ext_sr)))
        if fade_n > 1 and audio_out.size > (fade_n * 2):
            win = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
            audio_out[:fade_n] *= win
            audio_out[-fade_n:] *= win[::-1]
        self._log("TX", f"payload={len(data_bytes)}B, symbols={len(symbols)}, "
                  f"audio_8k={w} samples, cf={self.tx_center_freq:.0f}Hz")
        return audio_out.astype(np.float32)

    def estimate_tx_seconds(self, payload) -> float:
        """
        Fast TX duration estimate (seconds) without generating full audio.

        The FEC can expand the payload a great deal, depending on which one is chosen.
        This is used by the GUI countdown and to avoid "start TX" latency caused by
        precomputing the entire buffer.
        """
        # 1) input -> bytes
        if isinstance(payload, str):
            data_bytes = [ord(c) & 0xFF for c in payload]
        elif isinstance(payload, (bytes, bytearray)):
            data_bytes = [int(b) & 0xFF for b in payload]
        elif isinstance(payload, list):
            data_bytes = [int(b) & 0xFF for b in payload]
        else:
            data_bytes = []

        data_bytes = self._escape_encode_bytes(data_bytes)
        if self._non_walsh_frame_enabled():
            data_bytes = self._wrap_non_walsh_frame(data_bytes)

        fec_tmp = getattr(self.proto, "fec_handler", None)
        pad_blocks = int(getattr(fec_tmp, "tx_pad_blocks", 0))
        if pad_blocks > 0 and data_bytes:
            bpb_tmp = int(getattr(fec_tmp, "bytes_per_block", 3) or 3)
            pad_byte = int(getattr(fec_tmp, "tx_pad_byte", 0x00)) & 0xFF
            data_bytes = [pad_byte] * (pad_blocks * bpb_tmp) + data_bytes

        bps = int(self.bits_per_symbol)
        if bps <= 0:
            return 0.0

        fec = getattr(self.proto, "fec_handler", None)
        bpb = int(getattr(fec, "bytes_per_block", bps) or bps)
        spb = int(getattr(fec, "symbols_per_block", 64) or 64)
        if bpb <= 0:
            bpb = bps
        if spb <= 0:
            spb = 64

        blocks = int(math.ceil(len(data_bytes) / float(bpb))) if data_bytes else 0
        total_symbols = int(blocks) * int(spb)

        # Each symbol yields SymbolSepar samples @ 8k, plus two extra hops to flush overlap-add.
        hops = int(total_symbols) + 2
        base_s = float(hops) * (float(self.symbol_hop) / float(self.int_sr))

        # Add pilot lead-in time (if enabled) to match modulate()
        if self._tx_pilot_enabled_for_fec():
            base_s += float(tx_pilot_duration_s(self.config))

        return base_s

    def modulate_iter(self, payload, fec_type: str = "") -> Iterator[np.ndarray]:
        """
        Streaming TX generator.

        Yields audio blocks at external sample rate (typically 48 kHz) to allow
        near-immediate TX start without precomputing the entire audio buffer.
        """
        # 1) input -> bytes
        if isinstance(payload, str):
            data_bytes = [ord(c) & 0xFF for c in payload]
        elif isinstance(payload, (bytes, bytearray)):
            data_bytes = [int(b) & 0xFF for b in payload]
        elif isinstance(payload, list):
            data_bytes = [int(b) & 0xFF for b in payload]
        else:
            data_bytes = []

        data_bytes = self._escape_encode_bytes(data_bytes)
        if self._non_walsh_frame_enabled():
            data_bytes = self._wrap_non_walsh_frame(data_bytes)

        fec_tmp = getattr(self.proto, "fec_handler", None)
        pad_blocks = int(getattr(fec_tmp, "tx_pad_blocks", 0))
        if pad_blocks > 0 and data_bytes:
            bpb_tmp = int(getattr(fec_tmp, "bytes_per_block", 3) or 3)
            pad_byte = int(getattr(fec_tmp, "tx_pad_byte", 0x00)) & 0xFF
            data_bytes = [pad_byte] * (pad_blocks * bpb_tmp) + data_bytes

        bps = int(self.bits_per_symbol)
        if bps <= 0:
            return

        fec = getattr(self.proto, "fec_handler", None)
        if fec is None:
            # Fallback: keep behavior, but lose streaming advantage
            full = self.modulate(payload, fec_type=fec_type)
            if full.size:
                yield full
            return

        # FEC block framing (bytes per block depends on selected FEC)
        bpb = int(getattr(fec, "bytes_per_block", bps) or bps)
        if bpb <= 0:
            bpb = bps

        # volume at 8k (matches offline path)
        tx_vol = float(self.config.OLIVIA_TX_VOLUME)

        # Streaming resampling:
        # Use a stateful causal FIR filter on the upsampled stream (x_up), chunk-by-chunk.
        #
        # Rationale:
        # - Avoids the long "precompute all audio" delay
        # - Preserves waveform integrity (only adds a tiny constant delay), which is safer
        #   for decode than an ad-hoc polyphase streaming implementation.
        use_stream_resample = (self.ext_sr != self.int_sr)
        up = down = 1
        if use_stream_resample:
            try:
                from fractions import Fraction
                frac = Fraction(float(self.ext_sr) / float(self.int_sr)).limit_denominator(640)
                up = int(frac.numerator)
                down = int(frac.denominator)
                if up <= 0 or down <= 0:
                    use_stream_resample = False
            except Exception:
                use_stream_resample = False
        h = None
        taps_len = 0
        xup_state = None  # type: ignore[assignment]
        xup_state_len = 0
        if use_stream_resample:
            try:
                import math as _math
                # Reduce by gcd
                g = _math.gcd(int(up), int(down))
                up //= g
                down //= g
                max_rate = max(int(up), int(down))
                cutoff = 0.5 / float(max_rate)

                tpp = int(config.OLIVIA_RESAMPLER_TAPS_PER_PHASE)
                tpp = max(8, min(64, tpp))
                taps_len = int(tpp) * int(max_rate) * 2 + 1
                half = taps_len // 2

                n = np.arange(-half, half + 1, dtype=np.float32)
                hh = (2.0 * cutoff) * np.sinc(2.0 * cutoff * n)
                ww = 0.5 - 0.5 * np.cos(
                    2.0
                    * np.pi
                    * (np.arange(taps_len, dtype=np.float32) / float(taps_len - 1))
                )
                hh = (hh * ww).astype(np.float32)
                hh /= float(np.sum(hh) + 1e-12)
                h = hh.astype(np.float32, copy=False)
                xup_state_len = max(0, int(taps_len) - 1)
                xup_state = np.zeros(int(xup_state_len), dtype=np.float32)
            except Exception:
                use_stream_resample = False
                h = None
                taps_len = 0
                xup_state = None
                xup_state_len = 0

        # Fade-in (click reduction). Fade-out is intentionally omitted in streaming mode.
        fade_s = float(self.config.OLIVIA_TX_FADE_S)
        fade_n = int(round(fade_s * float(self.ext_sr))) if self.ext_sr > 0 else 0
        fade_i = 0

        def apply_fade_in(y: np.ndarray) -> np.ndarray:
            nonlocal fade_i
            if fade_n > 1 and fade_i < fade_n and y.size > 0:
                n = min(int(fade_n - fade_i), int(y.size))
                ramp = np.linspace(
                    float(fade_i) / float(fade_n),
                    float(fade_i + n) / float(fade_n),
                    n,
                    endpoint=False,
                    dtype=np.float32,
                )
                y = y.astype(np.float32, copy=False)
                y[:n] *= ramp
                fade_i += n
            return y

        pending_8k = np.zeros(0, dtype=np.float32)

        # We resample in reasonably large blocks for efficiency and stable boundaries.
        block_len_in = int(self.config.OLIVIA_TX_STREAM_BLOCK_SAMPLES_8K)
        if block_len_in < 512:
            block_len_in = 512

        def emit_resampled_blocks(final_flush: bool = False, force: bool = False) -> Iterator[np.ndarray]:
            nonlocal pending_8k, xup_state
            if not use_stream_resample or h is None or xup_state is None:
                return

            if final_flush and xup_state_len > 0:
                import math as _math
                # Feed enough 8k zeros so the FIR can ring down smoothly.
                tail_in = int(_math.ceil(float(xup_state_len) / float(max(1, int(up)))))
                if tail_in > 0:
                    pending_8k = np.concatenate((pending_8k, np.zeros(int(tail_in), dtype=np.float32)))

            while True:
                if pending_8k.size <= 0:
                    break
                if (not final_flush) and (not force) and pending_8k.size < int(block_len_in):
                    break

                blk = int(min(int(block_len_in), int(pending_8k.size)))
                x_in = pending_8k[:blk].astype(np.float32, copy=False)

                # Upsample by inserting zeros
                x_up = np.zeros(int(x_in.size) * int(up), dtype=np.float32)
                x_up[:: int(up)] = x_in

                # Stateful causal FIR on x_up
                if xup_state_len > 0:
                    x_ext = np.concatenate((xup_state, x_up)).astype(np.float32, copy=False)
                else:
                    x_ext = x_up
                y_full = np.convolve(x_ext, h, mode="full").astype(np.float32, copy=False)
                y_ext = y_full[: x_ext.shape[0]]  # causal FIR output length == len(x_ext)
                y_chunk = y_ext[int(xup_state_len) : int(xup_state_len) + int(x_up.shape[0])]

                if xup_state_len > 0:
                    xup_state = x_ext[-xup_state_len:].astype(np.float32, copy=False)

                # Downsample
                y = y_chunk[:: int(down)].astype(np.float32, copy=False)
                y = apply_fade_in(y)
                if y.size:
                    yield y

                pending_8k = pending_8k[blk:].astype(np.float32, copy=False)

        # Pilot lead-in before data (streaming-safe)
        pilot_8k = self._build_tx_pilot_8k()
        if pilot_8k.size:
            pilot_8k = pilot_8k.astype(np.float32, copy=False) * tx_vol
            if self.ext_sr == self.int_sr:
                y = apply_fade_in(pilot_8k)
                if y.size:
                    yield y.astype(np.float32, copy=False)
            else:
                if use_stream_resample and h is not None:
                    pending_8k = np.concatenate((pending_8k, pilot_8k)).astype(np.float32, copy=False)
                    for seg in emit_resampled_blocks(final_flush=False, force=True):
                        yield seg.astype(np.float32, copy=False)
                else:
                    y = self._resample(pilot_8k, in_sr=self.int_sr, out_sr=self.ext_sr)
                    y = apply_fade_in(y)
                    if y.size:
                        yield y.astype(np.float32, copy=False)

        # Encode + modulate FEC blocks -> symbol stream
        for i in range(0, len(data_bytes), bpb):
            in_block = data_bytes[i : i + bpb]
            syms = fec.encode_bytes(in_block)
            if not syms:
                continue
            for s in syms:
                self.tx.send(int(s))
                chunk_8k = self.tx.output().astype(np.float32, copy=False)
                chunk_8k *= tx_vol

                if self.ext_sr == self.int_sr:
                    y = chunk_8k
                else:
                    if use_stream_resample and h is not None:
                        pending_8k = np.concatenate((pending_8k, chunk_8k)).astype(np.float32, copy=False)
                        for seg in emit_resampled_blocks(final_flush=False, force=False):
                            yield seg.astype(np.float32, copy=False)
                        continue
                    # Fallback: resample per-chunk (slower; may create edge effects, but used only if needed)
                    y = self._resample(chunk_8k, in_sr=self.int_sr, out_sr=self.ext_sr)

                y = apply_fade_in(y)
                if y.size:
                    yield y.astype(np.float32, copy=False)

        # Flush the overlap-add tail (2 * SymbolSepar = SymbolLen)
        for _ in range(2):
            chunk_8k = self.tx.output().astype(np.float32, copy=False)
            chunk_8k *= tx_vol
            if self.ext_sr == self.int_sr:
                y = chunk_8k
            else:
                if use_stream_resample and h is not None:
                    pending_8k = np.concatenate((pending_8k, chunk_8k)).astype(np.float32, copy=False)
                    for seg in emit_resampled_blocks(final_flush=False, force=False):
                        yield seg.astype(np.float32, copy=False)
                    continue
                y = self._resample(chunk_8k, in_sr=self.int_sr, out_sr=self.ext_sr)
            y = apply_fade_in(y)
            if y.size:
                yield y.astype(np.float32, copy=False)

        # Final flush for streaming resampler
        if use_stream_resample and h is not None:
            for seg in emit_resampled_blocks(final_flush=True):
                yield seg.astype(np.float32, copy=False)

    def _demod_symbol(self, chunk_8k: np.ndarray) -> int:
        """
        Simple FFT-tuned hard decoder for one symbol (512 samples).
        Returns the symbol in the BINARY domain (Gray decoded), 0..7.
        """
        w = chunk_8k * self.rx_window
        spec = np.fft.rfft(w)
        mags = np.abs(spec)

        # measure the energy in each tone bin
        base = int(self.first_carrier_bin)
        scores = np.zeros(self.mode.tones, dtype=np.float32)
        for i in range(self.mode.tones):
            bin_idx = base + (MFSKModulator.CARRIER_SEPAR * i)
            if 0 <= bin_idx < mags.shape[0]:
                # sum a little around the bin for robustness
                lo = max(0, bin_idx - 1)
                hi = min(mags.shape[0], bin_idx + 2)
                scores[i] = float(np.sum(mags[lo:hi]))

        tone_idx = int(np.argmax(scores))
        # Gray decode to the "real" symbol (bitmask)
        sym = gray_decode(tone_idx) & ((1 << self.bits_per_symbol) - 1)
        return int(sym)

    def _expected_tone_freqs(self) -> np.ndarray:
        # Use actual carrier-bin frequencies (matching TX exactly).
        # The sync-system returns *theoretical* tone positions that differ
        # from the bin-quantised frequencies the modulator actually transmits.
        # For Olivia 8/250 the offset is ~7.8 Hz — enough to push the RX
        # detection window off the true peak in a zero-padded FFT.
        # Plus the RSID retune's offset from the bin grid (step 13, set_rx_freq).
        if self.first_carrier_bin > 0:
            freq_per_bin = self.int_sr / float(self.symbol_len)
            return np.array(
                [
                    (self.first_carrier_bin + MFSKModulator.CARRIER_SEPAR * i)
                    * freq_per_bin + self._rx_tune_offset_hz
                    for i in range(self.mode.tones)
                ],
                dtype=np.float32,
            )
        return self.sync_system.get_freqs().astype(np.float32)

    def _estimate_cfo(self, chunk_8k: np.ndarray) -> Optional[float]:
        """
        Blind CFO estimate (Hz) by matching a tone comb against the spectrum.
        A practical variant that works well for Olivia 8/250.
        """
        if not bool(self.config.OLIVIA_RX_CFO_ENABLE):
            return None

        # Signal presence check
        rms = float(np.sqrt(np.mean(np.square(chunk_8k.astype(np.float32))))) + 1e-12
        squelch = float(self.config.SQUELCH_THRESHOLD)
        if rms < (squelch * 0.01):
            return None

        # Window + zero pad FFT
        w = chunk_8k[: self.symbol_len].astype(np.float32) * self.rx_window
        if self._rx_fft_size > self.symbol_len:
            x = np.zeros(self._rx_fft_size, dtype=np.float32)
            x[: self.symbol_len] = w
        else:
            x = w[: self._rx_fft_size]
        mag = np.abs(np.fft.rfft(x, n=self._rx_fft_size)).astype(np.float32)

        base_freqs = self._expected_tone_freqs()
        max_cfo = float(self.config.OLIVIA_RX_CFO_MAX_HZ)
        step = float(self.config.OLIVIA_RX_CFO_STEP_HZ)
        if step <= 0:
            step = 0.25

        test_cfos = np.arange(-max_cfo, max_cfo + 0.5 * step, step, dtype=np.float32)
        best_cfo = None
        best_score = -1.0
        second_score = -1.0

        # Use interpolation to avoid repeated argmin
        freqs_axis = self._rx_fft_freqs
        for cfo in test_cfos:
            f = base_freqs + float(cfo)
            # reject if outside axis
            if float(f[0]) < float(freqs_axis[0]) or float(f[-1]) > float(freqs_axis[-1]):
                continue
            score = float(np.interp(f, freqs_axis, mag).sum())
            if score > best_score:
                second_score = best_score
                best_score = score
                best_cfo = float(cfo)
            elif score > second_score:
                second_score = score

        if best_cfo is None:
            return None

        # Ambiguity guard
        if second_score > 0.0 and (best_score / second_score) < float(self.config.OLIVIA_RX_CFO_MIN_RATIO):
            return None

        return best_cfo

    def _demod_symbol_with_conf(self, chunk_8k: np.ndarray) -> tuple[int, float, float]:
        """
        FFT-based demodulation that returns:
        - symbol (binary domain 0..7, Gray decoded)
        - confidence 0..1
        - peak_ratio (best / mean)
        """
        w = chunk_8k[: self.symbol_len].astype(np.float32) * self.rx_window
        if self._rx_fft_size > self.symbol_len:
            x = np.zeros(self._rx_fft_size, dtype=np.float32)
            x[: self.symbol_len] = w
        else:
            x = w[: self._rx_fft_size]
        spec = np.fft.rfft(x, n=self._rx_fft_size)
        mag = np.abs(spec).astype(np.float32)

        freqs = self._expected_tone_freqs() + float(self.rx_cfo_hz)
        freq_res = float(self.int_sr) / float(self._rx_fft_size)
        scores = np.zeros(self.mode.tones, dtype=np.float32)
        for i, f in enumerate(freqs):
            bin_idx = int(round(float(f) / freq_res))
            lo = max(0, bin_idx - 2)
            hi = min(mag.shape[0], bin_idx + 3)
            scores[i] = float(np.sum(mag[lo:hi]))

        tone_idx = int(np.argmax(scores))
        best = float(scores[tone_idx])
        second = float(np.partition(scores, -2)[-2]) if scores.shape[0] > 1 else 0.0
        mean = float(np.mean(scores)) + 1e-12
        peak_ratio = best / mean

        conf = (best - second) / (best + second + 1e-12)
        if conf < 0.0:
            conf = 0.0
        elif conf > 1.0:
            conf = 1.0

        sym = gray_decode(tone_idx) & ((1 << self.bits_per_symbol) - 1)
        return int(sym), float(conf), float(peak_ratio)

    def _timing_adjusted_symbol(self) -> Optional[tuple[int, float, float]]:
        """
        Demod one symbol at rx_playhead, optionally adjusting the start by +/- timing_search.
        Returns (sym, conf, peak_ratio), or None when there are too few samples.
        """
        base = int(self.rx_playhead)
        N = int(self.symbol_len)
        if base < 0 or base + N > len(self.rx_buffer):
            return None

        if not self._timing_enable or self._timing_search <= 0:
            chunk = self.rx_buffer[base : base + N]
            sym, conf, pr = self._demod_symbol_with_conf(chunk)
            self.rx_playhead = base + self.symbol_hop
            return sym, conf, pr

        best_start = base
        best_sym, best_conf, best_pr = self._demod_symbol_with_conf(self.rx_buffer[base : base + N])
        best_score = (best_pr * 0.7) + (best_conf * 0.3)

        S = int(self._timing_search)
        for off in range(-S, S + 1):
            if off == 0:
                continue
            st = base + off
            if st < 0 or st + N > len(self.rx_buffer):
                continue
            sym, conf, pr = self._demod_symbol_with_conf(self.rx_buffer[st : st + N])
            score = (pr * 0.7) + (conf * 0.3)
            if score > best_score:
                best_score = score
                best_start = st
                best_sym, best_conf, best_pr = sym, conf, pr

        self.rx_playhead = best_start + self.symbol_hop
        return best_sym, best_conf, best_pr

    def _acquire_symbol_phase(self) -> bool:
        """
        Acquire initial symbol phase by searching full hop offset.
        This is critical when RX starts at arbitrary sample offset.
        """
        N = int(self.symbol_len)
        H = int(self.symbol_hop)
        if H <= 0:
            return False
        fec = getattr(self.proto, "fec_handler", None)
        spb = int(getattr(fec, "symbols_per_block", 0) or 0)
        need = N + (4 * H)
        if len(self.rx_buffer) < need:
            return False

        is_walsh_fec = bool(getattr(fec, "is_walsh", False))

        can_do_fec_refine = False
        if fec is not None and spb > 0:
            need_fec = N + (spb * H)
            if len(self.rx_buffer) >= need_fec:
                can_do_fec_refine = True
            elif not is_walsh_fec:
                return False

        # Anchor search near first non-silent region to avoid locking on leading silence.
        squelch = float(self.config.SQUELCH_THRESHOLD)
        thr = max(1e-8, squelch * 2.0)
        nz = np.nonzero(np.abs(self.rx_buffer) > thr)[0]
        base_anchor = int(nz[0]) if nz.size else 0
        if base_anchor < 0:
            base_anchor = 0
        if base_anchor > max(0, len(self.rx_buffer) - (N + H)):
            base_anchor = max(0, len(self.rx_buffer) - (N + H))

        coarse_scores: list[tuple[float, int]] = []
        for off in range(H):
            st0 = int(base_anchor + off)
            if st0 + N > len(self.rx_buffer):
                break
            total = 0.0
            count = 0
            for k in range(4):
                st = int(st0 + (k * H))
                if st < 0 or (st + N) > len(self.rx_buffer):
                    break
                _sym, conf, pr = self._demod_symbol_with_conf(self.rx_buffer[st : st + N])
                total += (float(pr) * 0.7) + (float(conf) * 0.3)
                count += 1
            if count <= 0:
                continue
            coarse_scores.append((total / float(count), int(st0)))

        if not coarse_scores:
            return False

        coarse_scores.sort(key=lambda x: x[0], reverse=True)
        top_candidates = coarse_scores[: min(12, len(coarse_scores))]

        best_start = int(top_candidates[0][1])
        best_tuple = (-1.0, -1.0)  # (reencode_ratio, coarse_score)
        if can_do_fec_refine:
            for coarse, st0 in top_candidates:
                if st0 + N + ((spb - 1) * H) > len(self.rx_buffer):
                    continue
                syms: List[int] = []
                confs: List[float] = []
                ok = True
                for i in range(spb):
                    st = int(st0 + (i * H))
                    if st < 0 or (st + N) > len(self.rx_buffer):
                        ok = False
                        break
                    s, c, _pr = self._demod_symbol_with_conf(self.rx_buffer[st : st + N])
                    syms.append(int(s))
                    confs.append(float(c))
                if not ok or not syms:
                    continue
                try:
                    dec = self.proto.decode(syms, conf=confs)
                except Exception:
                    dec = []
                rr = self._reencode_match_ratio(syms, dec)
                cand = (float(rr), float(coarse))
                if cand > best_tuple:
                    best_tuple = cand
                    best_start = int(st0)
        else:
            best_start = int(top_candidates[0][1])

        self.rx_playhead = int(best_start)
        self.rx_sym_queue = []
        self.rx_conf_queue = []
        self._phase_acquired = True
        return True

    # Symbol grid from the start tones (RX only, step 17). The TX pilot is 4 steady tones with
    # gaps and ends exactly at the first data symbol, so its position gives the data start.
    # Measured (step 17, out/margin_W*.jsonl): with a 256-sample window the true position
    # correlates >= 0.835 at -6 dB and 1.0 clean; the strongest false peak is the pilot's own
    # half repeat (lo-hi-lo-hi shifted two tones) at 0.575 clean. 0.7 sits between them.
    # A 64-sample window had no margin (0.546 true vs 0.548 false).
    _PILOT_WIN = 256          # envelope window, samples
    _PILOT_STEP = 32          # coarse search step, samples (1/8 symbol at 8/250)
    _PILOT_MIN_CORR = 0.7     # Pearson correlation of the two tone envelopes with the reference

    def _pilot_samples(self) -> int:
        return int(round(tx_pilot_duration_s(self.config) * float(self.int_sr)))

    def _pilot_envelopes(self, x: np.ndarray, tones) -> np.ndarray:
        """|moving sum| of x mixed down by each tone: shape (len(tones), len(x) - W + 1)."""
        W = self._PILOT_WIN
        n = np.arange(x.size, dtype=np.float64)
        out = []
        for f in tones:
            z = x.astype(np.float64) * np.exp(-2j * np.pi * float(f) / float(self.int_sr) * n)
            c = np.concatenate(([0.0 + 0.0j], np.cumsum(z)))
            out.append(np.abs(c[W:] - c[:-W]))
        return np.vstack(out)

    def _pilot_data_start(self) -> Optional[int]:
        """Index in rx_buffer of the first data sample, or None while the whole pilot is not
        in the buffer / the start tones do not correlate with the reference."""
        L = self._pilot_samples()
        H = int(self.symbol_hop)
        W, step = self._PILOT_WIN, self._PILOT_STEP
        if L <= 0 or H <= 0 or len(self.rx_buffer) < L + 4 * H:
            return None
        freqs = self._expected_tone_freqs() + float(self.rx_cfo_hz)
        tones = (float(freqs[0]), float(freqs[-1]))
        tpl = getattr(self, "_pilot_tpl", None)
        if tpl is None or tpl[0] != tones:
            ref = build_tx_pilot_8k(self.config, self.sync_system, self.center_freq, self.int_sr)
            if ref.size != L:
                return None
            k = np.arange(0, L - W + 1, step)
            v = self._pilot_envelopes(ref, tones)[:, k].ravel()
            v = v - v.mean()
            tpl = (tones, k, v / (np.linalg.norm(v) + 1e-12))
            self._pilot_tpl = tpl
        _tones, k, vref = tpl
        x = self.rx_buffer[-(L + 4 * H):]
        env = self._pilot_envelopes(x, tones)               # (2, len(x) - W + 1)

        def corr(shifts):
            idx = shifts[:, None] + k[None, :]
            m = np.concatenate((env[0][idx], env[1][idx]), axis=1)
            m = m - m.mean(axis=1, keepdims=True)
            return (m @ vref) / (np.linalg.norm(m, axis=1) + 1e-12)

        shifts = np.arange(0, 4 * H + 1, step)
        c = corr(shifts)
        b = int(np.argmax(c))
        interior = 0 < b < len(shifts) - 1
        if c[b] < self._PILOT_MIN_CORR or not interior:
            return None                                       # weak, or the pilot is not fully in
        fine = np.arange(max(0, shifts[b] - step), min(4 * H, shifts[b] + step) + 1, 4)
        s = int(fine[int(np.argmax(corr(fine)))])
        return len(self.rx_buffer) - x.size + s + L

    @staticmethod
    def _is_printable_byte(b: int, allow_high_bytes: bool = False) -> bool:
        b &= 0xFF
        if b in (9, 10, 13):
            return True
        if 32 <= b <= 126:
            return True
        if allow_high_bytes and 160 <= b <= 255:
            return True
        return False

    def _score_decoded_bytes(self, decoded_bytes: List[int]) -> float:
        if not decoded_bytes:
            return 0.0
        allow_high = bool(self.config.OLIVIA_RX_ALLOW_HIGH_BYTES)
        printable = 0
        total = 0
        for b in decoded_bytes:
            b &= 0xFF
            if b == 0:
                continue
            total += 1
            if self._is_printable_byte(b, allow_high_bytes=allow_high):
                printable += 1
        if total <= 0:
            return 0.0
        return float(printable) / float(total)

    def _score_ascii_bytes(self, decoded_bytes: List[int]) -> float:
        """Text-likeness metric for pre-lock and locked filtering.

        Accepts ASCII printable (32-126), common whitespace, and
        Latin-1 printable (160-255) when 8-bit mode is enabled.
        """
        if not decoded_bytes:
            return 0.0
        allow_high = bool(self.config.OLIVIA_RX_ALLOW_HIGH_BYTES)
        good = 0
        total = 0
        for b in decoded_bytes:
            v = int(b) & 0xFF
            if v == 0:
                continue
            total += 1
            if v in (9, 10, 13) or (32 <= v <= 126):
                good += 1
            elif allow_high and (160 <= v <= 255):
                good += 1
        if total <= 0:
            return 0.0
        return float(good) / float(total)

    def _is_walsh_olivia_mode(self, fec_name: str) -> bool:
        if str(fec_name).strip().lower() not in ("walsh", "olivia_walsh", "walsh_fec", "fec_walsh"):
            return False
        try:
            sname = str(getattr(self.sync_system, "get_name", lambda: "")()).strip().lower()
        except Exception:
            sname = ""
        return sname == "olivia"

    @staticmethod
    def _walsh_char_class(ch: str) -> str:
        if ("a" <= ch <= "z") or ("A" <= ch <= "Z"):
            return "L"
        if "0" <= ch <= "9":
            return "D"
        if ch == " ":
            return "S"
        if ch in ".,!?;:'\"-()/":
            return "P"
        if 32 <= ord(ch) <= 126:
            return "X"
        return "N"

    @classmethod
    def _walsh_trans_score(cls, prev_ch: Optional[str], ch: str) -> float:
        if prev_ch is None:
            return 0.0
        a = cls._walsh_char_class(prev_ch)
        b = cls._walsh_char_class(ch)
        score = 0.0
        if a == "L" and b == "L":
            score += 1.0
        if a == "L" and b == "S":
            score += 0.5
        if a == "S" and b == "L":
            score += 0.9
        if a == "D" and b == "D":
            score += 0.6
        if a == "X" and b == "X":
            score -= 0.4
        return score

    @staticmethod
    def _walsh_base_score(byte_val: int) -> float:
        b = int(byte_val) & 0xFF
        if b in (9, 10, 13):
            return 0.2
        if not (32 <= b <= 126):
            return -6.0
        ch = chr(b)
        if ch == " ":
            return 3.2
        if ("a" <= ch <= "z"):
            return 2.8
        if ("A" <= ch <= "Z"):
            return 2.3
        if "0" <= ch <= "9":
            return 1.2
        if ch in ".,!?;:'\"-()/":
            return 0.8
        if ch in "`|\\^~[]{}":
            return -1.2
        return -0.2

    def _repair_walsh_ambiguity_bytes(self, data: List[int]) -> List[int]:
        if not data:
            return data
        # Activate only on the known interop corruption signature.
        if not any((int(raw) & 0xFF) == 0x60 for raw in data):
            for raw in data:
                b = int(raw) & 0xFF
                if 32 <= b <= 126:
                    self._walsh_repair_prev = chr(b)
            return [int(v) & 0xFF for v in data]
        # Skip repair for already readable blocks to avoid harming clean links.
        rough = 0.0
        n = 0
        for raw in data:
            rough += self._walsh_base_score(int(raw) & 0xFF)
            n += 1
        if n > 0 and (rough / float(n)) >= 1.8:
            for raw in data:
                b = int(raw) & 0xFF
                if 32 <= b <= 126:
                    self._walsh_repair_prev = chr(b)
            return [int(v) & 0xFF for v in data]

        out: List[int] = []
        prev = self._walsh_repair_prev
        orig_score = 0.0
        rep_score = 0.0
        orig_prev = prev
        rep_prev = prev
        for raw in data:
            b0 = int(raw) & 0xFF
            b1 = b0 ^ 0x40

            s0 = self._walsh_base_score(b0)
            s1 = self._walsh_base_score(b1)
            if 32 <= b0 <= 126:
                s0 += self._walsh_trans_score(rep_prev, chr(b0))
            if 32 <= b1 <= 126:
                s1 += self._walsh_trans_score(rep_prev, chr(b1))

            if s1 > (s0 + 0.85):
                chosen = b1
            else:
                chosen = b0
            out.append(chosen)
            rep_score += max(s0, s1)
            if 32 <= chosen <= 126:
                rep_prev = chr(chosen)

            so = self._walsh_base_score(b0)
            if 32 <= b0 <= 126:
                so += self._walsh_trans_score(orig_prev, chr(b0))
                orig_prev = chr(b0)
            orig_score += so

        # Keep original stream unless repair is clearly better.
        if rep_score > (orig_score + 2.5):
            self._walsh_repair_prev = rep_prev
            return out
        self._walsh_repair_prev = orig_prev
        return [int(v) & 0xFF for v in data]

    def _reencode_match_ratio(self, blk_syms: List[int], decoded_raw: List[int]) -> float:
        """
        FEC-agnostic consistency check:
        decode -> re-encode and compare with received symbol block.
        Wrong block phase usually gives ~0.5 match; correct phase is much higher.
        """
        fec = getattr(self.proto, "fec_handler", None)
        if fec is None:
            return 0.0
        try:
            bpb = int(getattr(fec, "bytes_per_block", 0) or 0)
            if bpb <= 0:
                return 0.0
            src = [int(b) & 0xFF for b in (decoded_raw or [])][:bpb]
            if len(src) < bpb:
                src += [0] * (bpb - len(src))
            re = fec.encode_bytes(src)
            if not re:
                return 0.0
            n = min(len(re), len(blk_syms))
            if n <= 0:
                return 0.0
            eq = 0
            for i in range(n):
                if (int(re[i]) & 0xFF) == (int(blk_syms[i]) & 0xFF):
                    eq += 1
            return float(eq) / float(n)
        except Exception:
            return 0.0

    def _walsh_metric_for_block(self, blk_syms: List[int]) -> float:
        """
        Measure how Walsh-like a 64-symbol block is.

        At the correct block phase every "freq_bit" row gives an FHT spectrum with one strong peak.
        At the wrong phase, or on noise, the energy spreads out and peak/mean drops.

        Vectorized with cached scramble/rotation tables for speed.
        """
        spb = 64
        if len(blk_syms) < spb:
            return 0.0

        bps = int(self.bits_per_symbol)
        if bps <= 0:
            return 0.0

        cache = getattr(self, "_wm_cache", None)
        if cache is None:
            scramble_code = 0xE257E6D0291574EC
            n_shift = 13
            try:
                fec = getattr(self.proto, "fec_handler", None)
                params = getattr(fec, "params", None) if fec is not None else None
                if params is not None:
                    scramble_code = int(getattr(params, "scramble_code", scramble_code))
                    n_shift = int(getattr(params, "scramble_shift", n_shift))
            except Exception:
                pass

            code_wrap = spb - 1
            t_arr = np.arange(spb, dtype=np.int32)
            _rot = []
            _scr = []
            for fb in range(bps):
                _rot.append((fb + (t_arr % bps)) % bps)
                signs = np.ones(spb, dtype=np.float32)
                co = fb * n_shift
                for t in range(spb):
                    if (scramble_code >> ((co + t) & code_wrap)) & 1:
                        signs[t] = -1.0
                _scr.append(signs)
            self._wm_cache = (_rot, _scr)
            cache = self._wm_cache

        rotate_pos_list, scramble_signs_list = cache
        blk = np.array(blk_syms[:spb], dtype=np.int32)

        total_ratio = np.float32(0.0)
        for freq_bit in range(bps):
            bits = (blk >> rotate_pos_list[freq_bit]) & 1
            buf = np.where(bits, np.float32(-1.0), np.float32(1.0))
            buf *= scramble_signs_list[freq_bit]

            step = 1
            while step < spb:
                v = buf.reshape(-1, 2 * step)
                left = v[:, :step].copy()
                right = v[:, step:].copy()
                v[:, :step] = left + right
                v[:, step:] = left - right
                step <<= 1

            a = np.abs(buf)
            total_ratio += np.float32(np.max(a)) / (np.float32(np.mean(a)) + np.float32(1e-12))

        return float(total_ratio) / float(bps)

    def process_buffer(self, block: np.ndarray) -> str:
        """
        RX: audio in @ ext_sr (typically 48k) -> resample to 8k -> symbol demod -> FEC decode.
        """
        if block is None or len(block) == 0:
            return ""

        # Resample to 8k (stateful to avoid chunk-boundary artifacts).
        block_8k = self._resample_rx_block(block)
        self._rx_clock_s += block_8k.size / self.int_sr
        if block_8k.size:
            try:
                rms = float(np.sqrt(np.mean(np.square(block_8k.astype(np.float32)))))
            except Exception:
                rms = 0.0
            if rms > (float(self.config.SQUELCH_THRESHOLD) * 0.5):
                self._rx_last_active_ts = self._rx_clock_s

        self.rx_buffer = np.concatenate((self.rx_buffer, block_8k))

        out_txt = ""
        now = self._rx_clock_s

        if not self._phase_acquired:
            self._acquire_symbol_phase()

        # Pre-lock: once the sender's start tones are all in the buffer, put the playhead on
        # the data start they point at (the free-running clock above is uniform in
        # [-0.5, +0.5) symbol; late by > 0.35 symbol the first RS block was lost).
        if (not self._synced) and (not self._pilot_snapped):
            t = self._pilot_data_start()
            if t is not None:
                self._pilot_snapped = True
                self._log("SYNC", f"start tones found: data starts at buffer index {t} "
                                  f"(playhead {self.rx_playhead}); clock put on the sender's grid")
                self.rx_playhead = int(t)
                self.rx_sym_queue = []
                self.rx_conf_queue = []

        # process symbols via the playhead
        # rx_buffer is kept, and what has been consumed is trimmed off periodically.
        while self.rx_playhead + self.symbol_len <= len(self.rx_buffer):
            base_chunk = self.rx_buffer[self.rx_playhead : self.rx_playhead + self.symbol_len]

            # CFO update (periodic)
            self._cfo_counter += 1
            if (self._cfo_counter % self._cfo_update_every) == 0:
                new_cfo = self._estimate_cfo(base_chunk)
                if new_cfo is not None:
                    self._cfo_hist.append(float(new_cfo))
                    self.rx_cfo_hz = float(np.mean(self._cfo_hist))

            sym_tuple = self._timing_adjusted_symbol()
            if sym_tuple is None:
                break
            sym, conf, peak_ratio = sym_tuple

            # Do not drop symbols aggressively once locked; it can cut off the ending.
            # A pre-lock block waiting for its lookahead symbols takes weak ones too, so a
            # message that ends in digital silence still gets its last block decided.
            if (not self._synced) and (not self._prelock_lookahead_wait) and peak_ratio < self._min_symbol_peak_ratio and conf < (self._min_block_avg_conf * 0.75):
                # but let the playhead advance (timing_adjusted_symbol already did)
                continue

            self.rx_sym_queue.append(int(sym))
            self.rx_conf_queue.append(float(conf))

            # Sliding block sync: try to decode one FEC block once there are enough symbols
            fec = getattr(self.proto, "fec_handler", None)
            spb = int(getattr(fec, "symbols_per_block", 64) or 64)
            if spb <= 0:
                spb = 64

            # Bound the queues, but never below the block size of the chosen FEC.
            # DEEP/FEC with large blocks needs a bigger queue than the default.
            keep_cfg = int(self.config.OLIVIA_RX_QUEUE_KEEP)
            keep = max(int(spb * 2), keep_cfg)
            if len(self.rx_sym_queue) > keep:
                drop = len(self.rx_sym_queue) - keep
                self.rx_sym_queue = self.rx_sym_queue[drop:]
                self.rx_conf_queue = self.rx_conf_queue[drop:]

            while len(self.rx_sym_queue) >= spb:
                blk_syms = self.rx_sym_queue[:spb]
                blk_conf = self.rx_conf_queue[:spb]
                avg_conf = float(np.mean(blk_conf)) if blk_conf else 0.0

                min_block_conf = self._min_block_avg_conf if (not self._synced) else (self._min_block_avg_conf * 0.60)
                if avg_conf < min_block_conf:
                    # Not good enough: shift the phase by one symbol and try again
                    if not self._synced:
                        self._sync_good_block_streak = 0
                    self.rx_sym_queue = self.rx_sym_queue[1:]
                    self.rx_conf_queue = self.rx_conf_queue[1:]
                    continue

                # FEC-specific block metric (if available)
                metric_ok = True
                if fec is not None:
                    bm = getattr(fec, "block_metric", None)
                    if callable(bm):
                        try:
                            metric = float(bm(blk_syms, bits_per_symbol=self.bits_per_symbol))
                        except Exception:
                            metric = 0.0
                        try:
                            min_metric = float(getattr(fec, "min_block_metric", 0.0) or 0.0)
                        except Exception:
                            min_metric = 0.0
                        if metric < min_metric:
                            metric_ok = False
                    elif getattr(fec, "is_walsh", False) and spb == 64:
                        walsh_metric = self._walsh_metric_for_block(blk_syms)
                        if walsh_metric < self._min_block_walsh_metric:
                            metric_ok = False

                if not metric_ok:
                    if not self._synced:
                        self._sync_good_block_streak = 0
                        self._prelock_emit_bytes = []
                    self.rx_sym_queue = self.rx_sym_queue[1:]
                    self.rx_conf_queue = self.rx_conf_queue[1:]
                    continue

                try:
                    decoded = self.proto.decode(blk_syms, conf=blk_conf)
                except Exception:
                    decoded = []

                reenc_ratio = self._reencode_match_ratio(blk_syms, decoded)
                self._log("FEC", f"block decode: reenc={reenc_ratio:.3f} avg_conf={avg_conf:.3f}")
                min_reenc_base = float(self.config.OLIVIA_RX_MIN_REENCODE_MATCH)
                try:
                    if not self._synced:
                        min_reenc = float(getattr(fec, "min_reencode_match", min_reenc_base))
                    else:
                        min_reenc = float(getattr(fec, "min_reencode_match_locked", (min_reenc_base * 0.80)))
                except Exception:
                    min_reenc = min_reenc_base if (not self._synced) else (min_reenc_base * 0.80)
                if reenc_ratio < min_reenc:
                    if not self._synced:
                        self._sync_good_block_streak = 0
                        self._prelock_emit_bytes = []
                    self.rx_sym_queue = self.rx_sym_queue[1:]
                    self.rx_conf_queue = self.rx_conf_queue[1:]
                    continue

                # Pre-lock, the windows are tried oldest first, so a window that starts a
                # symbol or two before the real first block can pass the threshold by chance
                # and be taken before the right one is ever tried (8/250 BCH "En rolig":
                # 2 symbols early passes at 0.72 >= 0.66; 16/1000 POLAR 0.85 >= 0.80).
                # So an imperfect pre-lock window is only taken once the next
                # _PRELOCK_LOOKAHEAD windows have been decoded and none re-encodes better.
                # ponytail: lookahead 2 = the largest early start measured (step 10b).
                if (not self._synced) and reenc_ratio < 1.0:
                    if len(self.rx_sym_queue) < spb + self._PRELOCK_LOOKAHEAD:
                        self._prelock_lookahead_wait = True
                        break  # wait for the symbols the later windows need
                    self._prelock_lookahead_wait = False
                    best_k, best_r = 0, reenc_ratio
                    for k in range(1, self._PRELOCK_LOOKAHEAD + 1):
                        k_syms = self.rx_sym_queue[k:k + spb]
                        try:
                            k_dec = self.proto.decode(k_syms, conf=self.rx_conf_queue[k:k + spb])
                        except Exception:
                            k_dec = []
                        k_r = self._reencode_match_ratio(k_syms, k_dec)
                        if k_r > best_r:
                            best_k, best_r = k, k_r
                    if best_k:
                        self._log("FEC", f"pre-lock window +{best_k} re-encodes better: "
                                         f"{best_r:.3f} > {reenc_ratio:.3f}")
                        self.rx_sym_queue = self.rx_sym_queue[best_k:]
                        self.rx_conf_queue = self.rx_conf_queue[best_k:]
                        continue

                decoded_out: List[int] = []
                for b in decoded:
                    decoded_out.extend(self._escape_decode_byte(int(b)))

                try:
                    fec_name = str(getattr(fec, "name", "")).lower()
                except Exception:
                    fec_name = ""

                # Walsh blocks are 3-byte aligned and may include trailing NUL padding.
                # Trim only trailing NULs before printable scoring/output so short texts
                # (e.g. 1-2 chars) are not rejected by the printable-ratio gate.
                eval_bytes = list(decoded_out)
                if getattr(fec, "trim_trailing_nuls", False):
                    while eval_bytes and int(eval_bytes[-1]) == 0:
                        eval_bytes.pop()

                emit_bytes = eval_bytes
                if self._non_walsh_frame_enabled():
                    emit_bytes = self._extract_non_walsh_frames(decoded_out)
                    block_ok = True
                else:
                    _null_padblock_thr = float(getattr(fec, "null_padblock_reenc_min", 0.85))
                    _expected_pad = int(getattr(fec, "tx_pad_blocks", 0))
                    _pad_byte = int(getattr(fec, "tx_pad_byte", 0x00)) & 0xFF
                    _bytes_match_pad = (
                        (not eval_bytes)
                        or all((int(b) & 0xFF) == _pad_byte for b in eval_bytes)
                        or all((int(b) & 0xFF) == 0 for b in eval_bytes)
                    )
                    _pad_reenc_ok = (reenc_ratio >= _null_padblock_thr) or (
                        _pad_byte != 0 and _bytes_match_pad
                    )
                    _is_padblock = (
                        _pad_reenc_ok
                        and (self._rx_pad_blocks_seen < _expected_pad)
                        and _bytes_match_pad
                    )
                    if _is_padblock:
                        self._rx_pad_blocks_seen += 1
                        block_ok = True
                        emit_bytes = []
                    else:
                        pratio = self._score_decoded_bytes(eval_bytes)
                        block_ok = (pratio >= self._min_block_printable_ratio)
                    if (not _is_padblock) and getattr(fec, "ascii_guard", False):
                        ascii_ratio = self._score_ascii_bytes(eval_bytes)
                        if not self._synced:
                            min_ascii = float(getattr(fec, "prelock_ascii_min", 0.65))
                        else:
                            min_ascii = float(getattr(fec, "locked_ascii_min", 0.45))
                        if ascii_ratio < min_ascii:
                            block_ok = False

                if block_ok:
                    # Good block: consume spb and output the text
                    self.rx_sym_queue = self.rx_sym_queue[spb:]
                    self.rx_conf_queue = self.rx_conf_queue[spb:]
                    # Sync status: we have a good block
                    self._last_good_block_ts = self._rx_clock_s
                    self.last_sync_score = float(avg_conf)
                    self.last_sync_center_freq = float(self.center_freq)
                    actual_freq = float(self.center_freq + self.rx_cfo_hz)
                    newly_locked = False
                    required_lock_blocks = max(1, int(getattr(fec, "sync_lock_blocks", self._sync_lock_blocks)))

                    if not self._synced:
                        self._sync_good_block_streak += 1
                        if self._sync_good_block_streak >= required_lock_blocks:
                            self._synced = True
                            newly_locked = True
                            self._log("SYNC", f"LOCKED streak={self._sync_good_block_streak} "
                                      f"conf={self.last_sync_score:.3f} cf={self.center_freq:.0f}Hz")
                            self._emit_sync(True, self.last_sync_score, actual_freq)
                    else:
                        # already locked: periodic updates only
                        self._sync_good_block_streak = required_lock_blocks
                        if self._sync_cb_mode == "periodic":
                            self._emit_sync(True, self.last_sync_score, actual_freq)

                    if not (self._synced or newly_locked):
                        if emit_bytes and getattr(fec, "ascii_guard", False):
                            ascii_ratio = self._score_ascii_bytes(emit_bytes)
                            _pl_min = float(getattr(fec, "prelock_ascii_min", 0.65))
                            if ascii_ratio < _pl_min:
                                continue
                        if emit_bytes:
                            max_prelock = max(16, int(self.config.OLIVIA_RX_PRELOCK_BYTES_MAX))
                            self._prelock_emit_bytes.extend(emit_bytes)
                            if len(self._prelock_emit_bytes) > max_prelock:
                                self._prelock_emit_bytes = self._prelock_emit_bytes[-max_prelock:]
                        continue

                    if newly_locked and self._prelock_emit_bytes:
                        emit_bytes = self._merge_with_overlap(self._prelock_emit_bytes, emit_bytes, max_overlap=96)
                        if getattr(fec, "trim_noise_prefix", False):
                            emit_bytes = self._trim_short_noise_prefix(emit_bytes)
                        self._prelock_emit_bytes = []

                    treat_nul_as_space = bool(self.config.OLIVIA_RX_TREAT_NUL_AS_SPACE)
                    replace_ctrl_with_space = bool(self.config.OLIVIA_RX_REPLACE_CONTROL_WITH_SPACE)
                    if getattr(fec, "trim_noise_prefix", False):
                        emit_bytes = self._trim_short_noise_prefix(emit_bytes)
                    elif getattr(fec, "is_walsh", False):
                        emit_bytes = self._repair_walsh_ambiguity_bytes(emit_bytes)
                    for bb in emit_bytes:
                        b = int(bb) & 0xFF
                        if b == 0:
                            if treat_nul_as_space:
                                out_txt += " "
                            continue
                        if replace_ctrl_with_space and (b < 32) and (b not in (9, 10, 13)):
                            out_txt += " "
                            continue
                        if replace_ctrl_with_space and b == 127:
                            out_txt += " "
                            continue
                        try:
                            out_txt += chr(b)
                            if b not in (9, 10, 13, 32):
                                self._rx_text_started = True
                        except Exception:
                            out_txt += "?"
                    # continue with the next block (we are in sync now)
                    continue

                # bad block: shift the phase and try again
                if not self._synced:
                    self._sync_good_block_streak = 0
                    self._prelock_emit_bytes = []
                self.rx_sym_queue = self.rx_sym_queue[1:]
                self.rx_conf_queue = self.rx_conf_queue[1:]
# Trim rx_buffer when the playhead has run far ahead. Pre-lock keep the start tones
            # plus one symbol behind the playhead so _pilot_data_start can see the whole pilot;
            # locked, trim as before.
            keep = 0 if self._synced else int(self._pilot_samples() + self.symbol_len + 2 * self.symbol_hop)
            if self.rx_playhead > keep + (self.symbol_len * 8):
                self.rx_buffer = self.rx_buffer[self.rx_playhead - keep :]
                self.rx_playhead = keep

        # Tail flush: once the signal has gone quiet, retry the last blocks with softer thresholds.
        quiet_s = float(self.config.OLIVIA_RX_TAIL_QUIET_S)
        if self._synced and self._rx_last_active_ts > 0.0 and (now - self._rx_last_active_ts) >= quiet_s:
            fec = getattr(self.proto, "fec_handler", None)
            spb = int(getattr(fec, "symbols_per_block", 0) or 0)
            if spb > 0:
                tail_blocks = 0
                max_tail_blocks = max(1, int(getattr(fec, "tail_max_blocks", self.config.OLIVIA_RX_TAIL_MAX_BLOCKS)))
                while len(self.rx_sym_queue) >= spb:
                    if tail_blocks >= max_tail_blocks:
                        break
                    blk_syms = self.rx_sym_queue[:spb]
                    blk_conf = self.rx_conf_queue[:spb] if len(self.rx_conf_queue) >= spb else None
                    try:
                        decoded = self.proto.decode(blk_syms, conf=blk_conf)
                    except Exception:
                        decoded = []
                    reenc_ratio = self._reencode_match_ratio(blk_syms, decoded)
                    min_reenc_tail = float(getattr(fec, "tail_min_reencode_match",
                                                   getattr(fec, "min_reencode_match_tail",
                                                           self.config.OLIVIA_RX_TAIL_MIN_REENCODE_MATCH)))
                    if reenc_ratio < min_reenc_tail:
                        break
                    decoded_out: List[int] = []
                    for b in decoded:
                        decoded_out.extend(self._escape_decode_byte(int(b)))
                    _tail_ascii_min = getattr(fec, "tail_ascii_min", None)
                    if _tail_ascii_min is not None:
                        tail_ascii = self._score_ascii_bytes(decoded_out)
                        if tail_ascii < float(_tail_ascii_min):
                            break
                    tail_pr = self._score_decoded_bytes(decoded_out)
                    min_tail_pr = float(getattr(fec, "tail_min_printable_ratio",
                                                self.config.OLIVIA_RX_TAIL_MIN_PRINTABLE_RATIO))
                    if tail_pr < min_tail_pr:
                        break
                    self.rx_sym_queue = self.rx_sym_queue[spb:]
                    self.rx_conf_queue = self.rx_conf_queue[spb:]
                    tail_blocks += 1
                    if getattr(fec, "is_walsh", False):
                        decoded_out = self._repair_walsh_ambiguity_bytes(decoded_out)
                    for bb in decoded_out:
                        b = int(bb) & 0xFF
                        if b == 0:
                            out_txt += " "
                            continue
                        if (b < 32 and b not in (9, 10, 13)) or b == 127:
                            out_txt += " "
                            continue
                        try:
                            out_txt += chr(b)
                            if b not in (9, 10, 13, 32):
                                self._rx_text_started = True
                        except Exception:
                            out_txt += "?"

        # Sync timeout: release the lock when no good block has arrived for a while
        if self._synced:
            if self._last_good_block_ts <= 0.0 or (now - self._last_good_block_ts) > self._sync_hold_s:
                self._log("SYNC", f"UNLOCKED age={now - self._last_good_block_ts:.1f}s")
                self._synced = False
                self._sync_good_block_streak = 0
                self._rx_pad_blocks_seen = 0
                self.last_sync_score = 0.0
                # Drop stale data on unlock, so a re-lock does not start on rubbish.
                self.rx_sym_queue = []
                self.rx_conf_queue = []
                self._frame_rx_buf = bytearray()
                self._prelock_emit_bytes = []
                self._rx_text_started = False
                self._phase_acquired = False
                self._pilot_snapped = False
                self._prelock_lookahead_wait = False
                self._walsh_repair_prev = None
                self._emit_sync(False, 0.0, None)
        else:
            # not locked: if no good blocks lately, let the streak decay
            if self._last_good_block_ts <= 0.0 or (now - self._last_good_block_ts) > (self._sync_hold_s * 0.5):
                self._sync_good_block_streak = 0

        if out_txt:
            self._log("TEXT", f"+{len(out_txt)} chars")
        return out_txt

    def _reset(self) -> None:
        self._log("STATE", f"_reset() synced={getattr(self, '_synced', '?')}")
        self.tx.reset()
        self.rx_buffer = np.zeros(0, dtype=np.float32)
        self.rx_playhead = 0
        self.rx_sym_queue = []
        self.rx_conf_queue = []
        self.rx_cfo_hz = 0.0
        self._cfo_hist.clear()
        self._cfo_counter = 0
        self._esc_pending = False
        self._synced = False
        self.last_sync_score = 0.0
        self.last_sync_center_freq = None
        self._last_good_block_ts = 0.0
        self._last_sync_cb_ts = 0.0
        self._sync_good_block_streak = 0
        self._rx_pad_blocks_seen = 0
        self._phase_acquired = False
        self._pilot_snapped = False
        self._prelock_lookahead_wait = False
        self._frame_rx_buf = bytearray()
        self._prelock_emit_bytes = []
        self._rx_text_started = False
        self._walsh_repair_prev = None
        self._init_rx_resampler_state()
