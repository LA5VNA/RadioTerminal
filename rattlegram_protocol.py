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

"""rattlegram_protocol.py - Protocol layer for Rattlegram COFDM modem.

Mirrors bs_protocol.py: keeps Rattlegram independent from other modem stacks.
The COFDM modem handles its own FEC (polar code) internally, so this layer
provides the encode/decode interface that radioterminal.py expects, plus
optional zlib compression.

The polar code inside the modem already includes CRC-32 verification, so
this protocol layer is intentionally thin.
"""

from __future__ import annotations

import zlib
from typing import Optional

from rattlegram_sync import RattlegramSyncSystem, get_rattlegram_sync_system

try:
    import config
except Exception:
    config = None

_COMPRESS_RAW = 0x00
_COMPRESS_ZLIB = 0x01


class RattlegramProtocol:
    def __init__(self, sync_system: Optional[RattlegramSyncSystem] = None):
        self.crc_check_enabled = True
        if sync_system is None:
            if config is None:
                raise RuntimeError("sync_system is None and config could not be imported")
            sync_system = get_rattlegram_sync_system("RATTLEGRAM", config)
        self.sync_system = sync_system

    @staticmethod
    def _compress(payload: bytes) -> bytes:
        try:
            raw_deflate = zlib.compress(payload, 9)[2:-4]
            if len(raw_deflate) + 1 < len(payload) + 1:
                return bytes([_COMPRESS_ZLIB]) + raw_deflate
        except Exception:
            pass
        return bytes([_COMPRESS_RAW]) + payload

    @staticmethod
    def _decompress(data: bytes) -> bytes:
        if not data:
            return b""
        flag = data[0]
        body = data[1:]
        if flag == _COMPRESS_ZLIB:
            try:
                return zlib.decompress(body, -15)
            except Exception:
                return body
        return body

    def encode(self, data, **kw) -> bytes:
        if isinstance(data, str):
            payload = data.encode("utf-8", errors="replace")
        elif isinstance(data, (bytes, bytearray)):
            payload = bytes(data)
        else:
            payload = bytes(data)
        compressed = self._compress(payload)
        if len(compressed) <= 170:
            return compressed
        return compressed[:170]

    def decode(self, frame_bytes, **kw) -> str:
        if not frame_bytes:
            return ""
        if isinstance(frame_bytes, str):
            return frame_bytes
        raw = self._decompress(bytes(frame_bytes))
        return raw.decode("utf-8", errors="replace")
