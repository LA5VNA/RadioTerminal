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

"""rt_wav.py - WAV recording subsystem extracted from RadioTerminal.py.

Pilot for the staged decomposition of the RadioTerminalGui "god class": this
module owns all WAV *recording* state and logic as a self-contained unit.

Decoupling contract
-------------------
WavController never imports RadioTerminal and never touches the GUI directly.
It reaches the rest of the application ONLY through the small ``ctx`` object
passed to __init__ (implemented by RadioTerminalGui._WavCtx). Because that is
the entire outward surface, a change inside this file cannot break any other
subsystem except through the documented interface below:

    ctx.is_self_transmitting() -> bool     # skip RX capture while we transmit
    ctx.any_modem_running()    -> bool     # at least one modem is active
    ctx.active_sample_rate()   -> float    # sample rate of the running modem
    ctx.status(text)           -> None     # append a line to the RX pane
    ctx.rebuild_menu()         -> None     # refresh menubar (rec indicator)
    ctx.ask_save_path(title)   -> str      # save dialog; "" if cancelled
    ctx.show_info(title, msg)  -> None
    ctx.show_warning(title, msg) -> None
    ctx.show_error(title, msg) -> None

(WAV *playback* / offline decode is intentionally NOT part of this unit yet -
it is coupled to every modem's input queue and stays in the GUI behind a
callback. That coupling is exactly what this pilot's narrow interface isolates
the recording path from.)

Designed and developed by Steinar Aanesland (LA5VNA) in collaboration with
Claude (Anthropic). Ported from open-source DSP principles.
"""
from __future__ import annotations

import os
import threading
import wave
from typing import List, Optional

import numpy as np


class WavController:
    """Owns WAV recording state and logic; talks to the app only via ``ctx``."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._recording = False
        self._record_tx_enabled = True
        self._lock = threading.Lock()
        self._buffers: List[np.ndarray] = []
        self._record_sr: float = 48000.0
        self._sample_count: int = 0

    @property
    def recording(self) -> bool:
        """Read-only view exposed to the GUI (read by every RX audio callback)."""
        return self._recording

    @property
    def sample_count(self) -> int:
        """Total samples captured so far — the current position (in samples) in
        the WAV that stop() will write. Read by the RSID switch-buffer
        diagnostics to place live events on the recording's timeline, so a
        discarded audio window can be compared directly against offline replay
        positions in the same WAV."""
        return self._sample_count

    # ------------------------------------------------------------------
    # capture taps - called from each modem's audio callback (via the GUI)
    # ------------------------------------------------------------------
    def record_rx(self, indata: np.ndarray) -> None:
        """Capture raw RX samples while recording (skipped during our own TX)."""
        if not self._recording:
            return
        if self.ctx.is_self_transmitting():
            return
        block = indata[:, 0].copy()
        # An RSID switch can move the running modem to another rate after start()
        # fixed _record_sr; resample to it so the WAV header stays true.
        sr = float(self.ctx.active_sample_rate())
        with self._lock:
            if not self._recording:
                return
            if sr != self._record_sr:
                # Linear interpolation, phase carried across blocks (no drift, no seams).
                if getattr(self, "_rs_sr", None) != sr:
                    self._rs_sr, self._rs_in, self._rs_out, self._rs_last = sr, 0, 0, block[0]
                step = sr / self._record_sr
                n = len(block)
                k_end = int((self._rs_in + n - 1) / step) + 1
                pos = np.arange(self._rs_out, k_end) * step
                block = np.interp(pos, np.arange(self._rs_in - 1, self._rs_in + n),
                                  np.concatenate(([self._rs_last], block))).astype(np.float32)
                self._rs_in, self._rs_out, self._rs_last = self._rs_in + n, k_end, indata[-1, 0]
            else:
                self._rs_sr = None
            self._buffers.append(block)
            self._sample_count += len(block)

    def record_tx(self, audio: np.ndarray) -> None:
        """Capture TX audio so transmitted signals are saved into the recording.

        Turned off for an unattended capture meant to be replayed through the
        receiver: on the air the modem never hears its own transmission, so
        mixing it in makes the replay decode signals that were never received.
        """
        if not self._recording or not self._record_tx_enabled:
            return
        with self._lock:
            if self._recording:
                self._buffers.append(audio.astype(np.float32, copy=False).ravel().copy())
                self._sample_count += len(self._buffers[-1])

    # ------------------------------------------------------------------
    # start / stop
    # ------------------------------------------------------------------
    def toggle(self) -> None:
        if self._recording:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self._recording:
            self.ctx.show_info("Recording", "Already recording.")
            return
        if not self.ctx.any_modem_running():
            self.ctx.show_warning("Recording", "Start a modem first.")
            return
        with self._lock:
            self._buffers.clear()
            self._sample_count = 0
            self._record_sr = self.ctx.active_sample_rate()
            self._recording = True
        self.ctx.status("\n[WAV] Recording started...\n")
        self.ctx.rebuild_menu()

    def stop(self, path: Optional[str] = None) -> None:
        """Stop recording and save.

        ``path`` skips the save dialog, which is what an unattended autotest
        needs - the dialog would simply hang there with nobody to answer it.
        """
        if not self._recording:
            return
        with self._lock:
            self._recording = False
            buffers = list(self._buffers)
            sr = self._record_sr
            self._buffers.clear()
        self.ctx.status("\n[WAV] Recording stopped.\n")
        self.ctx.rebuild_menu()
        if not buffers:
            self.ctx.show_info("Recording", "No audio captured.")
            return
        audio = np.concatenate(buffers)
        duration = len(audio) / sr
        if not path:
            path = self.ctx.ask_save_path(f"Save WAV Recording ({duration:.1f}s)")
        if not path:
            return
        try:
            self.write_wav(path, audio, int(sr))
            self.ctx.status(f"\n[WAV] Saved {duration:.1f}s to {os.path.basename(path)}\n")
        except Exception as e:  # noqa: BLE001 - surfaced to the user via dialog
            self.ctx.show_error("WAV Save Error", str(e))

    # ------------------------------------------------------------------
    # file writer (pure helper)
    # ------------------------------------------------------------------
    @staticmethod
    def write_wav(path: str, samples: np.ndarray, sample_rate: int) -> None:
        if not np.isfinite(samples).all():
            samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
        int16 = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(int16.tobytes())
