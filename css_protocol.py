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

"""css_protocol.py - Protocol layer for HFCSS (CSS modem).

Design goals:
- Keep CSS independent from Olivia/SCAMP stacks.
- FEC is handled internally by css_sync (Hamming + interleave + Gray).
- Frame text payloads with length+CRC so RX can validate output.
"""

from __future__ import annotations

import zlib
from typing import Any, List, Optional, Tuple

from css_sync import get_css_sync_system

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


class CssProtocol:
    def __init__(self, sync_system=None):
        self.crc_check_enabled = True
        if sync_system is None:
            if config is None:
                raise RuntimeError("sync_system is None and config could not be imported")
            sync_system = get_css_sync_system("CSS", config)
        self.sync_system = sync_system

    def symbols_per_byte(self) -> int:
        try:
            return int(self.sync_system.symbols_per_byte())
        except Exception:
            return 2

    @staticmethod
    def _to_bytes(data) -> List[int]:
        if isinstance(data, str):
            return [ord(c) & 0xFF for c in data]
        if isinstance(data, (bytes, bytearray)):
            return [int(b) & 0xFF for b in data]
        if isinstance(data, list):
            return [int(b) & 0xFF for b in data]
        return []

    @staticmethod
    def _build_frame(payload_bytes: List[int]) -> List[int]:
        payload = [int(b) & 0xFF for b in payload_bytes]
        plen = len(payload) & 0xFFFF
        crc = zlib.crc32(bytes(payload)) & 0xFFFF
        return [(plen >> 8) & 0xFF, plen & 0xFF] + payload + [(crc >> 8) & 0xFF, crc & 0xFF]

    @staticmethod
    def _parse_frame(frame_bytes: List[int], check_crc: bool = True) -> str:
        if frame_bytes is None or len(frame_bytes) < 4:
            return ""
        safe = [int(b) & 0xFF for b in frame_bytes]
        plen = ((safe[0] & 0xFF) << 8) | (safe[1] & 0xFF)
        if plen < 0:
            return ""
        need = 2 + plen + 2
        if len(safe) < need:
            return ""
        payload = safe[2 : 2 + plen]
        crc_rx = ((safe[2 + plen] & 0xFF) << 8) | (safe[2 + plen + 1] & 0xFF)
        crc_calc = zlib.crc32(bytes(payload)) & 0xFFFF
        if crc_rx == crc_calc:
            return bytes(payload).decode("latin-1", errors="replace")

        if not check_crc:
            return "[CRC?] " + bytes(payload).decode("latin-1", errors="replace")

        crc_diff = crc_rx ^ crc_calc
        if crc_diff != 0 and bin(crc_diff).count("1") <= 2:
            return bytes(payload).decode("latin-1", errors="replace")

        if plen <= 256:
            for i in range(plen):
                orig = payload[i]
                for bit in range(8):
                    payload[i] = orig ^ (1 << bit)
                    if zlib.crc32(bytes(payload)) & 0xFFFF == crc_rx:
                        return bytes(payload).decode("latin-1", errors="replace")
                payload[i] = orig

        return ""

    def encode(self, data, mode: str = "RS") -> List[int]:
        payload = self._to_bytes(data)
        framed = self._build_frame(payload)
        return self.sync_system.encode_payload(framed)

    @staticmethod
    def _extract_printable(raw_bytes: List[int], min_len: int = 4) -> str:
        """Extract the longest run of printable ASCII from raw decoded bytes."""
        text = bytes([b & 0xFF for b in raw_bytes]).decode("latin-1", errors="replace")
        best = ""
        cur = ""
        for c in text:
            if 32 <= ord(c) <= 126:
                cur += c
            else:
                if len(cur) > len(best):
                    best = cur
                cur = ""
        if len(cur) > len(best):
            best = cur
        return best if len(best) >= min_len else ""

    def decode(
        self,
        symbols,
        mode: str = "RS",
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        spectra=None,
        **kwargs: Any,
    ) -> str:
        if symbols is None:
            return ""
        mask = self.sync_system.symbol_count - 1
        syms = [int(s) & mask for s in symbols]
        decoded_bytes = self.sync_system.decode_payload(syms, conf=conf, spectra=spectra)
        text = self._parse_frame(decoded_bytes, check_crc=self.crc_check_enabled)
        if text:
            return text
        # No printable-garbage fallback here: with the CRC
        # check ON, a CRC-failed frame must return "" so the modem's retry
        # machinery (_retry_decode_with_offsets, timing/frequency offsets, and
        # the re-acquire excludes) actually runs - returning ">=60 % printable"
        # garbage made every marginal decode look like a success and left the
        # retry chain dead code, measured live as garbled frame
        # tails delivered as text. With the CRC check OFF the GUI promises
        # "all received text shown" and _parse_frame already returns
        # everything.
        return ""

    def decode_prefix(
        self,
        symbols,
        conf: Optional[List[float]] = None,
        spectra=None,
        n_valid: Optional[int] = None,
    ) -> Tuple[int, bytes]:
        """v160 live preview: (declared payload length, payload bytes so far)
        from the FIRST symbols of a frame. No CRC - the bytes are tentative;
        n_valid is how many decoded bytes the caller trusts (see
        CssSyncSystem.preview_byte_count), the rest is decoder padding."""
        if symbols is None:
            return 0, b""
        mask = self.sync_system.symbol_count - 1
        syms = [int(s) & mask for s in symbols]
        raw = self.sync_system.decode_payload(syms, conf=conf, spectra=spectra)
        if n_valid is not None:
            raw = raw[:max(0, int(n_valid))]
        if len(raw) < 2:
            return 0, b""
        plen = ((int(raw[0]) & 0xFF) << 8) | (int(raw[1]) & 0xFF)
        return plen, bytes(int(b) & 0xFF for b in raw[2:2 + plen])
