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
rt_rxview.py — the "Received Text" output area as a self-contained Tk view
(RX-text unification, phase 2 step 1: extract the output area into its own file).

This module owns the Received-Text ScrolledText widget, its text queue, all of the
per-message rendering, and the sync-driven progress dots. It is mode-agnostic: the
only things it needs from the app are `root` (for scheduling), the shared text
queue, and the injected callables — `is_synced()`, `is_buffering()` and the
optional `wants_running_dots()` (v99). Modes hand it text by
putting (msg_type, text) tuples on the queue EXACTLY as before; the view renders
them. The pure dot-timing logic lives in rt_rxtext.py.

Keeping the whole output area here means a new mode needs no display code — it just
enqueues text. The mode-specific STATUS BADGES (IFKP / WinTOR) deliberately stay in
radioterminal.py so this view never gets coupled back to individual modes.

This is a faithful extraction of the former RadioTerminalGui.process_text_queue /
clear_rx — behaviour is intended to be byte-for-byte identical; the app keeps
working through `self.rx_text = view.widget` (the widget reference) and the shared
queue.
"""

import queue as _queue
import time
import tkinter as tk
from tkinter import scrolledtext

from rt_rxtext import should_emit_dot


class ReceivedTextView:
    """Owns the Received-Text widget + queue + rendering + sync-driven dots."""

    def __init__(self, parent, root, text_queue, *, is_synced, is_buffering,
                 wants_running_dots=None):
        self.root = root
        self.queue = text_queue
        self._is_synced = is_synced
        self._is_buffering = is_buffering
        # Optional injected predicate (same pattern as is_synced/is_buffering,
        # so the view stays mode-agnostic): when it returns True, the "last
        # char is already a dot" guard below is skipped and a NEW dot is
        # appended every dot_period while synced — a running "signal is coming
        # in" heartbeat. Used by modes that show no text at all until the
        # frame ends (IFKP+ since v99, when its live preview was removed).
        # Default None keeps the classic one-dot-per-silence behaviour.
        self._wants_running_dots = wants_running_dots or (lambda: False)
        self._rx_last_activity_t = None
        self._rx_engine_dots = 0
        self._preview_active = False
        self._preview_start = "1.0"
        self.widget = scrolledtext.ScrolledText(
            parent, height=12, width=80, state=tk.DISABLED, font=("Consolas", 9))
        self.widget.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))

    def start(self):
        """Begin the periodic queue/dots tick (call once after construction)."""
        self.root.after(100, self._process_queue)

    def clear(self):
        """Clear the receive window."""
        self.widget.config(state=tk.NORMAL)
        self.widget.delete("1.0", tk.END)
        self.widget.config(state=tk.DISABLED)

    def emit(self, text, *, status="rx", replace=None):
        """Mode-facing API — the ONE way a mode prints decoded text to the Received
        Text window. Thread-safe (enqueue only; the widget is touched on the Tk thread
        in _process_queue). Maps to the existing queue protocol, so a new mode needs no
        display knowledge and rendering is unchanged.

        status:  "rx" (normal) | "green" (highlighted) | "tx" (TX echo)
        replace: None | "preview" | "preview_final" | "inplace" (in-place
                 semantics; "preview" text is shown in blue until a
                 "preview_final" with real text replaces it - a whitespace-only
                 or empty "preview_final" keeps the blue text and closes the
                 region, v160)
        """
        if replace == "preview":
            self.queue.put(("preview", text))
        elif replace == "preview_final":
            self.queue.put(("preview_final", text))
        elif replace == "inplace":
            self.queue.put(("inplace_replace", text))
        elif status == "green":
            self.queue.put(("rx_green", text))
        elif status == "tx":
            self.queue.put(("tx", text))
        else:
            self.queue.put(("rx", text))

    def _clear_engine_dots(self):
        """Remove only the sync-driven progress dots this view appended. Tracks the
        exact count and deletes that many trailing chars only if they are still that
        run of dots — so a real period in decoded text is never touched. Caller must
        have the widget in NORMAL state."""
        n = self._rx_engine_dots
        if n > 0:
            try:
                tail = self.widget.get(f"end-{n + 1}c", "end-1c")
                if tail == "." * n:
                    self.widget.delete(f"end-{n + 1}c", "end-1c")
            except Exception:
                pass
        self._rx_engine_dots = 0

    def _process_queue(self):
        """Drain the text queue into the widget, then maybe append a progress dot."""
        rx = self.widget
        try:
            while True:
                msg_type, text = self.queue.get_nowait()
                if self._is_buffering() and msg_type in ("rx", "preview", "preview_final"):
                    continue
                rx.config(state=tk.NORMAL)

                # Real decoded text clears the engine's progress dots and resets the
                # dot clock (central; IFKP/RTTY manage their own display).
                # "preview_final" is included (v99): the finished IFKP+ frame is
                # the first real text of that reception, and the running-dot
                # trail accumulated while it decoded must not stay in front of it.
                # "preview" too (v160): the blue live text must not land behind
                # the dots that marched while its block was decoding.
                if msg_type in ("rx", "rx_green", "tx", "preview", "preview_final"):
                    self._clear_engine_dots()
                    self._rx_last_activity_t = time.monotonic()

                if msg_type == "rx":
                    text = text.replace('\xff', '')
                    if not text:
                        continue
                    rx.insert(tk.END, text)
                    rx.see(tk.END)
                elif msg_type == "preview":
                    # Accumulate the live preview, remembering where it started so the
                    # finished frame can replace exactly that region (one clean line).
                    # Blue (v160): the text is not CRC-checked yet.
                    text = text.replace('\xff', '')
                    if not text:
                        continue
                    if not self._preview_active:
                        self._preview_start = rx.index(tk.END + "-1c")
                        self._preview_active = True
                    rx.tag_configure("preview", foreground="#1f5fbf")
                    rx.insert(tk.END, text, "preview")
                    rx.see(tk.END)
                elif msg_type == "preview_final":
                    text = text.replace('\xff', '')
                    if self._preview_active:
                        if text.strip():
                            # The finished frame carries the CRC-checked text (or a
                            # relaxed decode) — replace the blue preview with it.
                            try:
                                rx.delete(self._preview_start, tk.END + "-1c")
                            except Exception:
                                pass
                            rx.insert(tk.END, text)
                        else:
                            # Frame over without checked text (v160: a CSS frame
                            # whose CRC failed sends ""): keep the blue preview - it
                            # is all the operator gets - and only append what came.
                            # (Deleting it here lost the text.)
                            rx.insert(tk.END, text)
                        self._preview_active = False
                        rx.see(tk.END)
                    elif text:
                        rx.insert(tk.END, text)
                        rx.see(tk.END)
                elif msg_type == "rx_green":
                    text = text.replace('\xff', '')
                    if not text:
                        continue
                    rx.tag_configure("fec_ok", foreground="#0d8a0d")
                    start_idx = rx.index(tk.END + "-1c")
                    rx.insert(tk.END, text)
                    end_idx = rx.index(tk.END + "-1c")
                    rx.tag_add("fec_ok", start_idx, end_idx)
                    rx.see(tk.END)
                elif msg_type == "debug":
                    # Add debug output to GUI
                    rx.insert(tk.END, text)
                    rx.see(tk.END)
                elif msg_type == "dots":
                    # Add dots (they will be shown temporarily). Counted, so the
                    # removal below knows exactly how many are ours.
                    rx.insert(tk.END, text)
                    self._rx_engine_dots += len(text or "")
                    rx.see(tk.END)
                elif msg_type == "remove_dots":
                    # Remove exactly the dots we appended. The old version rstrip'ed
                    # the tail instead, which could not tell a progress dot from a
                    # sentence-ending one: 'HUNDRE ORD.' + '..' came back as
                    # 'HUNDRE ORD', and rebuilding the widget from the rstrip'ed text
                    # dropped the line break before the next frame as well. The
                    # twelve-mode sweep lost four periods that way in
                    # VGR4FSK and three in RTTY.
                    self._clear_engine_dots()
                elif msg_type == "inplace_replace":
                    n_remove, green_text = text
                    green_text = green_text.replace('\xff', '')
                    total_len = len(rx.get("1.0", tk.END)) - 1
                    start_del = max(0, total_len - n_remove)
                    rx.delete(f"1.0+{start_del}c", tk.END)
                    if green_text:
                        rx.tag_configure("fec_ok", foreground="#0d8a0d")
                        ins_start = rx.index(tk.END + "-1c")
                        rx.insert(tk.END, green_text)
                        ins_end = rx.index(tk.END + "-1c")
                        rx.tag_add("fec_ok", ins_start, ins_end)
                    rx.see(tk.END)
                elif msg_type == "remove_arq_packets":
                    # Clear entire "Received Text" window before showing final message
                    rx.delete("1.0", tk.END)
                    rx.see(tk.END)

                rx.config(state=tk.DISABLED)
        except _queue.Empty:
            pass

        # Sync-driven progress dots (phase 1): while the OK-SYNC indicator is shown
        # but no text has arrived for a short period, append a dot; remove our own
        # dots when silence ends (text arrives) or sync drops. Mode-independent.
        try:
            synced = bool(self._is_synced())
            if synced:
                now = time.monotonic()
                if self._rx_last_activity_t is None:
                    self._rx_last_activity_t = now
                elif should_emit_dot(now, self._rx_last_activity_t, True, True):
                    # One dot per silence period normally; a mode whose
                    # wants_running_dots() is True gets a new dot every period
                    # instead (see __init__).
                    if self._wants_running_dots() or rx.get("end-2c", "end-1c") != ".":
                        rx.config(state=tk.NORMAL)
                        rx.insert(tk.END, ".")
                        rx.see(tk.END)
                        rx.config(state=tk.DISABLED)
                        self._rx_engine_dots += 1
                    self._rx_last_activity_t = now
            else:
                if self._rx_engine_dots > 0:
                    rx.config(state=tk.NORMAL)
                    self._clear_engine_dots()
                    rx.config(state=tk.DISABLED)
                self._rx_last_activity_t = None
        except Exception:
            pass

        # Schedule next check
        self.root.after(100, self._process_queue)
