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


from __future__ import annotations

import math
import threading
import time
import queue
from dataclasses import dataclass
from typing import Callable, Optional, Tuple, List

import numpy as np

try:
    import sounddevice as sd  # type: ignore
except Exception:
    sd = None

from scamp_protocol import (
    ScampProtocol,
    PROTOCOL_SCAMP_FSK, PROTOCOL_SCAMP_OOK, PROTOCOL_SCAMP_FSK_FAST,
    PROTOCOL_SCAMP_FSK_SLOW, PROTOCOL_SCAMP_OOK_SLOW, PROTOCOL_SCAMP_FSK_VSLW,
)

TWOPI = 2.0 * math.pi

DECAY_FUDGE_FACTOR = 0.999999999999  # same as scamp.cxx

MODE_TABLE = {
    "fsk": (PROTOCOL_SCAMP_FSK, True, 60, (0.5 * TWOPI) * 66.6666666),
    "ook": (PROTOCOL_SCAMP_OOK, False, 64, 0.0),
    "fsk-fast": (PROTOCOL_SCAMP_FSK_FAST, True, 24, (0.5 * TWOPI) * 166.6666666),
    "fsk-slow": (PROTOCOL_SCAMP_FSK_SLOW, True, 144, (0.5 * TWOPI) * 41.66666666),
    "ook-slow": (PROTOCOL_SCAMP_OOK_SLOW, False, 144, 0.0),
    "fsk-vslw": (PROTOCOL_SCAMP_FSK_VSLW, True, 288, (0.25 * TWOPI) * 41.66666666),
}

@dataclass
class AudioConfig:
    sample_rate: int = 48000
    center_freq_hz: float = 1500.0
    mode: str = "fsk"

    in_device: Optional[int] = None
    out_device: Optional[int] = None
    in_channels: int = 1
    out_channels: int = 1

    blocksize: int = 1536
    latency: Optional[str] = None  # e.g. "low"

