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

"""ifkp_protocol.py - Protocol layer for IFKP+ with pluggable FEC."""

from __future__ import annotations

import zlib
from typing import Any, List, Optional, Tuple

from fec_api import load_fec_handler, safe_decode_symbols
from ifkp_sync import get_ifkp_sync_system

try:
    from ifkp_psk import IFKPPSKOverlay  # type: ignore
except Exception as _psk_import_err:  # pragma: no cover
    IFKPPSKOverlay = None  # type: ignore
    print(f"[IFKP] Could not import IFKPPSKOverlay: {_psk_import_err}")

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


class IFKPProtocol:
    def __init__(self, sync_system=None, fec_handler=None, psk_overlay=None):
        self.crc_check_enabled = True
        if sync_system is None:
            if config is None:
                raise RuntimeError("sync_system is None and config could not be imported")
            sync_system = get_ifkp_sync_system("IFKP", config)
        self.sync_system = sync_system

        if fec_handler is None:
            module_name = "fec_viterbi"
            class_name = "ViterbiFecHandler"
            kwargs: dict[str, Any] = {
                "bits_per_symbol": int(getattr(self.sync_system, "bits_per_symbol", 4)),
                "interleave_depth": 8,
                "repeat_blocks": 2,
            }
            if config is not None:
                module_name = str(getattr(config, "IFKP_FEC_MODULE", module_name))
                class_name = str(getattr(config, "IFKP_FEC_CLASS", class_name))
                cfg_kwargs = getattr(config, "IFKP_FEC_KWARGS", {})
                if isinstance(cfg_kwargs, dict):
                    kwargs.update(cfg_kwargs)
            try:
                fec_handler = load_fec_handler(module_name, class_name, **kwargs)
            except Exception:
                fec_handler = load_fec_handler(
                    "fec_viterbi",
                    "ViterbiFecHandler",
                    bits_per_symbol=int(getattr(self.sync_system, "bits_per_symbol", 4)),
                    interleave_depth=8,
                    repeat_blocks=2,
                )

        self.fec_handler = fec_handler
        self.fec = fec_handler

        # Optional DBPSK redundancy overlay.
        # Fully isolated via ifkp_psk.IFKPPSKOverlay (no cross-dependencies
        # with other modems).  When overlay is None, the IFKP pipeline is
        # bit-identical to the pre-overlay build.  The overlay is created
        # whenever TX or RX wants it, regardless of FEC choice (RAW mode
        # is the default: fec_module=None, fec_class=None).
        self.psk_overlay = None
        if psk_overlay is not None:
            self.psk_overlay = psk_overlay
        elif IFKPPSKOverlay is not None and config is not None:
            tx_on = bool(getattr(config, "IFKP_PSK_OVERLAY_TX", False))
            rx_on = bool(getattr(config, "IFKP_PSK_OVERLAY_RX", True))
            if tx_on or rx_on:
                try:
                    psk_mod = getattr(config, "IFKP_PSK_FEC_MODULE", None)
                    psk_cls = getattr(config, "IFKP_PSK_FEC_CLASS", None)
                    kw = getattr(config, "IFKP_PSK_FEC_KWARGS", {})
                    if not isinstance(kw, dict):
                        kw = {}
                    ilv = int(getattr(config, "IFKP_PSK_INTERLEAVE_DEPTH", 16) or 16)
                    self.psk_overlay = IFKPPSKOverlay(
                        fec_module=(str(psk_mod) if psk_mod else None),
                        fec_class=(str(psk_cls) if psk_cls else None),
                        fec_kwargs=dict(kw),
                        interleave_depth=ilv,
                    )
                except Exception as _psk_err:
                    self.psk_overlay = None
                    print(f"[IFKP] PSK overlay init failed: {_psk_err}")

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

    @staticmethod
    def _parse_frame_prefix(frame_bytes: List[int]) -> str:
        """Return best-effort payload prefix without requiring full frame/CRC."""
        if frame_bytes is None or len(frame_bytes) < 2:
            return ""
        safe = [int(b) & 0xFF for b in frame_bytes]
        plen = ((safe[0] & 0xFF) << 8) | (safe[1] & 0xFF)
        if plen <= 0 or plen > 65535:
            return ""
        have = max(0, min(plen, len(safe) - 2))
        if have <= 0:
            return ""
        payload = safe[2 : 2 + have]
        return bytes(payload).decode("latin-1", errors="replace")

    def symbols_per_byte(self) -> int:
        try:
            return int(self.sync_system.symbols_per_byte())
        except Exception:
            return 2

    def encode(self, data, mode: str = "VITERBI") -> List[int]:
        _ = mode
        payload = self._to_bytes(data)
        framed = self._build_frame(payload)
        symbols = list(self.fec_handler.encode_bytes(framed))
        mask = int(getattr(self.sync_system, "symbol_mask", 0x0F))
        return [int(s) & mask for s in symbols]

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

    def _try_relaxed_decode(
        self,
        syms: List[int],
        conf: Optional[List[float]],
        snr_db: Optional[float],
        **kwargs: Any,
    ) -> str:
        """Re-attempt decode with relaxed FEC thresholds for weak signals."""
        fh = self.fec_handler
        saved = {}
        relax = {
            "min_reencode_match": 0.30,
            "min_reencode_match_locked": 0.25,
            "min_reencode_match_disagree": 0.40,
        }
        try:
            for attr, val in relax.items():
                if hasattr(fh, attr):
                    saved[attr] = getattr(fh, attr)
                    setattr(fh, attr, val)
            decoded = safe_decode_symbols(fh, syms, conf=conf, snr_db=snr_db, **kwargs)
        finally:
            for attr, val in saved.items():
                setattr(fh, attr, val)

        text = self._parse_frame(decoded, check_crc=True)
        if text:
            return text
        fallback = self._parse_frame(decoded, check_crc=False)
        if fallback and fallback.startswith("[CRC?] "):
            fallback = fallback[7:]
        if fallback and len(fallback) >= 3:
            printable = sum(1 for c in fallback if 32 <= ord(c) <= 126)
            if printable >= len(fallback) * 0.50:
                return fallback
        if decoded and len(decoded) >= 4:
            raw_text = self._extract_printable(decoded[2:], min_len=4)
            if not raw_text:
                raw_text = self._extract_printable(decoded, min_len=4)
            if raw_text:
                return raw_text
        return ""

    def decode_strict(
        self,
        symbols,
        mode: str = "VITERBI",
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> str:
        """MFSK decode that returns text only when CRC validates.

        Used by callers (e.g., modem) that want a clean "CRC OK?" signal
        before deciding whether to try the PSK overlay fallback.
        """
        _ = mode
        if symbols is None:
            return ""
        mask = int(getattr(self.sync_system, "symbol_mask", 0x0F))
        syms = [int(s) & mask for s in symbols]
        decoded_bytes = safe_decode_symbols(self.fec_handler, syms, conf=conf, snr_db=snr_db, **kwargs)
        return self._parse_frame(decoded_bytes, check_crc=self.crc_check_enabled) or ""

    def decode_relaxed(
        self,
        symbols,
        mode: str = "VITERBI",
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> str:
        """Relaxed (non-CRC) extraction of whatever printable text remains."""
        _ = mode
        if symbols is None:
            return ""
        mask = int(getattr(self.sync_system, "symbol_mask", 0x0F))
        syms = [int(s) & mask for s in symbols]
        return self._try_relaxed_decode(syms, conf, snr_db, **kwargs)

    def decode(
        self,
        symbols,
        mode: str = "VITERBI",
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> str:
        text = self.decode_strict(symbols, mode=mode, conf=conf, snr_db=snr_db, **kwargs)
        if text:
            return text
        return self.decode_relaxed(symbols, mode=mode, conf=conf, snr_db=snr_db, **kwargs)

    def decode_prefix(
        self,
        symbols,
        mode: str = "VITERBI",
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> str:
        """Best-effort incremental decode used for streaming UI updates."""
        _ = mode
        if symbols is None:
            return ""
        mask = int(getattr(self.sync_system, "symbol_mask", 0x0F))
        syms = [int(s) & mask for s in symbols]
        decoded_bytes = safe_decode_symbols(self.fec_handler, syms, conf=conf, snr_db=snr_db, **kwargs)
        return self._parse_frame_prefix(decoded_bytes)

    # ------------------------------------------------------------------
    # Optional DBPSK redundancy overlay (no-op when psk_overlay is None)
    # ------------------------------------------------------------------
    def has_psk_overlay(self) -> bool:
        return self.psk_overlay is not None

    # ------------------------------------------------------------------
    # PSK signature mode
    # ------------------------------------------------------------------
    # Fixed 8-byte signature frame:
    #   [0]   length byte (1..6 = number of valid ASCII chars)
    #   [1-6] ASCII chars (zero-padded to 6 bytes)
    #   [7]   CRC-8 over [length] + ascii[:6]
    SIGNATURE_FRAME_BYTES = 8
    SIGNATURE_MAX_CHARS = 6

    @staticmethod
    def _crc8(data: List[int]) -> int:
        """CRC-8-CCITT (poly 0x07, init 0x00) over a byte list."""
        crc = 0
        for b in data:
            crc ^= int(b) & 0xFF
            for _ in range(8):
                crc = ((crc << 1) ^ 0x07) if (crc & 0x80) else (crc << 1)
                crc &= 0xFF
        return crc

    @classmethod
    def _build_signature_frame(cls, signature: str) -> List[int]:
        """Pack a signature string into the fixed 8-byte frame."""
        sig = (signature or "").strip().upper()
        try:
            sig_bytes = sig.encode("ascii", errors="replace")[: cls.SIGNATURE_MAX_CHARS]
        except Exception:
            sig_bytes = b""
        sig_len = len(sig_bytes)
        framed = [sig_len] + list(sig_bytes) + [0] * (cls.SIGNATURE_MAX_CHARS - sig_len)
        framed.append(cls._crc8(framed))
        return framed

    def encode_psk_signature_bits(
        self,
        signature: str,
        n_target_bits: int,
    ) -> Tuple[List[int], int]:
        """Encode the operator's signature into the PSK bit budget.

        Returns ``(bits, rep_size)`` where ``bits`` is exactly
        ``n_target_bits`` long (zero-padded if leftover) and ``rep_size``
        is the per-repetition coded-bit length.  Returns ``([], 0)`` if
        the overlay is missing, the signature is empty, or one
        repetition does not fit in the budget — in which case the
        modulator should skip PSK injection for the frame entirely.
        """
        if self.psk_overlay is None or n_target_bits <= 0:
            return [], 0
        sig = (signature or "").strip()
        if not sig:
            return [], 0
        try:
            framed = self._build_signature_frame(sig)
            bits, rep_size = self.psk_overlay.encode_bits_repeated(
                framed, int(n_target_bits)
            )
            return [int(b) & 1 for b in (bits or [])], int(rep_size)
        except Exception:
            return [], 0

    def decode_psk_signature(
        self,
        bits: List[int],
        rep_size: int,
        conf: Optional[List[float]] = None,
        soft: Optional[List[float]] = None,
    ) -> Tuple[str, str]:
        """Decode a PSK bit stream into the operator's signature.

        Returns ``(signature_str, status)`` where ``status`` is one of:
          * ``"ok"``      — CRC validated, signature non-empty
          * ``"corrupt"`` — bits decoded but CRC mismatched / invalid
          * ``"empty"``   — no PSK bits available or decoder failure
        """
        if self.psk_overlay is None or not bits or rep_size <= 0:
            return "", "empty"
        try:
            decoded = self.psk_overlay.decode_bits_repeated(
                list(bits),
                int(rep_size),
                self.SIGNATURE_FRAME_BYTES,
                conf=list(conf) if conf is not None else None,
                soft=list(soft) if soft is not None else None,
            )
        except Exception:
            return "", "corrupt"
        if not decoded or len(decoded) < self.SIGNATURE_FRAME_BYTES:
            return "", "corrupt"
        sig_len = int(decoded[0]) & 0xFF
        if sig_len < 1 or sig_len > self.SIGNATURE_MAX_CHARS:
            return "", "corrupt"
        crc_rx = int(decoded[self.SIGNATURE_FRAME_BYTES - 1]) & 0xFF
        crc_calc = self._crc8(decoded[: self.SIGNATURE_FRAME_BYTES - 1])
        if crc_rx != crc_calc:
            return "", "corrupt"
        try:
            sig_str = bytes(decoded[1 : 1 + sig_len]).decode("ascii", errors="replace")
        except Exception:
            return "", "corrupt"
        sig_str = "".join(c for c in sig_str if c.isprintable())
        if not sig_str:
            return "", "corrupt"
        return sig_str, "ok"
