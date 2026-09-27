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

import time
import sys

# Try to import pyserial. If it is missing, fall back to a dummy class
# so the program does not crash.
try:
    import serial
except ImportError:
    serial = None

# v158: the one open serial handle kept across close()/__init__ pairs.  Every
# mode stop closes the CAT and every mode start opens it again (36 sites in
# radioterminal.py); the port itself opens in 4 ms, but __init__'s settle +
# init-command waits cost 0.15 s and close() 0.03 s per switch - on the Tk
# thread, inside the RSID switch budget.  close() parks the handle here
# (PTT already released) and the next __init__ for the same port and baud
# takes it back without the waits.  Only one handle is parked: a different
# port closes the parked one, so no port is held that the operator left.
# ponytail: process-wide single slot; on_closing need not empty it - the OS
# closes the handle with the process.
_PARKED = {}


def close_parked():
    """Really close the parked handle - before another controller (COM PTT)
    opens the same port, and at program exit."""
    for key in list(_PARKED):
        try:
            _PARKED.pop(key).close()
        except Exception:
            pass


class CatControl:
    """
    Handles PTT control over CAT (CI-V) for ICOM radios.
    """
    def __init__(self, port=None, baud=9600, address=0x7A, debug=False):
        self.port = port
        self.baud = baud
        self.address = address # Default 0x7A for ICOM-7600
        self.ser = None
        self.enabled = False
        self.debug = debug

        parked = _PARKED.pop((port, baud), None)
        for other in list(_PARKED):
            try:
                _PARKED.pop(other).close()
            except Exception:
                pass
        if parked is not None:
            self.ser = parked
            self.enabled = True
            return
        if port:
            if serial is None:
                print("[CAT Warning] 'pyserial' is not installed. CAT disabled.")
                print("              Run: pip install pyserial")
            else:
                try:
                    # Try to open the port
                    self.ser = serial.Serial(
                        port=self.port,
                        baudrate=self.baud,
                        timeout=0.5,
                        bytesize=serial.EIGHTBITS,
                        parity=serial.PARITY_NONE,
                        stopbits=serial.STOPBITS_ONE,
                        rtscts=False,
                        dsrdtr=False
                    )
                    # Reset the RTS and DTR lines to get a clean starting state
                    try:
                        self.ser.rts = False
                        self.ser.dtr = False
                    except Exception:
                        try:
                            self.ser.setRTS(False)
                            self.ser.setDTR(False)
                        except Exception:
                            pass
                    self.enabled = True
                    # Wait a moment after initialisation so the port is ready
                    time.sleep(0.1)
                    # Send an initial RX command so the radio is in a known state
                    try:
                        init_cmd = bytearray([
                            0xFE, 0xFE,
                            self.address,
                            0xE0,
                            0x1C, 0x00, 0x00,  # TX OFF
                            0xFD
                        ])
                        self.ser.write(init_cmd)
                        self.ser.flush()
                        time.sleep(0.05)  # Short wait after the init command
                    except Exception:
                        pass
                    # Decode detail is hidden - do not print it to the terminal
                    # print(f"[CAT] Connected to {port} @ {baud}bd (Addr: {hex(address)})")
                except Exception as e:
                    print(f"[CAT Error] Could not open {port}: {e}")
                    self.enabled = False
                    self.ser = None

    def set_ptt(self, active: bool, debug=None):
        """Send the CI-V command for TX (1C 00 01) or RX (1C 00 00)."""
        # Use provided debug flag, or fall back to instance debug flag
        debug_enabled = debug if debug is not None else self.debug
        
        if not self.enabled:
            if debug_enabled:
                print(f"[CAT Debug] set_ptt({active}) called, but CAT is not enabled (enabled={self.enabled})")
            return
        if not self.ser:
            if debug_enabled:
                print(f"[CAT Debug] set_ptt({active}) called, but the serial port is None")
            return

        # ICOM CI-V protocol structure:
        # FE FE [Radio Addr] [Controller Addr] [Cmd] [Sub] [Data] FD
        
        # Radio Addr: 0x7A (ICOM-7600 default) or 0x94 (ICOM-7300)
        # Controller Addr: 0xE0 (Standard PC)
        # Cmd: 0x1C (Transceiver control)
        # Sub: 0x00 (TX set)
        # Data: 0x01 (ON) / 0x00 (OFF)
        
        cmd_byte = 0x01 if active else 0x00
        
        # Build the byte array
        # Note: self.address must be an int, for example 0x7A or 0x94
        command = bytearray([
            0xFE, 0xFE,      # Preamble
            self.address,    # To Address (Radio)
            0xE0,            # From Address (PC)
            0x1C,            # Command: Control
            0x00,            # Subcommand: TX Set
            cmd_byte,        # Data: 1=On, 0=Off
            0xFD             # End of Message
        ])

        try:
            if debug_enabled:
                print(f"[CAT Debug] Sending PTT command: {'TX ON' if active else 'TX OFF'} to addr {hex(self.address)}")
            # Send the command twice so the radio receives it; some radios (e.g. IC-7300) need this
            self.ser.write(command)
            self.ser.flush()
            time.sleep(0.02)  # Short wait between the two sends
            self.ser.write(command)  # send once more
            self.ser.flush()
            if debug_enabled:
                print(f"[CAT Debug] PTT command sent OK (2x)")
        except Exception as e:
            # Transient CP210x/USB serial glitches (PermissionError 13, WriteFile
            # failed) can drop a PTT command — critically a TX-OFF. Reopen the port
            # and retry once so PTT is reliably released.
            print(f"[CAT Error] PTT write failed ({e}); reopening port and retrying...")
            try:
                if self.ser:
                    try:
                        self.ser.close()
                    except Exception:
                        pass
                self.ser = serial.Serial(
                    port=self.port, baudrate=self.baud, timeout=0.5,
                    bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE, rtscts=False, dsrdtr=False,
                )
                time.sleep(0.15)
                self.ser.write(command)
                self.ser.flush()
                time.sleep(0.02)
                self.ser.write(command)
                self.ser.flush()
                print(f"[CAT] PTT {'ON' if active else 'OFF'} retry OK after reopen")
            except Exception as e2:
                print(f"[CAT Error] PTT retry after reopen also failed: {e2}")

    # ------------------------------------------------------------------
    #  CI-V query helpers (RF power, S-meter) — used by the RSID low-SNR test
    # ------------------------------------------------------------------
    def _civ_query(self, sub_cmd: bytes, timeout: float = 0.5):
        """Send a CI-V read command and return its response data bytes.

        Returns the bytes *after* the echoed sub-command in the radio's reply
        frame (FE FE E0 <addr> <sub_cmd...> <data...> FD), or None on failure.
        Handles the CI-V bus echo by scanning all FD-terminated frames and
        picking the one addressed to the controller (0xE0).
        """
        if not self.enabled or not self.ser:
            return None
        try:
            self.ser.reset_input_buffer()
            frame = bytearray([0xFE, 0xFE, self.address, 0xE0]) + bytes(sub_cmd) + bytes([0xFD])
            self.ser.write(frame)
            self.ser.flush()
            deadline = time.time() + timeout
            buf = bytearray()
            while time.time() < deadline:
                n = self.ser.in_waiting if hasattr(self.ser, "in_waiting") else 0
                chunk = self.ser.read(n or 1)
                if chunk:
                    buf += chunk
                    if buf.count(0xFD) >= 2 or (buf.count(0xFD) >= 1 and len(buf) > 8):
                        pass
                if 0xFD in buf:
                    # try to parse a controller-addressed reply
                    parts = bytes(buf).split(b"\xfd")
                    for p in parts:
                        if len(p) >= 6 and p[0] == 0xFE and p[1] == 0xFE and p[2] == 0xE0:
                            # p = FE FE E0 addr <sub_cmd...> <data...>
                            payload = p[4:]
                            if payload[:len(sub_cmd)] == bytes(sub_cmd):
                                return bytes(payload[len(sub_cmd):])
            return None
        except Exception as e:
            if self.debug:
                print(f"[CAT Debug] _civ_query error: {e}")
            return None

    @staticmethod
    def _bcd2(data: bytes):
        """Decode 2-byte CI-V BCD level (0000-0255) to an int 0..255."""
        if not data or len(data) < 2:
            return None
        hi, lo = data[0], data[1]
        return ((hi >> 4) * 1000 + (hi & 0x0F) * 100
                + (lo >> 4) * 10 + (lo & 0x0F))

    def set_power(self, pct: float, debug=None):
        """Set RF output power (0-100%) via CI-V 0x14 0x0A (level 0..255 BCD)."""
        debug_enabled = debug if debug is not None else self.debug
        if not self.enabled or not self.ser:
            return False
        v = int(max(0, min(255, round(pct / 100.0 * 255))))
        hundreds, tens, ones = v // 100, (v // 10) % 10, v % 10
        d1 = (0 << 4) | hundreds
        d2 = (tens << 4) | ones
        frame = bytearray([0xFE, 0xFE, self.address, 0xE0, 0x14, 0x0A, d1, d2, 0xFD])
        try:
            self.ser.write(frame)
            self.ser.flush()
            if debug_enabled:
                print(f"[CAT Debug] set_power({pct:.1f}%) -> level {v} (0x{d1:02X}{d2:02X})")
            return True
        except Exception as e:
            print(f"[CAT Error] set_power failed: {e}")
            return False

    def read_power(self):
        """Read RF output power setting (0..255) via CI-V 0x14 0x0A."""
        return self._bcd2(self._civ_query(bytes([0x14, 0x0A])))

    def read_smeter(self):
        """Read S-meter level (0..255) via CI-V 0x15 0x02. Only valid in RX."""
        return self._bcd2(self._civ_query(bytes([0x15, 0x02])))

    def close(self):
        """Release PTT and park the port for the next CatControl (v158);
        the handle is only really closed when another port replaces it."""
        if self.ser:
            try:
                # Release PTT before closing
                try:
                    self.set_ptt(False)
                except Exception:
                    pass
                if self.ser.is_open:
                    _PARKED[(self.port, self.baud)] = self.ser
                else:
                    self.ser.close()
            except Exception:
                pass
        self.ser = None
        self.enabled = False