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

# com_ptt.py
# PTT control over a COM port without CAT, by toggling RTS/DTR.
# Requires pyserial (pip install pyserial)

from __future__ import annotations

try:
    import serial  # type: ignore
except ImportError:
    serial = None


class ComPttControl:
    """
    Simple PTT control via the RS-232 control lines.
    - line: "rts", "dtr" or "both"
    - invert: when True the logic is inverted; some interfaces are active low
    """

    def __init__(
        self,
        port: str | None = None,
        baud: int = 9600,
        line: str = "rts",
        invert: bool = False,
        timeout: float = 0.2,
    ):
        self.enabled = False
        self.port = port
        self.baud = baud
        self.line = (line or "rts").lower()
        self.invert = bool(invert)
        self._ser = None

        if not self.port:
            return

        if serial is None:
            print("[PTT] pyserial missing (pip install pyserial). COM-PTT disabled.")
            return

        try:
            # No data is sent; the port is opened only to drive RTS/DTR.
            self._ser = serial.Serial(
                port=self.port,
                baudrate=self.baud,
                timeout=timeout,
                write_timeout=timeout,
            )
            self.enabled = True
            # Start in RX (PTT off)
            self.set_ptt(False)
            print(f"[PTT] COM-PTT enabled on {self.port} (baud={self.baud}, line={self.line}, invert={self.invert})")
        except Exception as e:
            print(f"[PTT] Could not open {self.port}: {e}")
            self.enabled = False
            self._ser = None

    def set_ptt(self, on: bool) -> None:
        if not self.enabled or self._ser is None:
            return

        level = bool(on)
        if self.invert:
            level = not level

        try:
            if self.line in ("rts", "both"):
                # in practice pyserial supports both the property and the method form
                try:
                    self._ser.rts = level
                except Exception:
                    self._ser.setRTS(level)

            if self.line in ("dtr", "both"):
                try:
                    self._ser.dtr = level
                except Exception:
                    self._ser.setDTR(level)

        except Exception as e:
            # A failure here must not bring down the TX/RX loop
            print(f"[PTT] set_ptt error: {e}")

    def close(self) -> None:
        try:
            if self._ser is not None:
                # Release PTT before closing
                try:
                    self.set_ptt(False)
                except Exception:
                    pass
                self._ser.close()
        except Exception:
            pass
        finally:
            self._ser = None
            self.enabled = False
