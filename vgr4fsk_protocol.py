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
VGR4FSK protocol — framing (length + CRC-16) for VGR4FSK modem.

Frame format: [length_hi:1][length_lo:1][payload:N][crc_hi:1][crc_lo:1]

Independent of all other modem protocols (FHSS, CSS, Olivia etc.).
"""

from __future__ import annotations

import codecs
import zlib
from typing import List, Optional


class VGR4FSKProtocol:
    """VGR4FSK frame protocol: [length:2B][payload:NB][CRC-16:2B]."""

    def __init__(self):
        self.crc_check_enabled = True

    @staticmethod
    def _to_bytes(data) -> List[int]:
        if isinstance(data, str):
            return list(data.encode("utf-8"))
        if isinstance(data, (bytes, bytearray)):
            return [int(b) & 0xFF for b in data]
        if isinstance(data, list):
            return [int(b) & 0xFF for b in data]
        return []

    def encode(self, data, **kw) -> List[int]:
        """Encode payload into frame bytes: [len_hi][len_lo][payload...][crc_hi][crc_lo]."""
        payload = self._to_bytes(data)
        plen = len(payload) & 0xFFFF
        crc = zlib.crc32(bytes(payload)) & 0xFFFF
        return [
            (plen >> 8) & 0xFF, plen & 0xFF,
        ] + payload + [
            (crc >> 8) & 0xFF, crc & 0xFF,
        ]

    # Sanity cap on declared frame payload length when doing best-effort
    # partial decode; protects against bogus length prefixes from corrupt FEC
    # output.  Full decode (with CRC) is unaffected by this cap.
    _PARTIAL_MAX_PLEN = 4096

    def decode(
        self,
        frame_bytes: List[int],
        check_crc: Optional[bool] = None,
        **kw,
    ) -> str:
        """Decode frame bytes to text. Returns '' on failure.

        When check_crc is False and the frame is incomplete, performs a
        best-effort partial decode of the payload bytes available so far so
        callers can display text progressively as FEC delivers more bytes.
        The returned text is always a strict prefix of the eventual full
        frame decode (same payload bytes are used), so progressive printing
        will only grow, never rewrite.
        """
        if check_crc is None:
            check_crc = self.crc_check_enabled
        if not frame_bytes:
            return ""
        safe = [int(b) & 0xFF for b in frame_bytes]
        if len(safe) < 2:
            return ""
        plen = (safe[0] << 8) | safe[1]
        if plen <= 0:
            return ""
        need = 2 + plen + 2
        if len(safe) < need:
            if check_crc:
                return ""
            partial_plen = min(plen, self._PARTIAL_MAX_PLEN, max(0, len(safe) - 2))
            if partial_plen <= 0:
                return ""
            partial_payload = safe[2:2 + partial_plen]
            # The cut lands on a byte boundary, not a character boundary: a
            # two-byte character ('å') split by the cut must be held back
            # until its second byte arrives, or the progressive printer shows
            # U+FFFD for it and never rewrites (measured on the air
            # 05.10.2026, row 10i, character 17).  final=False keeps the
            # incomplete tail out of the returned text.
            return codecs.getincrementaldecoder("utf-8")("replace").decode(
                bytes(partial_payload), final=False)
        payload = safe[2:2 + plen]
        crc_rx = (safe[2 + plen] << 8) | safe[2 + plen + 1]
        crc_calc = zlib.crc32(bytes(payload)) & 0xFFFF

        if crc_rx == crc_calc:
            return bytes(payload).decode("utf-8", errors="replace")

        if not check_crc:
            return bytes(payload).decode("utf-8", errors="replace")

        crc_diff = crc_rx ^ crc_calc
        if crc_diff != 0 and bin(crc_diff).count("1") <= 2:
            return bytes(payload).decode("utf-8", errors="replace")

        if plen <= 256:
            for i in range(plen):
                orig = payload[i]
                for bit in range(8):
                    payload[i] = orig ^ (1 << bit)
                    if zlib.crc32(bytes(payload)) & 0xFFFF == crc_rx:
                        return bytes(payload).decode("utf-8", errors="replace")
                    payload[i] = orig

        return ""
