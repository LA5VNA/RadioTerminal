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
Pure helpers for the "Received Text" display (RX-text unification, phase 1).

Tk-free; imports nothing at module level, so it is unit-testable without a GUI or
a soundcard. The GUI (radioterminal.py) owns the widget and the timer; this module
only holds the small decision logic, kept pure so it can be golden-tested offline.

Progress dots: the GUI shows a "still decoding" dot only when a receiving mode is
running AND a signal is currently synced AND no activity (decoded text, or a
previous dot) has happened for `dot_period` seconds. This makes STREAMING modes
(text flowing continuously) show no dots, and BURST modes (text arriving in
chunks) show dots between chunks — without the display needing to know which mode
is active. It is therefore fully mode-independent: a new mode gets dots for free
as soon as it reports sync, with no per-mode display code.
"""

DEFAULT_DOT_PERIOD = 0.6   # seconds of silence (while synced) before the next dot


def should_emit_dot(now, last_activity_t, synced, mode_running,
                    dot_period=DEFAULT_DOT_PERIOD):
    """Return True if a progress dot should be appended right now.

    now             - current monotonic time, in seconds.
    last_activity_t - time of the last text insert OR last dot (None = never).
    synced          - True if a signal is currently detected for the active mode.
    mode_running    - True if a receiving mode is running.
    dot_period      - minimum seconds since the last activity before the next dot.

    No dot is emitted when nothing is running, when there is no sync (so dots do
    not appear on an idle/quiet channel), or before any activity has been seen.
    """
    if not mode_running or not synced:
        return False
    if last_activity_t is None:
        return False
    return (now - last_activity_t) >= dot_period


def strip_trailing_dots(text):
    """Remove only a trailing run of '.' from the end of `text`.

    Used when real decoded text arrives, to clear the progress dots that were
    appended while waiting. Dots in the middle of the message are kept; only a
    run of dots at the very end is removed.
    """
    return text.rstrip('.')