class ScampHfModem:
    """
    DSP layer ported from scamp.cxx:
      - Sliding coherent correlators for mark/space (or carrier for OOK)
      - Calls ScampProtocol.decode_process() at SCAMP_SAMPLE_COUNT_CHECK_RATE equivalent.
      - Generates TX audio from 30-bit frames exactly like scamp::send_frame().
    """
    def __init__(self, cfg: AudioConfig) -> None:
        if cfg.mode not in MODE_TABLE:
            raise ValueError(f"Unknown --mode {cfg.mode!r}. Valid: {', '.join(MODE_TABLE.keys())}")

        self.cfg = cfg
        self.protocol_id, self.fsk_mode, base, shift_scale = MODE_TABLE[cfg.mode]

        sr = int(cfg.sample_rate)
        if sr <= 0:
            raise ValueError("sample_rate must be > 0")

        mul = sr // 2000
        if mul <= 0:
            raise ValueError("sample_rate must be >= 2000")

        self.circbuffer_samples = int(base * mul)
        if self.circbuffer_samples <= 0:
            raise ValueError("Invalid circbuffer_samples")

        # shift_freq is radians-per-sample offset from carrier to mark/space (±shift_freq)
        self.shift_freq = float(shift_scale) / float(sr)
        # phaseinc is carrier radians-per-sample (center frequency)
        self.phaseinc = float(cfg.center_freq_hz) * TWOPI / float(sr)

        # receiver "tick" rate: SCAMP_SAMPLE_COUNT_CHECK_RATE == 500
        self.sample_count_check = max(1, sr // 500)
        if cfg.mode == "fsk-vslw":
            self.sample_count_check *= 2

        self.transmit_scale = 1.0 / float(self.circbuffer_samples)

        # Sliding correlator buffers
        n = self.circbuffer_samples
        self._cb1_re = np.zeros(n, dtype=np.float64)
        self._cb1_im = np.zeros(n, dtype=np.float64)
        self._cb2_re = np.zeros(n, dtype=np.float64)
        self._cb2_im = np.zeros(n, dtype=np.float64)

        self._cb1_ac_re = 0.0
        self._cb1_ac_im = 0.0
        self._cb2_ac_re = 0.0
        self._cb2_ac_im = 0.0

        self._cb_head = 0
        self._sample_count = 0

        # Oscillators as complex phasors (avoid sin/cos per sample)
        self._carrier = 1.0 + 0.0j
        self._carrier_inc = complex(math.cos(self.phaseinc), math.sin(self.phaseinc))

        self._circ = 1.0 + 0.0j
        self._circ_inc = complex(math.cos(self.shift_freq), math.sin(self.shift_freq))

        # TX oscillator phase
        self._tx_phase = 0.0

        # Separate TX frequency (for TX lock feature)
        # None means TX follows RX (center_freq_hz)
        self._tx_freq_hz: Optional[float] = None

        # Protocol
        self.proto = ScampProtocol()
        self.proto.init(self.protocol_id)

    def reset_rx(self) -> None:
        n = self.circbuffer_samples
        self._cb1_re.fill(0.0)
        self._cb1_im.fill(0.0)
        self._cb2_re.fill(0.0)
        self._cb2_im.fill(0.0)
        self._cb1_ac_re = self._cb1_ac_im = 0.0
        self._cb2_ac_re = self._cb2_ac_im = 0.0
        self._cb_head = 0
        self._sample_count = 0
        self._carrier = 1.0 + 0.0j
        self._circ = 1.0 + 0.0j

    def set_resync_repeat(self, resync_frames: int, repeat_frames: int) -> None:
        self.proto.set_resync_repeat_frames(resync_frames, repeat_frames)
    
    def _apply_rx_freq(self) -> None:
        """Internal: retune the RX oscillator and clear the correlator buffers after a frequency change."""
        sr = int(self.cfg.sample_rate)
        self.phaseinc = float(self.cfg.center_freq_hz) * TWOPI / float(sr)
        self._carrier_inc = complex(math.cos(self.phaseinc), math.sin(self.phaseinc))
        # Clear the sliding correlators -- they hold energy from the old frequency
        # and would otherwise contaminate detection for many hundreds of samples.
        self._cb1_re.fill(0.0)
        self._cb1_im.fill(0.0)
        self._cb2_re.fill(0.0)
        self._cb2_im.fill(0.0)
        self._cb1_ac_re = self._cb1_ac_im = 0.0
        self._cb2_ac_re = self._cb2_ac_im = 0.0
        self._cb_head = 0
        # Reset the carrier phasor to unity so it starts cleanly on the new frequency
        self._carrier = 1.0 + 0.0j
        self._circ = 1.0 + 0.0j

    def set_center_freq(self, center_freq_hz: float) -> None:
        """Retune the centre frequency at runtime; sets both RX and TX unless TX is locked."""
        self.cfg.center_freq_hz = float(center_freq_hz)
        self._apply_rx_freq()
    
    def set_tx_freq(self, tx_freq_hz: Optional[float]) -> None:
        """Set the TX frequency separately from RX. None means TX follows RX."""
        self._tx_freq_hz = float(tx_freq_hz) if tx_freq_hz is not None else None

    def effective_tx_freq(self) -> float:
        """Frequency this modem actually transmits data at (TX follows RX/centre
        unless an explicit TX freq was set). The RSID MUST be generated at this same
        frequency so the RSID and the data are never announced on different centres."""
        return (self._tx_freq_hz if self._tx_freq_hz is not None
                else float(self.cfg.center_freq_hz))

    def set_rx_freq(self, rx_freq_hz: float) -> None:
        """Set the RX frequency separately from TX"""
        self.cfg.center_freq_hz = float(rx_freq_hz)
        self._apply_rx_freq()

    def process_audio_block(self, in_samples: np.ndarray) -> List[int]:
        """
        Process input audio samples (float32/float64, mono). Returns decoded bytes (0..255).
        """
        out_bytes: List[int] = []
        # Ensure 1D
        xs = in_samples.reshape(-1)
        for val in xs:
            v = float(val)

            if self.fsk_mode:
                ph1 = self._carrier * self._circ
                ph2 = self._carrier * self._circ.conjugate()

                buf_re = v * ph1.real
                buf_im = v * ph1.imag
                old_re = self._cb1_re[self._cb_head]
                old_im = self._cb1_im[self._cb_head]
                self._cb1_ac_re = (self._cb1_ac_re + buf_re - old_re) * DECAY_FUDGE_FACTOR
                self._cb1_ac_im = (self._cb1_ac_im + buf_im - old_im) * DECAY_FUDGE_FACTOR
                self._cb1_re[self._cb_head] = buf_re
                self._cb1_im[self._cb_head] = buf_im

                buf_re = v * ph2.real
                buf_im = v * ph2.imag
                old_re = self._cb2_re[self._cb_head]
                old_im = self._cb2_im[self._cb_head]
                self._cb2_ac_re = (self._cb2_ac_re + buf_re - old_re) * DECAY_FUDGE_FACTOR
                self._cb2_ac_im = (self._cb2_ac_im + buf_im - old_im) * DECAY_FUDGE_FACTOR
                self._cb2_re[self._cb_head] = buf_re
                self._cb2_im[self._cb_head] = buf_im

                # advance circ oscillator
                self._circ *= self._circ_inc
            else:
                ph = self._carrier
                buf_re = v * ph.real
                buf_im = v * ph.imag
                old_re = self._cb1_re[self._cb_head]
                old_im = self._cb1_im[self._cb_head]
                self._cb1_ac_re = (self._cb1_ac_re + buf_re - old_re) * DECAY_FUDGE_FACTOR
                self._cb1_ac_im = (self._cb1_ac_im + buf_im - old_im) * DECAY_FUDGE_FACTOR
                self._cb1_re[self._cb_head] = buf_re
                self._cb1_im[self._cb_head] = buf_im

            self._cb_head += 1
            if self._cb_head >= self.circbuffer_samples:
                self._cb_head = 0

            self._sample_count += 1
            if self._sample_count >= self.sample_count_check:
                self._sample_count = 0

                mag1 = math.hypot(self._cb1_ac_re, self._cb1_ac_im) * self.transmit_scale
                mag2 = 0.0
                if self.fsk_mode:
                    mag2 = math.hypot(self._cb2_ac_re, self._cb2_ac_im) * self.transmit_scale

                c1, c2 = self.proto.decode_process(mag1, mag2)
                if c1 != -1:
                    out_bytes.append(c1)
                if c2 != -1:
                    out_bytes.append(c2)

            # advance carrier oscillator
            self._carrier *= self._carrier_inc

            # normalize occasionally to avoid drift
            # (cheap renorm every 1024 samples)
            # done implicitly by complex multiplication; optional.

        return out_bytes

    def frames_to_audio(self, frames_30: List[int]) -> np.ndarray:
        """
        Convert list of 30-bit frames to TX audio samples (float32).
        Mirrors scamp::send_frame().
        """
        sr = float(self.cfg.sample_rate)
        nspb = int(self.circbuffer_samples)

        out = np.zeros(len(frames_30) * 30 * nspb, dtype=np.float32)
        out_i = 0

        # Use TX frequency if locked, otherwise use center_freq_hz
        tx_freq = self._tx_freq_hz if self._tx_freq_hz is not None else float(self.cfg.center_freq_hz)
        phaseinc = float(tx_freq) * TWOPI / sr
        shift = float(self.shift_freq)  # already radians per sample

        phase = float(self._tx_phase)

        for fr in frames_30:
            frame = int(fr) & 0x3FFFFFFF
            for _bitno in range(30):
                bitv = 1 if (frame & 0x20000000) != 0 else 0
                frame = ((frame << 1) & 0x3FFFFFFF)

                if self.fsk_mode:
                    freq = phaseinc + (shift if bitv else -shift)
                    for _ in range(nspb):
                        out[out_i] = math.sin(phase)
                        phase += freq
                        if phase > TWOPI:
                            phase -= TWOPI
                        out_i += 1
                else:
                    amp = 1.0 if bitv else 0.0
                    for _ in range(nspb):
                        out[out_i] = float(amp * math.sin(phase))
                        phase += phaseinc
                        if phase > TWOPI:
                            phase -= TWOPI
                        out_i += 1

        self._tx_phase = float(phase)
        return out

    def text_to_frames(self, text: str, append_cr: bool = False) -> List[int]:
        """
        Build frame sequence for a complete transmission: start + payload + EOT.
        """
        frames: List[int] = []
        payload = text
        if append_cr and (not payload.endswith("\r")):
            payload += "\r"

        for ch in payload:
            frames.extend(self.proto.send_char(ord(ch), max_frames=100))

        frames.extend(self.proto.send_char(-1, max_frames=100))
        return frames


class AudioDuplexEngine:
    """
    Full duplex audio engine:
      - Continuous RX decode from input
      - TX by queuing generated audio into output
      - Optional gating RX while TX
    """
    def __init__(
        self,
        modem: ScampHfModem,
        on_rx_bytes: Callable[[List[int]], None],
        rx_while_tx: bool = False,
        on_rx_audio: Optional[Callable[[np.ndarray], None]] = None,
        on_tx_peak: Optional[Callable[[float], None]] = None,
    ) -> None:
        if sd is None:
            raise RuntimeError("sounddevice is not available. Install it with: pip install sounddevice")
        self.modem = modem
        self.on_rx_bytes = on_rx_bytes
        self.rx_while_tx = rx_while_tx
        self.on_rx_audio = on_rx_audio
        # Called from _fill_out with max|block| AFTER the master TX scale (v162,
        # feeds the GUI 'Peak out' meter; None = no report).
        self.on_tx_peak = on_tx_peak
        self._mute_rx = False

        self._q: "queue.Queue[np.ndarray]" = queue.Queue()
        self._cur: Optional[np.ndarray] = None
        self._off: int = 0

        self._lock = threading.Lock()
        self._tx_running = False
        self._stop = threading.Event()
        self._signal_polarity = 1.0
        # Live master TX output scale (0..1), applied per-block in _fill_out so the
        # GUI level slider takes effect in real time DURING a transmission, even
        # though the audio buffer was queued whole. Updated via set_tx_scale().
        self._tx_scale = 1.0

        # Prefer a single full-duplex stream, but fall back to separate streams on Windows
        # when PortAudio rejects certain input/output device combinations (PaErrorCode -9993).
        self.stream: Optional[sd.Stream] = None
        self.in_stream: Optional[sd.InputStream] = None
        self.out_stream: Optional[sd.OutputStream] = None

    def start(self, cfg: AudioConfig) -> None:
        dev = None
        if cfg.in_device is not None or cfg.out_device is not None:
            dev = (cfg.in_device, cfg.out_device)

        # 1) Try a single duplex stream first (lowest latency / simplest).
        try:
            self.stream = sd.Stream(
                samplerate=cfg.sample_rate,
                blocksize=cfg.blocksize,
                dtype="float32",
                device=dev,
                channels=(cfg.in_channels, cfg.out_channels),
                latency=cfg.latency,
                callback=self._callback,
            )
            self.stream.start()
            return
        except Exception as e:
            # 2) Fallback: open separate input/output streams.
            # This avoids "Illegal combination of I/O devices" on some Windows setups.
            msg = str(e)
            if ("Illegal combination of I/O devices" not in msg) and ("PaErrorCode=-9993" not in msg):
                raise

        # If we get here, duplex failed with -9993: use split streams.
        self.stream = None
        self.in_stream = sd.InputStream(
            samplerate=cfg.sample_rate,
            blocksize=cfg.blocksize,
            dtype="float32",
            device=cfg.in_device,
            channels=cfg.in_channels,
            latency=cfg.latency,
            callback=self._in_callback,
        )
        self.out_stream = sd.OutputStream(
            samplerate=cfg.sample_rate,
            blocksize=cfg.blocksize,
            dtype="float32",
            device=cfg.out_device,
            channels=cfg.out_channels,
            latency=cfg.latency,
            callback=self._out_callback,
        )
        self.in_stream.start()
        self.out_stream.start()

    def stop(self) -> None:
        self._stop.set()
        if self.stream is not None:
            try:
                self.stream.stop()
            finally:
                self.stream.close()
        self.stream = None
        if self.in_stream is not None:
            try:
                self.in_stream.stop()
            finally:
                self.in_stream.close()
        self.in_stream = None
        if self.out_stream is not None:
            try:
                self.out_stream.stop()
            finally:
                self.out_stream.close()
        self.out_stream = None

    def enqueue_tx(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        # Avoid a race where wait_tx_done() is entered before the audio callback
        # has pulled any data from the queue (tx_running would still be False).
        # Mark TX as running as soon as we have queued audio.
        with self._lock:
            self._tx_running = True
        self._q.put(samples.astype(np.float32, copy=False))

    def set_signal_polarity(self, inverted: bool) -> None:
        """Invert both RX and TX sample polarity when enabled."""
        self._signal_polarity = -1.0 if bool(inverted) else 1.0

    def set_tx_scale(self, scale: float) -> None:
        """Set live master TX output scale (0..1), applied per-block in _fill_out.
        Lets the GUI level slider change TX amplitude in real time during a
        transmission. Plain float write; read in the audio callback."""
        try:
            self._tx_scale = max(0.0, min(1.0, float(scale)))
        except (TypeError, ValueError):
            pass

    def tx_running(self) -> bool:
        with self._lock:
            return self._tx_running

    def wait_tx_done(self, poll: float = 0.02) -> None:
        # Wait until the queue is drained AND the callback reports TX finished.
        # This prevents PTT from dropping before the first callback cycle.
        while not self._stop.is_set():
            with self._lock:
                running = self._tx_running
                cur_has_data = (self._cur is not None) and (self._off < int(self._cur.shape[0]))
            if (not running) and self._q.empty() and (not cur_has_data):
                return
            time.sleep(poll)

    def abort_tx(self) -> None:
        """Flush the TX queue and stop transmitting immediately."""
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._cur = None
            self._off = 0
            self._tx_running = False

    def _process_in(self, indata) -> None:
        try:
            if indata is not None and getattr(indata, "size", 0) > 0:
                if self.on_rx_audio is not None:
                    try:
                        self.on_rx_audio(indata)
                    except Exception:
                        pass
                if self._mute_rx:
                    return
                if self.rx_while_tx or (not self.tx_running()):
                    mono = indata[:, 0] * self._signal_polarity
                    rx_bytes = self.modem.process_audio_block(mono)
                    if rx_bytes:
                        self.on_rx_bytes(rx_bytes)
        except Exception:
            # never raise in callback
            pass

    def _fill_out(self, outdata, frames: int) -> None:
        out = outdata[:, 0]
        out.fill(0.0)
        filled = 0
        try:
            while filled < frames:
                if self._cur is None or self._off >= self._cur.shape[0]:
                    try:
                        self._cur = self._q.get_nowait()
                        self._off = 0
                    except queue.Empty:
                        self._cur = None
                        break

                take = min(frames - filled, int(self._cur.shape[0] - self._off))
                out[filled:filled + take] = self._cur[self._off:self._off + take]
                self._off += take
                filled += take

            if self._signal_polarity < 0.0 and filled > 0:
                out[:filled] *= -1.0

            # Live master TX scale — applied here (per audio block) so the GUI
            # slider regulates amplitude in real time during a transmission.
            if filled > 0:
                s = self._tx_scale
                if s != 1.0:
                    out[:filled] *= s
                if self.on_tx_peak is not None:
                    try:
                        self.on_tx_peak(float(np.max(np.abs(out[:filled]))))
                    except Exception:
                        pass

            running = (filled > 0) or (self._cur is not None) or (not self._q.empty())
            with self._lock:
                self._tx_running = bool(running)
        except Exception:
            with self._lock:
                self._tx_running = False
            return

    def _callback(self, indata, outdata, frames, time_info, status) -> None:
        self._process_in(indata)
        self._fill_out(outdata, int(frames))

    def _in_callback(self, indata, frames, time_info, status) -> None:
        self._process_in(indata)

    def _out_callback(self, outdata, frames, time_info, status) -> None:
        self._fill_out(outdata, int(frames))
