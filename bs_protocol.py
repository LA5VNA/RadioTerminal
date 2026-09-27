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

"""bs_protocol.py - Protocol layer for BitSchreiber OOK modem.

Mirrors css_protocol.py: keeps BitSchreiber independent from Olivia/SCAMP
stacks.  Framing (length + CRC16 XMODEM) is handled by BitSchreiber's
build_frame / HellBReceiver internally; this layer provides the same
encode/decode interface that radioterminal.py expects.

FEC modes:
  "OOK"     - No FEC, CRC16 only (fastest, needs strong signal)
  "RS"      - Reed-Solomon RS(8,4) (moderate overhead, corrects 2 sym/block)
  "VITERBI" - Convolutional K=7 R=1/2 with soft Viterbi decoding + inner
              CRC16 (best weak-signal performance, ~2.7x overhead, ~5 dB gain)

Transparent zlib compression is applied automatically.  A 1-byte flag
(0x00 = raw, 0x01 = zlib deflate) prefixes the payload so the receiver
can always decompress correctly.
"""

from __future__ import annotations

import math
import zlib
from typing import Any, List, Optional

from bs_sync import BsSyncSystem, crc16_xmodem, get_bs_sync_system

try:
    import config  # type: ignore
except Exception:
    config = None  # type: ignore

try:
    from fec_rs import ReedSolomon84Enhanced
    _RS_AVAILABLE = True
except Exception as _e:
    _RS_AVAILABLE = False
    print(f"[BS] fec_rs not available: {_e}")

try:
    from fec_viterbi import ViterbiK7R12
    _VITERBI_AVAILABLE = True
except Exception as _e:
    _VITERBI_AVAILABLE = False
    print(f"[BS] fec_viterbi not available: {_e}")

_COMPRESS_RAW = 0x00
_COMPRESS_ZLIB = 0x01


