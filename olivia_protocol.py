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

"""olivia_protocol.py - Protocol layer for Olivia (TX/RX).

This layer ties together:
- the sync system (tone plan / mode info)
- the chosen FEC handler (Walsh, RS, LDPC, etc.)

The FEC is chosen as follows:
1) If `fec_handler` is passed to the ctor: use it.
2) Otherwise, if `config` defines `OLIVIA_FEC_MODULE` and `OLIVIA_FEC_CLASS`, load it dynamically.
3) Otherwise: default `fec_walsh.WalshFecHandler` (fldigi-compatible Olivia Walsh/FHT).
"""

from __future__ import annotations

from typing import List, Optional, Any

from fec_api import load_fec_handler, safe_decode_symbols
from olivia_sync import get_olivia_sync_system

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


class OliviaProtocol:
    def __init__(self, sync_system=None, fec_handler=None):
        if sync_system is None:
            if config is None:
                raise RuntimeError("sync_system is None and `config` could not be imported")
            sync_system = get_olivia_sync_system("Olivia", config)
        self.sync_system = sync_system

        if fec_handler is None:
            module_name = "fec_walsh"
            class_name = "WalshFecHandler"
            kwargs: dict[str, Any] = {}

            try:
                bps = int(getattr(self.sync_system, "bits_per_symbol", 3))
            except Exception:
                bps = 3

            if config is not None:
                module_name = config.OLIVIA_FEC_MODULE
                class_name = config.OLIVIA_FEC_CLASS
                cfg_kwargs = config.OLIVIA_FEC_KWARGS
                if isinstance(cfg_kwargs, dict):
                    kwargs.update(cfg_kwargs)
            kwargs["bits_per_symbol"] = bps

            try:
                fec_handler = load_fec_handler(module_name, class_name, **kwargs)
            except Exception:
                # Safety default (always try Walsh)
                fec_handler = load_fec_handler("fec_walsh", "WalshFecHandler")

        self.fec_handler = fec_handler
        # Alias
        self.fec = fec_handler

    def symbols_per_byte(self) -> int:
        try:
            return int(self.sync_system.symbols_per_byte())
        except Exception:
            return 3

    def encode(self, data, mode=None) -> List[int]:
        if isinstance(data, str):
            data_bytes = [ord(c) & 0xFF for c in data]
        elif isinstance(data, (bytes, bytearray)):
            data_bytes = [int(b) & 0xFF for b in data]
        elif isinstance(data, list):
            data_bytes = [int(b) & 0xFF for b in data]
        else:
            return []
        return list(self.fec_handler.encode_bytes(data_bytes))

    def decode(
        self,
        symbols,
        mode=None,
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        if symbols is None:
            return []
        sym_list = [int(s) & 0xFF for s in symbols]
        return list(safe_decode_symbols(self.fec_handler, sym_list, conf=conf, snr_db=snr_db, **kwargs))
