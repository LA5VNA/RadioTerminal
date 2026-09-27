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
fhss_sync.py  –  Sync system for FHSS modem.

Follows the same *_sync.py pattern as olivia_sync.py, css_sync.py, ifkp_sync.py.
"""

from __future__ import annotations

from typing import Any, Optional

try:
    import config as _default_config
except ImportError:
    _default_config = None


class FhssSyncSystem:
    """Sync system for FHSS — provides display_name for UI."""

    def __init__(self, name: str = "FHSS", config: Any = None):
        self.display_name = name
        self._config = config

    def header_symbol_count(self) -> int:
        return 0

    def encode_payload(self, frame_bytes: list[int]) -> list[int]:
        return frame_bytes

    def decode_payload(self, coded_bits: list[int], **kw: Any) -> list[int]:
        return coded_bits


def get_fhss_sync_system(name: str = "FHSS", config: Any = None) -> FhssSyncSystem:
    if config is None:
        config = _default_config
    return FhssSyncSystem(name, config)
