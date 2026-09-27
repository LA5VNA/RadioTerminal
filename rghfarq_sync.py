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
rghfarq_sync.py - Sync system for the Rattlegram-HF-ARQ (RGHFARQ) mode.

Follows the same *_sync.py pattern as rghf_sync.py, rattlegram_sync.py and
bs_sync.py.  Kept as a standalone module so RGHFARQ never reaches into
rghf_* or wintor_*, and the modes cannot break each other.

The COFDM burst carries its own polar FEC and CRC-32, so like RGHF this
layer is a display-name holder plus pass-through payload hooks.
"""

from __future__ import annotations

from typing import Any, Optional

try:
    import config as _default_config
except ImportError:
    _default_config = None


class RGHFARQSyncSystem:
    """Sync system for Rattlegram-HF-ARQ -- provides display_name to the UI."""

    def __init__(self, name: str = "RGHFARQ", config: Any = None):
        self.display_name = name
        self._config = config

    def header_symbol_count(self) -> int:
        return 0

    def encode_payload(self, frame_bytes: list[int]) -> list[int]:
        return frame_bytes

    def decode_payload(self, coded_bits: list[int], **kw: Any) -> list[int]:
        return coded_bits


def get_rghfarq_sync_system(name: str = "RGHFARQ", config: Any = None) -> RGHFARQSyncSystem:
    if config is None:
        config = _default_config
    return RGHFARQSyncSystem(name, config)
