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

"""rghf_protocol.py - Protocol layer for the Rattlegram-HF (RGHF) COFDM modem.

Mirrors rattlegram_protocol.py / bs_protocol.py: keeps RGHF independent from
every other modem stack.  The COFDM modem handles its own FEC (polar code)
internally, so this layer only provides the encode/decode interface that
radioterminal.py expects, plus optional zlib compression.

The polar code inside the modem already includes CRC-32 verification, so this
protocol layer is intentionally thin.

Difference from rattlegram_protocol.py: the frame budget follows the RGHF
robust profile.  RGHF defaults to the rate-1/3 polar mode (85 bytes per burst)
instead of Rattlegram's 170-byte rate-2/3 mode, because the extra coding gain
is what buys the link margin on a fading HF path.  Set RGHF_ROBUST_PAYLOAD to
False in config.py to fall back to the full 170-byte frame.
"""

from __future__ import annotations

import zlib
from typing import Optional

from rghf_sync import RGHFSyncSystem, get_rghf_sync_system

try:
    import config
except Exception:
    config = None

_COMPRESS_RAW = 0x00
_COMPRESS_ZLIB = 0x01

# Frame budgets, in bytes of protocol payload (compression flag included).
_ROBUST_FRAME_BYTES = 85    # polar mode 16, rate ~1/3
_FULL_FRAME_BYTES = 170     # polar mode 14, rate ~2/3


def _frame_budget() -> int:
    """Bytes that fit in one RGHF burst, per the configured profile."""
    if config is not None and not bool(getattr(config, "RGHF_ROBUST_PAYLOAD", True)):
        return _FULL_FRAME_BYTES
    return _ROBUST_FRAME_BYTES


class RGHFProtocol:
    def __init__(self, sync_system: Optional[RGHFSyncSystem] = None):
        self.crc_check_enabled = True
        if sync_system is None:
            if config is None:
                raise RuntimeError("sync_system is None and config could not be imported")
            sync_system = get_rghf_sync_system("RGHF", config)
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
        budget = _frame_budget()
        if len(compressed) <= budget:
            return compressed
        return compressed[:budget]

    def decode(self, frame_bytes, **kw) -> str:
        if not frame_bytes:
            return ""
        if isinstance(frame_bytes, str):
            return frame_bytes
        raw = self._decompress(bytes(frame_bytes))
        return raw.decode("utf-8", errors="replace")
