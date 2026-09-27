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

"""rt_polarity.py - signal-polarity unit split out of RadioTerminal.py.

PolarityController owns the polarity-inversion flag and the (pure) TX audio
transform. It imports nothing from RadioTerminal and holds no GUI state, so a
change here cannot reach any other subsystem. The GUI exposes the flag via a
property + setter, so the ~13 read-sites (RX paths, status) and the
toggle/settings write-sites keep working unchanged.

Designed and developed by Steinar Aanesland (LA5VNA) in collaboration with
Claude (Anthropic). Ported from open-source DSP principles.
"""
from __future__ import annotations


class PolarityController:
    """Owns the signal-polarity flag and the TX polarity-flip transform."""

    def __init__(self) -> None:
        self._inverted = False

    @property
    def inverted(self) -> bool:
        return self._inverted

    @inverted.setter
    def inverted(self, value) -> None:
        self._inverted = bool(value)

    def toggle(self) -> bool:
        self._inverted = not self._inverted
        return self._inverted

    def factor(self) -> float:
        return -1.0 if self._inverted else 1.0

    def apply_tx(self, audio):
        """Apply polarity flip (only) to TX audio. Scaling happens elsewhere
        (in _play_tx_audio() at play-time), exactly as before."""
        if audio is None:
            return audio
        factor = self.factor()
        out = audio
        if factor < 0.0:
            out = out * factor
        return out