class BsProtocol:
    def __init__(self, sync_system: Optional[BsSyncSystem] = None):
        self.crc_check_enabled = True
        self.fec_type: str = "OOK"
        self._last_decode_crc_ok: Optional[bool] = None
        self._rs_codec = None
        self._viterbi_codec = None
        if sync_system is None:
            if config is None:
                raise RuntimeError("sync_system is None and config could not be imported")
            sync_system = get_bs_sync_system("BITSCHREIBER", config)
        self.sync_system = sync_system
        self._interleave_depth = int(getattr(config, "BS_INTERLEAVE_DEPTH", 8) or 8)

    def _get_rs(self):
        if self._rs_codec is None and _RS_AVAILABLE:
            self._rs_codec = ReedSolomon84Enhanced()
        return self._rs_codec

    def _get_viterbi(self) -> Optional["ViterbiK7R12"]:
        if self._viterbi_codec is None and _VITERBI_AVAILABLE:
            self._viterbi_codec = ViterbiK7R12(llr_scale=5.0)
        return self._viterbi_codec

    # ---- compression -------------------------------------------------------

    @staticmethod
    def _compress(payload: bytes) -> bytes:
        """Compress with zlib raw deflate; only use if it saves space."""
        try:
            raw_deflate = zlib.compress(payload, 9)[2:-4]
            if len(raw_deflate) + 1 < len(payload) + 1:
                return bytes([_COMPRESS_ZLIB]) + raw_deflate
        except Exception:
            pass
        return bytes([_COMPRESS_RAW]) + payload

    @staticmethod
    def _decompress(data: bytes) -> bytes:
        """Decompress payload based on flag byte."""
        if not data:
            return data
        flag = data[0]
        body = data[1:]
        if flag == _COMPRESS_ZLIB:
            try:
                return zlib.decompress(body, -15)
            except Exception:
                return body
        return body

    # ---- RS encode / decode ------------------------------------------------

    def _rs_encode(self, payload: bytes) -> bytes:
        """RS-encode payload with inner CRC for post-correction verification.

        Layout: [orig_len(2B) | payload | CRC16(2B)] -> RS-encode
        The inner CRC lets the receiver verify data integrity after RS
        error correction, independent of the outer frame CRC which may
        fail on noisy channels before RS gets to correct the errors.
        """
        rs = self._get_rs()
        if rs is None:
            return payload
        orig_len = len(payload)
        inner = bytearray(orig_len.to_bytes(2, "big")) + bytearray(payload)
        crc = crc16_xmodem(bytes(inner))
        inner += crc.to_bytes(2, "big")
        data = list(inner)
        pad = (-len(data)) % rs.k
        if pad:
            data += [0] * pad
        out: List[int] = []
        for i in range(0, len(data), rs.k):
            out.extend(rs.encode_block(data[i : i + rs.k]))
        return bytes(out)

    def _rs_decode(self, data: bytes) -> bytes:
        """RS-decode payload, verify inner CRC, and trim to original length.

        Returns payload on CRC success. On CRC failure, returns payload
        only when ``crc_check_enabled`` is False (user disabled CRC);
        otherwise returns empty bytes to reject the corrupted frame.
        """
        rs = self._get_rs()
        if rs is None:
            return data
        coded = list(data)
        decoded: List[int] = []
        for i in range(0, len(coded), rs.n):
            block = coded[i : i + rs.n]
            if len(block) < rs.n:
                block += [0] * (rs.n - len(block))
            result = rs.decode_block(block)
            if result:
                decoded.extend(result)
            else:
                decoded.extend([0] * rs.k)
        if len(decoded) < 4:
            self._last_decode_crc_ok = False
            return b"" if self.crc_check_enabled else bytes(decoded)
        orig_len = (decoded[0] << 8) | decoded[1]
        if orig_len < 0 or 2 + orig_len + 2 > len(decoded):
            self._last_decode_crc_ok = False
            if orig_len >= 0 and 2 + orig_len <= len(decoded):
                return b"" if self.crc_check_enabled else bytes(decoded[2 : 2 + orig_len])
            return b"" if self.crc_check_enabled else bytes(decoded[2:])
        payload = bytes(decoded[2 : 2 + orig_len])
        inner = bytes(decoded[: 2 + orig_len])
        rx_crc = (decoded[2 + orig_len] << 8) | decoded[2 + orig_len + 1]
        calc_crc = crc16_xmodem(inner)
        if rx_crc != calc_crc:
            self._last_decode_crc_ok = False
            return b"" if self.crc_check_enabled else payload
        self._last_decode_crc_ok = True
        return payload

    # ---- Viterbi K=7 R=1/2 encode / decode ---------------------------------

    @staticmethod
    def _interleave_perm(n: int, depth: int) -> List[int]:
        d = max(1, int(depth))
        cols = int(math.ceil(float(n) / float(d)))
        perm: List[int] = []
        for c in range(cols):
            for r in range(d):
                i = r * cols + c
                if i < n:
                    perm.append(i)
        return perm if len(perm) == n else list(range(n))

    def _viterbi_encode(self, payload: bytes) -> bytes:
        """Viterbi-encode payload with inner CRC and interleaving.

        Layout: [orig_len(2B) | payload | CRC16(2B)] -> Viterbi -> interleave
        The inner CRC protects the original data so the outer frame CRC
        (in build_frame) can be bypassed -- Viterbi corrects bit errors
        that would cause the outer CRC to fail.
        """
        vit = self._get_viterbi()
        if vit is None:
            return payload

        orig_len = len(payload)
        inner = bytearray(orig_len.to_bytes(2, "big")) + bytearray(payload)
        crc = crc16_xmodem(bytes(inner))
        inner += crc.to_bytes(2, "big")

        coded = vit.encode(list(inner))

        depth = self._interleave_depth
        if depth > 1 and len(coded) > depth:
            perm = self._interleave_perm(len(coded), depth)
            coded = [coded[perm[i]] for i in range(len(coded))]

        return bytes(coded)

    def _viterbi_decode(
        self,
        data: bytes,
        bit_conf: Optional[List[float]] = None,
    ) -> bytes:
        """Viterbi-decode with optional soft-decision confidence.

        De-interleaves, runs Viterbi soft decode with per-byte confidence
        derived from Manchester magnitude pairs, then validates inner CRC.
        """
        vit = self._get_viterbi()
        if vit is None:
            return data

        coded = list(data)
        byte_conf: Optional[List[float]] = None

        # De-interleave
        depth = self._interleave_depth
        if depth > 1 and len(coded) > depth:
            perm = self._interleave_perm(len(coded), depth)
            inv_perm = [0] * len(perm)
            for i, p in enumerate(perm):
                inv_perm[p] = i
            deinterleaved = [coded[inv_perm[i]] for i in range(len(coded))]

            if bit_conf is not None:
                bc: List[float] = []
                for bi in range(len(coded)):
                    src = inv_perm[bi]
                    bits_for_byte: List[float] = []
                    for j in range(8):
                        idx = src * 8 + j
                        if idx < len(bit_conf):
                            bits_for_byte.append(bit_conf[idx])
                        else:
                            bits_for_byte.append(0.5)
                    avg_c = sum(bits_for_byte) / 8.0
                    bc.append(avg_c)
                byte_conf = bc
            coded = deinterleaved

        if bit_conf is not None and byte_conf is None:
            bc2: List[float] = []
            for bi in range(len(coded)):
                bits_for_byte2: List[float] = []
                for j in range(8):
                    idx = bi * 8 + j
                    if idx < len(bit_conf):
                        bits_for_byte2.append(bit_conf[idx])
                    else:
                        bits_for_byte2.append(0.5)
                bc2.append(sum(bits_for_byte2) / 8.0)
            byte_conf = bc2

        saved_match = vit.min_reencode_match
        vit.min_reencode_match = 0.50
        try:
            decoded = vit.decode(coded, conf=byte_conf, snr_db=6.0)
        finally:
            vit.min_reencode_match = saved_match

        if len(decoded) < 4:
            self._last_decode_crc_ok = False
            return b"" if self.crc_check_enabled else bytes(decoded)

        inner = bytes(decoded)
        orig_len = int.from_bytes(inner[:2], "big")
        if orig_len < 0 or 2 + orig_len + 2 > len(inner):
            self._last_decode_crc_ok = False
            payload = inner[2:] if len(inner) > 2 else bytes(inner)
            return b"" if self.crc_check_enabled else payload

        payload = inner[2: 2 + orig_len]
        rx_crc = int.from_bytes(inner[2 + orig_len: 2 + orig_len + 2], "big")
        calc_crc = crc16_xmodem(inner[: 2 + orig_len])
        if rx_crc != calc_crc:
            self._last_decode_crc_ok = False
            return b"" if self.crc_check_enabled else payload
        self._last_decode_crc_ok = True
        return payload

    # ---- public API --------------------------------------------------------

    def encode(self, data, mode: str = "OOK") -> List[int]:
        """Encode text/bytes into a bit list ready for audio generation."""
        payload = bytes(self._to_bytes(data))
        payload = self._compress(payload)
        if self.fec_type == "RS":
            payload = self._rs_encode(payload)
        elif self.fec_type == "VITERBI":
            payload = self._viterbi_encode(payload)
        return self.sync_system.encode_payload(payload)

    def decode(self, payload_bytes: bytes, **kwargs: Any) -> str:
        """Decode received payload bytes to text."""
        if payload_bytes is None or len(payload_bytes) == 0:
            return ""
        self._last_decode_crc_ok = None
        bit_conf = kwargs.get("bit_conf", None)
        if self.fec_type == "RS":
            payload_bytes = self._rs_decode(payload_bytes)
        elif self.fec_type == "VITERBI":
            payload_bytes = self._viterbi_decode(payload_bytes, bit_conf=bit_conf)
        else:
            self._last_decode_crc_ok = True
        if not payload_bytes:
            return ""
        payload_bytes = self._decompress(payload_bytes)
        try:
            return payload_bytes.decode("utf-8", errors="replace")
        except Exception:
            return ""

    @staticmethod
    def _to_bytes(data) -> List[int]:
        if isinstance(data, str):
            return list(data.encode("utf-8"))
        if isinstance(data, (bytes, bytearray)):
            return [int(b) & 0xFF for b in data]
        if isinstance(data, list):
            return [int(b) & 0xFF for b in data]
        return []
