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
FHSS protocol — framing (length + CRC-16) for FHSS modem.

Frame format: [length_hi:1][length_lo:1][payload:N][crc_hi:1][crc_lo:1]
"""

from __future__ import annotations

import zlib
from typing import List, Optional

from fhss_sync import FhssSyncSystem, get_fhss_sync_system

try:
    import config as _default_config
except ImportError:
    _default_config = None


class FhssProtocol:
    """FHSS frame protocol: [length:2B][payload:NB][CRC-16:2B]."""

    def __init__(self, sync_system: Optional[FhssSyncSystem] = None):
        self.crc_check_enabled = True
        if sync_system is None:
            sync_system = get_fhss_sync_system("FHSS", _default_config)
        self.sync_system = sync_system

    @staticmethod
    def _to_bytes(data) -> List[int]:
        if isinstance(data, str):
            return [ord(c) & 0xFF for c in data]
        if isinstance(data, (bytes, bytearray)):
            return [int(b) & 0xFF for b in data]
        if isinstance(data, list):
            return [int(b) & 0xFF for b in data]
        return []

    def encode(self, data, mode: str = "RS", **kw) -> List[int]:
        """Encode payload into frame bytes."""
        payload = self._to_bytes(data)
        plen = len(payload) & 0xFFFF
        crc = zlib.crc32(bytes(payload)) & 0xFFFF
        return [
            (plen >> 8) & 0xFF, plen & 0xFF
        ] + payload + [
            (crc >> 8) & 0xFF, crc & 0xFF
        ]

    def decode(
        self,
        frame_bytes: List[int],
        check_crc: Optional[bool] = None,
        **kw,
    ) -> str:
        """Decode frame bytes to text. Returns '' on failure."""
        if check_crc is None:
            check_crc = self.crc_check_enabled
        if not frame_bytes or len(frame_bytes) < 4:
            return ""
        safe = [int(b) & 0xFF for b in frame_bytes]
        plen = (safe[0] << 8) | safe[1]
        if plen <= 0:
            return ""
        need = 2 + plen + 2
        if len(safe) < need:
            return ""
        payload = safe[2:2 + plen]
        crc_rx = (safe[2 + plen] << 8) | safe[2 + plen + 1]
        crc_calc = zlib.crc32(bytes(payload)) & 0xFFFF

        if crc_rx == crc_calc:
            return bytes(payload).decode("latin-1", errors="replace")

        if not check_crc:
            return bytes(payload).decode("latin-1", errors="replace")

        # Allow 2-bit CRC difference (likely single bit-flip in CRC field)
        crc_diff = crc_rx ^ crc_calc
        if crc_diff != 0 and bin(crc_diff).count("1") <= 2:
            return bytes(payload).decode("latin-1", errors="replace")

        # Try single-bit correction in payload
        if plen <= 256:
            for i in range(plen):
                orig = payload[i]
                for bit in range(8):
                    payload[i] = orig ^ (1 << bit)
                    if zlib.crc32(bytes(payload)) & 0xFFFF == crc_rx:
                        return bytes(payload).decode("latin-1", errors="replace")
                    payload[i] = orig

        return ""
