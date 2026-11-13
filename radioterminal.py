#!/usr/bin/env python3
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
RadioTerminal - Multi-mode digital HF terminal
Graphical user interface for SCAMP, Olivia, HFCSS, IFKP+, FHSS, FHSS8,
BitSchreiber, Rattlegram, Rattlegram-HF, Rattlegram-HF-ARQ, VGR4FSK,
RTTY, LightFHSS, WinTOR and WinTOR-FEC modems.

Designed and developed by Steinar Aanesland (LA5VNA) in collaboration
with Claude (Anthropic).  Ported from open-source DSP principles.

Windows 11 compatible.
"""

from __future__ import annotations

# v154: the audio capture child (rt_capture.py) is this exe run again with
# --capture - PyInstaller has no python.exe to spawn.  Dispatched HERE, before
# the heavy imports below, the child loads the stdlib + rt_capture + sounddevice
# only; dispatched from main() it paid every import first (measured:
# 12.5 s onedir / 19-20 s onefile against rt_capture.READY_TIMEOUT_S = 15 s).
# From source this block is never reached: CaptureStream.command() runs
# rt_capture.py directly, and the station's own argv[1] is never --capture.
import sys
if len(sys.argv) > 1 and sys.argv[1] == "--capture":
    import rt_capture
    sys.exit(rt_capture.main(sys.argv[2:]))

# Version history lives in Read_me_Changelog.txt, not in this file.
# Increment APP_VERSION / APP_VERSION_DATE below on changes and add the
# changelog entry there.
APP_VERSION = 176
APP_VERSION_DATE = "13.11.2026"

# FEC protocols - brief overview for F1 help
FEC_HELP_TEXT = """
FEC PROTOCOLS - OVERVIEW
========================

WALSH - Walsh-Hadamard / FHT (fldigi-compatible)
  7-bit ASCII, 64-symbol blocks, Fast Hadamard Transform.
  Advantages: fldigi-compatible, proven on HF, low overhead.
  Drawbacks: 7-bit ASCII only (no extended characters).

RS - Reed-Solomon (8,4)
  Advantages: Simple, fast, good for short messages. Default choice.
  Drawbacks: Limited error correction.

GOLAY - Golay (24,12)
  Advantages: Good error correction, compatible with fldigi/SCAMP.
  Drawbacks: Fixed block sizes.

VITERBI - Viterbi (K=7, R=1/2)
  Advantages: Good for continuous streams, widely used in radio.
  Drawbacks: Higher computational load.

TURBO - Turbo coding
  Advantages: Very strong error correction, near Shannon limit.
  Drawbacks: Heavier processing, added latency.

LDPC - Low-Density Parity-Check
  Advantages: Strong performance, suitable for LF (e.g. 137 kHz).
  Drawbacks: Requires more computation.

POLAR - Polar CRC-SCL (Polar + CRC + Successive Cancellation List)
  Advantages: Modern approach, good performance.
  Drawbacks: Newer, fewer external implementations.

BCH - Bose-Chaudhuri-Hocquenghem
  Advantages: Good block error correction, flexible.
  Drawbacks: Performance depends on parameter choices.

DEEP_FAST - Deep Space Fast (HF-friendly)
  Concatenated RS + Viterbi, optimized for HF.
  Advantages: Faster lock and text on HF, still robust.
  Drawbacks: Weaker correction than full deep-space profile.

"""

WINTOR_HELP_TEXT = """\
WinTOR — ARQ text mode for HF
══════════════════════════════════════════════════════════════════

OVERVIEW
WinTOR is a stop-and-wait ARQ text mode built on a 2-tone FSK PHY
with preamble + sync-word + matched-filter sync (V2 PHY).

   • Mark = 1600 Hz, Space = 1400 Hz, centered at 1500 Hz
   • 200 baud data frames (20-byte payload) / 100 baud CS-ACKs
   • CRC-16 protected, automatic retransmits, role-swap support
   • AUTO-CAL tracks sound-card clock drift over the session


GETTING STARTED
1. Set your callsign in Setup → CAT Settings (Callsign field) and
   choose your CAT-port or PTT-line.
2. Pick your USB CODEC as input AND output device (Setup → Audio
   Setup → Input/Output device).
3. Make sure the radio is tuned to a clear frequency and the mode
   is USB/DATA (so 1.4-1.6 kHz audio is faithfully modulated).
4. Choose System → WinTOR.


COMMANDS (type in Send Text and press Enter or click Send)

   /connect <CALLSIGN>      Initiate call. You become master (ISS).
                            The runner sends CALLSYNC frames until
                            the peer answers with CS1/CS2.

   /disconnect              Queue QRT (clean disconnect). Both
   /qrt                     stations return to IDLE.

   /cancel                  Abort a CALLING attempt and go IDLE.

   <any other text>         Queued for transmission once LINKED.
                            Works from BOTH master and slave —
                            slave-typed text triggers an automatic
                            role-swap so the IRS becomes ISS.


GUI INDICATORS

   Status bar (top)         WinTOR idle / listening
                            WinTOR calling <peer>...
                            WinTOR LINKED with <peer> (tx|rx)
                            WinTOR disconnecting...

   Received Text header:
     OK SYNC: ...            Sync indicator (green) — peer carrier
                             detected on the air.
     [CRC OK]                Flashes briefly (3 s) each time a
                             frame is decoded successfully.

   Sent Text                Text turns green and bold once it
                            has been transmitted.


KEYBOARD

   Enter                    Trigger Send (same as Send button).
   Shift+Enter              Insert a literal newline in the draft.


PROTOCOL NOTES

   • First T_retransmit is computed from PTT/audio timing as
     ~1.4 s and adapts to observed RTT (EMA, 2.5× margin).
   • Master watchdog: gives up after 8 unsuccessful retransmits.
   • Slave watchdog: gives up after 5 × T_retransmit (min 90 s)
     of silence in LINKED phase.
   • No turn-taking: every frame carries both the acknowledgement
     of the peer's last frame and this station's own text, so both
     stations send on every exchange (wintor_link.py). There is no
     break-in.

   • UTF-8 chars (æ, ø, å, ä, …) are transmitted byte-exact in
     ASCII mode. Frames containing only 7-bit ASCII still use
     Huffman compression (≈ 30 % less air-time).


OVER-AIR TIPS

   • Use a dummy load for first-link tests — the protocol is
     verified there before stepping onto a real antenna.
   • IC-7300 / IC-7600 USB CODEC: leave the radio at its default
     sample rate; the modem opens a persistent 48 kHz stereo
     OutputStream so Windows-MME shared-mode resampling is
     avoided. Master TX audio output goes to both stereo channels
     to match what the radio's modulator expects.
   • CAT-PTT works well; COM/RTS-DTR PTT is even faster (~150 ms
     less per TX cycle). Adjust ptt_lead in Setup if you switch.


TROUBLESHOOTING

   Slave never goes LINKED while master sends CALLSYNC
     → Check that the slave actually hears the master's audio
       (TX-monitor on master, S-meter on slave). Check that the
       slave's input device is the radio's USB CODEC mic.
       Confirm both radios are on the same dial frequency.

   Frames decoded but text shows as ??? or garbled
     → That is mid-frame UTF-8 split + display codepage.
       The bytes are correct; the GUI font may not render them.

   Long PTT relay clicks back-to-back
     → A 250 ms minimum gap is enforced between PTT cycles.
       If you still observe it, increase ptt_tail in Setup.
"""

import sys
import threading
import time
import queue
import subprocess
import os
import json
from datetime import datetime
from typing import Optional, List

# OpenBLAS thread cap - MUST be set before the first numpy import anywhere in
# this process.  Measured (v120, solo IFKP listen runs on radio
# noise): numpy's bundled OpenBLAS
# spawns one worker thread per logical CPU (8 on a 4-core test PC) for the
# small real-time matmuls (acquisition scan, tone demod) and busy-spins them
# between calls.  Colliding with the PortAudio callback, the RSID thread and
# Tk, one 64 ms audio block then cost 28-320 ms wall live (episodic) against
# 8 ms for the same code offline - the IFKP RX worker fell to ~0.18x real
# time, the 600-block queue overran, and both stations went deaf in a live
# test.  With a single BLAS thread the same block costs a
# steady 12-13 ms live with zero queue drops.  The matmuls here are far too
# small for multi-threaded BLAS to help; real-time stability matters more
# than peak throughput.  setdefault so an operator can still override from
# the environment.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

try:
    import tkinter as tk
    from tkinter import ttk, scrolledtext, messagebox, simpledialog, filedialog
except ImportError:
    print("tkinter is not available. Install Python with tkinter support.")
    sys.exit(1)

import wave

try:
    import serial
except ImportError:
    serial = None

import numpy as np
# v158: matplotlib is no longer imported here.  It served only the in-process
# waterfall window (create_waterfall_window, removed - nothing called it; the
# waterfall runs in waterfall_monitor.py's own process) and cost 1.2 s of the
# 5.6-s import time measured.

# SCAMP imports - wrapped in try/except for independence
try:
    from scamp_modem import AudioConfig, ScampHfModem, AudioDuplexEngine, sd
    SCAMP_AVAILABLE = True
except ImportError as e:
    SCAMP_AVAILABLE = False
    ScampHfModem = None
    AudioDuplexEngine = None
    AudioConfig = None
    sd = None
    print(f"SCAMP modules not available: {e}")

if sd is None:
    try:
        import sounddevice as sd  # type: ignore
    except Exception:
        sd = None

from cat_control import CatControl, close_parked as close_parked_cat
from com_ptt import ComPttControl
from rt_wav import WavController
from rt_polarity import PolarityController
from rt_config_defaults import _build_fhss8_config, _ensure_runtime_config_defaults, _set_mode_centres
from rt_menu import build_system_menu_items
from rt_modes import is_known_mode, card_for
import rt_rxview
import rt_txplay
import rt_capture

# Waterfall ID import - wrapped in try/except for independence
try:
    from waterfall_id import generate_waterfall_text, build_wf_id_text
    WF_ID_AVAILABLE = True
except ImportError:
    WF_ID_AVAILABLE = False
    print("waterfall_id module is not available. WF-ID will not work.")

# Config loading
# For PyInstaller exe: try loading config.py from the exe folder first (if it exists)
# This allows overriding settings by placing config.py in the same folder as the exe file
config = None
config_path = None
if getattr(sys, 'frozen', False):
    # Running as exe – try loading config.py from the exe folder first (if it exists)
    # This allows overriding settings by placing config.py in the same folder as the exe file
    try:
        exe_dir = os.path.dirname(sys.executable) if hasattr(sys, '_MEIPASS') else os.path.dirname(os.path.abspath(sys.executable))
        external_config_path = os.path.join(exe_dir, "config.py")
        if os.path.exists(external_config_path):
            # Add exe folder to Python path to import external config
            if exe_dir not in sys.path:
                sys.path.insert(0, exe_dir)
            config_path = os.path.abspath(external_config_path)
            # Decode info hidden – do not print to terminal
            # print(f"[DEBUG] Config file: {config_path}")
            # Reload config to use external version
            if 'config' in sys.modules:
                import importlib
                config = importlib.reload(sys.modules['config'])
            else:
                import config
        else:
            # No external config, use bundled version (included in exe)
            import config
            # Try to locate bundled config path
            try:
                if hasattr(config, '__file__'):
                    config_path = os.path.abspath(config.__file__)
                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Config file: {config_path}")
                else:
                    # Config is bundled in exe, display exe path
                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Config file: bundled in exe ({os.path.abspath(sys.executable)})")
                    pass
            except:
                # Decode info hidden – do not print to terminal
                # print(f"[DEBUG] Config file: bundled in exe ({os.path.abspath(sys.executable)})")
                pass
    except ImportError as e:
        # Fallback to bundled version
        try:
            import config
            try:
                if hasattr(config, '__file__'):
                    config_path = os.path.abspath(config.__file__)
                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Config file: {config_path}")
                else:
                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Config file: bundled in exe ({os.path.abspath(sys.executable)})")
                    pass
            except:
                # Decode info hidden – do not print to terminal
                # print(f"[DEBUG] Config file: bundled in exe ({os.path.abspath(sys.executable)})")
                pass
        except ImportError:
            print(f"[ERROR] Could not load config.py: {e}")
            raise
else:
    # Running as Python script – normal import
    import config
    # Find config.py path
    try:
        config_path = os.path.abspath(config.__file__)
        # Decode info hidden – do not print to terminal
        # print(f"[DEBUG] Config file: {config_path}")
    except:
        # Fallback: try to find config.py in the script folder
        script_dir = os.path.dirname(__file__)
        possible_config_path = os.path.join(script_dir, "config.py")
        if os.path.exists(possible_config_path):
            config_path = os.path.abspath(possible_config_path)
            # Decode info hidden – do not print to terminal
            # print(f"[DEBUG] Config file: {config_path}")


# _ensure_runtime_config_defaults moved to rt_config_defaults.py (imported above).


_ensure_runtime_config_defaults(config)

# The SoftARQ/PACTOR1-ARQ mode has been removed. Stubs so that legacy call sites
# in radioterminal.py do not raise NameError; all SoftARQ branches are dead code.
FEC_ARQ_AVAILABLE = False
ArqHandler = None
create_fec_manager = None
OLIVIA_AVAILABLE = False
SoftARQModem = None

# Olivia (fldigi-compatible) imports - wrapped in try/except for independence
try:
    from olivia_modem import OliviaModem
    OLIVIA_FLDIGI_AVAILABLE = True
except ImportError as e:
    OLIVIA_FLDIGI_AVAILABLE = False
    OliviaModem = None
    print(f"Olivia (fldigi-compatible) modules not available: {e}")

# CSS (LoRa-like chirp spread spectrum) imports - wrapped in try/except for independence
try:
    from css_modem import CSSModem
    CSS_AVAILABLE = True
except ImportError as e:
    CSS_AVAILABLE = False
    CSSModem = None
    print(f"CSS modules not available: {e}")


# FHSS (Frequency Hopping Spread Spectrum) imports
try:
    from fhss_modem import FHSSModem
    FHSS_AVAILABLE = True
except ImportError as e:
    FHSS_AVAILABLE = False
    FHSSModem = None
    print(f"FHSS modules not available: {e}")


# _build_fhss8_config now lives in rt_config_defaults.py (imported above).

# IFKP+ imports - wrapped in try/except for independence
# Explicit imports for ifkp_psk and fec_viterbi so PyInstaller includes
# them in the exe bundle (they are otherwise only imported inside
# try/except blocks in ifkp_protocol.py and ifkp_psk.py, which
# PyInstaller's static analysis may not trace).
try:
    import ifkp_psk  # noqa: F401  # PyInstaller hint
except Exception:
    pass
try:
    import fec_viterbi  # noqa: F401  # PyInstaller hint
except Exception:
    pass

try:
    from ifkp_modem import IFKPModem
    IFKP_AVAILABLE = True
except ImportError as e:
    IFKP_AVAILABLE = False
    IFKPModem = None
    print(f"IFKP modules not available: {e}")

# BitSchreiber (Hellschreiber-inspired OOK) imports
try:
    from bs_modem import BSModem
    BS_AVAILABLE = True
except ImportError as e:
    BS_AVAILABLE = False
    BSModem = None
    print(f"BitSchreiber modules not available: {e}")

# Rattlegram (COFDM burst modem) imports
try:
    from rattlegram_modem import RattlegramModem
    RATTLEGRAM_AVAILABLE = True
except ImportError as e:
    RATTLEGRAM_AVAILABLE = False
    RattlegramModem = None
    print(f"Rattlegram modules not available: {e}")

# Rattlegram-HF / RGHF (HF-optimised COFDM burst modem) imports
try:
    from rghf_modem import RGHFModem
    RGHF_AVAILABLE = True
except ImportError as e:
    RGHF_AVAILABLE = False
    RGHFModem = None
    print(f"Rattlegram-HF modules not available: {e}")

# VGR4FSK (4-FSK + triple FEC: Viterbi + Golay + Reed-Solomon) imports
try:
    from vgr4fsk_modem import VGR4FSKModem
    VGR4FSK_AVAILABLE = True
except ImportError as e:
    VGR4FSK_AVAILABLE = False
    VGR4FSKModem = None
    print(f"VGR4FSK modules not available: {e}")

# RTTY (Baudot FSK with AM-FEC: RS / Viterbi / DUAL) imports
try:
    from rtty_modem import RTTYModem
    RTTY_AVAILABLE = True
except ImportError as e:
    RTTY_AVAILABLE = False
    RTTYModem = None
    print(f"RTTY modules not available: {e}")

# LightFHSS (adaptive MFSK RS/Turbo, 3-band frequency hopping) imports
# Explicit sub-dependency hints so PyInstaller includes them in the bundle
try:
    import lightfhss_sync      # noqa: F401  PyInstaller hint
    import lightfhss_protocol  # noqa: F401  PyInstaller hint
except Exception:
    pass
try:
    from lightfhss_modem import LightFHSSModem
    LIGHTFHSS_AVAILABLE = True
except ImportError as e:
    LIGHTFHSS_AVAILABLE = False
    LightFHSSModem = None
    print(f"LightFHSS modules not available: {e}")

# WinTOR (2-tone FSK, preamble + sync-word, matched-filter V2 PHY) imports
# Explicit sub-dependency hints so PyInstaller includes them in the bundle
try:
    import wintor             # noqa: F401  PyInstaller hint (codec)
    import wintor_phy         # noqa: F401  PyInstaller hint (V1 PHY)
    import wintor_phy_v2      # noqa: F401  PyInstaller hint (V2 PHY)
except Exception:
    pass
try:
    from wintor_modem import WinTORModem
    WINTOR_AVAILABLE = True
except ImportError as e:
    WINTOR_AVAILABLE = False
    WinTORModem = None
    print(f"WinTOR modules not available: {e}")

try:
    from wintorfec_modem import WinTORFecModem
    WINTORFEC_AVAILABLE = True
except ImportError as e:
    WINTORFEC_AVAILABLE = False
    WinTORFecModem = None
    print(f"WinTOR-FEC modules not available: {e}")

try:
    import rghfarq_protocol     # noqa: F401  PyInstaller hint
    import rghfarq_sync         # noqa: F401  PyInstaller hint
    from rghfarq_modem import RGHFARQModem
    RGHFARQ_AVAILABLE = True
except ImportError as e:
    RGHFARQ_AVAILABLE = False
    RGHFARQModem = None
    print(f"Rattlegram-HF-ARQ modules not available: {e}")


# The ARQ family: every mode that runs a connected, acknowledged link instead
# of firing bursts into the void. Today that is plain WinTOR, its
# forward-error-corrected variant, and Rattlegram-HF-ARQ.
#
# They are separate entries in the System menu and separate modes on the air
# (no two of the wire formats are compatible), but inside the GUI they are one
# mode: same audio callback, same RX/step/TX-pump workers, same persistent
# OutputStream, same ARQ control bar, CRC badge and sync indicator. The only
# thing that differs is which modem class start_wintor() constructs -- they
# all present the same API.
#
# Everything below therefore tests membership of this tuple rather than
# equality with "WINTOR". Adding a mode by duplicating that ~900-line
# machinery would have meant maintaining near-identical copies of the most
# timing-sensitive code in the application.
ARQ_MODES = ("WINTOR", "WINTORFEC", "RGHFARQ")

# Members whose modem is a WinTOR-family 2-FSK modem. Used for the settings
# that only those have -- HARQ chase combining, PHY version, tone calibration.
WINTOR_MODES = ("WINTOR", "WINTORFEC")


def _is_arq_mode(name) -> bool:
    """True when `name` is any member of the ARQ family (case-insensitive)."""
    return bool(name) and str(name).upper().strip() in ARQ_MODES


def _is_wintor_mode(name) -> bool:
    """True when `name` is a 2-FSK WinTOR-family mode (case-insensitive).

    Narrower than _is_arq_mode: RGHFARQ shares the GUI machinery but is a
    COFDM burst modem with no tones to calibrate and no HARQ buffer.
    """
    return bool(name) and str(name).upper().strip() in WINTOR_MODES

# RSID (Reed-Solomon IDentifier — fldigi-compatible)
try:
    from rsid import (
        make_rsid_audio, get_rsid_for_system, RSIDReceiver,
        RSID_PRIMARY, RSID_SECONDARY, RSID_ESCAPE,
    )
    RSID_AVAILABLE = True
except ImportError as e:
    RSID_AVAILABLE = False
    make_rsid_audio = None
    get_rsid_for_system = None
    RSIDReceiver = None
    print(f"RSID module not available: {e}")


class _WavCtx:
    """Narrow adapter binding WavController (rt_wav.py) to the GUI.

    This is the ENTIRE surface that the WAV recording unit is allowed to touch
    in the rest of the application. Keeping it explicit is what makes the unit
    independent: a change inside rt_wav.py can only reach the app through here.
    """

    def __init__(self, gui: "RadioTerminalGui") -> None:
        self._g = gui

    def is_self_transmitting(self) -> bool:
        return self._g._is_self_transmitting()

    def any_modem_running(self) -> bool:
        # Every mode that can be running belongs here. A mode left out cannot be
        # recorded at all: start() refuses with a MODAL warning, which under
        # --auto-test nobody answers - LightFHSS was missing and froze a whole
        # unattended sweep for 72 minutes.
        g = self._g
        return bool(
            g.running or g.SoftARQ_running or g.Olivia_running or g.CSS_running
            or g.IFKP_running or g.FHSS_running or g.BS_running
            or g.RATTLEGRAM_running or g.RGHF_running or g.VGR4FSK_running or g.RTTY_running
            or g.LIGHTFHSS_running or g.WINTOR_running
        )

    def active_sample_rate(self) -> float:
        return self._g._get_active_sample_rate()

    def status(self, text: str) -> None:
        self._g._rxview.emit(text)

    def rebuild_menu(self) -> None:
        self._g._build_menubar()

    def ask_save_path(self, title: str) -> str:
        return filedialog.asksaveasfilename(
            title=title,
            defaultextension=".wav",
            filetypes=[("WAV files", "*.wav"), ("All files", "*.*")],
            parent=self._g.root,
        ) or ""

    def _say(self, box, title: str, msg: str) -> None:
        """Show a dialog - or print it, when there is nobody to click OK.

        Every one of these is MODAL: it stops the Tk main loop until answered,
        which stops every after() callback the autotest roles run on. Under
        --auto-test that is not a warning, it is a hang.
        """
        if getattr(self._g, "_autotest_active", False):
            print(f"[WAV] {title}: {msg}", flush=True)
            return
        box(title, msg, parent=self._g.root)

    def show_info(self, title: str, msg: str) -> None:
        self._say(messagebox.showinfo, title, msg)

    def show_warning(self, title: str, msg: str) -> None:
        self._say(messagebox.showwarning, title, msg)

    def show_error(self, title: str, msg: str) -> None:
        self._say(messagebox.showerror, title, msg)


class RadioTerminalGui:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"RadioTerminal  -  Version: {APP_VERSION}, {APP_VERSION_DATE}")
        self.root.resizable(True, True)  # Allow window resizing
        self.root.minsize(620, 420)  # More flexible minimum size
        
        # Settings file path
        # Check if running as PyInstaller exe
        if getattr(sys, 'frozen', False):
            # Running as exe – use same folder as the exe file
            if hasattr(sys, '_MEIPASS'):
                exe_dir = os.path.dirname(sys.executable)
            else:
                exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            script_dir = exe_dir
        else:
            # Running as Python script
            script_dir = os.path.dirname(__file__)

        self.settings_file = os.path.join(script_dir, ".radioterminal_settings.json")
        self._debug_log_file = os.path.join(script_dir, "_debug.log")
        try:
            with open(self._debug_log_file, "w") as f:
                f.write(f"RadioTerminal started from {script_dir}\n")
        except Exception:
            pass
        # v125: _dbg only queues; this thread does the stdout write and the
        # _debug.log open/append/close.  Measured: that file I/O
        # ran INSIDE the PortAudio callback (via _audio_cb_health) at 1 ms
        # median / 48 ms max per line and lengthened every input stall it
        # reported.
        self._dbg_queue = queue.SimpleQueue()
        threading.Thread(target=self._dbg_writer, name="dbg writer", daemon=True).start()

        # State - SCAMP
        self.modem: Optional[ScampHfModem] = None
        self.engine: Optional[AudioDuplexEngine] = None
        self.cat: Optional[CatControl] = None
        self.ptt: Optional[ComPttControl] = None
        self.running = False
        # SCAMP mode and FEC variables (used when SCAMP is selected in sync dropdown)
        self.mode_var = tk.StringVar(value="fsk")
        self.fec_var = tk.StringVar(value="golay")
        
        # State - SoftARQ
        self.SoftARQ_modem = None
        self.SoftARQ_protocol = None
        self.SoftARQ_fec_manager = None
        self.SoftARQ_arq = None
        self.SoftARQ_running = False
        self.SoftARQ_audio_queue = None
        self.SoftARQ_audio_stream = None
        self.SoftARQ_rx_thread = None
        self.SoftARQ_transmitting = False
        self.SoftARQ_rx_mute_until = 0.0
        self.loading_settings = False  # Flag to prevent reset when loading settings
        self._sync_ui_update_in_progress = False
        self._pending_system_start_job = None
        self._pending_system_start_token = 0
        self.tx_countdown_active = False  # Flag for countdown timer
        self.tx_countdown_id = None  # ID for countdown timer callback
        
        # State - Olivia (fldigi-compatible)
        self.Olivia_modem = None
        self.Olivia_protocol = None
        self.Olivia_running = False
        self.Olivia_audio_queue = None
        self.Olivia_audio_stream = None
        self.Olivia_rx_thread = None
        self.Olivia_transmitting = False
        self.Olivia_rx_mute_until = 0.0

        # State - CSS / HFCSS
        self.css_sf_var = tk.StringVar(value=str(getattr(config, "CSS_SPREADING_FACTOR", 7)))
        self.CSS_modem = None
        self.CSS_protocol = None
        self.CSS_running = False
        self.CSS_audio_queue = None
        self.CSS_audio_stream = None
        self.CSS_rx_thread = None
        self.CSS_transmitting = False
        self.CSS_rx_mute_until = 0.0
        self.CSS_last_rx_text = ""
        self.CSS_last_rx_ts = 0.0
        self._css_sync_clear_job = None
        self._css_sync_clear_token = 0


        # State - FHSS
        self._fhss_sync_clear_job = None
        self._fhss_sync_clear_token = 0
        self._fhss_sync_off_job = None
        self.FHSS_modem = None
        self.FHSS_protocol = None
        self.FHSS_running = False
        self.FHSS_audio_queue = None
        self.FHSS_audio_stream = None
        self.FHSS_rx_thread = None
        self.FHSS_transmitting = False
        self.FHSS_rx_mute_until = 0.0
        self.FHSS_last_rx_text = ""
        self.FHSS_last_rx_ts = 0.0

        # State - IFKP+
        self._ifkp_sync_clear_job = None
        self._ifkp_sync_clear_token = 0
        self.IFKP_modem = None
        self.IFKP_protocol = None
        self.IFKP_running = False
        self.IFKP_audio_queue = None
        self.IFKP_audio_stream = None
        self.IFKP_rx_thread = None
        self.IFKP_transmitting = False
        self.IFKP_rx_mute_until = 0.0
        self.IFKP_last_rx_text = ""
        self.IFKP_last_rx_ts = 0.0

        # State - BitSchreiber
        self._bs_sync_clear_job = None
        self._bs_sync_clear_token = 0
        self.BS_modem = None
        self.BS_protocol = None
        self.BS_running = False
        self.BS_audio_queue = None
        self.BS_audio_stream = None
        self.BS_rx_thread = None
        self.BS_transmitting = False
        self.BS_rx_mute_until = 0.0
        self.BS_last_rx_text = ""
        self.BS_last_rx_ts = 0.0
        
        # State - Rattlegram
        self._rattlegram_sync_clear_job = None
        self._rattlegram_sync_clear_token = 0
        self.RATTLEGRAM_modem = None
        self.RATTLEGRAM_protocol = None
        self.RATTLEGRAM_running = False
        self.RATTLEGRAM_audio_queue = None
        self.RATTLEGRAM_audio_stream = None
        self.RATTLEGRAM_rx_thread = None
        self.RATTLEGRAM_transmitting = False
        self.RATTLEGRAM_rx_mute_until = 0.0
        self.RATTLEGRAM_last_rx_text = ""
        self.RATTLEGRAM_last_rx_ts = 0.0

        # State - Rattlegram-HF (RGHF)
        self._rghf_sync_clear_job = None
        self._rghf_sync_clear_token = 0
        self.RGHF_modem = None
        self.RGHF_protocol = None
        self.RGHF_running = False
        self.RGHF_audio_queue = None
        self.RGHF_audio_stream = None
        self.RGHF_rx_thread = None
        self.RGHF_transmitting = False
        self.RGHF_rx_mute_until = 0.0
        self.RGHF_last_rx_text = ""
        self.RGHF_last_rx_ts = 0.0

        # State - VGR4FSK
        self._vgr4fsk_sync_clear_job = None
        self._vgr4fsk_sync_clear_token = 0
        self._vgr4fsk_sync_off_job = None
        self.VGR4FSK_modem = None
        self.VGR4FSK_protocol = None
        self.VGR4FSK_running = False
        self.VGR4FSK_audio_queue = None
        self.VGR4FSK_audio_stream = None
        self.VGR4FSK_rx_thread = None
        self.VGR4FSK_transmitting = False
        self.VGR4FSK_rx_mute_until = 0.0
        self.VGR4FSK_last_rx_text = ""
        self.VGR4FSK_last_rx_ts = 0.0

        # State - RTTY
        self._rtty_sync_clear_job = None
        self._rtty_sync_clear_token = 0
        self._rtty_sync_off_job = None
        self.RTTY_modem = None
        self.RTTY_running = False
        self.RTTY_audio_queue = None
        self.RTTY_audio_stream = None
        self.RTTY_rx_thread = None
        self.RTTY_transmitting = False
        self.RTTY_rx_mute_until = 0.0

        # State - LightFHSS
        self._lightfhss_sync_clear_job   = None
        self._lightfhss_sync_clear_token = 0
        self._lightfhss_sync_off_job     = None
        self.LIGHTFHSS_modem         = None
        self.LIGHTFHSS_running       = False
        self.LIGHTFHSS_audio_queue   = None
        self.LIGHTFHSS_audio_stream  = None
        self.LIGHTFHSS_rx_thread     = None
        self.LIGHTFHSS_transmitting  = False
        self.LIGHTFHSS_rx_mute_until = 0.0
        self.LIGHTFHSS_last_rx_text  = ""
        self.LIGHTFHSS_last_rx_ts    = 0.0

        # State - WinTOR
        self._wintor_sync_clear_job   = None
        self._wintor_sync_clear_token = 0
        self._wintor_sync_off_job     = None
        self.WINTOR_modem            = None
        self.WINTOR_running          = False
        # Gate on the audio-callback: set True from stop_wintor BEFORE the
        # streams are torn down. PortAudio on Windows keeps invoking the
        # InputStream callback for one or two more blocks after abort()
        # returns (the callback thread can already be inside _wrap_callback
        # when abort() runs). If those late callbacks touch state that the
        # main thread has already reassigned (audio_queue, etc.), or worse,
        # if a new WinTOR has just been started and is racing to set up its
        # own state, the C callback ends up trampling freed memory and we
        # get the access violation seen on rapid WinTOR<->X switches. Gating
        # the callback to an immediate return when this flag is True closes
        # that window without affecting normal RX. Re-armed (False) at the
        # start of every start_wintor.
        self._wintor_callback_disabled = False
        self.WINTOR_audio_queue      = None
        self.WINTOR_audio_stream     = None     # InputStream (RX)
        self.WINTOR_output_stream    = None     # OutputStream (TX, persistent — see start_wintor)
        self.WINTOR_rx_thread        = None
        self.WINTOR_step_thread      = None
        self.WINTOR_tx_pump_thread   = None
        self.WINTOR_transmitting     = False
        self.WINTOR_rx_mute_until    = 0.0

        # State - RSID
        self.rsid_enabled = bool(getattr(config, 'RSID_ENABLED', False))
        self._rsid_receiver: Optional[object] = None
        self._rsid_sync_clear_job = None

        # RSID mode-switch audio buffer: captures audio during mode transition
        # so the new modem can replay what was received while switching.
        self._rsid_switch_buffer: list = []
        self._rsid_switch_buffer_sr: float = 0.0
        self._rsid_buffering: bool = False
        self._rsid_indicator_protected: bool = False
        self._rsid_fec_update: bool = False
        self._rsid_detected_freq: Optional[float] = None
        self._rsid_cooldown_until: float = 0.0
        self._rsid_cooldown_mode: str = ""
        self._rsid_cooldown_freq: float = 0.0
        self._rsid_deferred_mode: Optional[str] = None

        # Waterfall
        self.waterfall_window: Optional[tk.Toplevel] = None
        self.waterfall_stream: Optional[sd.InputStream] = None
        self.waterfall_running = False
        self.waterfall_process: Optional[subprocess.Popen] = None
        # File for communication with waterfall_monitor
        # Check if running as PyInstaller exe
        if getattr(sys, 'frozen', False):
            # Running as exe – use same folder as the exe file
            if hasattr(sys, '_MEIPASS'):
                exe_dir = os.path.dirname(sys.executable)
            else:
                exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            script_dir = exe_dir
        else:
            # Running as Python script
            script_dir = os.path.dirname(__file__)
        
        self.waterfall_freq_file = os.path.join(script_dir, ".waterfall_freq.txt")
        self.waterfall_offset_file = os.path.join(script_dir, ".waterfall_offset.txt")
        self.last_waterfall_freq: Optional[float] = None
        self.waterfall_active = False
        self.waterfall_dock_margin = 4
        self.waterfall_docked = True
        self._wf_hwnd = 0
        self._wf_redock_job = None
        
        # TX frequency lock state
        self.tx_freq_locked = False
        self.css_log_file = os.path.join(script_dir, ".css_runtime.log")
        self._css_audio_block_count = 0
        self._css_queue_drop_count = 0
        self._polarity = PolarityController()

        # WAV recording is owned by WavController (rt_wav.py) via the _WavCtx
        # adapter; only playback state remains in the GUI for now.
        self._wav = WavController(_WavCtx(self))
        self._wav_playback_active = False
        self._wav_playback_stop = threading.Event()

        # Radio control (CAT/PTT) configured via menu/dialogs
        self.radio_control_var = tk.StringVar(value="CAT")
        self.available_com_ports: list[str] = []
        self.cat_port_var = tk.StringVar()
        default_cat_addr_hex = config.DEFAULT_CAT_ADDR_HEX
        self.cat_addr_var = tk.StringVar(value=f"0x{default_cat_addr_hex}")
        default_cat_baud = str(config.DEFAULT_CAT_BAUD)
        self.cat_baud_var = tk.StringVar(value=default_cat_baud)
        self.cat_ptt_debug_var = tk.BooleanVar(value=False)

        self.ptt_port_var = tk.StringVar()
        default_ptt_baud = str(config.DEFAULT_PTT_BAUD)
        self.ptt_baud_var = tk.StringVar(value=default_ptt_baud)
        self.ptt_line_var = tk.StringVar(value=config.DEFAULT_PTT_LINE)
        self.ptt_invert_var = tk.BooleanVar(value=False)
        self.ptt_lead_var = tk.StringVar(value="200")
        self.ptt_tail_var = tk.StringVar(value="200")
        self.cat_port_var.trace_add('write', lambda *args: self.on_cat_port_changed())
        self.ptt_port_var.trace_add('write', lambda *args: self.on_ptt_port_changed())
        self.mode_var.trace_add('write', lambda *args: self.on_scamp_mode_changed())
        self.radio_control_var.trace_add('write', lambda *args: self._update_mode_summary())
        
        # Text queue for thread-safe updates
        self.text_queue = queue.Queue()
        self._menubar_rebuild_job = None
        self._startup_auto_start_done = False
        
        # GUI setup
        self.setup_ui()
        self._refresh_polarity_button()
        
        # Sync-driven progress dots (RX-text unification, phase 1). The engine in
        # process_text_queue appends "still decoding" dots while a mode is synced
        # but silent. It tracks exactly how many dots IT added so it can remove
        # only those (never a legitimate sentence-ending period in decoded text).
        # Start the Received-Text view's render/dots loop. The view owns all of the
        # rx_text rendering + the sync-driven progress dots now — see rt_rxview.py.
        self._rxview.start()
        
        # Start checking for waterfall frequency updates
        self.root.after(200, self.check_waterfall_freq)
        
        # Load available devices
        self.refresh_devices()
        self.refresh_com_ports()
        self._build_menubar()
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        
        # Load saved settings after UI is created
        self.root.after(100, self.load_all_settings)
    
    def _dbg(self, msg: str) -> None:
        """Queue a debug line; _dbg_writer prints it.  Safe from the audio
        callback: no file, no stdout, no lock beyond the queue's (v125)."""
        try:
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            self._dbg_queue.put(f"{ts} {msg}")
        except Exception:
            pass

    def _dbg_writer(self) -> None:
        while True:
            line = self._dbg_queue.get()
            try:
                real_stdout = getattr(self, "original_stdout", sys.__stdout__) or sys.__stdout__
                real_stdout.write(f"[DBG] {line}\n")
                real_stdout.flush()
                with open(self._debug_log_file, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                    f.flush()
            except Exception:
                pass

    def _dbg_flush(self, timeout: float = 1.0) -> None:
        """Let the writer drain before exit; the writer is a daemon thread
        and would otherwise lose the last lines (the close-time totals)."""
        end = time.time() + timeout
        while not self._dbg_queue.empty() and time.time() < end:
            time.sleep(0.01)

    def _audio_cb_health(self, tag, frames, sample_rate, status, now=None):
        """Report a starved receive callback on the shared debug log.

        VGR4FSK carried this measurement inline first, and it is what
        identified the fault: PortAudio holds 0.040 s of input on the test PC
        and throws the rest away, so HOW LONG the callback was away says
        directly how much audio was lost.  The other modes had no equivalent -
        CSS does notice the status flag, but writes it to .css_runtime.log,
        which is truncated on every start and is not captured by the sweep, so
        a CSS run that lost audio and a CSS run that decoded badly looked
        identical from the outside.  Measured on a clean-cable
        baseline: the one VGR4FSK failure of five logged 9 overflows and 225
        gaps with a median of 91 ms, against 0 and 8 at 67 ms on a run that
        passed, while the one CSS failure of five could not be told apart from
        a decoder fault at all.

        Call it once per callback, before any early return, or the gap is
        measured against the wrong previous call.

        Besides the throttled per-overflow lines this publishes the exact
        session total once per config.AUDIO_CB_SUMMARY_S (only when it
        changed), because the throttle plus the sweep's kill-on-timeout left
        "at least 100" as the best number a lost run could produce.
        """
        now = time.perf_counter() if now is None else now
        seen = getattr(self, "_audio_cb_seen", None)
        if seen is None:
            seen = self._audio_cb_seen = {}
        prev, lost = seen.get(tag, (0.0, 0))
        block_s = frames / float(sample_rate or 48000)
        if prev and block_s > 0.0:
            gap = now - prev
            # shortcut: gaps above AUDIO_CB_GAP_MAX_S are read as a closed and
            # reopened stream, not a stall, and stay silent.  Stopping a mode
            # and starting it again in the same session leaves a stale clock
            # behind on every tag, and there is no single place a stream is
            # created where it could be cleared instead.  The ceiling this
            # accepts: a genuine stall longer than the limit goes unreported.
            # Nothing in the audio path can survive one - PortAudio holds
            # 0.040 s of input on the test PC - so the run is lost either way,
            # and the deliberate closes that DO fall under the limit (an ARQ
            # mode pausing RX for a one-second burst) are handled exactly by
            # _audio_cb_reset.
            if 3 * block_s < gap <= getattr(config, "AUDIO_CB_GAP_MAX_S", 5.0):
                self._dbg(f"{tag} callback gap {gap * 1000:.0f} ms "
                          f"({gap / block_s:.1f} blocks, block={block_s * 1000:.0f} ms)")
        if status:
            lost += 1
            if lost <= 5 or lost % 20 == 0:
                self._dbg(f"{tag} audio callback status: {status} "
                          f"(#{lost}) - AUDIO WAS LOST")
        seen[tag] = (now, lost)
        # The throttle above means a log whose last counted line is "#100" says
        # only "between 100 and 119", and the sweep kills a timed-out station
        # outright, so no close-time line could ever report the total (the
        # VGR4FSK run lost "at least 100" overflows and the exact
        # number is gone).  Publish the exact session total on a clock instead:
        # at most one line per AUDIO_CB_SUMMARY_S per tag, and only when the
        # count changed, so a healthy run stays silent and the total in a
        # killed log is at most one interval stale.
        summ = getattr(self, "_audio_cb_summary", None)
        if summ is None:
            summ = self._audio_cb_summary = {}
        if tag not in summ:
            summ[tag] = (now, lost)
        else:
            s_at, s_lost = summ[tag]
            if lost != s_lost and now - s_at >= getattr(
                    config, "AUDIO_CB_SUMMARY_S", 30.0):
                self._dbg(f"{tag} input overflow total this session: {lost}")
                summ[tag] = (now, lost)

    def _audio_cb_reset(self, tag):
        """Forget the last callback time - the stream was closed on purpose.

        CSS closes its input stream for the whole transmission
        (_pause_css_rx_stream_for_tx, virtual audio cable contention), so without this
        every transmission logs a gap the length of itself.  Measured on a
        live run: 37 s, 62 s and 383 s, each matching a
        STREAM PLAY to the second, none of them a stall.  The overflow count
        is kept - it is a per-session total.
        """
        seen = getattr(self, "_audio_cb_seen", None)
        if seen and tag in seen:
            seen[tag] = (0.0, seen[tag][1])

    # ------------------------------------------------------------------
    # Shared input opener (v126): the one place that opens, pauses, resumes
    # and releases a mode's receive input.  config.AUDIO_CAPTURE_PROCESS_MODES
    # names the modes whose input lives in rt_capture's own process (v125;
    # measured: the in-process PortAudio callback waits 100-600 ms
    # for the interpreter lock behind 2-3 CPU-bound station threads while
    # PortAudio holds ~100 ms).  Every other mode gets the in-process sd.InputStream it
    # always had.  A mode moves over by being named in that list after its
    # own test QSO; its start/stop/pause/resume code calls these four and
    # nothing else changes.  VGR4FSK is the first (v125 inline, v126 here).
    # ------------------------------------------------------------------

    def _input_uses_capture_process(self, tag):
        names = str(getattr(config, "AUDIO_CAPTURE_PROCESS_MODES", "") or "")
        return tag.upper() in [n.strip().upper() for n in names.split(",") if n.strip()]

    def _open_input(self, tag, callback, device, samplerate, blocksize, latency):
        """Open and start the input for `tag`; returns the object the mode
        keeps in its *_audio_stream attribute (sd.InputStream or
        rt_capture.CaptureStream).  A capture process that _release_input
        left paused is reused whatever mode owned it (v158): it is told the
        new rate, block, latency and callback (CaptureStream.reconfigure,
        a device reopen inside the living process) as long as the device is
        the same.  Before v158 only the SAME tag resumed its process and
        every cross-mode switch paid a new process - measured 1.0 s before
        the device even opened, waited for on the Tk thread, so an
        RSID-triggered switch froze the GUI and captured nothing for that
        long (fatal for the 1.5-s post_gap modes).  At most one idles.
        """
        idle = getattr(self, "_capture_idle", None)
        if idle is None:
            idle = self._capture_idle = {}
        kept = idle.pop(tag, None)
        for other in list(idle):
            if kept is None:
                kept = idle.pop(other)
            else:
                idle.pop(other).close()
        if not self._input_uses_capture_process(tag):
            if kept is not None:
                kept.close()
            stream = sd.InputStream(
                callback=callback,
                channels=1,
                samplerate=float(samplerate),
                blocksize=int(blocksize),
                device=device,
                dtype='float32',
                latency=latency,
            )
            stream.start()
            return stream
        device_name = self._strip_device_index(self.in_device_var.get())
        stream = None
        if (kept is not None and kept.alive and kept.device == device
                and kept.device_name == device_name):
            try:
                kept.reconfigure(callback, samplerate, blocksize, latency)
                stream, how = kept, "reconfigured"
            except RuntimeError as e:
                # reconfigure() closed the process; a fresh one follows
                self._dbg(f"{tag} input: reconfigure failed ({e}), new process")
                kept = None
        if stream is None:
            if kept is not None:
                kept.close()
            stream = rt_capture.CaptureStream(
                callback=callback, device=device, samplerate=float(samplerate),
                blocksize=int(blocksize), latency=latency,
                device_name=device_name)
            how = "started"
        stream.start()
        self._dbg(f"{tag} input: rt_capture process pid={stream.pid} "
                  f"device={device} block={int(blocksize)} ({how})")
        return stream

    def _pause_input(self, stream):
        """Release the device while the mode transmits.  Returns what the
        mode keeps: the paused capture process (resumed by _resume_input in
        ~0.2 s), or None when an in-process stream was closed (reopened by
        _resume_input through the mode's own reopen)."""
        stream.stop()
        if isinstance(stream, rt_capture.CaptureStream):
            return stream
        stream.close()
        return None

    def _resume_input(self, stream, reopen):
        """Undo _pause_input.  A paused capture process is resumed; None is
        reopened through `reopen()` (the mode's _open_input call, so the
        device is read only when a stream really has to be opened); an
        in-process stream that is still open is returned unchanged."""
        if isinstance(stream, rt_capture.CaptureStream):
            stream.start()                     # no-op unless paused
            return stream
        if stream is not None:
            return stream
        return reopen()

    def _release_input(self, tag, stream):
        """The mode stops.  An in-process stream is closed; a capture process
        is paused and kept for the next _open_input of the same tag."""
        if stream is None:
            return
        stream.stop()
        if isinstance(stream, rt_capture.CaptureStream):
            idle = getattr(self, "_capture_idle", None)
            if idle is None:
                idle = self._capture_idle = {}
            idle[tag] = stream
        else:
            stream.close()

    def _close_idle_inputs(self):
        idle = getattr(self, "_capture_idle", None) or {}
        for tag in list(idle):
            try:
                idle.pop(tag).close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # IFKP+ PSK signature glue
    # ------------------------------------------------------------------

    def _apply_ifkp_signature(self) -> None:
        """Push the system callsign into the IFKP modem as the PSK
        signature (if IFKP is running).  Reads from the shared
        ``callsign_var`` which is set via System → Set Callsign, so no
        separate input field is needed.
        """
        sig = ""
        if hasattr(self, "callsign_var"):
            sig = self.callsign_var.get().strip().upper()[:6]
        try:
            modem = getattr(self, "IFKP_modem", None)
            if modem is not None and hasattr(modem, "set_signature"):
                modem.set_signature(sig)
        except Exception:
            pass

    def _on_ifkp_psk_signature(self, signature: str, status: str) -> None:
        """Modem-RX callback: update the colored RX-signature label.

        Runs in the modem's RX worker thread, so we hop to the Tk main
        thread before touching widgets.
        """
        if not hasattr(self, "ifkp_signature_rx_var"):
            return
        sig = (signature or "").strip()
        st = (status or "").lower()
        if st == "ok" and sig:
            display = f"RX: {sig}"
            color = "#0d8a0d"  # green
        elif st == "corrupt":
            display = "RX: ?"
            color = "#c80000"  # red
        else:  # "empty" or unexpected
            display = ""
            color = "gray"
        try:
            self.root.after(
                0,
                lambda d=display, c=color: (
                    self.ifkp_signature_rx_var.set(d),
                    self.ifkp_signature_rx_label.configure(foreground=c),
                ),
            )
        except Exception:
            pass

    def _ptt_enabled(self) -> bool:
        """Check if PTT is active (either via CAT or COM port)."""
        if self.cat is not None and getattr(self.cat, "enabled", False):
            return True
        if self.ptt is not None and getattr(self.ptt, "enabled", False):
            return True
        return False
    
    def _set_ptt(self, active: bool) -> None:
        """Set PTT status. Prioritize based on which tab is active."""
        cat_port = self.cat_port_var.get().strip() if hasattr(self, 'cat_port_var') else ""
        ptt_port = self.ptt_port_var.get().strip() if hasattr(self, 'ptt_port_var') else ""
        active_tab = self._active_radio_mode(cat_port or None, ptt_port or None)
        
        debug_enabled = getattr(self, 'cat_ptt_debug_var', None) and self.cat_ptt_debug_var.get()
        
        if debug_enabled:
            print(f"[PTT Debug] _set_ptt({active}) called, active_tab={active_tab}, cat.enabled={getattr(self.cat, 'enabled', False) if self.cat else None}, ptt.enabled={getattr(self.ptt, 'enabled', False) if self.ptt else None}")
        
        # Use the active tab if it has been determined
        if active_tab == "CAT":
            if self.cat is not None and getattr(self.cat, "enabled", False):
                if debug_enabled:
                    print(f"[PTT Debug] Using CAT for PTT control")
                self.cat.set_ptt(active, debug=debug_enabled)
                return
            else:
                if debug_enabled:
                    print(f"[PTT Debug] CAT tab is active, but CAT is not enabled (cat={self.cat}, enabled={getattr(self.cat, 'enabled', False) if self.cat else None})")
        elif active_tab == "PTT":
            if self.ptt is not None and getattr(self.ptt, "enabled", False):
                if debug_enabled:
                    print(f"[PTT Debug] Using PTT for PTT control")
                self.ptt.set_ptt(active)
                return
            else:
                if debug_enabled:
                    print(f"[PTT Debug] PTT tab is active, but PTT is not enabled")
        
        # Fallback: if no tab is active or the active tab is unavailable
        # Try CAT first if enabled, then PTT
        if self.cat is not None and getattr(self.cat, "enabled", False):
            if debug_enabled:
                print(f"[PTT Debug] Fallback: Using CAT for PTT control")
            self.cat.set_ptt(active, debug=debug_enabled)
            return
        if self.ptt is not None and getattr(self.ptt, "enabled", False):
            if debug_enabled:
                print(f"[PTT Debug] Fallback: Using PTT for PTT control")
            self.ptt.set_ptt(active)
            return
        
        if debug_enabled:
            print(f"[PTT Debug] No PTT method available!")

    @property
    def signal_polarity_inverted(self) -> bool:
        # Polarity state now lives in PolarityController (rt_polarity.py); exposed
        # read/write so the ~13 read-sites and toggle/settings writes stay unchanged.
        return self._polarity.inverted

    @signal_polarity_inverted.setter
    def signal_polarity_inverted(self, value) -> None:
        self._polarity.inverted = value

    def _signal_polarity_factor(self) -> float:
        return self._polarity.factor()

    def _apply_signal_polarity_to_tx(self, audio):
        """Apply polarity flip (only). Scaling is applied once in _play_tx_audio() at play-time."""
        return self._polarity.apply_tx(audio)

    def _on_tx_level_change(self, *args):
        """Trace callback for tx_level_var: set master TX output scale (0..1) and update label."""
        try:
            pct = float(self.tx_level_var.get())
        except (ValueError, TypeError, AttributeError):
            return
        pct = max(0.0, min(100.0, pct))
        self.tx_output_scale = pct / 100.0
        # Push live to the SCAMP/Olivia duplex engine so the slider regulates
        # amplitude in real time DURING a transmission (engine applies it per
        # audio block in its output callback). Other modes read tx_output_scale
        # at play-time in _play_tx_audio().
        try:
            if self.engine is not None and hasattr(self.engine, "set_tx_scale"):
                self.engine.set_tx_scale(self.tx_output_scale)
        except Exception:
            pass
        if hasattr(self, "tx_level_label"):
            self.tx_level_label.config(text=f"{int(round(pct))} %")

    def _update_tx_meter(self):
        """Render the 'Peak out' (TX) and 'Peak in' (RX, v162) meters every 60 ms."""
        self._tick_level_meter("_tx_last_peak", "_tx_meter_disp", "tx_meter_canvas", "tx_meter_label")
        self._tick_level_meter("_rx_last_peak", "_rx_meter_disp", "rx_meter_canvas", "rx_meter_label")
        try:
            self.root.after(60, self._update_tx_meter)
        except Exception:
            pass

    def _tick_level_meter(self, peak_attr, disp_attr, canvas_attr, label_attr):
        """Render one level meter on its canvas: green 0–80%, red 80–100% (clipping warning).

        peak_attr holds the latest peak fed from an audio thread (peak-hold, decayed
        here); disp_attr the displayed value (fast attack, smooth decay).
        """
        try:
            peak = float(getattr(self, peak_attr, 0.0))
            disp = float(getattr(self, disp_attr, 0.0))
            # Fast attack, smooth decay
            disp = peak if peak >= disp else (disp * 0.90 + peak * 0.10)
            setattr(self, disp_attr, disp)
            setattr(self, peak_attr, peak * 0.90)
            pct = max(0.0, min(100.0, disp * 100.0))

            # Canvas meter: 0–200 pixels = 0–100%, 160 px = 80%, 200 px = 100%
            canvas = getattr(self, canvas_attr, None)
            if canvas is not None:
                canvas.delete("meter_fill")
                px = int(pct * 2.0)
                if px <= 160:  # Green zone
                    canvas.create_rectangle(
                        0, 0, px, 14, fill="green", tags="meter_fill")
                else:  # Red zone (clipping warning)
                    canvas.create_rectangle(
                        0, 0, 160, 14, fill="green", tags="meter_fill")
                    canvas.create_rectangle(
                        160, 0, px, 14, fill="red", tags="meter_fill")

            label = getattr(self, label_attr, None)
            if label is not None:
                if disp > 1e-4:
                    import math as _m
                    label.config(text=f"{20.0 * _m.log10(disp):+.1f} dB")
                else:
                    label.config(text="-inf dB")
        except Exception:
            pass

    def _on_test_tone_freq_change(self, *args):
        """Update test-tone frequency label when slider moves."""
        try:
            f = float(self.test_tone_freq_var.get())
            if hasattr(self, "test_tone_freq_label"):
                self.test_tone_freq_label.config(text=f"{int(f)} Hz")
        except Exception:
            pass

    def _toggle_test_tone(self):
        """Toggle test-tone TX on/off."""
        import threading
        self._test_tone_active = not self._test_tone_active
        if hasattr(self, "test_tone_button"):
            self.test_tone_button.config(
                text=f"Tone: {'On' if self._test_tone_active else 'Off'}")

        if self._test_tone_active:
            # Start background thread to generate and play tone
            if self._test_tone_thread is None or not self._test_tone_thread.is_alive():
                self._test_tone_thread = threading.Thread(
                    target=self._generate_test_tone, daemon=True)
                self._test_tone_thread.start()
        # When toggled off, the thread exits naturally on next check

    def _generate_test_tone(self):
        """Generate and play a continuous test tone (background thread).
        PTT is enabled while tone is active."""
        import numpy as np
        try:
            sr = int(config.SAMPLE_RATE)
            dur = 0.5  # 500 ms chunks
            self._set_ptt(True)  # Enable PTT when tone starts
            try:
                while self._test_tone_active:
                    try:
                        f = float(self.test_tone_freq_var.get())
                    except (ValueError, AttributeError):
                        f = 1500.0
                    # Read master TX scale per chunk so the level slider regulates
                    # the tone in real time (same path concept as _play_tx_audio).
                    scale = float(getattr(self, "tx_output_scale", 1.0))
                    n = int(sr * dur)
                    t = np.linspace(0, dur, n, endpoint=False)
                    audio = (0.3 * scale * np.sin(2 * np.pi * f * t)).astype(np.float32)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    self._tx_note_peak(float(np.max(np.abs(audio))))
                    import sounddevice as sd
                    sd.play(audio, samplerate=sr, device=self.get_selected_out_device(), blocking=True)
            finally:
                self._set_ptt(False)  # Disable PTT when tone stops
        except Exception:
            try:
                self._set_ptt(False)
            except Exception:
                pass
        self._test_tone_active = False

    def _refresh_polarity_button(self) -> None:
        if hasattr(self, "polarity_button"):
            text = "Polarity: Inverted" if self.signal_polarity_inverted else "Polarity: Normal"
            self.polarity_button.config(text=text)

    def _apply_runtime_signal_polarity(self) -> None:
        if self.engine and hasattr(self.engine, "set_signal_polarity"):
            try:
                self.engine.set_signal_polarity(self.signal_polarity_inverted)
            except Exception:
                pass
        self._refresh_polarity_button()
        self._update_mode_summary()

    def toggle_signal_polarity(self) -> None:
        self.signal_polarity_inverted = not bool(self.signal_polarity_inverted)
        self._apply_runtime_signal_polarity()
        self.status_var.set(
            "Signal polarity: Inverted" if self.signal_polarity_inverted else "Signal polarity: Normal"
        )

    def toggle_css_crc(self) -> None:
        self.css_crc_enabled = not self.css_crc_enabled
        if hasattr(self, "css_crc_button"):
            self.css_crc_button.config(text="CRC: On" if self.css_crc_enabled else "CRC: Off")
        if self.CSS_modem is not None and hasattr(self.CSS_modem, "proto") and self.CSS_modem.proto is not None:
            self.CSS_modem.proto.crc_check_enabled = self.css_crc_enabled
        self.status_var.set(
            "HFCSS CRC check: On" if self.css_crc_enabled else "HFCSS CRC check: Off – all received text shown"
        )

    def _update_css_crc_button_visibility(self) -> None:
        if not hasattr(self, "css_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "CSS"
        is_visible = bool(self.css_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.css_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.css_crc_button.pack_forget()

    def toggle_fhss_crc(self) -> None:
        self.fhss_crc_enabled = not self.fhss_crc_enabled
        if hasattr(self, "fhss_crc_button"):
            self.fhss_crc_button.config(text="CRC: On" if self.fhss_crc_enabled else "CRC: Off")
        if self.FHSS_modem is not None and hasattr(self.FHSS_modem, "proto") and self.FHSS_modem.proto is not None:
            self.FHSS_modem.proto.crc_check_enabled = self.fhss_crc_enabled
        self.status_var.set(
            "FHSS CRC check: On" if self.fhss_crc_enabled else "FHSS CRC check: Off – all received text shown"
        )

    def _update_fhss_crc_button_visibility(self) -> None:
        if not hasattr(self, "fhss_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name in ("FHSS", "FHSS8")
        is_visible = bool(self.fhss_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.fhss_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.fhss_crc_button.pack_forget()

    def toggle_fhss_rs(self) -> None:
        self.fhss_rs_enabled = not self.fhss_rs_enabled
        if hasattr(self, "fhss_rs_button"):
            self.fhss_rs_button.config(text="RS: On" if self.fhss_rs_enabled else "RS: Off")
        if self.FHSS_modem is not None:
            self.FHSS_modem._rs_outer_enable = self.fhss_rs_enabled
        self.status_var.set(
            "FHSS RS outer code: On" if self.fhss_rs_enabled else "FHSS RS outer code: Off"
        )

    def _update_fhss_rs_button_visibility(self) -> None:
        if not hasattr(self, "fhss_rs_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name in ("FHSS", "FHSS8")
        is_visible = bool(self.fhss_rs_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.fhss_rs_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.fhss_rs_button.pack_forget()

    def toggle_bs_crc(self) -> None:
        self.bs_crc_enabled = not self.bs_crc_enabled
        if hasattr(self, "bs_crc_button"):
            self.bs_crc_button.config(text="CRC: On" if self.bs_crc_enabled else "CRC: Off")
        if self.BS_modem is not None and hasattr(self.BS_modem, "proto") and self.BS_modem.proto is not None:
            self.BS_modem.proto.crc_check_enabled = self.bs_crc_enabled
        if self.BS_modem is not None and hasattr(self.BS_modem, "_rx"):
            self.BS_modem._rx.crc_check_enabled = False
        self.status_var.set(
            "BitSchreiber CRC check: On" if self.bs_crc_enabled else "BitSchreiber CRC check: Off \u2013 all received text shown"
        )

    def _update_bs_crc_button_visibility(self) -> None:
        if not hasattr(self, "bs_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "BITSCHREIBER"
        is_visible = bool(self.bs_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.bs_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.bs_crc_button.pack_forget()

    def toggle_ifkp_crc(self) -> None:
        self.ifkp_crc_enabled = not self.ifkp_crc_enabled
        if hasattr(self, "ifkp_crc_button"):
            self.ifkp_crc_button.config(text="CRC: On" if self.ifkp_crc_enabled else "CRC: Off")
        if (
            self.IFKP_modem is not None
            and hasattr(self.IFKP_modem, "proto")
            and self.IFKP_modem.proto is not None
        ):
            self.IFKP_modem.proto.crc_check_enabled = self.ifkp_crc_enabled
        self.status_var.set(
            "IFKP CRC check: On"
            if self.ifkp_crc_enabled
            else "IFKP CRC check: Off \u2013 all received text shown"
        )

    def _update_ifkp_crc_button_visibility(self) -> None:
        if not hasattr(self, "ifkp_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "IFKP"
        is_visible = bool(self.ifkp_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.ifkp_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.ifkp_crc_button.pack_forget()

    def _update_ifkp_signature_rx_visibility(self) -> None:
        """Show the PSK signature RX label only when IFKP is selected."""
        if not hasattr(self, "ifkp_signature_rx_label"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "IFKP"
        is_visible = bool(self.ifkp_signature_rx_label.winfo_ismapped())
        if want_visible and not is_visible:
            self.ifkp_signature_rx_label.pack(side=tk.LEFT, padx=(8, 2))
        elif not want_visible and is_visible:
            self.ifkp_signature_rx_label.pack_forget()
            self.ifkp_signature_rx_var.set("")
            self.ifkp_signature_rx_label.configure(foreground="gray")

    def toggle_rattlegram_crc(self) -> None:
        self.rattlegram_crc_enabled = not self.rattlegram_crc_enabled
        if hasattr(self, "rattlegram_crc_button"):
            self.rattlegram_crc_button.config(text="CRC: On" if self.rattlegram_crc_enabled else "CRC: Off")
        if self.RATTLEGRAM_modem is not None:
            self.RATTLEGRAM_modem.crc_check_enabled = self.rattlegram_crc_enabled
        self.status_var.set(
            "Rattlegram CRC check: On" if self.rattlegram_crc_enabled else "Rattlegram CRC check: Off \u2013 all received text shown"
        )

    def _update_rattlegram_crc_button_visibility(self) -> None:
        if not hasattr(self, "rattlegram_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "RATTLEGRAM"
        is_visible = bool(self.rattlegram_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.rattlegram_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.rattlegram_crc_button.pack_forget()

    def toggle_vgr4fsk_crc(self) -> None:
        self.vgr4fsk_crc_enabled = not self.vgr4fsk_crc_enabled
        if hasattr(self, "vgr4fsk_crc_button"):
            self.vgr4fsk_crc_button.config(text="CRC: On" if self.vgr4fsk_crc_enabled else "CRC: Off")
        if self.VGR4FSK_modem is not None and hasattr(self.VGR4FSK_modem, "proto") and self.VGR4FSK_modem.proto is not None:
            self.VGR4FSK_modem.proto.crc_check_enabled = self.vgr4fsk_crc_enabled
        self.status_var.set(
            "VGR4FSK CRC check: On" if self.vgr4fsk_crc_enabled else "VGR4FSK CRC check: Off \u2013 all received text shown"
        )

    def _update_vgr4fsk_crc_button_visibility(self) -> None:
        if not hasattr(self, "vgr4fsk_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "VGR4FSK"
        is_visible = bool(self.vgr4fsk_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.vgr4fsk_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.vgr4fsk_crc_button.pack_forget()

    def toggle_rattlegram_combine(self) -> None:
        self.rattlegram_combine_enabled = not self.rattlegram_combine_enabled
        if hasattr(self, "rattlegram_combine_button"):
            self.rattlegram_combine_button.config(
                text="Combine: On" if self.rattlegram_combine_enabled else "Combine: Off")
        if self.RATTLEGRAM_modem is not None:
            self.RATTLEGRAM_modem.soft_combine = self.rattlegram_combine_enabled
        self.status_var.set(
            "Rattlegram soft-combine: On" if self.rattlegram_combine_enabled
            else "Rattlegram soft-combine: Off")

    def _update_rattlegram_combine_button_visibility(self) -> None:
        if not hasattr(self, "rattlegram_combine_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "RATTLEGRAM"
        is_visible = bool(self.rattlegram_combine_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.rattlegram_combine_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.rattlegram_combine_button.pack_forget()

    def toggle_rghf_crc(self) -> None:
        self.rghf_crc_enabled = not self.rghf_crc_enabled
        if hasattr(self, "rghf_crc_button"):
            self.rghf_crc_button.config(text="CRC: On" if self.rghf_crc_enabled else "CRC: Off")
        if self.RGHF_modem is not None:
            self.RGHF_modem.crc_check_enabled = self.rghf_crc_enabled
        self.status_var.set(
            "Rattlegram-HF CRC check: On" if self.rghf_crc_enabled else "Rattlegram-HF CRC check: Off – all received text shown"
        )

    def _update_rghf_crc_button_visibility(self) -> None:
        if not hasattr(self, "rghf_crc_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "RGHF"
        is_visible = bool(self.rghf_crc_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.rghf_crc_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.rghf_crc_button.pack_forget()

    def toggle_rghf_combine(self) -> None:
        self.rghf_combine_enabled = not self.rghf_combine_enabled
        if hasattr(self, "rghf_combine_button"):
            self.rghf_combine_button.config(
                text="Combine: On" if self.rghf_combine_enabled else "Combine: Off")
        if self.RGHF_modem is not None:
            self.RGHF_modem.soft_combine = self.rghf_combine_enabled
        self.status_var.set(
            "Rattlegram-HF soft-combine: On" if self.rghf_combine_enabled
            else "Rattlegram-HF soft-combine: Off")

    def _update_rghf_combine_button_visibility(self) -> None:
        if not hasattr(self, "rghf_combine_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "RGHF"
        is_visible = bool(self.rghf_combine_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.rghf_combine_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.rghf_combine_button.pack_forget()

    def toggle_bs_fec(self) -> None:
        _cycle = {"OOK": "VITERBI", "VITERBI": "RS", "RS": "OOK"}
        cur = getattr(self, "bs_fec_var", None)
        cur_val = cur.get() if cur else "OOK"
        new_val = _cycle.get(cur_val, "VITERBI")
        if hasattr(self, "bs_fec_var"):
            self.bs_fec_var.set(new_val)
        self.bs_fec_enabled = new_val != "OOK"
        self._apply_bs_fec_state()

    def _on_bs_fec_menu_changed(self) -> None:
        if hasattr(self, "bs_fec_var"):
            val = self.bs_fec_var.get()
            self.bs_fec_enabled = val != "OOK"
        self._apply_bs_fec_state()

    def _hot_swap_bs_modem(self, fec_up: str) -> None:
        """Create a new BSModem with the correct FEC without stopping the audio
        stream. The worker thread picks up the new modem on its next iteration
        via its local ``modem = self.BS_modem`` reference."""
        if not BS_AVAILABLE or self.BS_modem is None:
            self._apply_bs_fec_state()
            return
        try:
            old_freq = float(getattr(self.BS_modem, 'center_freq', 1500.0))
        except Exception:
            old_freq = 1500.0
        try:
            debug_mode = self.SoftARQ_debug_var.get() if hasattr(self, 'SoftARQ_debug_var') else False
            new_modem = BSModem(config_obj=config, debug=debug_mode)
            if hasattr(new_modem, "proto") and new_modem.proto is not None:
                new_modem.proto.crc_check_enabled = self.bs_crc_enabled
                new_modem.proto.fec_type = fec_up
            if hasattr(new_modem, "_rx"):
                new_modem._rx.crc_check_enabled = False
            new_modem.set_center_freq(old_freq)
            old_modem = self.BS_modem
            if hasattr(old_modem, '_sync_callback') and old_modem._sync_callback:
                new_modem.set_sync_callback(old_modem._sync_callback)
            self.BS_modem = new_modem
            self.BS_protocol = new_modem.proto if hasattr(new_modem, "proto") else None
            self._dbg(f"BS hot-swap: new modem FEC={fec_up} freq={old_freq:.1f}")
        except Exception as e:
            self._dbg(f"BS hot-swap failed ({e}), falling back to in-place")
            self._apply_bs_fec_state()
            return
        self._apply_bs_fec_state()

    def _apply_bs_fec_state(self) -> None:
        fec_type = self.bs_fec_var.get() if hasattr(self, "bs_fec_var") else "OOK"
        _labels = {"OOK": "FEC: Off", "VITERBI": "FEC: Viterbi", "RS": "FEC: RS"}
        if hasattr(self, "bs_fec_button"):
            self.bs_fec_button.config(text=_labels.get(fec_type, "FEC: Off"))
        if self.BS_modem is not None and hasattr(self.BS_modem, "proto") and self.BS_modem.proto is not None:
            self.BS_modem.proto.fec_type = fec_type
            if hasattr(self.BS_modem, "_rx"):
                self.BS_modem._rx.crc_check_enabled = False
        _status = {"OOK": "BitSchreiber FEC: Off", "VITERBI": "BitSchreiber FEC: Viterbi K=7 R=1/2", "RS": "BitSchreiber FEC: Reed-Solomon RS(8,4)"}
        self.status_var.set(_status.get(fec_type, "BitSchreiber FEC: Off"))

    def _update_bs_fec_button_visibility(self) -> None:
        if not hasattr(self, "bs_fec_button"):
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        want_visible = sync_name == "BITSCHREIBER"
        is_visible = bool(self.bs_fec_button.winfo_ismapped())
        if want_visible and not is_visible:
            self.bs_fec_button.pack(side=tk.LEFT, padx=(2, 0))
        elif not want_visible and is_visible:
            self.bs_fec_button.pack_forget()

    # ------ Debug-logging toggle ------

    def _on_debug_logging_toggled(self) -> None:
        """User toggled the 'Debug logging' checkbox in Setup.

        The flag is read at start-up time by each modem (in the start_*
        functions) so a running modem won't normally see the change until
        the user restarts it. For modems whose Python object exposes a
        live debug switch (currently WinTOR; lightfhss/olivia/etc. read
        the flag once at construction), we update it in-place so the
        operator can switch traces on without stopping the link.
        """
        enabled = bool(self.debug_log_var.get())
        self.status_var.set(f"Debug logging: {'ON' if enabled else 'OFF'}")
        # WinTOR has a writable .debug attribute on its modem facade.
        try:
            if getattr(self, "WINTOR_modem", None) is not None:
                self.WINTOR_modem.debug = enabled
        except Exception:
            pass
        # LightFHSS exposes the same.
        try:
            if getattr(self, "LIGHTFHSS_modem", None) is not None:
                self.LIGHTFHSS_modem.debug = enabled
        except Exception:
            pass
        self._dbg(f"Debug logging toggled -> {enabled}")

    def _refresh_wintor_harq_status(self) -> None:
        """On-demand HARQ-stats snapshot (no longer self-scheduled).

        Previously this re-armed itself every 5 s on the Tk main thread.
        Removed after a freeze that appeared right after LINKED
        (the chain was the newest mainthread work and the
        simplest candidate to back out). The query is still useful for
        manual inspection — bind to a menu item if desired, or call
        ``WINTOR_modem.harq_stats()`` from a script.
        """
        try:
            modem = getattr(self, "WINTOR_modem", None)
            if modem is None:
                return
            stats = modem.harq_stats() or {}
            phase = (
                getattr(modem.runner, "phase", "?").upper()
                if hasattr(modem, "runner") else "?"
            )
            txt = (
                f"WinTOR | {phase} | "
                f"Frames: {stats.get('frames_seen', 0)} | "
                f"Clean: {stats.get('crc_ok_first', 0)} | "
                f"Rescued: {stats.get('rescued', 0)} | "
                f"Hard-miss: {stats.get('hard_miss', 0)} | "
                f"Buf: {stats.get('buffered', 0)}"
            )
            self.status_var.set(txt)
        except Exception as e:
            self._dbg(f"_refresh_wintor_harq_status raised: {e}")

    # ── WinTOR control-bar handlers ──────────────────────────────────────

    def _wintor_btn_connect(self) -> None:
        """Connect button: drive a /connect <CALL> through the WinTOR modem.

        Mirrors the textual command path so behaviour stays identical
        whether the operator types or clicks. We require WinTOR to be the
        selected system AND running (otherwise show a hint in the status
        bar and bail) so the user gets a clear message instead of a
        silent no-op.
        """
        peer = (self.wintor_peer_var.get() or "").strip().upper()
        if not peer:
            self.status_var.set("ARQ: enter a peer callsign first")
            return
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        if not _is_arq_mode(sync_name):
            self.status_var.set("ARQ: select an ARQ mode in the System dropdown first")
            return
        if not getattr(self, "WINTOR_running", False):
            self.status_var.set("ARQ: press Start before connecting")
            return
        modem = getattr(self, "WINTOR_modem", None)
        if modem is None:
            self.status_var.set("ARQ: modem not ready")
            return
        # Drive the modem directly — same code path that /connect uses.
        try:
            ok = modem.connect(peer)
        except Exception as e:
            self.status_var.set(f"ARQ: connect raised {type(e).__name__}: {e}")
            return
        if ok:
            # connect() only reports that the CALL STARTED - the station went
            # from idle to calling. It says nothing about the peer, which may
            # not even be switched on. Saying "OK" here read as "connected"
            # and was simply untrue. The link is confirmed by the
            # "linked to <call>" marker, emitted when the peer actually
            # answers.
            self.status_var.set(f"ARQ: calling {peer}...")
            self._rxview.emit("\n")
            self._rxview.emit(f"/connect {peer} -> calling, waiting for an answer")
        else:
            phase = getattr(modem.runner, "phase", "?")
            self.status_var.set(
                f"ARQ: connect rejected (phase={phase}). "
                "Try /disconnect or /cancel first."
            )

    def _wintor_btn_disconnect(self) -> None:
        """Disconnect / QRT button: queue a clean disconnect."""
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        if not _is_arq_mode(sync_name) or not getattr(self, "WINTOR_running", False):
            self.status_var.set("ARQ: not running")
            return
        modem = getattr(self, "WINTOR_modem", None)
        if modem is None:
            return
        try:
            modem.disconnect()
            self.status_var.set("ARQ: disconnecting...")
            self._rxview.emit("\n")
            self._rxview.emit("/disconnect (QRT queued)")
        except Exception as e:
            self.status_var.set(f"ARQ: disconnect raised {type(e).__name__}: {e}")

    def _wintor_btn_cancel(self) -> None:
        """Cancel button: abort a CALLING attempt and return to IDLE.

        Only meaningful in CALLING phase. In LINKED phase use Disconnect
        instead. We still call the cancel API in all phases so the modem
        can decide (it returns False and we surface that).
        """
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        if not _is_arq_mode(sync_name) or not getattr(self, "WINTOR_running", False):
            self.status_var.set("ARQ: not running")
            return
        modem = getattr(self, "WINTOR_modem", None)
        if modem is None:
            return
        try:
            modem.cancel()
            self.status_var.set("ARQ: call cancelled -> IDLE")
            self._rxview.emit("\n")
            self._rxview.emit("/cancel")
        except Exception as e:
            self.status_var.set(f"ARQ: cancel raised {type(e).__name__}: {e}")

    def _on_wintor_harq_toggled(self) -> None:
        """User toggled WinTOR HARQ (chase combining) in Setup.

        Applies to the slave-side decode path only — master TX is
        unchanged. Safe to flip during an active session; combine state
        is dropped at the transition so we don't mix configs.

        WinTOR family only. Rattlegram-HF-ARQ shares this control bar but is
        a COFDM burst modem with no HARQ buffer, so say so plainly instead of
        letting the call fail into the debug log.
        """
        enabled = bool(self.wintor_harq_var.get())
        current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        if _is_arq_mode(current) and not _is_wintor_mode(current):
            self.status_var.set("HARQ: not used by this mode")
            self._dbg(f"HARQ toggle ignored: {current} has no HARQ buffer")
            return
        self.status_var.set(f"WinTOR HARQ: {'ON' if enabled else 'OFF'}")
        try:
            if getattr(self, "WINTOR_modem", None) is not None:
                self.WINTOR_modem.set_harq_enabled(enabled)
        except Exception as e:
            self._dbg(f"WinTOR HARQ toggle raised: {e}")
        self._dbg(f"WinTOR HARQ toggled -> {enabled}")

    def _on_rghfarq_combine_toggled(self) -> None:
        """User toggled RGHFARQ soft combine (chase combining) in Setup.

        Receive path only -- TX is unchanged. Safe to flip during an
        active session; the buffered attempt is dropped at the transition
        so attempts made under different settings are never summed. The
        WinTOR family has its own toggle above (HARQ); only the RGHFARQ
        modem exposes set_soft_combine_enabled, so this is a no-op for
        every other mode.
        """
        enabled = bool(self.rghfarq_combine_var.get())
        self.status_var.set(f"RGHFARQ soft combine: {'ON' if enabled else 'OFF'}")
        try:
            modem = getattr(self, "WINTOR_modem", None)
            if modem is not None and hasattr(modem, "set_soft_combine_enabled"):
                modem.set_soft_combine_enabled(enabled)
        except Exception as e:
            self._dbg(f"RGHFARQ combine toggle raised: {e}")
        self._dbg(f"RGHFARQ soft combine toggled -> {enabled}")

    # ------ RSID toggle ------

    def _rsid_button_label(self) -> str:
        """Mode-aware RSID button label.

        WinTOR deliberately does NOT participate in RSID (see config.py
        comments and the changelog) — its V2 AUTO-CAL conflicts with
        RSID's MFSK tones in the 1100-1700 Hz scan band. Show 'N/A'
        instead of 'On/Off' so the user is not misled into thinking RSID
        is active while WinTOR is selected.
        """
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if _is_arq_mode(current):
            return "RSID: N/A"
        return "RSID: On" if self.rsid_enabled else "RSID: Off"

    def _refresh_rsid_button(self) -> None:
        if not hasattr(self, "rsid_button"):
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        try:
            self.rsid_button.config(
                text=self._rsid_button_label(),
                state=(tk.DISABLED if _is_arq_mode(current) else tk.NORMAL),
            )
        except Exception:
            pass

    def toggle_rsid(self) -> None:
        # No-op for WinTOR — RSID is intentionally disabled for this mode.
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if _is_arq_mode(current):
            self.status_var.set("RSID: N/A (WinTOR does not use RSID)")
            self._refresh_rsid_button()
            return
        self.rsid_enabled = not self.rsid_enabled
        self._refresh_rsid_button()
        if self.rsid_enabled:
            self._start_rsid_receiver()
        else:
            self._stop_rsid_receiver()
        self.status_var.set("RSID: On" if self.rsid_enabled else "RSID: Off")

    def _get_active_rsid_input_sr(self) -> float:
        if self.running:
            return 48000.0
        if self.FHSS_running:
            return float(getattr(config, "FHSS_SAMPLE_RATE", 48000))
        if self.CSS_running:
            return float(getattr(config, "CSS_SAMPLE_RATE", 48000))
        if self.IFKP_running:
            return float(getattr(config, "IFKP_SAMPLE_RATE", 48000))
        if self.Olivia_running:
            return float(getattr(config, "OLIVIA_SAMPLE_RATE", 48000))
        if self.BS_running:
            return float(getattr(config, "BS_SAMPLE_RATE", 48000))
        if self.RATTLEGRAM_running:
            return float(getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000))
        if self.RGHF_running:
            return float(getattr(config, "RGHF_SAMPLE_RATE", 48000))
        if self.VGR4FSK_running:
            return float(getattr(config, "VGR4FSK_SAMPLE_RATE", 48000))
        if self.RTTY_running:
            return float(getattr(config, "RTTY_SAMPLE_RATE", 44100))
        if getattr(self, "LIGHTFHSS_running", False):
            return float(getattr(config, "LIGHTFHSS_SAMPLE_RATE", 44100))
        if getattr(self, "WINTOR_running", False):
            return float(getattr(self.WINTOR_modem, "sample_rate", 0)
                         or self._arq_cfg("SAMPLE_RATE", 48000))
        return float(getattr(config, "SAMPLE_RATE", 48000))

    def _start_rsid_receiver(self):
        if not RSID_AVAILABLE:
            return
        self._stop_rsid_receiver()
        sr = self._get_active_rsid_input_sr()
        center = float(getattr(config, "CENTER_FREQ", 1500.0))
        wide = bool(getattr(config, "RSID_WIDE_SEARCH", True))
        hamming = int(getattr(config, "RSID_HAMMING_RESOLUTION", 3))
        self._dbg(f"RSID receiver start: sr={sr} center={center} wide={wide} "
                  f"hamming={hamming}")
        self._rsid_receiver = RSIDReceiver(
            input_sr=sr,
            callback=self._on_rsid_detected,
            wide_search=wide,
            center_freq=center,
            hamming_resolution=hamming,
        )
        self._rsid_receiver.start()

    def _stop_rsid_receiver(self):
        if self._rsid_receiver is not None:
            self._rsid_receiver.stop()
            self._rsid_receiver = None

    def _on_rsid_detected(self, name: str, code: int, freq: float):
        current = (self.system_var.get() if hasattr(self, "system_var") else "?").upper().strip()
        print(f"[RSID:DETECT] name='{name}' code={code} freq={freq:.1f}Hz current={current}")
        if RSID_AVAILABLE:
            from rsid import RSID_NAME_TO_MODE
            info = RSID_NAME_TO_MODE.get(name.upper())
            if info is not None:
                target = info[0].upper().strip()
                fec_info = info[1] if len(info) > 1 else ""
                speed_info = info[2] if len(info) > 2 else ""

                now = time.time()
                waiting_for_fec = getattr(self, "_rsid_deferred_mode", None) is not None
                if (now < self._rsid_cooldown_until
                        and target == self._rsid_cooldown_mode
                        and abs(freq - self._rsid_cooldown_freq) > 100.0
                        and not waiting_for_fec):
                    print(f"[RSID:COOLDOWN] suppressed {target}@{freq:.0f}Hz "
                          f"(expected ~{self._rsid_cooldown_freq:.0f}Hz, "
                          f"cooldown={self._rsid_cooldown_until - now:.1f}s left)")
                    return

                need_switch = (current != target)
                print(f"[RSID:SWITCH] current='{current}' target='{target}' "
                      f"need_switch={need_switch} fec={fec_info} speed={speed_info} "
                      f"deferred={getattr(self, '_rsid_deferred_mode', None)}")

                if target in ("RATTLEGRAM", "RGHF") and not need_switch:
                    print(f"[RSID:SKIP] Rattlegram already active — preserving RX data")
                else:
                    self._rsid_switch_buffer = []
                    self._rsid_switch_buffer_sr = self._get_active_rsid_input_sr()
                    self._rsid_buffering = True
                    print(f"[RSID:BUFFER] buffering=True sr={self._rsid_switch_buffer_sr}")
                    # Diagnostics: wav_pos ties the buffering window to the recording
                    # timeline, so a discarded window can be compared directly
                    # against offline replay frame positions in the same WAV.
                    self._dbg(f"RSID: buffering ON wav_pos={self._wav.sample_count} samples")
                    if need_switch:
                        self._drain_queues_on_rsid_switch()
                        print(f"[RSID:DRAIN] queues drained for mode switch")

                self._rsid_cooldown_until = now + 30.0
                self._rsid_cooldown_mode = target
                self._rsid_cooldown_freq = freq
                print(f"[RSID:COOLDOWN_SET] mode={target} freq={freq:.1f}Hz for 30s")
            else:
                print(f"[RSID:UNKNOWN] name '{name}' not in RSID_NAME_TO_MODE")

        def _update():
            self._rsid_indicator_protected = True
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                self.sync_indicator_label.config(
                    text=f"RSID: {name} @{freq:.1f}Hz",
                    foreground="#2060FF",
                )
            self._schedule_rsid_sync_clear()
            self._auto_switch_mode_on_rsid(name, freq)
            self.root.after(2000, self._unprotect_rsid_indicator)
        self.root.after(0, _update)

    # Burst / framed modes (FEC block needs the full signal from the start of the frame).
    # When an RSID switch lands right before such a transmission, the data-start is buffered
    # during the switch; replaying it to the new modem's queue lets it decode the frame
    # instead of mis-framing on a truncated start (switch-drop fix). Continuous modes
    # (BitSchreiber, RTTY) re-sync per character and their preamble detectors can mistake an
    # RSID-tone tail for data, so they are NOT replayed — they keep the discard behaviour.
    _RSID_REPLAY_MODES = {"RATTLEGRAM", "RGHF", "VGR4FSK", "CSS", "FHSS", "FHSS8",
                          "IFKP", "OLIVIA", "LIGHTFHSS"}

    def _log_rsid_buffer_discard(self, buf, where: str) -> None:
        """Diagnostics only: a discarded RSID switch buffer is audio the
        active modem never saw.  Log how much was withheld and where it sits on
        the recording timeline (wav_pos), so the hole can be compared directly
        against offline replay frame positions in the same WAV."""
        if not buf:
            return
        n = sum(len(c) for c in buf)
        sr = float(self._rsid_switch_buffer_sr or 48000.0)
        self._dbg(f"RSID: switch buffer DISCARDED ({where}): {len(buf)} block(s), "
                  f"{n} samples (~{n * 1000.0 / sr:.0f} ms), "
                  f"wav_pos={self._wav.sample_count}")

    def _replay_rsid_switch_buffer(self):
        """Replay audio buffered during an RSID mode switch to the new modem's queue, for the
        burst/framed modes in _RSID_REPLAY_MODES that need the full signal from the start of
        the frame.  Continuous modes (BitSchreiber, RTTY) are excluded (their preamble
        detectors can misread RSID-tone tails as data)."""
        buf = self._rsid_switch_buffer
        self._rsid_switch_buffer = []
        self._rsid_buffering = False

        current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        if current not in self._RSID_REPLAY_MODES or not buf:
            if current not in self._RSID_REPLAY_MODES:
                self._log_rsid_buffer_discard(buf, f"replay-skip {current}")
            return

        q = getattr(self, self._MODE_QUEUE_ATTR.get(current, ""), None)
        if q is None:
            return
        replayed = 0
        for chunk in buf:
            try:
                q.put_nowait(chunk)
                replayed += 1
            except Exception:
                break
        self._dbg(f"RSID: replayed {replayed} audio chunks to {current} queue")

    # Mapping from RSID_MODE_REGISTRY mode name to the audio-queue attribute
    # name on self.  Modes whose attribute does not follow the pattern
    # "<MODE>_audio_queue" are listed explicitly.
    _MODE_QUEUE_ATTR = {
        "OLIVIA":       "Olivia_audio_queue",
        "CSS":          "CSS_audio_queue",
        "FHSS":         "FHSS_audio_queue",
        "FHSS8":        "FHSS_audio_queue",
        "IFKP":         "IFKP_audio_queue",
        "BITSCHREIBER": "BS_audio_queue",
        "RATTLEGRAM":   "RATTLEGRAM_audio_queue",
        "RGHF":         "RGHF_audio_queue",
        "VGR4FSK":      "VGR4FSK_audio_queue",
        "RTTY":         "RTTY_audio_queue",
    }

    def _get_all_audio_queue_attrs(self):
        """Return the set of audio-queue attribute names for all registered modes."""
        return sorted(set(self._MODE_QUEUE_ATTR.values()))

    def _drain_queues_on_rsid_switch(self):
        """Drain text and audio queues when RSID triggers a mode switch.
        The old modem may have decoded foreign audio as garbage (e.g. 0xFF
        bytes from RSID tones). Draining removes that garbage before it
        reaches the RX widget."""
        import queue as _q
        preserved = []
        try:
            while True:
                item = self.text_queue.get_nowait()
                if item[0] != "rx":
                    preserved.append(item)
        except _q.Empty:
            pass
        for item in preserved:
            self.text_queue.put(item)
        for q_attr in self._get_all_audio_queue_attrs():
            q = getattr(self, q_attr, None)
            if q is not None:
                try:
                    while True:
                        q.get_nowait()
                except _q.Empty:
                    pass

    def _drain_active_audio_queues(self):
        """Drain audio queues to remove RSID-contaminated blocks.
        Called after in-place FEC change + modem reset, before clearing
        _rsid_buffering, so the modem starts fresh with clean audio."""
        import queue as _q
        for q_attr in self._get_all_audio_queue_attrs():
            q = getattr(self, q_attr, None)
            if q is not None:
                try:
                    while True:
                        q.get_nowait()
                except _q.Empty:
                    pass

    def _cleanup_rsid_switch_garbage(self):
        """Remove trailing high-byte garbage from the RX widget.
        Called shortly after an RSID mode switch to clean up characters that
        were displayed before the switch was detected."""
        try:
            self.rx_text.config(state=tk.NORMAL)
            content = self.rx_text.get("end-101c", "end-1c")
            if not content:
                self.rx_text.config(state=tk.DISABLED)
                return
            trailing = 0
            for ch in reversed(content):
                if ord(ch) >= 0x80:
                    trailing += 1
                else:
                    break
            if trailing > 0:
                self._dbg(f"RSID cleanup: removing {trailing} garbage chars from RX")
                self.rx_text.delete(f"end-{trailing + 1}c", "end-1c")
            self.rx_text.config(state=tk.DISABLED)
        except Exception as e:
            self._dbg(f"RSID cleanup error: {e}")

    def _auto_switch_mode_on_rsid(self, rsid_name: str, rsid_freq: float = 0.0):
        """Auto-switch to the detected mode+FEC when RSID is received."""
        if not RSID_AVAILABLE:
            return
        from rsid import RSID_NAME_TO_MODE
        info = RSID_NAME_TO_MODE.get(rsid_name.upper())
        if info is None:
            self._rsid_buffering = False
            return
        target_mode, fec_type, olivia_speed = info

        current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        target_up = target_mode.upper().strip()

        if rsid_freq > 0:
            self._rsid_detected_freq = rsid_freq
            print(f"[RSID:FREQ] storing detected freq {rsid_freq:.1f} Hz")

        need_switch = (current != target_up)
        if current in ("FHSS", "FHSS8") and target_up in ("FHSS", "FHSS8"):
            need_switch = (current != target_up)

        need_restart = False
        if olivia_speed and target_up in ("OLIVIA",):
            if hasattr(self, "olivia_speed_var"):
                cur_speed = (self.olivia_speed_var.get() or "").strip()
                if cur_speed != olivia_speed:
                    print(f"[RSID:SPEED] Olivia speed change {cur_speed} -> {olivia_speed}")
                    self.olivia_speed_var.set(olivia_speed)
                    self._apply_olivia_speed_mode()
                    if not need_switch:
                        need_restart = True

        if olivia_speed and target_up == "CSS" and olivia_speed.startswith("SF"):
            try:
                rsid_sf = int(olivia_speed[2:])
            except (ValueError, IndexError):
                rsid_sf = 0
            if rsid_sf in (6, 7):
                cur_sf = int(getattr(config, "CSS_SPREADING_FACTOR", 7) or 7)
                if cur_sf != rsid_sf:
                    print(f"[RSID:SF] CSS SF change {cur_sf} -> {rsid_sf}")
                    config.CSS_SPREADING_FACTOR = rsid_sf
                    if not need_switch:
                        need_restart = True
                # The selector value carries the SF7 FEC variant too
                # ("7V" = SF7+Viterbi, RSID 718). config.CSS_FEC_VARIANT
                # itself is applied by _set_fec_for_mode below.
                ui_sf = ("7V" if (rsid_sf == 7 and
                                  (fec_type or "").upper().strip() == "VITERBI")
                         else str(rsid_sf))
                if hasattr(self, "css_sf_var") and self.css_sf_var.get() != ui_sf:
                    self._sync_ui_update_in_progress = True
                    try:
                        self.css_sf_var.set(ui_sf)
                    finally:
                        self._sync_ui_update_in_progress = False

        fec_changed = False
        if fec_type:
            fec_changed = self._set_fec_for_mode(target_up, fec_type)
            print(f"[RSID:FEC] target={target_up} fec={fec_type} changed={fec_changed}")
            if fec_changed and not need_switch:
                if target_up not in ("BITSCHREIBER", "FHSS", "FHSS8"):
                    need_restart = True

        deferred = getattr(self, "_rsid_deferred_mode", None)
        if deferred and fec_type and target_up in ("OLIVIA",):
            if target_up == deferred.upper():
                # FEC code confirms the deferred mode — execute the switch
                print(f"[RSID:DEFERRED_EXEC] FEC {fec_type} arrived — executing deferred {deferred} switch")
                self._rsid_deferred_mode = None
                saved_freq = getattr(self, "_rsid_deferred_freq", 0.0)
                if saved_freq and saved_freq > 0:
                    self._rsid_detected_freq = saved_freq
                    print(f"[RSID:DEFERRED_FREQ] restoring freq {saved_freq:.1f} Hz")
                self._select_system_from_menu(deferred)
                self.status_var.set(f"RSID: {deferred} FEC:{fec_type}" +
                                    (f" {olivia_speed}" if olivia_speed else ""))
                return
            else:
                # FEC code belongs to a different mode — cancel the deferred switch
                print(f"[RSID:DEFERRED_CANCEL] FEC {fec_type} for {target_up} cancels deferred {deferred} switch")
                self._rsid_deferred_mode = None

        if need_switch:
            print(f"[RSID:ACTION] SWITCH {current} -> {target_mode} (fec={fec_type} speed={olivia_speed})")
            self.root.after(200, self._cleanup_rsid_switch_garbage)
            if target_up in ("OLIVIA",) and not fec_type:
                defer_ms = int(getattr(config, "OLIVIA_RSID_FEC_DEFER_MS", 12000))
                print(f"[RSID:DEFER] deferring {target_mode} — waiting for FEC RSID "
                      f"({defer_ms / 1000:.0f}s timeout)")
                self._rsid_deferred_mode = target_mode
                self._rsid_deferred_freq = rsid_freq
                self._rsid_deferred_speed = olivia_speed or ""
                self.status_var.set(f"RSID: {target_mode} {olivia_speed or ''} — waiting for FEC …")

                def _deferred_switch():
                    if getattr(self, "_rsid_deferred_mode", None) != target_mode:
                        print(f"[RSID:DEFER_CANCEL] deferred mode changed, skipping switch")
                        return
                    self._rsid_deferred_mode = None
                    saved_freq = getattr(self, "_rsid_deferred_freq", 0.0)
                    if saved_freq and saved_freq > 0:
                        self._rsid_detected_freq = saved_freq
                    print(f"[RSID:DEFER_TIMEOUT] executing deferred switch -> {target_mode}")
                    self._select_system_from_menu(target_mode)
                self.root.after(defer_ms, _deferred_switch)
            else:
                self._rsid_deferred_mode = None
                self._select_system_from_menu(target_mode)
            self.status_var.set(f"RSID: switched to {target_mode}" +
                                (f" FEC:{fec_type}" if fec_type else "") +
                                (f" {olivia_speed}" if olivia_speed else ""))
        elif need_restart:
            print(f"[RSID:ACTION] RESTART {target_mode} (speed/FEC change)")
            self._stop_active_mode(target_up)
            self._schedule_start_system(target_mode)
            status_parts = [f"RSID: {target_mode}"]
            if olivia_speed:
                status_parts.append(olivia_speed)
            if fec_type:
                status_parts.append(f"FEC:{fec_type}")
            self.status_var.set(" ".join(status_parts))
        else:
            print(f"[RSID:ACTION] SAME_MODE {target_mode} (fec_changed={fec_changed})")
            if fec_changed:
                # Legitimate in-place FEC change (e.g. FHSS RS->NONE): reset the modem and,
                # for a burst/framed mode, replay the buffered data-start to its queue (this
                # also clears _rsid_buffering) instead of draining it. Draining dropped the
                # start of the frame -> FEC mis-frame ("header invalid n_data=None"); after the
                # replay the modem keeps running and decodes the rest of the frame.
                #
                # Exception — FHSS/FHSS8 (registry fec_type "toggle"): their RX decoder is
                # FEC-agnostic (it tries both RS and non-RS per frame and keeps whichever
                # CRC-validates), so the FEC flag does not change how a frame is received and a
                # full modem reset here serves no decode purpose. The reset only forces a fragile
                # re-acquisition that drops the incoming frame (observed on NONE->RS: blind-sync
                # mis-lock on a bogus n_data, or a silent miss). Treat them like the same-FEC
                # path: keep the running RX and just replay the buffered start.
                print(f"[RSID:FEC_INPLACE] {target_mode} FEC -> {fec_type}")
                _registry = getattr(config, "RSID_MODE_REGISTRY", {})
                _is_fec_toggle = _registry.get(target_up, {}).get("fec_type") == "toggle"
                if not _is_fec_toggle:
                    self._reset_active_modem_on_rsid()
                if target_up in self._RSID_REPLAY_MODES:
                    self._replay_rsid_switch_buffer()
                else:
                    self._drain_active_audio_queues()
            else:
                # Pure re-detection of the RSID we are ALREADY locked onto (same mode AND same
                # FEC). The RSID tone is ~13 s long and the receiver matches it several times
                # per transmission; the old code reset the modem on every match, which wiped the
                # in-progress decode and made slow modes (e.g. Olivia 16/1000) need two or three
                # repeats before a data block happened to survive between resets. Do NOT reset
                # here: keep the running decoder and, for burst/framed modes, just hand back any
                # momentarily-buffered audio so the live stream stays continuous (continuous
                # modes keep the discard, matching their RSID-tail handling).
                print(f"[RSID:SAME_MODE] {target_mode} already active (same FEC) — "
                      f"preserving RX, no reset")
                if target_up in self._RSID_REPLAY_MODES:
                    self._replay_rsid_switch_buffer()
            if rsid_freq > 0:
                self._apply_rsid_detected_freq()
            status_parts = [f"RSID: {target_mode}"]
            if olivia_speed:
                status_parts.append(olivia_speed)
            if fec_type:
                status_parts.append(f"FEC:{fec_type}")
            self.status_var.set(" ".join(status_parts))
            self._log_rsid_buffer_discard(self._rsid_switch_buffer,
                                          f"same-mode {target_mode}")
            self._rsid_switch_buffer = []
            self._rsid_buffering = False

        # Refresh the SYSTEM status bar (mode_summary_var) after an RSID-triggered
        # change. A cross-mode SWITCH already refreshes it via _select_system_from_menu,
        # but in-place FEC/speed changes (RESTART / SAME_MODE) did not — so the bar kept
        # showing e.g. "FEC: WALSH" while the modem actually ran the new FEC (DEEP_FAST).
        # Scheduled so it reads the settled vars after any modem restart. Display-only;
        # it does not touch decode logic.
        self.root.after(400, self._update_mode_summary)

    def _get_active_modem_freq(self) -> float:
        """Return the current center/RX frequency of the active modem."""
        try:
            if self.running and self.modem:
                return float(getattr(self.modem.cfg, 'center_freq_hz', 0))
            if self.Olivia_running and self.Olivia_modem:
                return float(getattr(self.Olivia_modem, 'center_freq', 0))
            if self.SoftARQ_running and self.SoftARQ_modem:
                return float(getattr(self.SoftARQ_modem, 'center_freq', 0))
            if self.CSS_running and self.CSS_modem:
                return float(getattr(self.CSS_modem, 'center_freq', 0))
            if self.FHSS_running and self.FHSS_modem:
                return float(getattr(self.FHSS_modem, 'center_freq', 0))
            if self.IFKP_running and self.IFKP_modem:
                return float(getattr(self.IFKP_modem, 'center_freq', 0))
            if self.BS_running and self.BS_modem:
                return float(getattr(self.BS_modem, 'center_freq', 0))
            if self.RATTLEGRAM_running and self.RATTLEGRAM_modem:
                return float(getattr(self.RATTLEGRAM_modem, 'center_freq', 0))
            if self.RGHF_running and self.RGHF_modem:
                return float(getattr(self.RGHF_modem, 'center_freq', 0))
            if self.VGR4FSK_running and self.VGR4FSK_modem:
                return float(getattr(self.VGR4FSK_modem, 'center_freq', 0))
            if self.RTTY_running and self.RTTY_modem:
                return float(getattr(self.RTTY_modem, '_center_freq', 0))
        except Exception:
            pass
        return 0.0

    def _apply_rsid_detected_freq(self):
        """Apply the frequency detected by RSID to the active modem.
        Only retunes if the detected frequency differs significantly from the
        current modem frequency (the sub-bin interpolated RSID estimate is
        good to ~1 Hz).
        Per-mode retune policy and threshold are read from RSID_MODE_REGISTRY."""
        freq = self._rsid_detected_freq
        if freq is None or freq <= 0:
            return
        self._rsid_detected_freq = None
        mode_cfg = {}
        active_sys = getattr(self, 'system_var', None)
        if active_sys:
            cur = active_sys.get().upper()
            registry = getattr(config, "RSID_MODE_REGISTRY", {})
            mode_cfg = registry.get(cur, {})
            if not mode_cfg.get("retune", True):
                # Channel-plan modes never retune, but the RSID measurement
                # still carries the peer's dial offset. Forward it as a CFO
                # search hint to a modem that exposes set_cfo_hint
                # (FHSS/FHSS8 today; LightFHSS has no CFO search to steer).
                # The TX snap bias applies exactly as in the retune path
                # below: the RSID burst is snapped to the RSID FFT-bin grid
                # while the data stays on the channel plan, so the raw
                # measurement sits snap(nominal)-nominal away from the data
                # (+4.22 Hz at the 1600 Hz FHSS/FHSS8 centre). The bias is
                # computed from each mode's own nominal, never hardcoded.
                modem = getattr(self, f"{cur}_modem", None)
                if modem is None and cur.startswith("FHSS"):
                    # FHSS8 runs on the shared FHSS modem instance
                    modem = getattr(self, "FHSS_modem", None)
                if modem is None or not hasattr(modem, "set_cfo_hint"):
                    self._dbg(f"RSID: skip retune for {cur} (disabled in "
                              f"config; no CFO-hint hook)")
                    return
                freq_cfg = mode_cfg.get("frequency", {})
                nominal = 0.0
                if "center_attr" in freq_cfg:
                    nominal = float(getattr(config, freq_cfg["center_attr"],
                                            0.0) or 0.0)
                if nominal <= 0:
                    # channel_plan cards without a centre attr (FHSS/FHSS8):
                    # the RSID TX uses the modem's own computed centre
                    nominal = float(getattr(modem, "center_freq", 0.0) or 0.0)
                if nominal <= 0:
                    self._dbg(f"RSID: skip CFO hint for {cur} (no nominal)")
                    return
                try:
                    from rsid import _snap_center
                    cfo_hint = freq - _snap_center(nominal)
                    modem.set_cfo_hint(cfo_hint)
                    self._dbg(f"RSID: CFO hint for {cur}: measured "
                              f"{freq:.1f} Hz - RSID TX "
                              f"{_snap_center(nominal):.2f} Hz (nominal "
                              f"{nominal:.1f}) -> hint {cfo_hint:+.1f} Hz")
                except Exception as e:
                    self._dbg(f"RSID: CFO hint failed for {cur}: {e}")
                return
        # TX snap-bias compensation. The sender snaps the RSID centre to the
        # detector's FFT-bin grid (rsid._snap_center: 1500 -> 1496.6 Hz) while
        # the DATA transmission stays on the un-snapped nominal, so every RSID
        # measurement sits nominal-minus-snap below where the data will be
        # (+3.44 Hz at a 1500 Hz nominal). Correct for it using this mode's
        # configured nominal centre as the anchor — a constant, so the
        # correction cannot feed back on itself across retunes. Assumes both
        # stations run near the configured nominal (the project convention);
        # for an off-nominal QSO the residual error stays under one bin.
        # "mark_space" cards get the same correction: the RTTY sender snaps
        # its RSID exactly like the centre modes (rtty_center ->
        # _get_rsid_tx_audio -> make_rsid_audio -> _snap_center) while the
        # FSK data stays on the un-snapped mark/space midpoint. RTTY's card
        # has no center_attr, so its nominal is (mark + space) / 2. A plain
        # fldigi sender does not snap, so its RSID gains the bias as error —
        # under one bin, inside the assumption above. (WinTOR cards are also
        # mark_space but never reach here: the RSID feed stops while
        # WINTOR_running.)
        freq_cfg = mode_cfg.get("frequency", {})
        if freq_cfg.get("type") in ("center", "mark_space"):
            try:
                from rsid import _snap_center
                if "center_attr" in freq_cfg:
                    nominal = float(getattr(config, freq_cfg["center_attr"]))
                elif "mark_attr" in freq_cfg and "space_attr" in freq_cfg:
                    nominal = (float(getattr(config, freq_cfg["mark_attr"]))
                               + float(getattr(config, freq_cfg["space_attr"]))) / 2.0
                else:
                    nominal = float(freq_cfg.get("center_hz", 0.0))
                if nominal > 0:
                    bias = nominal - _snap_center(nominal)
                    if bias:
                        self._dbg(f"RSID: snap-bias compensation "
                                  f"{freq:.1f} -> {freq + bias:.1f} Hz "
                                  f"(+{bias:.2f})")
                    freq += bias
            except Exception:
                pass
        current = self._get_active_modem_freq()
        # Retune-skip threshold. Was a flat 25 Hz, chosen when the RSID
        # detected-frequency was FFT-bin quantised to ~10 Hz. The estimate is
        # now interpolated to ~1 Hz, so narrow modes (Olivia 31.25 Hz tone
        # spacing, IFKP, VGR4FSK, CSS) declare a tighter retune_threshold_hz
        # in RSID_MODE_REGISTRY: the stable ~11 Hz A->B radio mistuning
        # (measured in a sweep) fell inside the old 25 Hz dead zone, so the
        # receiver saw the offset but never followed it and the narrow modes
        # decoded corrupt. Broad modes keep the 25 Hz default.
        threshold = float(mode_cfg.get("retune_threshold_hz", 25.0))
        if current > 0 and abs(freq - current) < threshold:
            self._dbg(f"RSID: freq {freq:.1f} Hz close to current "
                      f"{current:.1f} Hz (delta={abs(freq-current):.1f} < "
                      f"threshold {threshold:.1f}), skip retune")
            try:
                with open(self.waterfall_freq_file, 'w') as f:
                    f.write(f"{freq:.1f}")
                self.last_waterfall_freq = freq
            except Exception:
                pass
            self._push_rsid_freq_to_waterfall(freq)
            return
        self._dbg(f"RSID: retuning {current:.1f} -> {freq:.1f} Hz "
                  f"(delta={abs(freq-current):.1f}, threshold {threshold:.1f})")
        try:
            with open(self.waterfall_freq_file, 'w') as f:
                f.write(f"{freq:.1f}")
            self.last_waterfall_freq = freq
        except Exception:
            pass
        self.update_modem_freq(freq, rsid_retune=True)
        self._push_rsid_freq_to_waterfall(freq)

    def _push_rsid_freq_to_waterfall(self, freq: float):
        """Push RSID-detected frequency to waterfall monitor via offset file.

        Writes the new center frequency so the external waterfall_monitor
        process moves its marker lines to match the retune.  A follow-up
        write with center=0.0 is scheduled so normal user-click behaviour
        resumes immediately after the marker has moved."""
        if not self.waterfall_active:
            return
        try:
            _, offset = self._get_active_system_bandwidth_info()
            with open(self.waterfall_offset_file, 'w') as f:
                f.write(f"{freq:.2f}\n{offset:.2f}\n")
        except Exception:
            pass

        def _restore_normal_offset():
            try:
                center, offset = self._get_active_system_bandwidth_info()
                with open(self.waterfall_offset_file, 'w') as f:
                    f.write(f"{center:.2f}\n{offset:.2f}\n")
            except Exception:
                pass
        self.root.after(500, _restore_normal_offset)

    def _set_fec_for_mode(self, mode_up: str, fec_type: str) -> bool:
        """Set the FEC variable for a given mode based on RSID detection.
        Uses RSID_MODE_REGISTRY to determine the FEC variable name and
        valid values.  Special-case logic (FHSS toggle, BS hot-swap) is
        handled via the registry's fec_type field.

        Three routes, in registry order: "fec_type": "toggle" (FHSS/FHSS8,
        a boolean on the app), "fec_var" (a tk variable on the app) and
        "fec_config_attr" (a plain config.py attribute, for a mode
        that has no GUI FEC selector). RTTY keeps its FEC in
        config.RTTY_FEC_MODE and so has only the third; without it the
        RSID was decoded and then thrown away, and the receiver stayed on
        whatever FEC it happened to be set to while the sender used
        another. Modes whose receiver decodes every variant regardless
        (FHSS's toggle, LightFHSS, HFCSS) need none of the three.

        Returns True if FEC was actually changed."""
        fec_up = fec_type.upper().strip()
        self._dbg(f"_set_fec_for_mode: mode={mode_up} fec={fec_up}")
        changed = False
        self._rsid_fec_update = True
        try:
            registry = getattr(config, "RSID_MODE_REGISTRY", {})
            mode_cfg = registry.get(mode_up, {})
            if not mode_cfg:
                return False

            valid_fec = mode_cfg.get("valid_fec",
                                     list(mode_cfg.get("fec_variants", {}).keys()))
            if fec_up and valid_fec and fec_up not in valid_fec:
                return False

            fec_var_name = mode_cfg.get("fec_var", "")
            fec_cfg_attr = mode_cfg.get("fec_config_attr", "")
            is_toggle = mode_cfg.get("fec_type") == "toggle"

            if is_toggle:
                want_rs = (fec_up == "RS")
                if self.fhss_rs_enabled != want_rs:
                    self.fhss_rs_enabled = want_rs
                    if hasattr(self, "fhss_rs_button"):
                        self.fhss_rs_button.config(
                            text="RS: On" if want_rs else "RS: Off"
                        )
                    if self.FHSS_modem is not None:
                        self.FHSS_modem._rs_outer_enable = want_rs
                    changed = True
                    self._dbg(f"RSID FEC switch: {mode_up} RS {'On' if want_rs else 'Off'}")
            elif fec_var_name and hasattr(self, fec_var_name) and fec_up:
                var = getattr(self, fec_var_name)
                current = var.get().upper().strip()
                if current != fec_up:
                    var.set(fec_up)
                    changed = True
                    self._dbg(f"RSID FEC switch: {mode_up} {current} -> {fec_up}")
                    if mode_up == "BITSCHREIBER":
                        self._hot_swap_bs_modem(fec_up)
            elif fec_cfg_attr and fec_up:
                # No GUI selector for this mode's FEC — it lives in config.py and the
                # modem reads it when it is constructed, so the caller's need_restart
                # path is what actually puts the new FEC into service.
                current = str(getattr(config, fec_cfg_attr, "")).upper().strip()
                if current != fec_up:
                    setattr(config, fec_cfg_attr, fec_up)
                    changed = True
                    self._dbg(f"RSID FEC switch: {mode_up} {current} -> {fec_up} "
                              f"(config.{fec_cfg_attr})")
                    # v123: while VGR4FSK is running its FEC combo is what the
                    # restart reads, so it must follow the RSID (the combo's
                    # trace is muted by _rsid_fec_update).  On a mode switch
                    # the combo does not show VGR4FSK's list yet; config
                    # carries the variant into the switch instead.
                    if (mode_up == "VGR4FSK" and self.VGR4FSK_running
                            and hasattr(self, "shared_fec_var")):
                        self.shared_fec_var.set(self._vgr4fsk_label_for_variant(fec_up))
        finally:
            self._rsid_fec_update = False
        return changed

    def _reset_active_modem_on_rsid(self):
        """Reset the active RX modem after RSID detection to clear preamble noise.

        Skips the reset when the modem is already collecting a frame
        (mid-receive) to avoid destroying a valid in-progress reception.
        RSID is transmitted before the payload, so a same-mode RSID hit
        during data collection is always the *current* frame's own RSID
        — resetting would discard the partially received data.
        """
        try:
            if getattr(self, "IFKP_running", False) and getattr(self, "IFKP_modem", None):
                if getattr(self.IFKP_modem, "_rx_collecting", False):
                    print(f"[RSID:RESET] skipping IFKP — frame collection in progress")
                    return
                print(f"[RSID:RESET] resetting IFKP modem")
                self.IFKP_modem._reset()
            elif getattr(self, "BS_running", False) and getattr(self, "BS_modem", None):
                if getattr(self.BS_modem, "_rx_collecting", False):
                    print(f"[RSID:RESET] skipping BS — frame collection in progress")
                    return
                print(f"[RSID:RESET] resetting BS modem")
                self.BS_modem._reset()
            elif getattr(self, "RATTLEGRAM_running", False) and getattr(self, "RATTLEGRAM_modem", None):
                print(f"[RSID:RESET] skipping Rattlegram (never reset)")
            elif getattr(self, "RGHF_running", False) and getattr(self, "RGHF_modem", None):
                print(f"[RSID:RESET] skipping Rattlegram-HF (never reset)")
            elif getattr(self, "VGR4FSK_running", False) and getattr(self, "VGR4FSK_modem", None):
                m = self.VGR4FSK_modem
                locked = bool(getattr(m, "_is_locked", False))
                last_text_t = float(getattr(m, "_last_new_text_time", 0.0) or 0.0)
                last_text_age = (time.time() - last_text_t) if last_text_t > 0 else float("inf")
                already_decoded = int(getattr(m, "_printed_text_len", 0) or 0) > 0
                if locked and not already_decoded and last_text_age < 2.0:
                    print(f"[RSID:RESET] skipping VGR4FSK — fresh frame in progress "
                          f"(locked={locked} decoded={already_decoded} age={last_text_age:.1f}s)")
                    return
                print(f"[RSID:RESET] resetting VGR4FSK (locked={locked} decoded={already_decoded})")
                m._reset()
            elif getattr(self, "RTTY_running", False) and getattr(self, "RTTY_modem", None):
                if getattr(self.RTTY_modem, "_locked", False):
                    print(f"[RSID:RESET] skipping RTTY — frame collection in progress")
                    return
                print(f"[RSID:RESET] resetting RTTY modem")
                self.RTTY_modem._reset()
            elif getattr(self, "FHSS_running", False) and getattr(self, "FHSS_modem", None):
                print(f"[RSID:RESET] resetting FHSS modem")
                self.FHSS_modem._reset()
            elif getattr(self, "CSS_running", False) and getattr(self, "CSS_modem", None):
                print(f"[RSID:RESET] resetting CSS modem")
                self.CSS_modem._reset()
            elif getattr(self, "Olivia_running", False) and getattr(self, "Olivia_modem", None):
                print(f"[RSID:RESET] resetting Olivia modem")
                self.Olivia_modem._reset()
            elif getattr(self, "SoftARQ_running", False) and getattr(self, "SoftARQ_modem", None):
                self.SoftARQ_modem._reset()
            elif getattr(self, "LIGHTFHSS_running", False) and getattr(self, "LIGHTFHSS_modem", None):
                modem = self.LIGHTFHSS_modem
                sync = modem._sync
                syms_so_far = len(getattr(sync, "fec_rx_syms", []))
                pilot_on = bool(getattr(sync, "_pilot_sustained", False))
                if pilot_on and syms_so_far > 0:
                    print(f"[LFHSS:RSID:RESET] skipping — frame in progress "
                          f"(pilot_sustained={pilot_on} syms={syms_so_far})")
                else:
                    print(f"[LFHSS:RSID:RESET] resetting LightFHSS modem "
                          f"(pilot_sustained={pilot_on} syms={syms_so_far})")
                    modem._reset()
            elif getattr(self, "WINTOR_running", False) and getattr(self, "WINTOR_modem", None):
                print(f"[WINTOR:RSID:RESET] resetting WinTOR modem")
                self.WINTOR_modem._reset()
        except Exception:
            pass

    def _stop_active_mode(self, mode_up: str):
        """Stop the specified mode's modem for a clean restart."""
        try:
            if mode_up == "SCAMP":
                self.stop_modem(keep_waterfall=True)
            elif mode_up == "OLIVIA":
                self.stop_Olivia()
            elif mode_up == "_REMOVED_SOFTARQ_":  # SoftARQ removed
                self.stop_SoftARQ()
            elif mode_up == "CSS":
                self.stop_css()
            elif mode_up in ("FHSS", "FHSS8"):
                self.stop_fhss()
            elif _is_arq_mode(mode_up):
                self.stop_wintor()
            elif mode_up == "IFKP":
                self.stop_ifkp()
            elif mode_up == "BITSCHREIBER":
                self.stop_bs()
            elif mode_up == "RATTLEGRAM":
                self.stop_rattlegram()
            elif mode_up == "RGHF":
                self.stop_rghf()
            elif mode_up == "VGR4FSK":
                self.stop_vgr4fsk()
            elif mode_up == "RTTY":
                self.stop_rtty()
        except Exception as e:
            self._dbg(f"_stop_active_mode({mode_up}): {e}")

    def _schedule_rsid_sync_clear(self):
        if self._rsid_sync_clear_job is not None:
            self.root.after_cancel(self._rsid_sync_clear_job)
        self._rsid_sync_clear_job = self.root.after(5000, self._clear_rsid_sync)

    def _unprotect_rsid_indicator(self):
        self._rsid_indicator_protected = False

    def _hide_sync_indicator(self, force: bool = False):
        if not force and self._rsid_indicator_protected:
            return
        if hasattr(self, "sync_indicator_frame"):
            self.sync_indicator_frame.pack_forget()

    def _clear_rsid_sync(self):
        self._rsid_sync_clear_job = None
        self._rsid_indicator_protected = False
        self._hide_sync_indicator(force=True)

    _RSID_MAX_FEED_BLOCK = 2048

    def _feed_rsid_rx(self, audio: np.ndarray, from_wav_playback: bool = False):
        # During WAV file playback the file's own samples are fed here
        # from _wav_playback_worker (from_wav_playback=True). Skip the LIVE
        # soundcard feed for that window: interleaving two different audio
        # streams tears apart the contiguous timeline the RSID detector
        # depends on (overlapped FFTs + a 30-slice symbol history), which
        # can both miss the file's RSID and produce false candidates.
        if self._wav_playback_active and not from_wav_playback:
            return
        if self._rsid_buffering:
            try:
                self._rsid_switch_buffer.append(audio.copy())
            except Exception:
                pass
        if not self.rsid_enabled:
            return
        # Hard skip for WinTOR: it does not participate in RSID, and the
        # secondary-code FFT search runs on the audio-callback thread which
        # starves the WinTOR runner of fresh samples.
        # IMPORTANT: this check used to read self.system_var.get(). That's
        # a Tk variable, and Tk variables are NOT thread-safe — the audio
        # callback runs on PortAudio's C thread, and racing the main Tk
        # thread's mainloop on a StringVar read has been observed to crash
        # the process with an access violation in tkinter's internals
        # whenever the mode is changing. Using a plain boolean attribute
        # (set by start_wintor/stop_wintor on the main thread but only
        # READ here) is race-safe at the GIL/CPython attribute level.
        if getattr(self, "WINTOR_running", False):
            return
        if self._rsid_receiver is None:
            self._dbg("RSID feed: receiver is None, restarting")
            self._start_rsid_receiver()
        if self._rsid_receiver is not None:
            flat = audio.flatten()
            mx = self._RSID_MAX_FEED_BLOCK
            if len(flat) <= mx:
                self._rsid_receiver.feed(flat)
            else:
                for i in range(0, len(flat), mx):
                    self._rsid_receiver.feed(flat[i:i + mx])

    def _get_rsid_post_gap(self, system_up: str) -> float:
        registry = getattr(config, "RSID_MODE_REGISTRY", {})
        mode_cfg = registry.get(system_up, {})
        return float(mode_cfg.get("post_gap", 1.0))

    def _get_rsid_tx_audio(self, output_sr: float, center_freq: float) -> Optional[np.ndarray]:
        """Generate RSID TX audio for the currently active system, or None.

        Appends a per-mode silence gap after RSID so the receiver has time
        to switch mode and start the new modem before payload begins.
        """
        if not self.rsid_enabled or not RSID_AVAILABLE:
            # DIAGNOSTIC (no behaviour change): record WHY no RSID was prepended.
            self._dbg(f"RSID-TX SKIPPED: rsid_enabled={self.rsid_enabled} "
                      f"RSID_AVAILABLE={RSID_AVAILABLE} "
                      f"system={(self.system_var.get() if hasattr(self, 'system_var') else '?')}")
            return None
        system = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        olivia_speed = str(getattr(config, "OLIVIA_SPEED_MODE", "8/250"))
        # RSID amplitude is fully decoupled from per-mode TX volume.
        # RSID_AMPLITUDE in config.py controls the RSID burst level only;
        # *_TX_VOLUME controls the corresponding mode payload only.
        amplitude = float(getattr(config, "RSID_AMPLITUDE", 0.8))
        fec_type = self._get_active_fec_for_rsid(system)
        gap_s = self._get_rsid_post_gap(system)
        # MEASUREMENT (Part B, debug only): the EXACT frequency the RSID is generated
        # at. This equals the modem's effective TX freq, so RSID and data
        # share one centre. Compare this against the receiver's [RSID:MATCH]/[RSID:NEAR]
        # freq to separate a real on-air frequency offset from a clean on-frequency burst.
        self._dbg(f"RSID-TX: system={system} fec={fec_type} centre={center_freq:.2f}Hz "
                  f"sr={output_sr:.0f} (exact RSID generation frequency)")
        if system == "OLIVIA" and str(fec_type).upper().strip() == "WALSH":
            # Olivia + WALSH announces exactly like fldigi: the standard primary speed
            # code (69 = 8/250, 73 = 16/1000, ...), sent ONCE - no ESCAPE, no FEC code
            # 730, no repeats. The receiver reads a plain Olivia speed code as WALSH
            # (rsid.py, _populate_from_registry). The other FECs never send a plain speed
            # code (combined code, or the ESCAPE+FEC fallback below), so they cannot be
            # mistaken for WALSH.
            speed_code = make_rsid_audio(system, center_freq, output_sr, amplitude,
                                         olivia_speed, fec_type="")
            if speed_code is None:
                self._dbg(f"RSID-TX SKIPPED: no Olivia speed code for {olivia_speed}")
                return None
            return np.concatenate([speed_code,
                                   np.zeros(int(output_sr * gap_s), dtype=np.float32)])
        if system in ("OLIVIA",) and fec_type:
            from rsid import (make_rsid_audio as _mk, get_combined_rsid as _gc,
                              generate_extended_rsid_audio as _gx, RSID_ESCAPE as _ESC)
            gap = np.zeros(int(output_sr * gap_s), dtype=np.float32)

            # Non-WALSH FEC at a SUPPORTED speed -> a SINGLE self-sufficient code that
            # carries BOTH speed and FEC, so the receiver switches on one detection (no
            # speed -> defer -> FEC handshake). No speed burst.
            # The combined code is sent ONCE — an ordinary single RSID lookup, the
            # same way WALSH announces with one code. This removes the old "double RSID"
            # (reps>1) that the user asked to drop for non-WALSH FECs. The combined code is a
            # strong RS-coded secondary, so a single detection is reliable; the repeat-
            # detection no-reset fix also means any re-detections no longer wipe the decode.
            combined = _gc(system, olivia_speed, fec_type)
            if combined is not None:
                one = _gx(_ESC, combined[0], center_freq, output_sr, amplitude)
                return np.concatenate([one, gap])

            # Fallback: a non-WALSH FEC at a speed with no combined code. Not reachable
            # today: the menu, the config guard (_apply_olivia_speed_mode runs 8/250 for
            # a speed without settings, step 14) and the rsid-sweep tools (8/250 and
            # 16/1000 only, step 15) all end at a speed that has a combined code. Kept
            # as a safety net. Sends the ESCAPE+FEC secondary ONCE and NO plain speed
            # code, since a plain speed code now means WALSH. The receiver keeps its
            # current speed.
            fec_audio = _mk(system, center_freq, output_sr, amplitude, olivia_speed, fec_type=fec_type)
            return np.concatenate([fec_audio, gap]) if fec_audio is not None else None
        audio = make_rsid_audio(system, center_freq, output_sr, amplitude, olivia_speed,
                                fec_type=fec_type)
        if audio is not None:
            gap = np.zeros(int(output_sr * gap_s), dtype=np.float32)
            audio = np.concatenate([audio, gap])
        else:
            # DIAGNOSTIC (no behaviour change): the code lookup found nothing for
            # this system+fec, so no RSID was generated.
            self._dbg(f"RSID-TX SKIPPED: make_rsid_audio returned None "
                      f"(system={system} fec={fec_type})")
        return audio

    def _get_active_fec_for_rsid(self, system_up: str) -> str:
        """Return the FEC type string used by the current mode for RSID encoding."""
        if system_up in ("FHSS", "FHSS8"):
            return "RS" if self.fhss_rs_enabled else "NONE"
        if system_up == "CSS":
            sf = int(getattr(config, "CSS_SPREADING_FACTOR", 7) or 7)
            variant = str(getattr(config, "CSS_FEC_VARIANT", "RS") or "RS").upper().strip()
            if sf == 7 and variant == "VITERBI":
                return "SF7_VITERBI"
            return f"SF{sf}_RS"
        if system_up == "IFKP":
            return self.ifkp_fec_var.get() if hasattr(self, "ifkp_fec_var") else "VITERBI"
        if system_up == "BITSCHREIBER":
            return self.bs_fec_var.get() if hasattr(self, "bs_fec_var") else "OOK"
        if system_up == "SCAMP":
            return "GOLAY"
        if system_up == "RATTLEGRAM":
            return "POLAR"
        if system_up == "RGHF":
            return "POLAR"
        if system_up == "VGR4FSK":
            # "VGR" (RSID 810) or "DI" (811, deep-interleave variant, v123).
            return str(getattr(config, "VGR4FSK_FEC_VARIANT", "VGR") or "VGR").upper()
        if system_up == "RTTY":
            return str(getattr(config, "RTTY_FEC_MODE", "DUAL")).upper()
        if system_up == "LIGHTFHSS":
            return "RS"
        if system_up == "OLIVIA":
            return self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else "WALSH"
        if system_up == "SOFTARQ":
            return self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else "WALSH"
        return ""

    def setup_ui(self):
        # Main container
        main_frame = ttk.Frame(self.root, padding="5")
        main_frame.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        main_frame.columnconfigure(0, weight=1)
        main_frame.columnconfigure(1, weight=1)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        
        # F1 FEC help is available as a keyboard shortcut/menu item, with no dedicated GUI button.
        self.root.bind_all("<F1>", lambda e: self.show_fec_help())
        self.root.bind_all("<F5>", lambda e: self._toggle_wav_recording())
        
        # Audio controls shown in GUI (device selectors are menu-only now)
        audio_frame = ttk.Frame(main_frame, padding="3")
        audio_frame.grid(row=0, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=2)

        # Keep hidden comboboxes/vars for existing logic and settings.
        self.in_device_var = tk.StringVar()
        self.in_device_combo = ttk.Combobox(audio_frame, textvariable=self.in_device_var, 
                                           state="readonly", width=35)

        self.out_device_var = tk.StringVar()
        self.out_device_combo = ttk.Combobox(audio_frame, textvariable=self.out_device_var,
                                            state="readonly", width=35)

        # Visible controls
        button_frame = ttk.Frame(audio_frame)
        button_frame.grid(row=0, column=0, sticky=tk.W, padx=(2, 0))
        
        # Waterfall button
        waterfall_button = ttk.Button(button_frame, text="Waterfall", command=self.toggle_waterfall)
        waterfall_button.pack(side=tk.LEFT, padx=0)
        
        # TX Lock button - right next to Waterfall
        self.tx_lock_button = ttk.Button(button_frame, text="Lock TX: 1500 Hz", command=self.toggle_tx_lock)
        self.tx_lock_button.pack(side=tk.LEFT, padx=(2, 0))
        
        # WF-ID button - sends text visible in the waterfall
        if WF_ID_AVAILABLE:
            self.wf_id_button = ttk.Button(button_frame, text="WF-ID", command=self.send_waterfall_id)
            self.wf_id_button.pack(side=tk.LEFT, padx=(2, 0))
        self.polarity_button = ttk.Button(button_frame, text="Polarity: Normal", command=self.toggle_signal_polarity)
        self.polarity_button.pack(side=tk.LEFT, padx=(2, 0))

        if RSID_AVAILABLE:
            self.rsid_button = ttk.Button(button_frame, text=self._rsid_button_label(), command=self.toggle_rsid)
            self.rsid_button.pack(side=tk.LEFT, padx=(2, 0))

        self.css_crc_enabled = True
        self.css_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_css_crc)

        self.fhss_crc_enabled = True
        self.fhss_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_fhss_crc)

        self.fhss_rs_enabled = True
        self.fhss_rs_button = ttk.Button(button_frame, text="RS: On", command=self.toggle_fhss_rs)

        self.bs_crc_enabled = True
        self.bs_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_bs_crc)

        self.ifkp_crc_enabled = True
        self.ifkp_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_ifkp_crc)

        self.rattlegram_crc_enabled = True
        self.rattlegram_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_rattlegram_crc)

        self.vgr4fsk_crc_enabled = True
        self.vgr4fsk_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_vgr4fsk_crc)

        self.rattlegram_combine_enabled = bool(getattr(config, "RATTLEGRAM_SOFT_COMBINE", False))
        _comb_label = "Combine: On" if self.rattlegram_combine_enabled else "Combine: Off"
        self.rattlegram_combine_button = ttk.Button(button_frame, text=_comb_label, command=self.toggle_rattlegram_combine)

        self.rghf_crc_enabled = True
        self.rghf_crc_button = ttk.Button(button_frame, text="CRC: On", command=self.toggle_rghf_crc)

        self.rghf_combine_enabled = bool(getattr(config, "RGHF_SOFT_COMBINE", True))
        _rghf_comb_label = "Combine: On" if self.rghf_combine_enabled else "Combine: Off"
        self.rghf_combine_button = ttk.Button(button_frame, text=_rghf_comb_label, command=self.toggle_rghf_combine)

        _bs_default_fec = str(getattr(config, "BS_FEC_TYPE", "VITERBI")).upper()
        self.bs_fec_enabled = _bs_default_fec != "OOK"
        self.bs_fec_var = tk.StringVar(value=_bs_default_fec)
        _bs_label = {"OOK": "FEC: Off", "VITERBI": "FEC: Viterbi", "RS": "FEC: RS"}.get(_bs_default_fec, "FEC: Off")
        self.bs_fec_button = ttk.Button(button_frame, text=_bs_label, command=self.toggle_bs_fec)

        audio_frame.columnconfigure(1, weight=1)
        self.mode_summary_var = tk.StringVar(value="")
        mode_summary_label = ttk.Label(
            audio_frame,
            textvariable=self.mode_summary_var,
            anchor="w",
            relief=tk.SUNKEN,
            padding=(6, 3),
        )
        mode_summary_label.grid(row=0, column=1, sticky=(tk.W, tk.E), padx=(10, 2))

        # ── TX output level: drive slider + live peak meter ──────────────────
        # Master scale applied to ALL TX audio in _apply_signal_polarity_to_tx
        # (the common pre-output chokepoint). Lets you trim output so the radio
        # is not overdriven. The meter shows the post-scale peak of transmitted
        # audio (peak-hold + decay), so you can dial the slider until the peak
        # sits at a safe level. Order-independent w.r.t. settings load.
        self.tx_output_scale = float(getattr(self, "tx_output_scale", 1.0))
        self._tx_last_peak   = float(getattr(self, "_tx_last_peak", 0.0))
        self._tx_meter_disp  = float(getattr(self, "_tx_meter_disp", 0.0))
        self.tx_level_var = tk.DoubleVar(value=self.tx_output_scale * 100.0)
        self.tx_level_var.trace_add('write', self._on_tx_level_change)
        tx_level_frame = ttk.Frame(audio_frame)
        tx_level_frame.grid(row=1, column=0, columnspan=2, sticky=tk.W, padx=(2, 2), pady=(3, 0))
        ttk.Label(tx_level_frame, text="TX level:").pack(side=tk.LEFT)
        self.tx_level_scale = ttk.Scale(
            tx_level_frame, from_=0, to=100, orient=tk.HORIZONTAL, length=160,
            variable=self.tx_level_var)
        self.tx_level_scale.pack(side=tk.LEFT, padx=(4, 4))
        self.tx_level_label = ttk.Label(
            tx_level_frame, text=f"{int(round(self.tx_output_scale * 100))} %", width=5)
        self.tx_level_label.pack(side=tk.LEFT)
        ttk.Label(tx_level_frame, text="   Peak out:").pack(side=tk.LEFT)
        self.tx_meter_var = tk.DoubleVar(value=0.0)
        # Canvas-based meter with colors: green 0–80%, red 80–100% (clipping warning)
        self.tx_meter_canvas = tk.Canvas(
            tx_level_frame, width=200, height=14, bg="#1a1a1a", highlightthickness=0)
        self.tx_meter_canvas.pack(side=tk.LEFT, padx=(4, 4))
        self.tx_meter_canvas.create_rectangle(0, 0, 200, 14, fill="#1a1a1a", outline="gray")
        self.tx_meter_label = ttk.Label(tx_level_frame, text="-inf dB", width=8)
        self.tx_meter_label.pack(side=tk.LEFT)

        # v162: 'Peak in' - the sound-card INPUT level as the decoders see it
        # (post Windows input gain), fed by _wav_record_tap from every RX callback.
        # Not signal strength: use it to set the radio's AF out / Windows input
        # level so the decoders never clip (red zone).
        self._rx_last_peak  = float(getattr(self, "_rx_last_peak", 0.0))
        self._rx_meter_disp = float(getattr(self, "_rx_meter_disp", 0.0))
        ttk.Label(tx_level_frame, text="   Peak in:").pack(side=tk.LEFT)
        self.rx_meter_canvas = tk.Canvas(
            tx_level_frame, width=200, height=14, bg="#1a1a1a", highlightthickness=0)
        self.rx_meter_canvas.pack(side=tk.LEFT, padx=(4, 4))
        self.rx_meter_canvas.create_rectangle(0, 0, 200, 14, fill="#1a1a1a", outline="gray")
        self.rx_meter_label = ttk.Label(tx_level_frame, text="-inf dB", width=8)
        self.rx_meter_label.pack(side=tk.LEFT)

        # Test-tone controls: frequency slider + On/Off button
        ttk.Label(tx_level_frame, text="   Test-tone:").pack(side=tk.LEFT, padx=(12, 0))
        self.test_tone_freq_var = tk.DoubleVar(value=1500.0)
        self.test_tone_freq_scale = ttk.Scale(
            tx_level_frame, from_=100, to=3000, orient=tk.HORIZONTAL, length=100,
            variable=self.test_tone_freq_var)
        self.test_tone_freq_scale.pack(side=tk.LEFT, padx=(2, 2))
        self.test_tone_freq_label = ttk.Label(tx_level_frame, text="1500 Hz", width=8)
        self.test_tone_freq_label.pack(side=tk.LEFT)
        self.test_tone_freq_var.trace_add('write', self._on_test_tone_freq_change)
        self.test_tone_button = ttk.Button(
            tx_level_frame, text="Tone: Off", command=self._toggle_test_tone, width=12)
        self.test_tone_button.pack(side=tk.LEFT, padx=(4, 0))
        self._test_tone_active = False
        self._test_tone_thread = None

        self.root.after(60, self._update_tx_meter)

        # System/FEC/ARQ/TS/Debug selection has been moved to the menu.
        # Hidden widgets/variables are kept for compatibility with existing logic.
        hidden_mode_frame = ttk.Frame(main_frame)

        default_sync = "Olivia"
        self.system_var = tk.StringVar(value=default_sync)
        SoftARQ_sync_combo = ttk.Combobox(
            hidden_mode_frame,
            textvariable=self.system_var,
            values=["SCAMP", "Olivia", "CSS", "FHSS", "FHSS8", "IFKP", "BITSCHREIBER", "RATTLEGRAM", "RGHF", "VGR4FSK", "RTTY", "LightFHSS", "WinTOR", "WINTORFEC"],
            state="readonly",
            width=12,
        )
        self.SoftARQ_sync_combo = SoftARQ_sync_combo

        self.shared_fec_label = ttk.Label(hidden_mode_frame, text="FEC:")
        # Shared FEC selector for non-IFKP systems (SoftARQ/Olivia/SCAMP/CSS).
        self.shared_fec_var = tk.StringVar(value="RS")
        # IFKP is hard-isolated from the shared selector.
        self.ifkp_fec_var = tk.StringVar(value="VITERBI")
        SoftARQ_fec_values = ["RS"]
        self._softarq_fec_values = SoftARQ_fec_values

        shared_fec_combo = ttk.Combobox(
            hidden_mode_frame,
            textvariable=self.shared_fec_var,
            values=SoftARQ_fec_values,
            state="readonly",
            width=15,
        )
        self.shared_fec_combo = shared_fec_combo
        self.shared_fec_var.trace_add('write', lambda *args: self.on_softarq_fec_changed())

        self.scamp_mode_label = ttk.Label(hidden_mode_frame, text="Mode:")
        scamp_mode_combo = ttk.Combobox(
            hidden_mode_frame,
            textvariable=self.mode_var,
            values=["fsk", "ook", "fsk-fast", "fsk-slow", "ook-slow", "fsk-vslw"],
            state="readonly",
            width=15,
        )
        self._scamp_mode_values = ["fsk", "ook", "fsk-fast", "fsk-slow", "ook-slow", "fsk-vslw"]
        self.scamp_mode_combo = scamp_mode_combo

        self.callsign_label = ttk.Label(hidden_mode_frame, text="Callsign:")
        self.callsign_var = tk.StringVar()
        self.callsign_entry = ttk.Entry(hidden_mode_frame, textvariable=self.callsign_var, width=12)

        # Global "Debug logging" toggle. When True, modems and runners emit
        # their detailed [TAG] traces to the console. Same flag is used by
        # WinTOR, LightFHSS, FHSS, IFKP, etc. (legacy name SoftARQ_debug_var
        # is kept as an alias for backwards compatibility — many call sites
        # still reference it via getattr(self, 'SoftARQ_debug_var', None)).
        self.debug_log_var = tk.BooleanVar(value=False)
        self.SoftARQ_debug_var = self.debug_log_var
        # WinTOR HARQ (chase combining). Visible only via the Setup menu;
        # affects the receive path only. See wintor_phy.WinTORPhyConfig
        # for the underlying flag (harq_enabled). ON by default; the
        # combine runs in the piggyback link (wintor_link.WinTORLink).
        self.wintor_harq_var = tk.BooleanVar(value=True)
        # RGHFARQ soft combine (chase combining / memory ARQ). ON by
        # default; see config.RGHFARQ_SOFT_COMBINE and
        # rghfarq_modem.RGHFARQPhy._try_soft_combine.
        self.rghfarq_combine_var = tk.BooleanVar(
            value=bool(getattr(config, "RGHFARQ_SOFT_COMBINE", True)))
        self.system_var.trace_add('write', lambda *args: self.on_system_settings_changed())

        self._last_sync_name = default_sync.upper() if default_sync else "OLIVIA"
        self.root.after(100, self._update_ui_for_sync)
        self.root.after(120, self._update_mode_summary)

        self.olivia_speed_var = tk.StringVar(value=getattr(config, "OLIVIA_SPEED_MODE", "8/250"))

        self.mode_opts_row = ttk.Frame(hidden_mode_frame)
        # SoftARQ-specific checkboxes (ARQ/TS/Debug) removed along with the mode

        # Start/Stop is controlled from the menu; the button is hidden.
        self.start_stop_button = ttk.Button(hidden_mode_frame, text="Start", command=self.toggle_system)
        
        # PanedWindow for resizable RX and TX windows
        self.text_paned = ttk.PanedWindow(main_frame, orient=tk.VERTICAL)
        self.text_paned.grid(row=3, column=0, columnspan=2, sticky=(tk.W, tk.E, tk.N, tk.S), pady=2)
        main_frame.rowconfigure(3, weight=1)
        
        # Receive window – title "Received Text" with SYNC/FEC/ARQ status on the same line, right after the title
        rx_frame = ttk.LabelFrame(self.text_paned, text="", padding="3")
        rx_frame.columnconfigure(0, weight=1)
        rx_frame.rowconfigure(1, weight=1)  # Text area row
        self.text_paned.add(rx_frame, weight=2)  # Give more weight to RX window
        
        rx_header = ttk.Frame(rx_frame)
        rx_header.grid(row=0, column=0, sticky=tk.W, pady=(0, 2))
        ttk.Label(rx_header, text="Received Text", font=("Arial", 10, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        self.sync_indicator_frame = ttk.Frame(rx_header)
        self.sync_indicator_frame.pack(side=tk.LEFT)
        self.sync_indicator_label = ttk.Label(self.sync_indicator_frame, text="", font=("Arial", 8))
        self.sync_indicator_label.pack(side=tk.LEFT, padx=2)
        # SoftARQ rx-status label removed along with the mode
        # Start with indicator hidden
        self.sync_indicator_frame.pack_forget()  # GUI init - always hide

        # IFKP+ PSK-overlay badge: visible only when the PSK FEC overlay
        # has actually contributed to a decoded frame (i.e., MFSK CRC had
        # failed and PSK produced a CRC-valid reconstruction).  Lives in
        # rx_header as a sibling of the shared sync indicator so its
        # visibility is independent of sync state.
        self.ifkp_psk_badge_label = ttk.Label(
            rx_header,
            text="",
            font=("Arial", 8, "bold"),
            foreground="#B84F00",
        )
        self._ifkp_psk_badge_job = None
        self._ifkp_psk_badge_token = 0

        # IFKP+ MFSK-relaxed badge: visible when the last frame was
        # decoded only via the printable-extraction (relaxed) fallback.
        # Such text is NOT CRC-validated and may contain undetected
        # errors, so this amber badge warns the operator to view the
        # latest message with caution.
        self.ifkp_relaxed_badge_label = ttk.Label(
            rx_header,
            text="",
            font=("Arial", 8, "bold"),
            foreground="#B8860B",  # dark goldenrod
        )
        self._ifkp_relaxed_badge_job = None
        self._ifkp_relaxed_badge_token = 0

        # WinTOR CRC-OK badge — flashes briefly after each successfully
        # decoded WinTOR frame so the operator can see ARQ acknowledgment
        # without cluttering the text area with inline "[CRC OK]" markers
        # on every frame boundary.
        self.wintor_crc_badge_label = ttk.Label(
            rx_header,
            text="",
            font=("Arial", 8, "bold"),
            foreground="#1B7F1B",  # dark green
        )
        self._wintor_crc_badge_job = None
        self._wintor_crc_badge_token = 0
        
        # The "Received Text" output area now lives in its own module (rt_rxview).
        # The view owns the widget + rendering + queue + progress dots; the app keeps
        # `self.rx_text` as the widget reference so all existing code works unchanged.
        self._rxview = rt_rxview.ReceivedTextView(
            rx_frame, self.root, self.text_queue,
            is_synced=lambda: bool(getattr(self, "sync_indicator_frame", None)
                                   and self.sync_indicator_frame.winfo_ismapped()),
            is_buffering=lambda: getattr(self, "_rsid_buffering", False),
            # IFKP+: running dots while OK SYNC is shown. IFKP+ emits no
            # text at all until the frame ends (the live preview was removed),
            # so the view appends a NEW dot every period as a "signal is
            # coming in" heartbeat instead of the single per-silence dot.
            # CSS joins for the same reason: nothing is shown until a
            # whole frame decodes (~33 s at 48 chars), and its sentences end
            # with '.', which the classic last-char-is-a-dot guard cannot
            # tell from a progress dot - so CSS showed no dots at all.
            wants_running_dots=lambda: bool(getattr(self, "IFKP_running", False)
                                            or getattr(self, "CSS_running", False)),
        )
        self.rx_text = self._rxview.widget
        
        # Clear button for RX window
        rx_button_frame = ttk.Frame(rx_frame)
        rx_button_frame.grid(row=2, column=0, sticky=(tk.W, tk.E), pady=2)
        
        ttk.Button(rx_button_frame, text="Clear", command=self.clear_rx).pack(side=tk.LEFT, padx=2)
        self.show_hex_button = ttk.Button(rx_button_frame, text="Show HEX", command=self.show_hex_data)
        self.show_hex_button.pack(side=tk.LEFT, padx=2)

        # IFKP+ PSK signature display (callsign / handle decoded from the
        # PSK overlay).  Sits next to Clear / Show HEX so it's visible
        # together with the message it belongs to.  Color-coded:
        #   green = CRC OK (trusted)
        #   gray  = no PSK bits decoded (legacy or no signature TX)
        #   red   = PSK bits decoded but CRC failed
        self.ifkp_signature_rx_var = tk.StringVar(value="")
        self.ifkp_signature_rx_label = ttk.Label(
            rx_button_frame,
            textvariable=self.ifkp_signature_rx_var,
            font=("Consolas", 9, "bold"),
            foreground="gray",
        )
        self.ifkp_signature_rx_label.pack_forget()  # hidden by default; shown only in IFKP mode
        self._update_show_hex_visibility()
        self._update_css_crc_button_visibility()
        self._update_fhss_crc_button_visibility()
        self._update_fhss_rs_button_visibility()
        self._update_bs_crc_button_visibility()
        self._update_bs_fec_button_visibility()
        self._update_ifkp_crc_button_visibility()
        self._update_ifkp_signature_rx_visibility()
        self._update_rattlegram_crc_button_visibility()
        self._update_rattlegram_combine_button_visibility()
        self._update_rghf_crc_button_visibility()
        self._update_rghf_combine_button_visibility()
        self._update_vgr4fsk_crc_button_visibility()

        # Send window – title "Send Text" and FEC/ARQ status on the same line, right after the title
        tx_frame = ttk.LabelFrame(self.text_paned, text="", padding="3")
        tx_frame.columnconfigure(0, weight=1)
        tx_frame.rowconfigure(1, weight=1)
        self.text_paned.add(tx_frame, weight=1)  # TX window can expand vertically
        
        tx_header = ttk.Frame(tx_frame)
        tx_header.grid(row=0, column=0, sticky=tk.W, pady=(0, 2))
        ttk.Label(tx_header, text="Send Text", font=("Arial", 10, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        # SoftARQ tx-status label removed along with the mode
        
        self.tx_text = scrolledtext.ScrolledText(tx_frame, height=4, width=80, font=("Consolas", 9))
        self.tx_text.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        # Tag for sent text: green and bold – transmitted characters are marked and remain visible
        self.tx_text.tag_configure("sent", foreground="#0d5c0d", font=("Consolas", 9, "bold"))

        # Enter inside the Send Text area is equivalent to clicking Send.
        # Shift+Enter still inserts a newline so multi-line drafts are
        # possible. Send is only triggered when the button is enabled
        # (a modem is started); otherwise the keystroke is ignored.
        def _send_on_enter(_event):
            try:
                if str(self.send_button.cget("state")) == tk.DISABLED:
                    return None  # let the default newline insert
            except Exception:
                pass
            self.send_text()
            return "break"
        self.tx_text.bind("<Return>", _send_on_enter)
        self.tx_text.bind("<KP_Enter>", _send_on_enter)
        # Shift+Return inserts a real newline (default Text widget behaviour
        # we explicitly preserve so the user can compose multi-line text).
        self.tx_text.bind("<Shift-Return>", lambda e: None)
        self.tx_text.bind("<Shift-KP_Enter>", lambda e: None)
        # Boundary for continuous sending: only text after tx_sent_end is sent on the next Send
        self.tx_sent_end = 0
        self.tx_abort_requested = False
        
        # PanedWindow sash position is loaded in load_all_settings
        
        # Progress indicator for transmission
        self.tx_progress_frame = ttk.Frame(tx_frame)
        self.tx_progress_var = tk.StringVar(value="")
        self.tx_progress_label = ttk.Label(tx_frame, textvariable=self.tx_progress_var, 
                                           font=("Consolas", 8), foreground="blue")
        self.tx_progress_label.grid(row=2, column=0, sticky=(tk.W, tk.E), pady=2, padx=2)
        # Initially hide progress indicator
        self.tx_progress_label.grid_remove()
        
        send_button_frame = ttk.Frame(tx_frame)
        send_button_frame.grid(row=3, column=0, sticky=(tk.W, tk.E), pady=2)
        tx_frame.rowconfigure(1, weight=1)  # Text area expands
        
        self.send_button = ttk.Button(send_button_frame, text="Send", command=self.send_text, state=tk.DISABLED)
        self.send_button.pack(side=tk.LEFT, padx=2)
        
        self.abort_button = ttk.Button(send_button_frame, text="Abort", command=self.abort_tx, state=tk.DISABLED)
        self.abort_button.pack(side=tk.LEFT, padx=2)
        
        ttk.Button(send_button_frame, text="Clear", command=self.clear_tx).pack(side=tk.LEFT, padx=2)

        # WinTOR ARQ control bar — peer-callsign entry + Connect/Disconnect/
        # Cancel buttons. Lives on the RIGHT side of the Send/Abort/Clear
        # row and is shown only when the WinTOR system is selected
        # (see _update_ui_for_sync). The buttons drive the same commands
        # the user would otherwise type in the Send Text box:
        #   /connect <CALL>    — start CALLING (master / ISS)
        #   /disconnect | /qrt — clean disconnect (QRT)
        #   /cancel            — abort a CALLING attempt
        self.wintor_ctrl_frame = ttk.Frame(send_button_frame)
        # Don't pack here — _update_ui_for_sync decides visibility.

        ttk.Label(self.wintor_ctrl_frame, text="Peer:").pack(side=tk.LEFT, padx=(8, 2))
        self.wintor_peer_var = tk.StringVar(value="")
        self.wintor_peer_entry = ttk.Entry(
            self.wintor_ctrl_frame, textvariable=self.wintor_peer_var,
            width=10,
        )
        self.wintor_peer_entry.pack(side=tk.LEFT, padx=2)
        # Enter in the entry triggers Connect, matching the muscle memory
        # for the textual command path.
        self.wintor_peer_entry.bind("<Return>", lambda e: self._wintor_btn_connect())

        self.wintor_connect_btn = ttk.Button(
            self.wintor_ctrl_frame, text="Connect",
            command=self._wintor_btn_connect,
        )
        self.wintor_connect_btn.pack(side=tk.LEFT, padx=2)

        self.wintor_disconnect_btn = ttk.Button(
            self.wintor_ctrl_frame, text="Disconnect",
            command=self._wintor_btn_disconnect,
        )
        self.wintor_disconnect_btn.pack(side=tk.LEFT, padx=2)

        self.wintor_cancel_btn = ttk.Button(
            self.wintor_ctrl_frame, text="Cancel",
            command=self._wintor_btn_cancel,
        )
        self.wintor_cancel_btn.pack(side=tk.LEFT, padx=2)

        # Status bar (left status only)
        self.status_var = tk.StringVar(value="Ready")

        status_bar = ttk.Frame(main_frame, relief=tk.SUNKEN)
        status_bar.grid(row=4, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=2)
        status_bar.columnconfigure(0, weight=1)

        ttk.Label(status_bar, textvariable=self.status_var).grid(
            row=0, column=0, sticky=(tk.W, tk.E), padx=(6, 6), pady=1
        )

    def _build_menubar(self):
        """Build the menu bar with only the options that exist in this GUI."""
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)

        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Load Settings", command=self.load_all_settings)
        file_menu.add_command(label="Save Settings", command=self.save_all_settings)
        file_menu.add_separator()
        if self._wav_recording:
            file_menu.add_command(label="■ Stop Recording    F5", command=self.wav_stop_recording)
        else:
            file_menu.add_command(label="Record RX to WAV    F5", command=self.wav_start_recording)
        file_menu.add_separator()
        file_menu.add_command(label="Exit    Alt-X", command=self.on_closing)
        menubar.add_cascade(label="File", menu=file_menu)

        setup_menu = tk.Menu(menubar, tearoff=0)
        setup_menu.add_command(label="Refresh Audio Devices", command=self._refresh_devices_and_menu)
        setup_menu.add_command(label="Refresh COM Ports", command=self.refresh_com_ports)
        setup_menu.add_separator()
        audio_menu = tk.Menu(setup_menu, tearoff=0)
        in_menu = tk.Menu(audio_menu, tearoff=0)
        in_values = list(self.in_device_combo["values"]) if hasattr(self, "in_device_combo") else []
        if in_values:
            for name in in_values:
                in_menu.add_radiobutton(label=str(name), variable=self.in_device_var, value=str(name))
        else:
            in_menu.add_command(label="No input devices", state=tk.DISABLED)
        audio_menu.add_cascade(label="Input device", menu=in_menu)

        out_menu = tk.Menu(audio_menu, tearoff=0)
        out_values = list(self.out_device_combo["values"]) if hasattr(self, "out_device_combo") else []
        if out_values:
            for name in out_values:
                out_menu.add_radiobutton(label=str(name), variable=self.out_device_var, value=str(name))
        else:
            out_menu.add_command(label="No output devices", state=tk.DISABLED)
        audio_menu.add_cascade(label="Output device", menu=out_menu)

        audio_menu.add_separator()
        if self._wav_recording:
            audio_menu.add_command(label="■ Stop Recording WAV file    F5", command=self.wav_stop_recording)
        else:
            audio_menu.add_command(label="Record RX to WAV file...    F5", command=self.wav_start_recording)
        if self._wav_playback_active:
            audio_menu.add_command(label="Stop WAV file Playback", command=self.wav_stop_playback)
        else:
            audio_menu.add_command(label="Play WAV file into RX...", command=self.wav_play_file)
        audio_menu.add_separator()
        audio_menu.add_command(label="Waterfall Open/Close", command=self.toggle_waterfall)
        audio_menu.add_command(label="Lock/Unlock TX @ 1500 Hz", command=self.toggle_tx_lock)
        if WF_ID_AVAILABLE:
            audio_menu.add_command(label="Send Waterfall ID", command=self.send_waterfall_id)
        setup_menu.add_cascade(label="Audio Setup", menu=audio_menu)
        setup_menu.add_separator()
        setup_menu.add_command(label="Waterfall: Docked", command=self._toggle_waterfall_dock_mode)
        setup_menu.add_separator()
        setup_menu.add_checkbutton(
            label="Debug logging",
            variable=self.debug_log_var,
            command=self._on_debug_logging_toggled,
        )
        setup_menu.add_checkbutton(
            label="WinTOR HARQ (chase combining)",
            variable=self.wintor_harq_var,
            command=self._on_wintor_harq_toggled,
        )
        setup_menu.add_checkbutton(
            label="RGHFARQ soft combine (chase combining)",
            variable=self.rghfarq_combine_var,
            command=self._on_rghfarq_combine_toggled,
        )
        menubar.add_cascade(label="Setup", menu=setup_menu)

        # System menu — built from the mode-descriptor cards in
        # config.RSID_MODE_REGISTRY via rt_menu.build_system_menu_items() (step 2:
        # the menu is the first consumer of the cards). Order = registry order
        # routed by each card's menu_placement; the OLIVIA entry renders as the
        # speed-preset cascade, every other entry as a flat radiobutton. The menu
        # stays byte-identical to the old hand-written one.
        system_menu = tk.Menu(menubar, tearoff=0)
        legacy_sub = tk.Menu(system_menu, tearoff=0)
        for _mi in build_system_menu_items(getattr(config, "RSID_MODE_REGISTRY", {})):
            _target = legacy_sub if _mi["placement"] == "legacy" else system_menu
            if _mi["kind"] == "olivia":
                olivia_sub = tk.Menu(system_menu, tearoff=0)
                speed_presets = getattr(config, "OLIVIA_SPEED_PRESETS", {})
                for speed_key in ("8/250", "16/1000"):
                    if speed_key not in speed_presets:
                        continue
                    tag = "standard" if speed_key == "8/250" else "fast"
                    p = speed_presets[speed_key]
                    olivia_sub.add_radiobutton(
                        label=f"Olivia {speed_key}  ({tag}, {p['tones']}T / {int(p['bandwidth_hz'])} Hz)",
                        variable=self.olivia_speed_var,
                        value=speed_key,
                        command=lambda sk=speed_key: self._select_olivia_speed_from_menu(sk),
                    )
                _target.add_cascade(label=_mi["label"], menu=olivia_sub)
            else:
                _val = _mi["value"]
                _target.add_radiobutton(
                    label=_mi["label"],
                    variable=self.system_var,
                    value=_val,
                    command=lambda v=_val: self._select_system_from_menu(v),
                )
        system_menu.add_cascade(label="Legacy", menu=legacy_sub)
        system_menu.add_separator()
        system_menu.add_command(label="Set Callsign...", command=self._set_callsign_from_menu)
        menubar.add_cascade(label="System", menu=system_menu)

        modem_menu = tk.Menu(menubar, tearoff=0)
        

        system_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA").strip().upper()
        _mode_card = card_for(getattr(config, "RSID_MODE_REGISTRY", {}), system_name) or {}

        if system_name == "OLIVIA":

            # Olivia has pluggable FEC, same list as the combobox shows

            try:

                fec_values = self._get_olivia_fec_values()

            except Exception:

                fec_values = ["WALSH"]

        elif _mode_card.get("fec_menu_values"):
            # Fixed FEC list now lives on the card (step 3b): CSS, FHSS, FHSS8.
            fec_values = list(_mode_card["fec_menu_values"])

        elif system_name == "IFKP":
            try:
                fec_values = self._get_ifkp_fec_values()
            except Exception:
                fec_values = ["VITERBI"]

        elif system_name == "BITSCHREIBER":
            fec_values = []
            if hasattr(self, "bs_fec_var"):
                modem_menu.add_radiobutton(
                    label="FEC: Off (OOK)", variable=self.bs_fec_var, value="OOK",
                    command=self._on_bs_fec_menu_changed)
                modem_menu.add_radiobutton(
                    label="FEC: Viterbi K=7 R=1/2", variable=self.bs_fec_var, value="VITERBI",
                    command=self._on_bs_fec_menu_changed)
                modem_menu.add_radiobutton(
                    label="FEC: RS(8,4)", variable=self.bs_fec_var, value="RS",
                    command=self._on_bs_fec_menu_changed)

        elif system_name == "_REMOVED_SOFTARQ_":  # SoftARQ removed
            # SoftARQ: Protocol menu should only expose ARQ/TS/Debug.
            fec_values = []
        else:
            fec_values = list(self.shared_fec_combo["values"]) if hasattr(self, "shared_fec_combo") else []

        fec_menu_var = self.ifkp_fec_var if system_name == "IFKP" else self.shared_fec_var
        _fec_display = {"VITERBI": "CONV/Viterbi"}
        for fec_name in fec_values:
            display = _fec_display.get(fec_name, fec_name)
            modem_menu.add_radiobutton(label=f"FEC: {display}", variable=fec_menu_var, value=str(fec_name))

        if system_name == "CSS" and hasattr(self, "css_sf_var"):
            modem_menu.add_separator()
            for sf_val in (6, 7):
                pg = 10 * __import__("math").log10(1 << sf_val)
                if sf_val == 6:
                    fec_gain = 10
                    label = f"SF={sf_val}v  ({pg:.0f} dB + {fec_gain} dB Viterbi = {pg + fec_gain:.0f} dB)"
                else:
                    fec_gain = 5
                    label = f"SF={sf_val}  ({pg:.0f} dB + {fec_gain} dB Hamming = {pg + fec_gain:.0f} dB)"
                modem_menu.add_radiobutton(
                    label=label,
                    variable=self.css_sf_var,
                    value=str(sf_val),
                    command=self.on_css_sf_changed,
                )
            pg7 = 10 * __import__("math").log10(1 << 7)
            modem_menu.add_radiobutton(
                label=f"SF=7v  ({pg7:.0f} dB + 10 dB Viterbi = {pg7 + 10:.0f} dB)",
                variable=self.css_sf_var,
                value="7V",
                command=self.on_css_sf_changed,
            )

        show_scamp_modes = system_name == "SCAMP"
        if show_scamp_modes:
            modem_menu.add_separator()
        if show_scamp_modes and hasattr(self, "scamp_mode_combo") and hasattr(self, "mode_var"):
            scamp_modes = list(self.scamp_mode_combo["values"])
            for mode_name in scamp_modes:
                modem_menu.add_radiobutton(label=f"SCAMP mode: {mode_name}", variable=self.mode_var, value=str(mode_name))
            modem_menu.add_separator()
        elif not show_scamp_modes:
            modem_menu.add_separator()
        show_softarq_opts = system_name == "SOFTARQ"
        if show_softarq_opts and hasattr(self, "SoftARQ_arq_var"):
            modem_menu.add_checkbutton(label="ARQ", variable=self.SoftARQ_arq_var)
        if show_softarq_opts and hasattr(self, "SoftARQ_ts_var"):
            modem_menu.add_checkbutton(label="TS", variable=self.SoftARQ_ts_var)
        
        menubar.add_cascade(label="Protocol", menu=modem_menu)

        radio_menu = tk.Menu(menubar, tearoff=0)
        radio_menu.add_radiobutton(
            label="Active control: CAT",
            variable=self.radio_control_var,
            value="CAT",
            command=self.refresh_com_ports,
        )
        radio_menu.add_radiobutton(
            label="Active control: PTT",
            variable=self.radio_control_var,
            value="PTT",
            command=self.refresh_com_ports,
        )
        radio_menu.add_separator()
        radio_menu.add_command(label="Configure CAT...", command=self._open_cat_settings_dialog)
        radio_menu.add_command(label="Configure PTT...", command=self._open_ptt_settings_dialog)
        radio_menu.add_separator()
        radio_menu.add_command(label="Show Radio/PTT Status", command=self._show_radio_status)
        menubar.add_cascade(label="Radio/PTT", menu=radio_menu)

        text_menu = tk.Menu(menubar, tearoff=0)
        text_menu.add_command(label="Send Text", command=self.send_text)
        text_menu.add_command(label="Send CW-ID", command=self.send_id)
        text_menu.add_separator()
        text_menu.add_command(label="Clear TX", command=self.clear_tx)
        text_menu.add_command(label="Clear RX", command=self.clear_rx)
        text_menu.add_command(label="Clear All", command=self._clear_all_windows)
        if self._is_hex_enabled_for_current_mode():
            text_menu.add_command(label="Show HEX RX", command=self.show_hex_data)
        if system_name == "CSS":
            text_menu.add_separator()
            text_menu.add_command(label="Reset HFCSS Sync", command=self.reset_css_sync_manual)
        menubar.add_cascade(label="Text", menu=text_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="FEC Help (F1)", command=self.show_fec_help)
        help_menu.add_command(label="WinTOR Help", command=self.show_wintor_help)
        help_menu.add_command(label="About", command=self._show_about)
        menubar.add_cascade(label="Help", menu=help_menu)

    def _clear_all_windows(self):
        self.clear_tx()
        self.clear_rx()

    def _select_system_from_menu(self, system_name: str):
        """Select system from the menu without radio checkmarks."""
        if not hasattr(self, "system_var"):
            return
        self._rsid_cooldown_until = 0.0
        old = (self.system_var.get() or "").upper().strip()
        self.system_var.set(system_name)
        # If the same system is selected, trace('w') is not triggered, so update UI manually.
        if old == str(system_name).upper().strip():
            # If the same system is selected and it is not running, start it.
            is_running = (
                (old == "SCAMP" and bool(self.running))
                or (old == "OLIVIA" and bool(getattr(self, "Olivia_running", False)))
                or (old == "CSS" and bool(getattr(self, "CSS_running", False)))
                or (old in ("FHSS", "FHSS8") and bool(getattr(self, "FHSS_running", False)))
                or (old == "IFKP" and bool(getattr(self, "IFKP_running", False)))
                or (old == "BITSCHREIBER" and bool(getattr(self, "BS_running", False)))
                or (old == "RATTLEGRAM" and bool(getattr(self, "RATTLEGRAM_running", False)))
                or (old == "RGHF" and bool(getattr(self, "RGHF_running", False)))
                or (old == "VGR4FSK" and bool(getattr(self, "VGR4FSK_running", False)))
                or (old == "RTTY" and bool(getattr(self, "RTTY_running", False)))
                or (old == "LIGHTFHSS" and bool(getattr(self, "LIGHTFHSS_running", False)))
                or (_is_arq_mode(old) and bool(getattr(self, "WINTOR_running", False)))
                or (old == "SOFTARQ" and bool(self.SoftARQ_running))
            )
            if not is_running:
                self._start_system(old)
            self._update_ui_for_sync()
            self._schedule_menubar_rebuild()
            self._update_mode_summary()

    def _auto_start_selected_system_once(self):
        """Auto-start selected system once at startup (after settings are loaded)."""
        if self._startup_auto_start_done:
            return
        _pre = globals().get("_SCIPY_PRELOAD")
        if _pre is not None and _pre.is_alive():
            # v158: scipy.signal is still loading on its thread; a mode start
            # now would block on the import lock. Look again shortly.
            self.root.after(100, self._auto_start_selected_system_once)
            return
        self._startup_auto_start_done = True

        if self.running or self.SoftARQ_running or getattr(self, "Olivia_running", False) or getattr(self, "CSS_running", False) or getattr(self, "FHSS_running", False) or getattr(self, "IFKP_running", False) or getattr(self, "BS_running", False) or getattr(self, "RATTLEGRAM_running", False) or getattr(self, "RGHF_running", False) or getattr(self, "VGR4FSK_running", False) or getattr(self, "RTTY_running", False) or getattr(self, "LIGHTFHSS_running", False) or getattr(self, "WINTOR_running", False):
            return

        system_name = (self.system_var.get() if hasattr(self, "system_var") else "Olivia") or "Olivia"
        system_name = system_name.upper().strip()
        # Mode-name guard now reads the registry (step 3a) instead of a hardcoded
        # 12-mode tuple — same set of keys, so behaviour is unchanged.
        if not is_known_mode(getattr(config, "RSID_MODE_REGISTRY", {}), system_name):
            return

        # Avoid startup popups if audio devices are not selected.
        if self.get_selected_in_device() is None or self.get_selected_out_device() is None:
            self.status_var.set(f"{system_name} not started: select audio devices")
            return

        self._start_system(system_name)

    def _refresh_devices_and_menu(self):
        self.refresh_devices()
        self._build_menubar()

    def _schedule_menubar_rebuild(self):
        if self._menubar_rebuild_job is not None:
            try:
                self.root.after_cancel(self._menubar_rebuild_job)
            except Exception:
                pass
        self._menubar_rebuild_job = self.root.after_idle(self._deferred_menubar_rebuild)

    def _deferred_menubar_rebuild(self):
        self._menubar_rebuild_job = None
        self._build_menubar()

    def _show_about(self):
        messagebox.showinfo(
            "About",
            f"RadioTerminal\nVersion: {APP_VERSION} ({APP_VERSION_DATE})\n\n"
            "Vibe-coded with Claude (Anthropic)\n"
            "by LA5VNA Steinar Aanesland\n\n"
            "License: GNU GPL v3.0-or-later (see LICENSE).\n"
            "Free software with NO WARRANTY.\n"
            "Portions ported from fldigi (W1HKJ) and other GPL projects.",
        )

    def _is_hex_enabled_for_current_mode(self) -> bool:
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA") or "OLIVIA"
        sync_up = sync_name.upper().strip()
        arq_on = bool(self.SoftARQ_arq_var.get()) if hasattr(self, "SoftARQ_arq_var") else False
        return sync_up == "SOFTARQ" and arq_on

    def _update_show_hex_visibility(self) -> None:
        if not hasattr(self, "show_hex_button"):
            return
        show_hex = self._is_hex_enabled_for_current_mode()
        is_visible = bool(self.show_hex_button.winfo_ismapped())
        if show_hex and not is_visible:
            self.show_hex_button.pack(side=tk.LEFT, padx=2)
        elif (not show_hex) and is_visible:
            self.show_hex_button.pack_forget()

    def _list_available_com_ports(self) -> list[str]:
        ports: list[str] = []
        if serial is not None:
            try:
                import serial.tools.list_ports as list_ports
                ports = [str(port.device) for port in list_ports.comports()]
            except Exception:
                ports = []
        if not ports:
            ports = [f"COM{i}" for i in range(1, 21)]
        return ports

    def _active_radio_mode(self, cat_port: Optional[str], ptt_port: Optional[str]) -> Optional[str]:
        preferred = (self.radio_control_var.get() if hasattr(self, "radio_control_var") else "").strip().upper()
        if preferred == "PTT" and ptt_port:
            return "PTT"
        if preferred == "CAT" and cat_port:
            return "CAT"
        if ptt_port:
            return "PTT"
        if cat_port:
            return "CAT"
        return None

    def _open_cat_settings_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("CAT Settings")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        outer = ttk.Frame(dlg, padding=10)
        outer.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))

        ports = self._list_available_com_ports()
        ptt_selected = self.ptt_port_var.get().strip()
        cat_choices = [p for p in ports if p != ptt_selected]
        if self.cat_port_var.get().strip() and self.cat_port_var.get().strip() not in cat_choices:
            cat_choices.append(self.cat_port_var.get().strip())
        cat_choices = sorted(set(cat_choices))

        cat_port_tmp = tk.StringVar(value=self.cat_port_var.get())
        cat_addr_tmp = tk.StringVar(value=self.cat_addr_var.get())
        cat_baud_tmp = tk.StringVar(value=self.cat_baud_var.get())
        cat_debug_tmp = tk.BooleanVar(value=self.cat_ptt_debug_var.get())
        active_tmp = tk.BooleanVar(value=self.radio_control_var.get().strip().upper() == "CAT")

        ttk.Label(outer, text="CAT Port:").grid(row=0, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Combobox(outer, textvariable=cat_port_tmp, values=cat_choices, state="readonly", width=18).grid(row=0, column=1, pady=4)
        ttk.Label(outer, text="CAT Address:").grid(row=1, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Entry(outer, textvariable=cat_addr_tmp, width=12).grid(row=1, column=1, sticky=tk.W, pady=4)
        ttk.Label(outer, text="CAT Baud:").grid(row=2, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Combobox(
            outer,
            textvariable=cat_baud_tmp,
            values=["1200", "2400", "4800", "9600", "19200", "38400"],
            state="readonly",
            width=10,
        ).grid(row=2, column=1, sticky=tk.W, pady=4)
        ttk.Checkbutton(outer, text="Use CAT as active control", variable=active_tmp).grid(row=3, column=0, columnspan=2, sticky=tk.W, pady=4)
        ttk.Checkbutton(outer, text="CAT/PTT Debug logging", variable=cat_debug_tmp).grid(row=4, column=0, columnspan=2, sticky=tk.W, pady=4)

        btns = ttk.Frame(outer)
        btns.grid(row=5, column=0, columnspan=2, sticky=tk.W, pady=(8, 0))

        def on_ok():
            self.cat_port_var.set(cat_port_tmp.get().strip())
            self.cat_addr_var.set(cat_addr_tmp.get().strip() or self.cat_addr_var.get())
            self.cat_baud_var.set(cat_baud_tmp.get().strip() or self.cat_baud_var.get())
            self.cat_ptt_debug_var.set(bool(cat_debug_tmp.get()))
            if active_tmp.get():
                self.radio_control_var.set("CAT")
            self.on_cat_ptt_debug_changed()
            self.refresh_com_ports()
            self._build_menubar()
            self._update_mode_summary()
            dlg.destroy()

        ttk.Button(btns, text="OK", command=on_ok).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side=tk.LEFT)
        self.root.wait_window(dlg)

    def _open_ptt_settings_dialog(self):
        dlg = tk.Toplevel(self.root)
        dlg.title("PTT Settings")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        outer = ttk.Frame(dlg, padding=10)
        outer.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))

        ports = self._list_available_com_ports()
        cat_selected = self.cat_port_var.get().strip()
        ptt_choices = [p for p in ports if p != cat_selected]
        if self.ptt_port_var.get().strip() and self.ptt_port_var.get().strip() not in ptt_choices:
            ptt_choices.append(self.ptt_port_var.get().strip())
        ptt_choices = sorted(set(ptt_choices))

        ptt_port_tmp = tk.StringVar(value=self.ptt_port_var.get())
        ptt_baud_tmp = tk.StringVar(value=self.ptt_baud_var.get())
        ptt_line_tmp = tk.StringVar(value=self.ptt_line_var.get())
        ptt_invert_tmp = tk.BooleanVar(value=self.ptt_invert_var.get())
        ptt_lead_tmp = tk.StringVar(value=self.ptt_lead_var.get())
        ptt_tail_tmp = tk.StringVar(value=self.ptt_tail_var.get())
        active_tmp = tk.BooleanVar(value=self.radio_control_var.get().strip().upper() == "PTT")

        ttk.Label(outer, text="PTT Port:").grid(row=0, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Combobox(outer, textvariable=ptt_port_tmp, values=ptt_choices, state="readonly", width=18).grid(row=0, column=1, pady=4)
        ttk.Label(outer, text="PTT Baud:").grid(row=1, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Combobox(
            outer,
            textvariable=ptt_baud_tmp,
            values=["1200", "2400", "4800", "9600", "19200", "38400"],
            state="readonly",
            width=10,
        ).grid(row=1, column=1, sticky=tk.W, pady=4)
        ttk.Label(outer, text="PTT Line:").grid(row=2, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Combobox(
            outer,
            textvariable=ptt_line_tmp,
            values=["rts", "dtr", "both"],
            state="readonly",
            width=10,
        ).grid(row=2, column=1, sticky=tk.W, pady=4)
        ttk.Checkbutton(outer, text="PTT Invert", variable=ptt_invert_tmp).grid(row=3, column=0, columnspan=2, sticky=tk.W, pady=4)
        ttk.Label(outer, text="PTT Lead (ms):").grid(row=4, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Entry(outer, textvariable=ptt_lead_tmp, width=10).grid(row=4, column=1, sticky=tk.W, pady=4)
        ttk.Label(outer, text="PTT Tail (ms):").grid(row=5, column=0, sticky=tk.W, padx=(0, 6), pady=4)
        ttk.Entry(outer, textvariable=ptt_tail_tmp, width=10).grid(row=5, column=1, sticky=tk.W, pady=4)
        ttk.Checkbutton(outer, text="Use PTT as active control", variable=active_tmp).grid(row=6, column=0, columnspan=2, sticky=tk.W, pady=4)

        btns = ttk.Frame(outer)
        btns.grid(row=7, column=0, columnspan=2, sticky=tk.W, pady=(8, 0))

        def on_ok():
            self.ptt_port_var.set(ptt_port_tmp.get().strip())
            self.ptt_baud_var.set(ptt_baud_tmp.get().strip() or self.ptt_baud_var.get())
            self.ptt_line_var.set(ptt_line_tmp.get().strip() or self.ptt_line_var.get())
            self.ptt_invert_var.set(bool(ptt_invert_tmp.get()))
            self.ptt_lead_var.set(ptt_lead_tmp.get().strip() or self.ptt_lead_var.get())
            self.ptt_tail_var.set(ptt_tail_tmp.get().strip() or self.ptt_tail_var.get())
            if active_tmp.get():
                self.radio_control_var.set("PTT")
            self.refresh_com_ports()
            self._build_menubar()
            self._update_mode_summary()
            dlg.destroy()

        ttk.Button(btns, text="OK", command=on_ok).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(btns, text="Cancel", command=dlg.destroy).pack(side=tk.LEFT)
        self.root.wait_window(dlg)

    def _show_radio_status(self):
        msg = (
            f"Active control: {self.radio_control_var.get()}\n"
            f"CAT: port={self.cat_port_var.get() or '-'} baud={self.cat_baud_var.get()} addr={self.cat_addr_var.get()} debug={self.cat_ptt_debug_var.get()}\n"
            f"PTT: port={self.ptt_port_var.get() or '-'} baud={self.ptt_baud_var.get()} line={self.ptt_line_var.get()} invert={self.ptt_invert_var.get()} lead={self.ptt_lead_var.get()}ms tail={self.ptt_tail_var.get()}ms"
        )
        messagebox.showinfo("Radio/PTT Status", msg)

    def _update_mode_summary(self):
        # Refresh the RSID button label so it shows N/A while WinTOR is
        # selected and reverts to On/Off when the user picks a mode that
        # actually participates in RSID.
        self._refresh_rsid_button()
        if not hasattr(self, "mode_summary_var"):
            return
        system = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA").strip() or "OLIVIA"
        system_up = system.upper()
        if system_up == "FHSS8":
            display_system = "FHSS8 (turbo)"
        elif system_up == "CSS":
            display_system = "HFCSS"
        elif system_up == "BITSCHREIBER":
            display_system = "BitSchreiber"
        elif system_up == "RATTLEGRAM":
            display_system = "Rattlegram"
        elif system_up == "RGHF":
            display_system = "Rattlegram-HF"
        else:
            display_system = system
        parts = [f"System: {display_system}"]

        if system_up == "SCAMP":
            parts.append(f"SCAMP mode: {self.mode_var.get() or 'fsk'}")
        elif system_up == "CSS":
            sf = self.css_sf_var.get() if hasattr(self, "css_sf_var") else "7"
            parts.append(f"SF={sf}")
            fec_tag = "Hamming" if sf == "7" else "Viterbi"
            parts.append(f"FEC: {fec_tag}")
            try:
                bw = float(getattr(config, "CSS_BANDWIDTH_HZ", 500.0))
                parts.append(f"BW: {min(500.0, bw):.0f} Hz")
            except Exception:
                parts.append("BW: 500 Hz")
        elif system_up == "IFKP":
            fec = self.ifkp_fec_var.get() if hasattr(self, "ifkp_fec_var") else "VITERBI"
            parts.append(f"FEC: {fec or 'VITERBI'}")
            try:
                tones = int(getattr(config, "IFKP_NUM_TONES", 17))
                bw = float(getattr(config, "IFKP_BANDWIDTH_HZ", 250.0))
                parts.append(f"Tones: {tones}")
                parts.append(f"BW: {bw:.0f} Hz")
            except Exception:
                parts.append("Tones: 17")
                parts.append("BW: 250 Hz")
        elif system_up == "OLIVIA":
            speed = self.olivia_speed_var.get() if hasattr(self, "olivia_speed_var") else "8/250"
            parts.append(f"Mode: {speed}")
            fec = self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else ""
            if fec:
                parts.append(f"FEC: {fec}")
        elif system_up in ("FHSS", "FHSS8"):
            _fec = (card_for(getattr(config, "RSID_MODE_REGISTRY", {}), system_up) or {}).get("fec_menu_values", ["Conv K=7 R=1/2"])
            parts.append(f"FEC: {_fec[0]}")
            cfg = _build_fhss8_config(config) if system_up == "FHSS8" else config
            try:
                nch = int(getattr(cfg, "FHSS_NUM_CHANNELS", 21))
                nt = int(getattr(cfg, "FHSS_NUM_TONES", 4))
                parts.append(f"{nt}-FSK / Ch: {nch}")
            except Exception:
                pass
        elif system_up == "BITSCHREIBER":
            parts.append("OOK")
            try:
                tone = float(getattr(config, "BS_CENTER_FREQ", 1500.0))
                parts.append(f"Tone: {tone:.0f} Hz")
                pms = float(getattr(config, "BS_PIXEL_MS", 5.0))
                parts.append(f"Pixel: {pms:.1f} ms")
            except Exception:
                pass
        elif system_up == "RATTLEGRAM":
            parts.append("COFDM Polar")
            try:
                bw = float(getattr(config, "RATTLEGRAM_BANDWIDTH_HZ", 1600.0))
                parts.append(f"BW: {bw:.0f} Hz")
                parts.append("256 carriers / QPSK")
            except Exception:
                pass
        elif system_up == "RGHF":
            parts.append("COFDM Polar (HF)")
            try:
                bw = float(getattr(config, "RGHF_BANDWIDTH_HZ", 1600.0))
                parts.append(f"BW: {bw:.0f} Hz")
                parts.append("256 carriers / QPSK diff-in-freq")
            except Exception:
                pass
        elif system_up == "LIGHTFHSS":
            parts.append("FEC: Turbo+RS(12,4)")
        elif system_up == "WINTORFEC":
            try:
                wt_baud = int(getattr(config, "WINTORFEC_BAUD", 200))
                parts.append(f"2-FSK {wt_baud} Bd / FEC K=9 R=1/2 + CRC-24")
            except Exception:
                parts.append("2-FSK / FEC")
        elif system_up == "WINTOR":
            try:
                wt_baud = int(getattr(config, "WINTOR_BAUD", 200))
                wt_phy = str(getattr(config, "WINTOR_PHY_VERSION", "v2")).upper()
                parts.append(f"2-FSK {wt_baud} Bd / {wt_phy}")
            except Exception:
                parts.append("2-FSK")
        elif system_up == "VGR4FSK":
            parts.append("FEC: Viterbi+Golay+RS")
            try:
                baud = float(getattr(config, "VGR4FSK_BAUD_RATE", 50))
                parts.append(f"4-FSK / {baud:.0f} baud")
                cf = float(getattr(config, "VGR4FSK_CENTER_FREQ", 1500.0))
                parts.append(f"CF: {cf:.0f} Hz")
            except Exception:
                pass
        elif system_up == "RTTY":
            fec = str(getattr(config, "RTTY_FEC_MODE", "DUAL")).upper()
            parts.append(f"FEC: {fec}")
            try:
                baud = float(getattr(config, "RTTY_BAUD", 45.45))
                parts.append(f"Baudot FSK / {baud:.2f} baud")
                mf = float(getattr(config, "RTTY_MARK_FREQ", 1585.0))
                sf = float(getattr(config, "RTTY_SPACE_FREQ", 1415.0))
                parts.append(f"M:{mf:.0f}/S:{sf:.0f} Hz")
            except Exception:
                pass
        elif system_up == "_REMOVED_SOFTARQ_":  # SoftARQ removed
            fec = self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else ""
            if fec:
                parts.append(f"FEC: {fec}")
            extras = []
            if hasattr(self, "SoftARQ_arq_var") and self.SoftARQ_arq_var.get():
                extras.append("ARQ")
            if hasattr(self, "SoftARQ_ts_var") and self.SoftARQ_ts_var.get():
                extras.append("TS")
            if hasattr(self, "SoftARQ_debug_var") and self.SoftARQ_debug_var.get():
                extras.append("Debug")
            if extras:
                parts.append("Options: " + "/".join(extras))
        else:
            fec = self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else ""
            if fec:
                parts.append(f"FEC: {fec}")

        if hasattr(self, "callsign_var"):
            cs = self.callsign_var.get().strip()
            if cs:
                parts.append(f"Call: {cs}")

        radio_ctrl = self.radio_control_var.get().strip() if hasattr(self, "radio_control_var") else "CAT"
        parts.append(f"Radio: {radio_ctrl}")
        parts.append("TX lock: ON" if getattr(self, "tx_freq_locked", False) else "TX lock: OFF")
        parts.append("Polarity: INV" if self.signal_polarity_inverted else "Polarity: NORM")
        self.mode_summary_var.set(" | ".join(parts))

    def _set_callsign_from_menu(self):
        if not hasattr(self, "callsign_var"):
            return
        current = self.callsign_var.get()
        value = simpledialog.askstring("Callsign", "Set callsign:", parent=self.root, initialvalue=current)
        if value is not None:
            self.callsign_var.set(value.strip())
            self._update_mode_summary()
    
    def show_fec_help(self):
        """Open FEC protocol overview (F1). Short descriptions, full names, pros/cons."""
        win = tk.Toplevel(self.root)
        win.title("FEC protocols - overview")
        win.transient(self.root)
        win.geometry("560x520")
        win.minsize(400, 300)
        fr = ttk.Frame(win, padding="8")
        fr.pack(fill=tk.BOTH, expand=True)
        txt = scrolledtext.ScrolledText(fr, wrap=tk.WORD, font=("Segoe UI", 9), width=70, height=32)
        txt.pack(fill=tk.BOTH, expand=True)
        txt.insert(tk.END, FEC_HELP_TEXT)
        txt.config(state=tk.DISABLED)
        ttk.Button(fr, text="Close", command=win.destroy).pack(pady=(8, 0))

    def show_wintor_help(self):
        """Open WinTOR mode overview: ARQ commands, indicators, tips."""
        win = tk.Toplevel(self.root)
        win.title("WinTOR mode - help")
        win.transient(self.root)
        win.geometry("640x600")
        win.minsize(500, 400)
        fr = ttk.Frame(win, padding="8")
        fr.pack(fill=tk.BOTH, expand=True)
        txt = scrolledtext.ScrolledText(fr, wrap=tk.WORD, font=("Segoe UI", 9), width=80, height=36)
        txt.pack(fill=tk.BOTH, expand=True)
        txt.insert(tk.END, WINTOR_HELP_TEXT)
        txt.config(state=tk.DISABLED)
        ttk.Button(fr, text="Close", command=win.destroy).pack(pady=(8, 0))
    
    def refresh_devices(self):
        """Refresh audio device list"""
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return
        
        devices = sd.query_devices()
        in_devices = []
        out_devices = []
        
        for i, dev in enumerate(devices):
            name = f"[{i}] {dev['name']}"
            if dev['max_input_channels'] > 0:
                in_devices.append((i, name))
            if dev['max_output_channels'] > 0:
                out_devices.append((i, name))
        
        self.in_device_combo['values'] = [name for _, name in in_devices]
        self.out_device_combo['values'] = [name for _, name in out_devices]
        
        # Store device indices
        self.in_device_map = {name: idx for idx, name in in_devices}
        self.out_device_map = {name: idx for idx, name in out_devices}
    
    def refresh_com_ports(self):
        """Update COM port list and enable/disable CAT/PTT based on active tab"""
        ports = []
        
        if serial is None:
            messagebox.showwarning("Warning", "pyserial is not installed. COM port functionality will not work.")
            self.available_com_ports = []
            return
        
        try:
            import serial.tools.list_ports as list_ports
            ports = [port.device for port in list_ports.comports()]
        except Exception:
            # Fallback: try listing COM1-COM20
            for i in range(1, 21):
                ports.append(f"COM{i}")
        
        self.available_com_ports = list(ports)
        # Update port lists, excluding ports already selected in the other combo
        self.update_port_lists(ports)
        
        cat_port = self.cat_port_var.get() if hasattr(self, 'cat_port_var') and self.cat_port_var.get() else None
        ptt_port = self.ptt_port_var.get() if hasattr(self, 'ptt_port_var') and self.ptt_port_var.get() else None
        active_tab = self._active_radio_mode(cat_port, ptt_port)
        
        # Reset and activate the active tab, deactivate the other
        # IMPORTANT: close PTT first if it exists, to release the port
        import time
        if self.ptt:
            try:
                self.ptt.close()
            except Exception:
                pass
            self.ptt = None
            # Wait longer to ensure the port is fully released from PTT
            time.sleep(0.5)

        if active_tab == "CAT":
            # CAT is active, reset CAT
            cat_port = self.cat_port_var.get() if hasattr(self, 'cat_port_var') and self.cat_port_var.get() else None
            if cat_port:
                # Close existing CAT to reset the port
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None

                # Wait briefly to ensure the port is fully released
                time.sleep(0.3)
                
                # Parse CAT settings
                cat_addr_str = self.cat_addr_var.get().strip() if hasattr(self, 'cat_addr_var') else ""
                cat_address = config.DEFAULT_CAT_ADDR_INT
                if cat_addr_str:
                    try:
                        if cat_addr_str.startswith("0x") or cat_addr_str.startswith("0X"):
                            cat_address = int(cat_addr_str, 16)
                        else:
                            try:
                                cat_address = int(cat_addr_str, 16)
                            except ValueError:
                                cat_address = int(cat_addr_str, 10)
                    except ValueError:
                        cat_address = config.DEFAULT_CAT_ADDR_INT
                
                try:
                    cat_baud = int(self.cat_baud_var.get()) if hasattr(self, 'cat_baud_var') else config.DEFAULT_CAT_BAUD
                except (ValueError, AttributeError):
                    cat_baud = config.DEFAULT_CAT_BAUD
                
                # Re-initialize CAT (reset) – always, even if it already exists
                cat_debug = getattr(self, 'cat_ptt_debug_var', None) and self.cat_ptt_debug_var.get()
                try:
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address, debug=cat_debug)
                    # Verify that CAT is actually enabled
                    if self.cat and not getattr(self.cat, 'enabled', False):
                        # If not enabled, try once more with a longer wait
                        time.sleep(0.3)
                        if self.cat:
                            try:
                                self.cat.close()
                            except Exception:
                                pass
                        time.sleep(0.3)
                        self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address, debug=cat_debug)
                except Exception as e:
                    print(f"[CAT Error] Could not initialize CAT: {e}")
                    # Try one final time after a longer wait
                    time.sleep(0.5)
                    try:
                        self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address, debug=cat_debug)
                    except Exception as e2:
                        print(f"[CAT Error] Could not initialize CAT after retry: {e2}")
                        self.cat = None

        elif active_tab == "PTT":
            # PTT is active, reset PTT and deactivate CAT
            # IMPORTANT: close CAT first if it exists, to release the port
            if self.cat:
                try:
                    self.cat.close()
                except Exception:
                    pass
                self.cat = None
                # Wait to ensure the port is fully released from CAT
                time.sleep(0.5)

            ptt_port = self.ptt_port_var.get() if hasattr(self, 'ptt_port_var') and self.ptt_port_var.get() else None
            if ptt_port:
                # Close existing PTT to reset the port
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                    time.sleep(0.3)

                # Parse PTT settings
                try:
                    ptt_baud = int(self.ptt_baud_var.get()) if hasattr(self, 'ptt_baud_var') else config.DEFAULT_PTT_BAUD
                except (ValueError, AttributeError):
                    ptt_baud = config.DEFAULT_PTT_BAUD

                default_ptt_line = config.DEFAULT_PTT_LINE
                ptt_line = self.ptt_line_var.get() if hasattr(self, 'ptt_line_var') and self.ptt_line_var.get() else default_ptt_line
                ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False

                # Re-initialize PTT (reset)
                close_parked_cat()      # v158: CAT may have parked this very port
                self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)

        # If the modem is running, restart it to apply the new CAT/PTT settings
        if self.running:
            # Stop and restart SCAMP
            was_running = True
            self.stop_modem(keep_waterfall=True)
            if was_running:
                self.root.after(200, self.start_modem)
        elif self.SoftARQ_running:
            # Stop and restart SoftARQ
            was_running = True
            self.stop_SoftARQ()
            if was_running:
                self.root.after(200, self.start_SoftARQ)
        elif self.Olivia_running:
            was_running = True
            self.stop_Olivia()
            if was_running:
                self.root.after(200, self.start_Olivia)
        elif self.CSS_running:
            was_running = True
            self.stop_css()
            if was_running:
                self.root.after(200, self.start_css)
        elif self.FHSS_running:
            was_running = True
            self.stop_fhss()
            if was_running:
                self.root.after(200, self.start_fhss)
        elif self.IFKP_running:
            # Stop and restart IFKP
            was_running = True
            self.stop_ifkp()
            if was_running:
                self.root.after(200, self.start_ifkp)
        elif self.BS_running:
            was_running = True
            self.stop_bs()
            if was_running:
                self.root.after(200, self.start_bs)
        elif self.RATTLEGRAM_running:
            was_running = True
            self.stop_rattlegram()
            if was_running:
                self.root.after(200, self.start_rattlegram)
        elif self.RGHF_running:
            was_running = True
            self.stop_rghf()
            if was_running:
                self.root.after(200, self.start_rghf)
        elif self.VGR4FSK_running:
            was_running = True
            self.stop_vgr4fsk()
            if was_running:
                self.root.after(200, self.start_vgr4fsk)
        elif self.RTTY_running:
            was_running = True
            self.stop_rtty()
            if was_running:
                self.root.after(200, self.start_rtty)
        self._update_mode_summary()
    
    def update_port_lists(self, all_ports):
        """Update port lists, excluding ports already selected in the other"""
        cat_selected = self.cat_port_var.get()
        ptt_selected = self.ptt_port_var.get()
        
        # CAT port list: exclude PTT selected port
        cat_ports = [p for p in all_ports if p != ptt_selected]
        if hasattr(self, 'cat_port_combo'):
            self.cat_port_combo['values'] = cat_ports
        # If current CAT selection is invalid (same as PTT), clear it
        if cat_selected == ptt_selected and ptt_selected:
            self.cat_port_var.set("")
        
        # PTT port list: exclude CAT selected port
        ptt_ports = [p for p in all_ports if p != cat_selected]
        if hasattr(self, 'ptt_port_combo'):
            self.ptt_port_combo['values'] = ptt_ports
        # If current PTT selection is invalid (same as CAT), clear it
        if ptt_selected == cat_selected and cat_selected:
            self.ptt_port_var.set("")
    
    def on_cat_port_changed(self):
        """Callback when CAT port changes - update PTT port list"""
        # If PTT has the same port selected, clear it
        cat_selected = self.cat_port_var.get()
        if self.ptt_port_var.get() == cat_selected and cat_selected:
            self.ptt_port_var.set("")
        if hasattr(self, 'ptt_port_combo'):
            try:
                import serial.tools.list_ports as list_ports
                all_ports = [port.device for port in list_ports.comports()]
            except Exception:
                all_ports = [f"COM{i}" for i in range(1, 21)]
            ptt_ports = [p for p in all_ports if p != cat_selected]
            self.ptt_port_combo['values'] = ptt_ports
    
    def on_ptt_port_changed(self):
        """Callback when PTT port changes - update CAT port list"""
        ptt_selected = self.ptt_port_var.get()
        # If CAT has the same port selected, clear it
        if self.cat_port_var.get() == ptt_selected and ptt_selected:
            self.cat_port_var.set("")
        if hasattr(self, 'cat_port_combo'):
            try:
                import serial.tools.list_ports as list_ports
                all_ports = [port.device for port in list_ports.comports()]
            except Exception:
                all_ports = [f"COM{i}" for i in range(1, 21)]
            cat_ports = [p for p in all_ports if p != ptt_selected]
            self.cat_port_combo['values'] = cat_ports
    
    def on_cat_ptt_debug_changed(self):
        """Callback when CAT/PTT debug checkbox changes - update debug flag in CatControl"""
        if self.cat and hasattr(self.cat, 'debug'):
            debug_enabled = self.cat_ptt_debug_var.get() if hasattr(self, 'cat_ptt_debug_var') else False
            self.cat.debug = debug_enabled
    
    def on_radio_tab_changed(self):
        """Callback when radio notebook tab changes - reset CAT/PTT based on active tab"""
        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.IFKP_running and not self.FHSS_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            self.refresh_com_ports()
    
    @staticmethod
    def _strip_device_index(name: str) -> str:
        """Strip the '[N] ' prefix from a device name."""
        import re
        return re.sub(r'^\[\d+\]\s*', '', name).strip()

    def _resolve_device(self, saved_name: str, device_map: dict) -> Optional[int]:
        """Resolve a saved device name to its current device index.

        Handles the case where Windows has renumbered devices between sessions
        (e.g. saved "[5] Speakers ..." but current is "[6] Speakers ...").
        """
        if not saved_name:
            return None
        idx = device_map.get(saved_name)
        if idx is not None:
            return idx
        stripped = self._strip_device_index(saved_name).lower()
        if not stripped:
            return None
        for key, dev_idx in device_map.items():
            key_stripped = self._strip_device_index(key).lower()
            if key_stripped == stripped:
                return dev_idx
        return None

    def _find_current_device_name(self, saved_name: str, device_map: dict) -> Optional[str]:
        """Find the current full device name that matches a saved (possibly renumbered) name."""
        if not saved_name:
            return None
        if saved_name in device_map:
            return saved_name
        stripped = self._strip_device_index(saved_name).lower()
        if not stripped:
            return None
        for key in device_map:
            key_stripped = self._strip_device_index(key).lower()
            if key_stripped == stripped:
                return key
        return None

    def get_selected_in_device(self) -> Optional[int]:
        """Get selected input-device index"""
        name = self.in_device_var.get()
        return self._resolve_device(name, self.in_device_map)

    def get_selected_out_device(self) -> Optional[int]:
        """Get selected output-device index"""
        name = self.out_device_var.get()
        return self._resolve_device(name, self.out_device_map)

    def _css_log(self, message: str) -> None:
        """Append lightweight runtime trace for HFCSS debugging."""
        try:
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
            with open(self.css_log_file, "a", encoding="utf-8") as f:
                f.write(f"{ts} {message}\n")
        except Exception:
            pass

    def _cancel_css_sync_clear_job(self) -> None:
        job = getattr(self, "_css_sync_clear_job", None)
        if job is None:
            return
        try:
            if hasattr(self, "root") and self.root:
                self.root.after_cancel(job)
        except Exception:
            pass
        self._css_sync_clear_job = None

    def _schedule_css_sync_clear(self) -> None:
        hold_s = float(
            getattr(
                config,
                "CSS_RX_SYNC_HOLD_S",
                getattr(config, "OLIVIA_RX_SYNC_HOLD_S", 3.0),
            )
            or 3.0
        )
        hold_ms = max(250, int(hold_s * 1000.0))

        def _arm():
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                cur_text = self.sync_indicator_label.cget("text") if hasattr(self, "sync_indicator_label") else ""
                # "[" = the red CRC-fail notice, "SIGNAL" = the v158 orange
                # activity notice; the generic hold text must not overwrite
                # them before their own hold expires.
                if not cur_text.startswith(("OK SYNC", "[", "SIGNAL")):
                    self.sync_indicator_label.config(
                        text="OK SYNC [CSS]", foreground="green")
            self._cancel_css_sync_clear_job()
            self._css_sync_clear_token += 1
            token = int(self._css_sync_clear_token)
            self._css_sync_clear_job = self.root.after(
                hold_ms, lambda tok=token: self._clear_css_sync_if_stale(tok)
            )

        if hasattr(self, "root") and self.root:
            self.root.after(0, _arm)

    def _clear_css_sync_if_stale(self, token: int) -> None:
        if int(token) != int(getattr(self, "_css_sync_clear_token", 0)):
            return
        self._css_sync_clear_job = None
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "CSS":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def reset_css_sync_manual(self) -> None:
        """Manually reset HFCSS sync/RX state without restarting the whole system."""
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "CSS":
            return
        if not (self.CSS_running and self.CSS_modem is not None):
            self.status_var.set("HFCSS is not running")
            return

        self._cancel_css_sync_clear_job()
        self._css_sync_clear_token += 1
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

        dropped = 0
        if self.CSS_audio_queue is not None:
            while True:
                try:
                    _ = self.CSS_audio_queue.get_nowait()
                    dropped += 1
                except queue.Empty:
                    break
                except Exception:
                    break

        try:
            self.CSS_modem._reset()
        except Exception as e:
            self._css_log(f"manual_sync_reset error={e}")
            self.status_var.set("HFCSS sync reset failed")
            return

        self.CSS_last_rx_text = ""
        self.CSS_last_rx_ts = 0.0
        self._css_log(f"manual_sync_reset ok dropped_blocks={dropped}")
        self.status_var.set("HFCSS sync reset")

    # ── IFKP sync-indicator auto-clear (same pattern as CSS) ──────────

    def _cancel_ifkp_sync_clear_job(self) -> None:
        job = getattr(self, "_ifkp_sync_clear_job", None)
        if job is None:
            return
        try:
            if hasattr(self, "root") and self.root:
                self.root.after_cancel(job)
        except Exception:
            pass
        self._ifkp_sync_clear_job = None

    def _schedule_ifkp_sync_clear(self) -> None:
        hold_s = float(
            getattr(config, "IFKP_RX_SYNC_HOLD_S",
                    getattr(config, "OLIVIA_RX_SYNC_HOLD_S", 4.0))
            or 4.0
        )
        hold_ms = max(250, int(hold_s * 1000.0))

        def _arm():
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                fec_name = str(getattr(config, "IFKP_FEC_NAME", "") or "").strip().upper()
                label = f"IFKP/{fec_name}" if fec_name else "IFKP"
                cur_text = self.sync_indicator_label.cget("text") if hasattr(self, "sync_indicator_label") else ""
                if not cur_text.startswith("OK SYNC"):
                    self.sync_indicator_label.config(
                        text=f"OK SYNC [{label}]", foreground="green")
            self._cancel_ifkp_sync_clear_job()
            self._ifkp_sync_clear_token += 1
            token = int(self._ifkp_sync_clear_token)
            self._ifkp_sync_clear_job = self.root.after(
                hold_ms, lambda tok=token: self._clear_ifkp_sync_if_stale(tok)
            )

        if hasattr(self, "root") and self.root:
            self.root.after(0, _arm)

    def _clear_ifkp_sync_if_stale(self, token: int) -> None:
        if int(token) != int(getattr(self, "_ifkp_sync_clear_token", 0)):
            return
        self._ifkp_sync_clear_job = None
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "IFKP":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    # ── IFKP+ PSK-overlay GUI badge ───────────────────────────────────
    # The badge is shown only when the DBPSK redundancy overlay actually
    # contributed to a decoded frame (MFSK CRC had failed, PSK recovered
    # a CRC-valid reconstruction).  It auto-hides after a hold period
    # so it acts as a visual "PSK saved this" flash without permanently
    # cluttering the header.

    def _cancel_ifkp_psk_badge_job(self) -> None:
        job = getattr(self, "_ifkp_psk_badge_job", None)
        if job is None:
            return
        try:
            if hasattr(self, "root") and self.root:
                self.root.after_cancel(job)
        except Exception:
            pass
        self._ifkp_psk_badge_job = None

    def _show_ifkp_psk_badge(self, count: int) -> None:
        if not hasattr(self, "ifkp_psk_badge_label"):
            return
        try:
            self.ifkp_psk_badge_label.config(text=f"PSK OK: {int(count)}")
            self.ifkp_psk_badge_label.pack(side=tk.LEFT, padx=(4, 0))
        except Exception:
            return
        hold_s = float(getattr(config, "IFKP_PSK_BADGE_HOLD_S", 10.0) or 10.0)
        hold_ms = max(500, int(hold_s * 1000.0))
        self._cancel_ifkp_psk_badge_job()
        self._ifkp_psk_badge_token = int(getattr(self, "_ifkp_psk_badge_token", 0)) + 1
        token = int(self._ifkp_psk_badge_token)
        self._ifkp_psk_badge_job = self.root.after(
            hold_ms, lambda tok=token: self._hide_ifkp_psk_badge_if_stale(tok)
        )

    def _hide_ifkp_psk_badge_if_stale(self, token: int) -> None:
        if int(token) != int(getattr(self, "_ifkp_psk_badge_token", 0)):
            return
        self._ifkp_psk_badge_job = None
        self._hide_ifkp_psk_badge()

    def _hide_ifkp_psk_badge(self) -> None:
        self._cancel_ifkp_psk_badge_job()
        if not hasattr(self, "ifkp_psk_badge_label"):
            return
        try:
            self.ifkp_psk_badge_label.pack_forget()
            self.ifkp_psk_badge_label.config(text="")
        except Exception:
            pass

    # ── IFKP+ MFSK-relaxed (printable-extraction) GUI badge ───────────
    # Shown when the last frame was decoded via the relaxed extraction
    # path — text appeared on screen but is NOT CRC-validated and may
    # contain undetected errors.  Auto-hides after a hold period.

    def _cancel_ifkp_relaxed_badge_job(self) -> None:
        job = getattr(self, "_ifkp_relaxed_badge_job", None)
        if job is None:
            return
        try:
            if hasattr(self, "root") and self.root:
                self.root.after_cancel(job)
        except Exception:
            pass
        self._ifkp_relaxed_badge_job = None

    def _show_ifkp_relaxed_badge(self) -> None:
        if not hasattr(self, "ifkp_relaxed_badge_label"):
            return
        try:
            self.ifkp_relaxed_badge_label.config(text="MFSK? (unvalidated)")
            self.ifkp_relaxed_badge_label.pack(side=tk.LEFT, padx=(4, 0))
        except Exception:
            return
        hold_s = float(getattr(config, "IFKP_RELAXED_BADGE_HOLD_S", 10.0) or 10.0)
        hold_ms = max(500, int(hold_s * 1000.0))
        self._cancel_ifkp_relaxed_badge_job()
        self._ifkp_relaxed_badge_token = int(getattr(self, "_ifkp_relaxed_badge_token", 0)) + 1
        token = int(self._ifkp_relaxed_badge_token)
        self._ifkp_relaxed_badge_job = self.root.after(
            hold_ms, lambda tok=token: self._hide_ifkp_relaxed_badge_if_stale(tok)
        )

    def _hide_ifkp_relaxed_badge_if_stale(self, token: int) -> None:
        if int(token) != int(getattr(self, "_ifkp_relaxed_badge_token", 0)):
            return
        self._ifkp_relaxed_badge_job = None
        self._hide_ifkp_relaxed_badge()

    def _hide_ifkp_relaxed_badge(self) -> None:
        self._cancel_ifkp_relaxed_badge_job()
        if not hasattr(self, "ifkp_relaxed_badge_label"):
            return
        try:
            self.ifkp_relaxed_badge_label.pack_forget()
            self.ifkp_relaxed_badge_label.config(text="")
        except Exception:
            pass

    # ── WinTOR CRC-OK GUI badge ───────────────────────────────────────
    # Flashes "[CRC OK]" next to "Received Text" after every successfully
    # decoded WinTOR frame so the RX text area stays clean (no inline
    # markers between frames). Auto-hides after a short hold.

    def _cancel_wintor_crc_badge_job(self) -> None:
        job = getattr(self, "_wintor_crc_badge_job", None)
        if job is None:
            return
        try:
            if hasattr(self, "root") and self.root:
                self.root.after_cancel(job)
        except Exception:
            pass
        self._wintor_crc_badge_job = None

    def _show_wintor_crc_badge(self) -> None:
        if not hasattr(self, "wintor_crc_badge_label"):
            return
        try:
            self.wintor_crc_badge_label.config(text="[CRC OK]")
            self.wintor_crc_badge_label.pack(side=tk.LEFT, padx=(4, 0))
        except Exception:
            return
        hold_s = float(getattr(config, "WINTOR_CRC_BADGE_HOLD_S", 3.0) or 3.0)
        hold_ms = max(500, int(hold_s * 1000.0))
        self._cancel_wintor_crc_badge_job()
        self._wintor_crc_badge_token = int(getattr(self, "_wintor_crc_badge_token", 0)) + 1
        token = int(self._wintor_crc_badge_token)
        self._wintor_crc_badge_job = self.root.after(
            hold_ms, lambda tok=token: self._hide_wintor_crc_badge_if_stale(tok)
        )

    def _hide_wintor_crc_badge_if_stale(self, token: int) -> None:
        if int(token) != int(getattr(self, "_wintor_crc_badge_token", 0)):
            return
        self._wintor_crc_badge_job = None
        self._hide_wintor_crc_badge()

    def _hide_wintor_crc_badge(self) -> None:
        self._cancel_wintor_crc_badge_job()
        if not hasattr(self, "wintor_crc_badge_label"):
            return
        try:
            self.wintor_crc_badge_label.pack_forget()
            self.wintor_crc_badge_label.config(text="")
        except Exception:
            pass

    def toggle_scamp(self):
        """Toggle SCAMP modem (Start/Stop)"""
        if self.running:
            self.stop_modem()
        else:
            self.start_modem()
    
    def toggle_system(self):
        """Toggle modem (Start/Stop) - routes to SCAMP or SoftARQ based on system selection"""
        # Get system selection (formerly sync)
        if not hasattr(self, "system_var"):
            sync_name = "OLIVIA"
        else:
            sync_name = self.system_var.get()
            if not sync_name or sync_name.strip() == "":
                sync_name = "OLIVIA"
        sync_name = sync_name.upper().strip()
        
        # Debug: Print selected system for troubleshooting (always print to help diagnose)
        raw_value = self.system_var.get() if hasattr(self, "system_var") else "N/A"
        print(f"[DEBUG] toggle_system: Raw value = '{raw_value}', Processed sync_name = '{sync_name}'")
        
        if sync_name == "SCAMP":
            # Route to SCAMP toggle
            if self.running:
                self.stop_modem()
            else:
                self.start_modem()
        elif sync_name == "CSS":
            if self.CSS_running:
                self.stop_css()
            else:
                self.start_css()
        elif sync_name in ("FHSS", "FHSS8"):
            if self.FHSS_running:
                self.stop_fhss()
            else:
                self.start_fhss()
        elif sync_name == "IFKP":
            if self.IFKP_running:
                self.stop_ifkp()
            else:
                self.start_ifkp()
        elif sync_name == "BITSCHREIBER":
            if self.BS_running:
                self.stop_bs()
            else:
                self.start_bs()
        elif sync_name == "RATTLEGRAM":
            if self.RATTLEGRAM_running:
                self.stop_rattlegram()
            else:
                self.start_rattlegram()
        elif sync_name == "RGHF":
            if self.RGHF_running:
                self.stop_rghf()
            else:
                self.start_rghf()
        elif sync_name == "VGR4FSK":
            if self.VGR4FSK_running:
                self.stop_vgr4fsk()
            else:
                self.start_vgr4fsk()
        elif sync_name == "RTTY":
            if self.RTTY_running:
                self.stop_rtty()
            else:
                self.start_rtty()
        elif sync_name == "LIGHTFHSS":
            if self.LIGHTFHSS_running:
                self.stop_lightfhss()
            else:
                self.start_lightfhss()
        elif _is_arq_mode(sync_name):
            if self.WINTOR_running:
                self.stop_wintor()
            else:
                self.start_wintor()
        elif sync_name == "OLIVIA":
            # Route to Olivia toggle
            if self.Olivia_running:
                self.stop_Olivia()
            else:
                self.start_Olivia()
        else:
            # Route to SoftARQ toggle
            if self.SoftARQ_running:
                self.stop_SoftARQ()
            else:
                self.start_SoftARQ()

    def start_Olivia(self):
        """Start Olivia (fldigi-compatible) modem standalone.

        Restored as a regression fix. Previously this method
        delegated to ``start_SoftARQ()`` which is now a no-op stub since
        SoftARQ was removed - the consequence was that selecting
        Olivia after another mode (e.g. WinTOR) printed the SoftARQ
        removal stub and crashed shortly after because no OliviaModem
        instance was ever created.
        """
        if self.Olivia_running:
            return
        if hasattr(self, "system_var"):
            current = (self.system_var.get() or "").upper().strip()
            if current != "OLIVIA":
                self.system_var.set("Olivia")

        if not OLIVIA_FLDIGI_AVAILABLE:
            messagebox.showerror("Error", "Olivia (fldigi-compatible) modules are not available")
            return

        # Make sure other modes are torn down first - _restart_system_on_change
        # usually does this, but defensive shutdowns are safe (no-op when not
        # running).
        for stopper in ("stop_modem", "stop_css", "stop_fhss", "stop_ifkp",
                        "stop_bs", "stop_rattlegram", "stop_rghf", "stop_vgr4fsk",
                        "stop_rtty", "stop_lightfhss", "stop_wintor"):
            try:
                fn = getattr(self, stopper, None)
                if callable(fn):
                    fn()
            except Exception:
                pass

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            debug_mode = bool(getattr(config, "OLIVIA_DEBUG", False))

            self._apply_olivia_speed_mode()
            self._apply_olivia_fec_config()

            # Create OliviaModem; if the configured FEC fails, fall back
            # to WALSH (known-stable profile).
            try:
                self.Olivia_modem = OliviaModem(config_obj=config, debug=debug_mode)
            except Exception:
                config.OLIVIA_FEC_NAME = "WALSH"
                config.OLIVIA_FEC_MODULE = "fec_walsh"
                config.OLIVIA_FEC_CLASS = "WalshFecHandler"
                config.OLIVIA_FEC_KWARGS = {}
                try:
                    self.shared_fec_var.set("WALSH")
                except Exception:
                    pass
                self.Olivia_modem = OliviaModem(config_obj=config, debug=debug_mode)

            self.Olivia_protocol = (
                self.Olivia_modem.get_protocol()
                if hasattr(self.Olivia_modem, "get_protocol") else None
            )

            fec_handler_name = type(self.Olivia_modem.proto.fec_handler).__name__
            fec_cfg_name = getattr(config, "OLIVIA_FEC_NAME", "?")
            self.status_var.set(f"Olivia started - FEC: {fec_cfg_name} ({fec_handler_name})")

            if hasattr(self, "sync_indicator_frame"):
                self._hide_sync_indicator()

            def on_sync_status(synced, score, protocol="", freq_hz=None):
                def update_gui():
                    if synced and hasattr(self, "sync_indicator_frame"):
                        self.sync_indicator_frame.pack(side=tk.LEFT)
                        parts = [f"OK SYNC: {score:.2f}"]
                        if protocol:
                            parts.append(f"[{protocol}]")
                        if freq_hz is not None:
                            parts.append(f"@{freq_hz:.1f}Hz")
                        self.sync_indicator_label.config(
                            text=" ".join(parts), foreground="green",
                        )
                    elif hasattr(self, "sync_indicator_frame"):
                        self._hide_sync_indicator()
                self.root.after(0, update_gui)

            self.Olivia_modem.set_sync_callback(on_sync_status)

            # Pick up the persisted waterfall frequency.
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, "r") as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                            if self.tx_freq_locked:
                                self.Olivia_modem.set_center_freq(1500.0)
                            else:
                                self.Olivia_modem.set_center_freq(initial_freq)
                except (ValueError, IOError):
                    pass
            elif self.tx_freq_locked:
                self.Olivia_modem.set_center_freq(1500.0)

            self.Olivia_modem.set_rx_lock(None)
            self.Olivia_arq = None
            # Step 6: the v164 counted queue (config.OLIVIA_AUDIO_QUEUE_MAX_BLOCKS).
            # Keep the next line on ONE line: tests/_test_olivia_turbo16_realtime.py reads it.
            self._olivia_dropped_blocks = 0
            self.Olivia_audio_queue = queue.Queue(maxsize=int(getattr(config, "OLIVIA_AUDIO_QUEUE_MAX_BLOCKS", 600)))
            self.Olivia_transmitting = False
            self.Olivia_rx_mute_until = 0.0

            # CAT/PTT setup follows the same pattern as other modes.
            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    if cat_addr_str.lower().startswith("0x"):
                        cat_address = int(cat_addr_str, 16)
                    else:
                        try:
                            cat_address = int(cat_addr_str, 16)
                        except ValueError:
                            cat_address = int(cat_addr_str, 10)
                except ValueError:
                    cat_address = config.DEFAULT_CAT_ADDR_INT
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD

            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, "ptt_invert_var") else False

            active_tab = self._active_radio_mode(cat_port, ptt_port)
            if active_tab == "PTT" and ptt_port:
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
            elif active_tab == "CAT" and cat_port:
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                    time.sleep(0.3)
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                    time.sleep(0.3)
                self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            else:
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None

            olivia_block_size = int(
                config.OLIVIA_SAMPLE_RATE / config.OLIVIA_BAUD_RATE
                * config.AUDIO_BLOCK_SYMBOLS
            )
            # v139: through the shared opener (rt_capture's process when
            # OLIVIA is named in config.AUDIO_CAPTURE_PROCESS_MODES, else the
            # in-process stream as before).
            self.Olivia_audio_stream = self._open_input(
                "OLIVIA", self.Olivia_audio_callback, in_dev,
                config.OLIVIA_SAMPLE_RATE, olivia_block_size,
                config.AUDIO_INPUT_LATENCY)

            self.Olivia_running = True
            # Step 8 (F1): each receive thread gets its own stop signal.  The
            # shared Olivia_running flag is True again after a quick restart,
            # so an old thread still inside a slow block (longer than
            # rx_join_timeout) would go on decoding the NEW queue and modem.
            # The event rides on the thread object, so the worker keeps its
            # plain (self) signature (tests/_test_rsid_worker_wait.py).
            self._olivia_rx_stop = threading.Event()
            self.Olivia_rx_thread = threading.Thread(
                target=self.Olivia_rx_worker, daemon=True,
            )
            self.Olivia_rx_thread.olivia_stop_ev = self._olivia_rx_stop
            self.Olivia_rx_thread.start()

            self._dbg(
                f"Olivia start: in_dev={in_dev} sr={config.OLIVIA_SAMPLE_RATE} "
                f"speed={getattr(config, 'OLIVIA_SPEED_MODE', '?')}"
            )
            self.start_stop_button.config(text="Stop", state=tk.NORMAL)
            self.send_button.config(state=tk.NORMAL)
            # A speed without settings left a note (_apply_olivia_speed_mode, RSID).
            self.status_var.set(getattr(self, "_olivia_speed_note", "") or "Olivia running")
            self._olivia_speed_note = ""

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            error_msg = f"Could not start Olivia: {e}\n\n{traceback.format_exc()}"
            messagebox.showerror("Error", error_msg)
            self.stop_Olivia()
    
    def on_scamp_fec_changed(self):
        """Callback when SCAMP FEC changes - restart modem if running"""
        if self.loading_settings or self._sync_ui_update_in_progress or self._rsid_fec_update:
            return
        if self.running:
            self._cancel_pending_system_start()
            self.stop_modem(keep_waterfall=True)
            self._schedule_start_system("SCAMP", delay_ms=220)
        self._update_mode_summary()
    
    def on_softarq_fec_changed(self):
        """Callback when SoftARQ FEC changes - restart modem if running"""
        if self.loading_settings or self._sync_ui_update_in_progress or self._rsid_fec_update:
            return
        self._update_arq_state_for_selected_system_fec()
        if self.SoftARQ_running:
            self._cancel_pending_system_start()
            self.stop_SoftARQ()
            self._schedule_start_system("SOFTARQ", delay_ms=220)
        self._update_mode_summary()

    def on_css_fec_changed(self):
        """Callback when CSS FEC changes - restart CSS if running."""
        if self.loading_settings or self._sync_ui_update_in_progress or self._rsid_fec_update:
            return
        if self.CSS_running:
            self._cancel_pending_system_start()
            self.stop_css()
            self._schedule_start_system("CSS", delay_ms=220)
        self._update_mode_summary()

    # --- VGR4FSK FEC/interleave variant (v123) -------------------------------
    # The registry card's fec_menu_values are the two combo labels; label ->
    # variant is "DEEP" in the text, variant -> label is the reverse lookup.
    def _vgr4fsk_fec_labels(self) -> list:
        card = (getattr(config, "RSID_MODE_REGISTRY", {}) or {}).get("VGR4FSK", {}) or {}
        return list(card.get("fec_menu_values", ["Viterbi+Golay+RS"]))

    @staticmethod
    def _vgr4fsk_variant_from_label(label) -> str:
        return "DI" if "DEEP" in str(label or "").upper() else "VGR"

    def _vgr4fsk_label_for_variant(self, variant) -> str:
        want = str(variant or "VGR").upper().strip()
        labels = self._vgr4fsk_fec_labels()
        for lbl in labels:
            if self._vgr4fsk_variant_from_label(lbl) == want:
                return lbl
        return labels[0]

    def on_vgr4fsk_fec_changed(self):
        """Callback when the VGR4FSK FEC/interleave variant changes - restart if running."""
        if self.loading_settings or self._sync_ui_update_in_progress or self._rsid_fec_update:
            return
        config.VGR4FSK_FEC_VARIANT = self._vgr4fsk_variant_from_label(self.shared_fec_var.get())
        if self.VGR4FSK_running:
            self._cancel_pending_system_start()
            self.stop_vgr4fsk()
            self._schedule_start_system("VGR4FSK", delay_ms=220)
        self._update_mode_summary()

    def on_css_sf_changed(self, *_args):
        """Callback when HFCSS spreading factor changes - update config and restart."""
        if self.loading_settings or self._sync_ui_update_in_progress:
            return
        choice = (self.css_sf_var.get() or "").strip().upper()
        if choice == "7V":
            sf = 7
            variant = "VITERBI"
        else:
            try:
                sf = int(choice)
            except (ValueError, TypeError):
                return
            variant = "RS"
        if sf not in (6, 7):
            return
        config.CSS_SPREADING_FACTOR = sf
        config.CSS_FEC_VARIANT = variant
        if self.CSS_running:
            self._cancel_pending_system_start()
            self.stop_css()
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side="left")
                self.sync_indicator_label.config(
                    text=f"Switching to SF={'7v' if variant == 'VITERBI' else sf}...",
                    foreground="#D08000",
                )
            self._schedule_start_system("CSS", delay_ms=120)
        self._update_mode_summary()
        self._schedule_menubar_rebuild()

    

    def _get_olivia_fec_presets(self):
        """Return the mapping for Olivia FEC (name -> (module, class, kwargs))."""
        presets = config.OLIVIA_FEC_PRESETS
        if isinstance(presets, dict) and presets:
            normalized = dict(presets)
            walsh_cfg = normalized.get("WALSH")
            if isinstance(walsh_cfg, tuple) and len(walsh_cfg) >= 3:
                _, walsh_class, walsh_kwargs = walsh_cfg[0], walsh_cfg[1], walsh_cfg[2]
                normalized["WALSH"] = ("fec_walsh", walsh_class, walsh_kwargs)
            else:
                normalized["WALSH"] = ("fec_walsh", "WalshFecHandler", {})
            if "DEEP_FAST" not in normalized:
                normalized["DEEP_FAST"] = ("fec_deep", "DeepSpaceFastFecHandler", {"interleave_depth": 4})
            return normalized
    
        # Fallback if config has no presets (or running against an older config.py)
        return {
            "WALSH": ("fec_walsh", "WalshFecHandler", {}),
            "RS": ("fec_rs", "RSFecHandlerEnhanced", {"interleave_depth": 8}),
            "GOLAY": ("fec_golay", "GolayFecHandler", {}),
            "VITERBI": ("fec_viterbi", "ViterbiFecHandler", {}),
            "TURBO": ("fec_turbo", "TurboFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}),
            "LDPC": ("fec_ldpc", "LdpcFecHandler", {}),
            "POLAR": ("fec_polar", "PolarFecHandler", {}),
            "BCH": ("fec_bch", "BCHFecHandler", {}),
            "DEEP_FAST": ("fec_deep", "DeepSpaceFastFecHandler", {"interleave_depth": 4}),
        }
    
    def _get_olivia_fec_values(self):
        presets = self._get_olivia_fec_presets()
        # Olivia (fldigi-compatible): keep WALSH as the safe default.
        # Other FEC variants in this RX chain are currently experimental.
        if not bool(config.OLIVIA_EXPERIMENTAL_FEC):
            if "WALSH" in presets:
                return ["WALSH"]
            # Fallback if presets were overridden without WALSH
            return [next(iter(presets.keys()))] if presets else []

        # Order follows the shared config.FEC_DESCRIPTORS table (identical to the old
        # hard-coded list today); a new FEC added to the descriptor auto-joins Olivia's
        # menu in place. Fallback keeps the original order if the table is unavailable.
        preferred = list(getattr(config, "FEC_DESCRIPTORS", {}).keys()) or [
            "WALSH", "RS", "GOLAY", "VITERBI", "TURBO", "LDPC", "POLAR", "BCH", "DEEP_FAST"]
        out = [k for k in preferred if k in presets]
        for k in presets.keys():
            if k not in out:
                out.append(k)
        return out
    
    def _apply_olivia_fec_config(self):
        """Update config.* so OliviaModem/OliviaProtocol uses selected FEC."""
        if not hasattr(self, "shared_fec_var"):
            return
        presets = self._get_olivia_fec_presets()
        name = (self.shared_fec_var.get() or "").upper().strip()
        if name not in presets:
            name = "WALSH" if "WALSH" in presets else next(iter(presets.keys()))
        module_name, class_name, kwargs = presets.get(name, ("fec_walsh", "WalshFecHandler", {}))
        try:
            config.OLIVIA_FEC_NAME = name
            config.OLIVIA_FEC_MODULE = str(module_name)
            config.OLIVIA_FEC_CLASS = str(class_name)
            config.OLIVIA_FEC_KWARGS = dict(kwargs) if isinstance(kwargs, dict) else {}
            # Keep non-Walsh frame wrapper disabled by default in GUI mode.
            # This avoids "sync but no visible text" on some non-Walsh FEC paths.
            config.OLIVIA_NON_WALSH_FRAME_ENABLE = False
        except Exception:
            # config may be "frozen" or non-modifiable in some environments
            pass
    
    def on_olivia_fec_changed(self):
        """Callback when FEC changes while sync system is OLIVIA."""
        if getattr(self, "loading_settings", False) or self._sync_ui_update_in_progress or self._rsid_fec_update:
            return
    
        self._apply_olivia_fec_config()
    
        # Restart Olivia if it is running, so the new FEC takes effect
        if getattr(self, "Olivia_running", False):
            try:
                self._cancel_pending_system_start()
                self.stop_Olivia()
            except Exception:
                pass
            self._schedule_start_system("OLIVIA", delay_ms=220)
    
        self._schedule_menubar_rebuild()
        self._update_mode_summary()

    def _select_olivia_speed_from_menu(self, speed_key: str):
        """Select Olivia system + set speed mode from System submenu."""
        self.olivia_speed_var.set(speed_key)
        if (self.system_var.get() or "").upper().strip() != "OLIVIA":
            self._select_system_from_menu("Olivia")
        else:
            self.on_olivia_speed_changed()

    def _apply_olivia_speed_mode(self):
        """Update config.OLIVIA_* params to match selected speed mode."""
        mode = (self.olivia_speed_var.get() if hasattr(self, "olivia_speed_var") else "8/250") or "8/250"
        presets = getattr(config, "OLIVIA_SPEED_PRESETS", {})
        if mode not in presets:
            # A speed without settings (config.OLIVIA_SPEED_MODE, a test tool) runs
            # 8/250 and is called 8/250 everywhere - status bar, mode summary, log and
            # the RSID announced on TX - instead of keeping the unsupported label.
            msg = f"Olivia {mode} is not supported. Running 8/250."
            print(f"[OLIVIA] {msg}")
            self._dbg(msg)
            if hasattr(self, "status_var"):
                self.status_var.set(msg)
            # start_olivia overwrites the status bar; it shows this note instead.
            self._olivia_speed_note = msg
            mode = "8/250"
            if hasattr(self, "olivia_speed_var"):
                self.olivia_speed_var.set(mode)
        p = presets.get(mode, {})
        if not p:
            return
        config.OLIVIA_SPEED_MODE = mode
        config.OLIVIA_NUM_TONES = int(p["tones"])
        config.OLIVIA_BANDWIDTH_HZ = float(p["bandwidth_hz"])
        config.OLIVIA_TONE_SPACING = float(p["tone_spacing"])
        config.OLIVIA_BAUD_RATE = float(p["baud_rate"])

    def on_olivia_speed_changed(self):
        """Callback when Olivia speed mode changes."""
        if getattr(self, "loading_settings", False) or self._sync_ui_update_in_progress:
            return
        self._apply_olivia_speed_mode()
        self._write_waterfall_offset()
        if getattr(self, "Olivia_running", False):
            try:
                self._cancel_pending_system_start()
                self.stop_Olivia()
            except Exception:
                pass
            self._schedule_start_system("OLIVIA", delay_ms=220)
        self._schedule_menubar_rebuild()
        self._update_mode_summary()

    def _get_ifkp_fec_presets(self):
        presets = getattr(config, "IFKP_FEC_PRESETS", None)
        if isinstance(presets, dict) and presets:
            return dict(presets)
        return {
            "VITERBI": ("fec_viterbi", "ViterbiFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}),
        }

    def _get_ifkp_fec_values(self):
        presets = self._get_ifkp_fec_presets()
        preferred = ["VITERBI"]
        out = [k for k in preferred if k in presets]
        for k in presets.keys():
            if k not in out:
                out.append(k)
        return out

    def _apply_ifkp_fec_config(self):
        if not hasattr(self, "ifkp_fec_var"):
            return
        presets = self._get_ifkp_fec_presets()
        name = (self.ifkp_fec_var.get() or "").upper().strip()
        if name not in presets:
            name = "VITERBI" if "VITERBI" in presets else next(iter(presets.keys()))
        module_name, class_name, kwargs = presets.get(name, ("fec_viterbi", "ViterbiFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}))
        try:
            config.IFKP_FEC_NAME = name
            config.IFKP_FEC_MODULE = str(module_name)
            config.IFKP_FEC_CLASS = str(class_name)
            config.IFKP_FEC_KWARGS = dict(kwargs) if isinstance(kwargs, dict) else {}
        except Exception:
            pass

    def on_ifkp_fec_changed(self):
        if getattr(self, "loading_settings", False) or self._sync_ui_update_in_progress or self._rsid_fec_update:
            return
        self._apply_ifkp_fec_config()
        if getattr(self, "IFKP_running", False):
            self._cancel_pending_system_start()
            self.stop_ifkp()
            self._schedule_start_system("IFKP", delay_ms=220)
        self._schedule_menubar_rebuild()
        self._update_mode_summary()

    def _find_fec_combo(self, widget):
        """Helper to find FEC combobox widget"""
        if isinstance(widget, ttk.Combobox) and widget.cget('textvariable') in (
            str(getattr(self, "shared_fec_var", "")),
            str(getattr(self, "ifkp_fec_var", "")),
        ):
            return widget
        for child in widget.winfo_children():
            result = self._find_fec_combo(child)
            if result:
                return result
        return None
    
    def _apply_arq_exclusion_rules(self):
        """ARQ can now be used together with SoftARQ - exclusivity removed."""
        # ARQ and SoftARQ can be used together; this function makes no changes.
        pass
    
    def _update_arq_state_for_selected_system_fec(self):
        """SoftARQ rule: only RS is allowed and ARQ is mandatory."""
        if not hasattr(self, "SoftARQ_arq_check"):
            return
    
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA") or "OLIVIA"
        sync_up = sync_name.upper().strip()
        fec_name = (self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else "RS") or "RS"
        fec_up = fec_name.upper().strip()

        # SoftARQ-specific ARQ checkbox handling removed along with the mode.
        # (SoftARQ_arq_check no longer exists; no state change needed.)
        if sync_up == "SOFTARQ" and fec_up != "RS":
            prev_loading = self.loading_settings
            self.loading_settings = True
            try:
                self.shared_fec_var.set("RS")
            finally:
                self.loading_settings = prev_loading
    
    def _update_ui_for_sync(self):
        """Update UI elements based on selected sync system"""
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA") or "OLIVIA"
        sync_name = sync_name.upper().strip()

        # WinTOR control bar starts hidden; the WINTOR branch re-shows it.
        # Doing this once at the top avoids replicating pack_forget() in
        # every other elif arm.
        if hasattr(self, 'wintor_ctrl_frame'):
            try:
                self.wintor_ctrl_frame.pack_forget()
            except Exception:
                pass

        self.shared_fec_var.get() if hasattr(self, 'shared_fec_var') else None
        self._sync_ui_update_in_progress = True
        try:
    
            # Remove existing FEC traces so we can bind the correct callback per system.
            if hasattr(self, 'shared_fec_var'):
                trace_info = self.shared_fec_var.trace_info()
                if trace_info:
                    for trace_id in trace_info:
                        try:
                            self.shared_fec_var.trace_remove(trace_id[0], trace_id[1])
                        except Exception:
                            pass
            if hasattr(self, 'ifkp_fec_var'):
                trace_info = self.ifkp_fec_var.trace_info()
                if trace_info:
                    for trace_id in trace_info:
                        try:
                            self.ifkp_fec_var.trace_remove(trace_id[0], trace_id[1])
                        except Exception:
                            pass
    
            if sync_name == "SCAMP":
                # Show SCAMP mode dropdown, hide Callsign
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
    
                # Show FEC dropdown (golay only)
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
                    self.shared_fec_combo['values'] = ["golay"]
    
                if hasattr(self, 'shared_fec_var'):
                    if self.shared_fec_var.get() != "golay":
                        self.shared_fec_var.set("golay")
                    self.shared_fec_var.trace_add('write', lambda *args: self.on_scamp_fec_changed())
    
                # Hide ARQ, TS, Debug checkboxes for SCAMP
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()
    
            elif sync_name == "CSS":
                # CSS/HFCSS: show FEC label, hide SCAMP mode and ARQ-specific options.
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()

                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
                    self.shared_fec_combo['values'] = list(
                        (card_for(getattr(config, "RSID_MODE_REGISTRY", {}), sync_name) or {})
                        .get("fec_menu_values", ["Viterbi/Hamming"]))

                if hasattr(self, 'shared_fec_var'):
                    _css_fec0 = (card_for(getattr(config, "RSID_MODE_REGISTRY", {}), sync_name) or {}).get("fec_menu_values", ["Viterbi/Hamming"])[0]
                    if (self.shared_fec_var.get() or "").upper().strip() != _css_fec0:
                        self.shared_fec_var.set(_css_fec0)
                    self.shared_fec_var.trace_add('write', lambda *args: self.on_css_fec_changed())

                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name in ("FHSS", "FHSS8"):
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid_remove()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.grid_remove()
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name == "IFKP":
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()

                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.ifkp_fec_var)
                    self.shared_fec_combo.grid()

                if hasattr(self, 'shared_fec_combo') and hasattr(self, 'ifkp_fec_var'):
                    ifkp_fec_values = self._get_ifkp_fec_values()
                    self.shared_fec_combo['values'] = ifkp_fec_values
                    raw_val = (self.ifkp_fec_var.get() or '').strip()
                    if raw_val in ifkp_fec_values:
                        pass
                    elif raw_val.upper() in ifkp_fec_values:
                        self.ifkp_fec_var.set(raw_val.upper())
                    else:
                        default_val = 'VITERBI' if 'VITERBI' in ifkp_fec_values else (ifkp_fec_values[0] if ifkp_fec_values else 'VITERBI')
                        self.ifkp_fec_var.set(default_val)
                    self.ifkp_fec_var.trace_add('write', lambda *args: self.on_ifkp_fec_changed())
                    self._apply_ifkp_fec_config()

                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name == "BITSCHREIBER":
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid_remove()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.grid_remove()
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name in ("RATTLEGRAM", "RGHF"):
                # RGHF shares Rattlegram's control layout: call sign in use,
                # one fixed FEC entry, no speed selector.
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid()

                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
                    self.shared_fec_combo['values'] = ["COFDM (BCH+Polar)"]
                if hasattr(self, 'shared_fec_var'):
                    self.shared_fec_var.set("COFDM (BCH+Polar)")

                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name == "VGR4FSK":
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
                    self.shared_fec_combo['values'] = self._vgr4fsk_fec_labels()
                if hasattr(self, 'shared_fec_var'):
                    # v123: config.VGR4FSK_FEC_VARIANT is the truth (settings key
                    # 'vgr4fsk_fec_variant', RSID, or the combo's own trace); the
                    # shared combo only mirrors it here.  Measured: another
                    # mode's UI setup overwrote the shared label before the switch
                    # to VGR4FSK, and B came up plain while A sent deep-interleave.
                    self.shared_fec_var.set(self._vgr4fsk_label_for_variant(
                        getattr(config, "VGR4FSK_FEC_VARIANT", "VGR")))
                    self.shared_fec_var.trace_add(
                        'write', lambda *args: self.on_vgr4fsk_fec_changed())
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name == "RTTY":
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
                    _rtty_fec = str(getattr(config, "RTTY_FEC_MODE", "DUAL")).upper()
                    self.shared_fec_combo['values'] = [_rtty_fec]
                if hasattr(self, 'shared_fec_var'):
                    _rtty_fec = str(getattr(config, "RTTY_FEC_MODE", "DUAL")).upper()
                    self.shared_fec_var.set(_rtty_fec)
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif sync_name == "LIGHTFHSS":
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid_remove()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.grid_remove()
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()

            elif _is_arq_mode(sync_name):
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid_remove()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.grid_remove()
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()
                # Show the WinTOR control bar (Peer/Connect/Disconnect/Cancel)
                # in the Send-button row.
                if hasattr(self, 'wintor_ctrl_frame'):
                    try:
                        self.wintor_ctrl_frame.pack(side=tk.RIGHT, padx=4)
                    except Exception:
                        pass

            elif sync_name == "OLIVIA":
                # Olivia (fldigi-compatible): show FEC, hide ARQ/TS/Debug/Callsign
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid_remove()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid_remove()
    
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
    
                if hasattr(self, 'shared_fec_combo') and hasattr(self, 'shared_fec_var'):
                    olivia_fec_values = self._get_olivia_fec_values()
                    self.shared_fec_combo['values'] = olivia_fec_values
    
                    raw_val = (self.shared_fec_var.get() or '').strip()
                    if raw_val in olivia_fec_values:
                        pass
                    elif raw_val.upper() in olivia_fec_values:
                        self.shared_fec_var.set(raw_val.upper())
                    else:
                        default_val = 'WALSH' if 'WALSH' in olivia_fec_values else (olivia_fec_values[0] if olivia_fec_values else 'WALSH')
                        self.shared_fec_var.set(default_val)
    
                    self.shared_fec_var.trace_add('write', lambda *args: self.on_olivia_fec_changed())
    
                    # Ensure config points to the selected speed mode + FEC (used at startup)
                    self._apply_olivia_speed_mode()
                    self._apply_olivia_fec_config()
    
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid_remove()
    
            else:
                # SoftARQ: Show Callsign, hide SCAMP mode dropdown
                if hasattr(self, 'scamp_mode_label'):
                    self.scamp_mode_label.grid_remove()
                if hasattr(self, 'scamp_mode_combo'):
                    self.scamp_mode_combo.grid_remove()
                if hasattr(self, 'callsign_label'):
                    self.callsign_label.grid()
                if hasattr(self, 'callsign_entry'):
                    self.callsign_entry.grid()
    
                if hasattr(self, 'shared_fec_label'):
                    self.shared_fec_label.grid()
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo.configure(textvariable=self.shared_fec_var)
                    self.shared_fec_combo.grid()
    
                SoftARQ_fec_values = ["RS"]
    
                if hasattr(self, 'shared_fec_combo'):
                    self.shared_fec_combo['values'] = SoftARQ_fec_values
    
                if hasattr(self, 'shared_fec_var'):
                    current_val = self.shared_fec_var.get()
                    if current_val not in SoftARQ_fec_values:
                        self.shared_fec_var.set("RS")
                    self.shared_fec_var.trace_add('write', lambda *args: self.on_softarq_fec_changed())
    
                if hasattr(self, 'mode_opts_row'):
                    self.mode_opts_row.grid()
    
            self._update_arq_state_for_selected_system_fec()
            self._update_show_hex_visibility()
            self._update_css_crc_button_visibility()
            self._update_fhss_crc_button_visibility()
            self._update_fhss_rs_button_visibility()
            self._update_bs_crc_button_visibility()
            self._update_bs_fec_button_visibility()
            self._update_ifkp_crc_button_visibility()
            self._update_ifkp_signature_rx_visibility()
            self._update_rattlegram_crc_button_visibility()
            self._update_rattlegram_combine_button_visibility()
            self._update_rghf_crc_button_visibility()
            self._update_rghf_combine_button_visibility()
            self._update_vgr4fsk_crc_button_visibility()
        finally:
            self._sync_ui_update_in_progress = False
    
    
        
    def _get_system_state(self):
        """Get state for all systems. Returns dict with system names as keys and True/False values."""
        return {
            "SCAMP": getattr(self, 'running', False),
            "OLIVIA": getattr(self, 'Olivia_running', False),
            "CSS": getattr(self, 'CSS_running', False),
            "FHSS": getattr(self, 'FHSS_running', False),
            "FHSS8": getattr(self, 'FHSS_running', False),
            "IFKP": getattr(self, 'IFKP_running', False),
            "BITSCHREIBER": getattr(self, 'BS_running', False),
            "RATTLEGRAM": getattr(self, 'RATTLEGRAM_running', False),
            "RGHF": getattr(self, 'RGHF_running', False),
            "VGR4FSK": getattr(self, 'VGR4FSK_running', False),
            "RTTY": getattr(self, 'RTTY_running', False),
        }
    
    def _stop_all_systems(self, keep_waterfall=False):
        """Stop all running systems. Generic function that works for all systems."""
        systems_stopped = []
        
        # Stop SCAMP if running
        if getattr(self, 'running', False):
            try:
                self.stop_modem(keep_waterfall=keep_waterfall)
                systems_stopped.append("SCAMP")
                print(f"[DEBUG] _stop_all_systems: Stopped SCAMP")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping SCAMP: {e}")
        
        # Stop SoftARQ if running
        if getattr(self, 'SoftARQ_running', False):
            try:
                self.stop_SoftARQ()
                systems_stopped.append("SOFTARQ")
                print(f"[DEBUG] _stop_all_systems: Stopped SoftARQ")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping SoftARQ: {e}")
        
        # Stop Olivia if running
        if getattr(self, 'Olivia_running', False):
            try:
                self.stop_Olivia()
                systems_stopped.append("OLIVIA")
                print(f"[DEBUG] _stop_all_systems: Stopped Olivia")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping Olivia: {e}")

        # Stop CSS if running
        if getattr(self, 'CSS_running', False):
            try:
                self.stop_css()
                systems_stopped.append("CSS")
                print(f"[DEBUG] _stop_all_systems: Stopped CSS")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping CSS: {e}")

        if getattr(self, 'FHSS_running', False):
            try:
                self.stop_fhss()
                systems_stopped.append("FHSS")
                print(f"[DEBUG] _stop_all_systems: Stopped FHSS")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping FHSS: {e}")

        if getattr(self, 'IFKP_running', False):
            try:
                self.stop_ifkp()
                systems_stopped.append("IFKP")
                print(f"[DEBUG] _stop_all_systems: Stopped IFKP")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping IFKP: {e}")

        if getattr(self, 'BS_running', False):
            try:
                self.stop_bs()
                systems_stopped.append("BITSCHREIBER")
                print(f"[DEBUG] _stop_all_systems: Stopped BitSchreiber")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping BitSchreiber: {e}")

        if getattr(self, 'RATTLEGRAM_running', False):
            try:
                self.stop_rattlegram()
                systems_stopped.append("RATTLEGRAM")
                print(f"[DEBUG] _stop_all_systems: Stopped Rattlegram")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping Rattlegram: {e}")

        if getattr(self, 'RGHF_running', False):
            try:
                self.stop_rghf()
                systems_stopped.append("RGHF")
                print(f"[DEBUG] _stop_all_systems: Stopped Rattlegram-HF")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping Rattlegram-HF: {e}")

        if getattr(self, 'VGR4FSK_running', False):
            try:
                self.stop_vgr4fsk()
                systems_stopped.append("VGR4FSK")
                print(f"[DEBUG] _stop_all_systems: Stopped VGR4FSK")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping VGR4FSK: {e}")

        if getattr(self, 'RTTY_running', False):
            try:
                self.stop_rtty()
                systems_stopped.append("RTTY")
                print(f"[DEBUG] _stop_all_systems: Stopped RTTY")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping RTTY: {e}")

        if getattr(self, 'LIGHTFHSS_running', False):
            try:
                self.stop_lightfhss()
                systems_stopped.append("LIGHTFHSS")
                print(f"[DEBUG] _stop_all_systems: Stopped LightFHSS")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping LightFHSS: {e}")

        if getattr(self, 'WINTOR_running', False):
            try:
                self.stop_wintor()
                systems_stopped.append("WINTOR")
                print(f"[DEBUG] _stop_all_systems: Stopped WinTOR")
            except Exception as e:
                print(f"[DEBUG] _stop_all_systems: Error stopping WinTOR: {e}")

        self._stop_rsid_receiver()

        return systems_stopped
    
    def _start_system(self, system_name):
        """Start a specific system. Generic function that works for all systems."""
        system_name = system_name.upper().strip()
        self._dbg(f"_start_system: attempting {system_name}")

        started = False
        try:
            if system_name == "SCAMP":
                self.start_modem()
            elif system_name == "OLIVIA":
                self.start_Olivia()
            elif system_name == "_REMOVED_SOFTARQ_":  # SoftARQ removed
                self.start_SoftARQ()
            elif system_name == "CSS":
                self.start_css()
            elif system_name in ("FHSS", "FHSS8"):
                self.start_fhss()
            elif system_name == "IFKP":
                self.start_ifkp()
            elif system_name == "BITSCHREIBER":
                self.start_bs()
            elif system_name == "RATTLEGRAM":
                self.start_rattlegram()
            elif system_name == "RGHF":
                self.start_rghf()
            elif system_name == "VGR4FSK":
                self.start_vgr4fsk()
            elif system_name == "RTTY":
                self.start_rtty()
            elif system_name == "LIGHTFHSS":
                self.start_lightfhss()
            elif _is_arq_mode(system_name):
                self.start_wintor()
            else:
                self._dbg(f"_start_system: unknown '{system_name}'")
                self._rsid_buffering = False
                return False
            # start_<mode>() catch and handle their own audio/CAT-open failures
            # (messagebox + stop_<mode>(), then return normally), so a silently
            # failed start used to still reach here and report "started OK" while
            # the modem never came up — this masked the stale audio-device-index
            # failure seen once. Verify the mode's run flag actually went
            # True (set synchronously by every start_* on success) before reporting.
            _run_flag = {
                "SCAMP": "running", "OLIVIA": "Olivia_running", "CSS": "CSS_running",
                "FHSS": "FHSS_running", "FHSS8": "FHSS_running", "IFKP": "IFKP_running",
                "BITSCHREIBER": "BS_running", "RATTLEGRAM": "RATTLEGRAM_running",
                "RGHF": "RGHF_running",
                "VGR4FSK": "VGR4FSK_running", "RTTY": "RTTY_running",
                "LIGHTFHSS": "LIGHTFHSS_running", "WINTOR": "WINTOR_running",
                # The FEC variant runs on the shared WinTOR machinery, so it
                # reports readiness through the same flag.
                "WINTORFEC": "WINTOR_running",
            }.get(system_name)
            if _run_flag is not None and not getattr(self, _run_flag, False):
                started = False
                self._dbg(f"_start_system: {system_name} did NOT come up — "
                          f"start_{system_name.lower()} handled a failure internally "
                          f"({_run_flag} is False; e.g. audio device / CAT open failed, "
                          f"or a saved device no longer resolves). Reporting start failure.")
            else:
                started = True
                self._dbg(f"_start_system: started {system_name} OK")
                self._write_waterfall_offset()
        except Exception as e:
            self._dbg(f"_start_system: ERROR {system_name}: {e}")
            self._rsid_buffering = False
            self._rsid_detected_freq = None
            return False

        if started and self._rsid_buffering:
            if system_name in self._RSID_REPLAY_MODES:
                self.root.after(100, self._replay_rsid_switch_buffer)
            else:
                self._log_rsid_buffer_discard(self._rsid_switch_buffer,
                                              f"mode-start {system_name}")
                self._rsid_switch_buffer = []
                self._rsid_buffering = False
                self._reset_active_modem_on_rsid()

        if started and self._rsid_detected_freq is not None:
            self._apply_rsid_detected_freq()

        return started

    def _cancel_pending_system_start(self) -> None:
        if self._pending_system_start_job is not None:
            try:
                self.root.after_cancel(self._pending_system_start_job)
            except Exception:
                pass
            self._pending_system_start_job = None

    def _schedule_start_system(self, system_name: str, delay_ms: int = 220) -> None:
        self._cancel_pending_system_start()
        self._pending_system_start_token += 1
        token = self._pending_system_start_token
        target = (system_name or "").upper().strip()

        def _start_if_latest():
            self._pending_system_start_job = None
            if token != self._pending_system_start_token:
                return
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            if current and current != target:
                return
            self._start_system(target)

        self._pending_system_start_job = self.root.after(int(delay_ms), _start_if_latest)
    
    def _restart_system_on_change(self, old_system, new_system):
        """Restart system when system selection changes. Generic function that works for all systems."""
        old_system = old_system.upper().strip() if old_system else None
        new_system = new_system.upper().strip() if new_system else None
        
        # If the system has not changed, do nothing
        if old_system == new_system:
            return
        
        print(f"[DEBUG] _restart_system_on_change: {old_system} -> {new_system}")
        
        self._cancel_pending_system_start()

        # Stop all systems
        self._stop_all_systems(keep_waterfall=True)
        
        # RSID-triggered switches use shorter delay: the TX post_gap
        # provides ample time, so we minimize RX startup latency.
        delay = 80 if self._rsid_buffering else 220
        if new_system:
            self._schedule_start_system(new_system, delay_ms=delay)

    def on_scamp_mode_changed(self):
        """Callback when SCAMP mode changes; restart running SCAMP so mode is applied."""
        if self.loading_settings or self._sync_ui_update_in_progress:
            return
        self._update_mode_summary()
        system = (self.system_var.get() if hasattr(self, "system_var") else "SCAMP").upper().strip()
        if system == "SCAMP" and self.running:
            self._cancel_pending_system_start()
            self.stop_modem(keep_waterfall=True)
            self._schedule_start_system("SCAMP", delay_ms=220)
    
    def on_system_settings_changed(self):
        """Callback when SoftARQ ARQ, TS, Debug or Sync changes - restart modem if running"""
        # Don't reset if we're loading settings from file
        if self.loading_settings or self._sync_ui_update_in_progress:
            return
        # Enforce ARQ/FEC consistency on every settings change.
        self._update_arq_state_for_selected_system_fec()
        
        # Get sync name before UI update to detect if it actually changed
        old_sync_name = getattr(self, '_last_sync_name', None)
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA") or "OLIVIA"
        sync_name = sync_name.upper().strip()
        sync_changed = (old_sync_name != sync_name)
        
        # Update UI based on sync selection (only if sync actually changed or on first call)
        if sync_changed or old_sync_name is None:
            self._update_ui_for_sync()
        
        # If the system selection has changed, restart the system automatically
        if sync_changed:
            self._restart_system_on_change(old_sync_name, sync_name)
            self._last_sync_name = sync_name
        else:
            # Other setting changes (ARQ, TS, Debug) - restart if running
            sync_name = sync_name.upper().strip()
            if sync_name == "SCAMP":
                # SCAMP doesn't use ARQ/TS/Debug, so no restart needed
                pass
            elif sync_name == "CSS":
                pass
            elif sync_name in ("FHSS", "FHSS8"):
                if self.FHSS_running and self.FHSS_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.FHSS_modem.debug = _dbg
            elif sync_name == "BITSCHREIBER":
                if self.BS_running and self.BS_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.BS_modem.debug = _dbg
            elif sync_name == "RATTLEGRAM":
                if self.RATTLEGRAM_running and self.RATTLEGRAM_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.RATTLEGRAM_modem.debug = _dbg
            elif sync_name == "RGHF":
                if self.RGHF_running and self.RGHF_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.RGHF_modem.debug = _dbg
            elif sync_name == "VGR4FSK":
                if self.VGR4FSK_running and self.VGR4FSK_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.VGR4FSK_modem.debug = _dbg
            elif sync_name == "RTTY":
                if self.RTTY_running and self.RTTY_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.RTTY_modem.debug = _dbg
            elif sync_name == "LIGHTFHSS":
                if self.LIGHTFHSS_running and self.LIGHTFHSS_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.LIGHTFHSS_modem.debug = _dbg
            elif _is_arq_mode(sync_name):
                if self.WINTOR_running and self.WINTOR_modem is not None:
                    _dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
                    self.WINTOR_modem.debug = _dbg
            elif sync_name == "IFKP":
                pass
            elif sync_name == "OLIVIA":
                # Olivia doesn't use ARQ/TS/Debug, so no restart needed (like SCAMP)
                pass
            else:
                # For SoftARQ, restart if running (ARQ, TS, Debug changes)
                if self.SoftARQ_running:
                    self._cancel_pending_system_start()
                    self.stop_SoftARQ()
                    self._schedule_start_system("SOFTARQ", delay_ms=220)
        # Avoid building the menu directly inside a menu callback/trace; it can crash Tk.
        self._schedule_menubar_rebuild()
        self._update_show_hex_visibility()
        self._update_css_crc_button_visibility()
        self._update_fhss_crc_button_visibility()
        self._update_fhss_rs_button_visibility()
        self._update_bs_crc_button_visibility()
        self._update_bs_fec_button_visibility()
        self._update_ifkp_crc_button_visibility()
        self._update_ifkp_signature_rx_visibility()
        self._update_rattlegram_crc_button_visibility()
        self._update_rattlegram_combine_button_visibility()
        self._update_rghf_crc_button_visibility()
        self._update_rghf_combine_button_visibility()
        self._update_vgr4fsk_crc_button_visibility()
        self._update_mode_summary()
    
    def start_modem(self):
        """Start the modem and the audio engine"""
        if not SCAMP_AVAILABLE:
            messagebox.showerror("Error", "SCAMP modules are not available")
            return
        
        if self.running:
            return

        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()
        if self.Olivia_running:
            self.stop_Olivia()
            print(f"[DEBUG] start_modem: Stopped Olivia")
        if self.SoftARQ_running:
            self.stop_SoftARQ()
            print(f"[DEBUG] start_modem: Stopped SoftARQ (SoftARQ_running={self.SoftARQ_running})")
        
        try:
            # Get selected devices
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            self._dbg(f"SCAMP start: in_dev={in_dev} (var='{self.in_device_var.get()}'), out_dev={out_dev} (var='{self.out_device_var.get()}')")
            
            # Get selected mode
            selected_mode = self.mode_var.get() or "fsk"
            
            # Determine center frequency: use waterfall if active, otherwise 1500 Hz
            initial_freq = 1500.0
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, 'r') as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                except (ValueError, IOError):
                    pass
            
            # Create audio config
            cfg = AudioConfig(
                sample_rate=48000,
                center_freq_hz=initial_freq,
                mode=selected_mode,
                in_device=in_dev,
                out_device=out_dev,
                in_channels=1,
                out_channels=1,
                blocksize=1536,
            )
            
            # Create modem
            self.modem = ScampHfModem(cfg)
            self.modem.set_resync_repeat(3, 1)
            
            # Set TX frequency if locked
            if self.tx_freq_locked:
                self.modem.set_tx_freq(1500.0)
                # RX is already set via center_freq_hz in config, but make it explicit
                self.modem.set_rx_freq(initial_freq)
            
            def on_rx(bs: List[int]) -> None:
                if self._rsid_buffering:
                    return
                text = ""
                for b in bs:
                    ch = chr(b & 0xFF)
                    if ch.isprintable() or ch in '\r\n\t':
                        text += ch
                if text:
                    self._dbg(f"SCAMP RX: Got {len(bs)} bytes: '{text}'")
                    self._rxview.emit(text)
            
            _scamp_tap_count = [0]
            def _scamp_rx_audio_tap(indata):
                self._wav_record_tap(indata)
                _scamp_tap_count[0] += 1
                if _scamp_tap_count[0] == 1:
                    print(f"[RSID:SCAMP_TAP] FIRST audio tap: rsid_receiver={self._rsid_receiver is not None}")
                elif _scamp_tap_count[0] % 1000 == 0:
                    rr = self._rsid_receiver
                    running = getattr(rr, '_running', '?') if rr else 'None'
                    qsize = rr._queue.qsize() if rr and hasattr(rr, '_queue') else '?'
                    print(f"[RSID:SCAMP_TAP] #{_scamp_tap_count[0]}: rsid_running={running} qsize={qsize} buffering={self._rsid_buffering}")
                self._feed_rsid_rx(indata)

            # TX-playback EXCEPTION (card field tx_playback="engine"): SCAMP runs
            # full-duplex via this engine, which applies the master TX level itself
            # (engine.set_tx_scale). New modes should NOT copy this — use the shared
            # _stream_play_audio player so the scale can never be bypassed.
            self.engine = AudioDuplexEngine(self.modem, on_rx_bytes=on_rx, rx_while_tx=False,
                                            on_rx_audio=_scamp_rx_audio_tap,
                                            on_tx_peak=self._tx_note_peak)  # v162: 'Peak out' meter
            self._apply_runtime_signal_polarity()
            
            # Setup radio PTT
            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            
            # Parse CAT address (hex or decimal)
            cat_addr_str = self.cat_addr_var.get().strip()
            # Use default from config
            default_cat_addr = config.DEFAULT_CAT_ADDR_INT
            cat_address = default_cat_addr
            if cat_addr_str:
                try:
                    if cat_addr_str.startswith("0x") or cat_addr_str.startswith("0X"):
                        cat_address = int(cat_addr_str, 16)
                    else:
                        # Try hex first, then decimal
                        try:
                            cat_address = int(cat_addr_str, 16)
                        except ValueError:
                            cat_address = int(cat_addr_str, 10)
                except ValueError:
                    default_hex = config.DEFAULT_CAT_ADDR_HEX
                    messagebox.showwarning("Warning", f"Invalid CAT address: {cat_addr_str}. Using default 0x{default_hex}")
                    cat_address = default_cat_addr
            
            # Parse CAT baudrate
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD
            
            # PTT settings
            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            
            # Parse PTT baudrate
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            
            # PTT line
            default_ptt_line = config.DEFAULT_PTT_LINE
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else default_ptt_line
            
            # PTT invert
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            
            # Determine active radio control (CAT/PTT) from menu selection
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            # Initialize only the active tab, deactivate the other
            if active_tab == "PTT" and ptt_port:
                # PTT is active, close CAT if it exists and initialize PTT
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None

                # Handle PTT initialization
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    # Close existing PTT if the port has changed
                    if self.ptt:
                        try:
                            self.ptt.close()
                        except Exception:
                            pass
                        self.ptt = None
                    # Initialize new PTT
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
                elif self.ptt and not getattr(self.ptt, 'enabled', False):
                    # PTT port is the same but PTT is not active – try re-initializing
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
            elif active_tab == "CAT" and cat_port:
                # CAT is active, close PTT first to release the port
                import time
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                    # Wait longer to ensure the port is fully released from PTT
                    time.sleep(0.5)

                # Handle CAT initialization – always reset to ensure it works
                if self.cat:
                    # Close existing CAT to reset the port
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None
                    time.sleep(0.3)

                # Re-initialize CAT (always reset)
                try:
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
                    # Verify that CAT is actually enabled
                    if self.cat and not getattr(self.cat, 'enabled', False):
                        # If not enabled, try once more with a longer wait
                        time.sleep(0.3)
                        if self.cat:
                            try:
                                self.cat.close()
                            except Exception:
                                pass
                        time.sleep(0.3)
                        self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
                except Exception as e:
                    print(f"[CAT Error] Could not initialize CAT: {e}")
                    # Try one final time after a longer wait
                    time.sleep(0.5)
                    try:
                        self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
                    except Exception as e2:
                        print(f"[CAT Error] Could not initialize CAT after retry: {e2}")
                        self.cat = None
            else:
                # Neither is selected, close both if they exist
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None
            
            # Start engine
            self._dbg(f"SCAMP engine.start: sr={cfg.sample_rate} bs={cfg.blocksize} in={cfg.in_device} out={cfg.out_device}")
            if self._input_uses_capture_process("SCAMP"):
                # v144: the engine's INPUT comes from rt_capture's process through
                # the shared opener, in the engine's own split-stream shape
                # (in_stream + out_stream, no duplex sd.Stream); the OUTPUT stays
                # the engine's in-process stream, fed by _fill_out as before.
                # SCAMP never pauses its input during TX (full duplex, _process_in
                # gates on tx_running), so there is no pause/resume.  An empty
                # list keeps engine.start(cfg) below.
                self.engine.out_stream = sd.OutputStream(
                    samplerate=cfg.sample_rate, blocksize=cfg.blocksize, dtype="float32",
                    device=cfg.out_device, channels=cfg.out_channels, latency=cfg.latency,
                    callback=self.engine._out_callback)
                self.engine.out_stream.start()
                self.engine.in_stream = self._open_input(
                    "SCAMP", self.SCAMP_audio_callback, cfg.in_device,
                    cfg.sample_rate, cfg.blocksize, config.AUDIO_INPUT_LATENCY)
            else:
                self.engine.start(cfg)
            self._dbg(f"SCAMP engine started OK, stream type: {'duplex' if self.engine.stream else 'split'}")
            self.running = True
            
            # Start waterfall if it's open and not already running
            # (waterfall_monitor.py process may still be running if we restarted for FEC change)
            if self.waterfall_window and self.waterfall_window.winfo_exists():
                # Only start waterfall stream if waterfall_monitor.py is not running
                # or if waterfall stream is not already running
                if not (self.waterfall_process and self.waterfall_process.poll() is None):
                    # waterfall_monitor.py is not running, start waterfall window stream
                    if not self.waterfall_running:
                        self.start_waterfall(in_dev)
                elif not self.waterfall_running:
                    # waterfall_monitor.py is running but stream is not, start it
                    self.start_waterfall(in_dev)
            
            # Update UI
            if hasattr(self, 'start_stop_button'):
                self.start_stop_button.config(text="Stop", state=tk.NORMAL)
            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("SCAMP running")

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            error_msg = f"Could not start modem: {e}\n\nDetails:\n{traceback.format_exc()}"
            messagebox.showerror("Error", error_msg)
            self.stop_modem()
            # Make sure buttons are in correct state even on error
            if hasattr(self, 'start_stop_button'):
                self.start_stop_button.config(text="Start", state=tk.NORMAL)
            self.send_button.config(state=tk.DISABLED)
    
    def SCAMP_audio_callback(self, indata, frames, time_info, status, now=None):
        """Input callback for SCAMP when its input comes from rt_capture's
        process (v144): the callback health clock, then the duplex engine's
        own input handler (the wav tap, the RSID feed and the decode live
        there, gated on tx_running as always).  start_modem builds the
        engine at 48000."""
        self._audio_cb_health("SCAMP", frames, 48000, status, now=now)
        engine = self.engine
        if engine is not None:
            engine._in_callback(indata, frames, time_info, status)

    def stop_modem(self, keep_waterfall=False):
        """Stop the modem and the audio engine
        
        Args:
            keep_waterfall: If True, don't stop waterfall (used when restarting for FEC change)
        """
        self._dbg(f"stop_modem: called (keep_waterfall={keep_waterfall})")
        # Update UI immediately so user sees the button is responding
        if hasattr(self, 'start_stop_button'):
            self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping...")
        self.root.update_idletasks()  # Force UI update
        
        # Set running to False regardless of current state
        # This ensures we always try to stop, even if there was an error during start
        was_running = self.running
        self.running = False
        
        # Only proceed with cleanup if we actually had something running
        # or if we have objects that need to be cleaned up
        if not was_running and not self.engine and not self.modem and not self.cat and not self.ptt:
            # Nothing to stop
            self.status_var.set("Stopped")
            return
        
        try:
            if self._ptt_enabled():
                self._set_ptt(False)
        except Exception:
            pass
        
        try:
            if self.engine:
                # v144: a capture-process input is released through the opener
                # (paused and kept for the next start of SCAMP); the engine then
                # closes only what it opened itself (the duplex stream, or the
                # split output stream).  An in-process in_stream is closed here too.
                self._release_input("SCAMP", getattr(self.engine, "in_stream", None))
                self.engine.in_stream = None
                self.engine.stop()
        except Exception:
            pass
        
        # Only close radio if no other modem stack is active
        if not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass
        
        # Stop waterfall only if not keeping it running
        if not keep_waterfall:
            self.stop_waterfall()
            
            # Stop waterfall_monitor.py process if running
            if self.waterfall_process and self.waterfall_process.poll() is None:
                try:
                    self.waterfall_process.terminate()
                    self.waterfall_process.wait(timeout=2)
                except Exception:
                    try:
                        self.waterfall_process.kill()
                    except Exception:
                        pass
                self.waterfall_process = None
                self.waterfall_active = False
        
        if self.modem is not None:
            try:
                self.modem.reset_rx()
                self._dbg("SCAMP modem reset on stop")
            except Exception:
                pass
        self.modem = None
        self.engine = None
        self.cat = None
        self.ptt = None

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
    
    def start_SoftARQ(self):
        """SoftARQ/PACTOR1-ARQ mode has been removed. No-op."""
        try:
            print("[SoftARQ] mode has been removed from this build.")
            if hasattr(self, "set_rx_status"):
                self.set_rx_status("SoftARQ has been removed. Select another mode.")
        except Exception:
            pass
        return None

    def stop_SoftARQ(self):
        """SoftARQ/PACTOR1-ARQ mode has been removed. No-op."""
        return None

    def clear_SoftARQ_arq_sync_display(self):
        """SoftARQ display has been removed. No-op."""
        return None

    def set_rx_status(self, msg):
        """Set FEC/ARQ RX status to the right of Received Text (thread-safe)."""
        def _do():
            if hasattr(self, "SoftARQ_rx_status_var"):
                self.SoftARQ_rx_status_var.set(msg if msg else "")
        if hasattr(self, "root") and self.root:
            self.root.after(0, _do)
    
    def set_SoftARQ_tx_status(self, msg):
        """Set FEC/ARQ TX status to the right of Send Text (thread-safe)."""
        def _do():
            if hasattr(self, "SoftARQ_tx_status_var"):
                self.SoftARQ_tx_status_var.set(msg if msg else "")
        if hasattr(self, "root") and self.root:
            self.root.after(0, _do)
    
    def SoftARQ_audio_callback(self, indata, frames, time_info, status):
        """Audio callback for SoftARQ"""
        self._audio_cb_health("SoftARQ", frames,
                              getattr(config, "SAMPLE_RATE", 48000), status)

        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)

        if self._rsid_buffering:
            return

        if self._wav_playback_active:
            return
        
        # Don't process RX audio during TX or mute period
        if self.SoftARQ_transmitting or time.time() < self.SoftARQ_rx_mute_until:
            return
        
        q = self.SoftARQ_audio_queue
        if q is None:
            return
        
        block = indata[:, 0].copy()
        if self.signal_polarity_inverted:
            block *= -1.0
        try:
            q.put_nowait(block)
        except (queue.Full, AttributeError):
            try:
                q.get_nowait()
            except (queue.Empty, AttributeError):
                pass
            try:
                q.put_nowait(block)
            except (queue.Full, AttributeError):
                pass
    
    def SoftARQ_rx_worker(self):
        """RX worker thread for SoftARQ"""
        while self.SoftARQ_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.SoftARQ_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(config.QUEUE_GET_TIMEOUT_S))
            except queue.Empty:
                continue
            
            if not self.SoftARQ_running:
                break
            
            if self.SoftARQ_transmitting:
                continue
            
            modem = self.SoftARQ_modem
            if modem is None:
                continue
            
            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.SoftARQ_running:
                    print(f"[SoftARQ RX Error] {e}")
                continue
            
            if not txt:
                continue
    
            # When ARQ is off: do not display pure ARQ control messages in Received Text.
            # The modem detects the ARQ start byte regardless; without this check,
            # e.g. <ARQ_ACK:0> would appear even when the user is not using ARQ.
            if not self.SoftARQ_arq:
                t = txt.strip()
                if t in ("<ARQ_ACK:0>", "<ARQ_ACK:1>", "<ARQ_NACK>", "<ARQ_EOT:0>"):
                    continue
    
            if self.SoftARQ_arq:
                try:
                    handled, outputs, id_delay = self.SoftARQ_arq.handle_rx_text(txt)
                    if handled:
                        for out in outputs:
                            # Support both string outputs and tuple (msg_type, text) outputs
                            if isinstance(out, tuple):
                                self.text_queue.put(out)
                            else:
                                # ARQ packets arrive as "[text]" – remove dots and brackets, show only the text
                                s = str(out)
                                if s.startswith('[') and s.endswith(']') and len(s) >= 2:
                                    self.text_queue.put(("remove_dots", None))
                                    self._rxview.emit(s[1:-1])
                                elif s.startswith('(Duplikat) [') and s.endswith(']'):
                                    self.text_queue.put(("remove_dots", None))
                                    self._rxview.emit("(Duplikat) " + s[12:-1])
                                else:
                                    self._rxview.emit(out)
                        if id_delay is not None:
                            # Schedule ID transmission (delay is already included in id_delay)
                            self.root.after(int(id_delay * 1000), lambda: self.SoftARQ_send_id(0.0))
                        continue
                except Exception as e:
                    print(f"[ARQ Error] {e}")
                    # Fall through to normal processing
            
            # Format text: dots on same line, [XXX RX]: lines on new lines
            if hasattr(self, 'SoftARQ_ts_var') and self.SoftARQ_ts_var.get():
                from datetime import datetime
                import re
                # Format: dots on same line, [XXX RX]: lines on new lines with timestamp
                # Example: "....\n[11:10:47] [VITERBI RX]: vvvvv\n....\n[11:10:52] [VITERBI RX]: vvvvv"
                lines = txt.split('\n')
                formatted_lines = []
                current_dots = ""
                
                for line in lines:
                    # Check if line starts with [XXX RX]:
                    if re.match(r'^\[.*RX\]:', line):
                        # Update FEC/ARQ RX status to the right of Received Text
                        m = re.match(r'^\[([^\]]+)\s*RX\]:', line)
                        if m:
                            self.set_rx_status(f"[{m.group(1).strip()} RX] received")
                        # If we have accumulated dots, add them first
                        if current_dots:
                            formatted_lines.append(current_dots)
                            current_dots = ""
                        # Add timestamp and RX line on new line
                        ts = datetime.now().strftime("[%H:%M:%S] ")
                        formatted_lines.append(ts + line)
                    else:
                        # Accumulate dots on same line
                        # Remove any existing newlines and add dots
                        line_clean = line.replace('\n', '').replace('\r', '')
                        if line_clean.strip() == '.' or line_clean == '.':
                            current_dots += '.'
                        elif line_clean:
                            # If there's other content, add accumulated dots first
                            if current_dots:
                                formatted_lines.append(current_dots)
                                current_dots = ""
                            formatted_lines.append(line_clean)
                
                # Add any remaining dots
                if current_dots:
                    formatted_lines.append(current_dots)
                
                txt = '\n'.join(formatted_lines)
                # Send formatted text to the queue when TS is enabled
                if txt:
                    self._rxview.emit(txt)
            else:
                # Without timestamp: show dots while receiving, remove them when RX line arrives
                import re
                # IMPORTANT: use regex to find RX lines without splitting on \n first
                # This preserves newlines within the text itself (e.g. in chunk 8: 'dag.\n\nUSAs presi')
                formatted_parts = []
                current_dots = ""
                
                # Find all RX lines with regex (including newlines within the text)
                # Pattern: [XXX RX]: text (may contain newlines)
                # modem.py returns the format: "\n[MODE RX]: text\n"
                # IMPORTANT: match ]: and take everything after it directly
                # modem.py always adds one space between ]: and the text.
                # If the text starts with a space, there will be two spaces total.
                # We match ]: and take everything after it, removing only the first whitespace
                # (from modem.py) so that spaces within the text are preserved.
                rx_pattern = r'\n\[([^\]]+)\s*RX\]:'
                rx_matches = list(re.finditer(rx_pattern, txt))
                
                if rx_matches:
                    last_end = 0
                    for i, match in enumerate(rx_matches):
                        # Update FEC/ARQ RX status to the right of Received Text
                        protocol_name = match.group(1).strip() if match.lastindex else ""
                        if protocol_name:
                            self.set_rx_status(f"[{protocol_name} RX] received")
                        # Handle text before this RX line (dots, etc.)
                        before_text = txt[last_end:match.start()]
                        if before_text.strip():
                            # Check if it is dots
                            dots_only = ''.join(c for c in before_text if c == '.')
                            if len(dots_only) == len(before_text.strip()):
                                current_dots += dots_only
                            else:
                                if current_dots:
                                    formatted_parts.append(("dots", current_dots))
                                    current_dots = ""
                                # Add other text (should not happen normally)
                                formatted_parts.append(("rx", before_text))
                        
                        # Extract the text from this RX line
                        # match.end() is after the space that modem.py added
                        rx_start = match.end()
                        # Find the end of this RX line (before the next RX line or end of text)
                        if i + 1 < len(rx_matches):
                            rx_end = rx_matches[i + 1].start()
                        else:
                            rx_end = len(txt)
                        
                        rx_line_content = txt[rx_start:rx_end]
                        # Strip trailing newline if present (from modem.py format "\n[MODE RX]: text\n")
                        if rx_line_content.endswith('\n'):
                            rx_line_content = rx_line_content[:-1]

                        # IMPORTANT: remove only the first whitespace character (from modem.py)
                        # modem.py always adds one space between ]: and the text.
                        # Our regex matches ]: directly, so rx_start is right after ]:.
                        # If the text starts with a space (e.g. ' killed and shot '),
                        # there will be two spaces total and we remove only the first.
                        if rx_line_content and rx_line_content[0] in ' \t':
                            # There is leading whitespace – remove only the first whitespace character (from modem.py)
                            rx_line_content = rx_line_content[1:] if len(rx_line_content) > 1 else rx_line_content

                        # If we have dots, send them first
                        if current_dots:
                            formatted_parts.append(("dots", current_dots))
                            current_dots = ""
                        # Send remove_dots command followed by RX line (without [XXX RX]: prefix)
                        formatted_parts.append(("remove_dots", None))
                        formatted_parts.append(("rx", rx_line_content + "\n"))
                        
                        last_end = rx_end
                    
                    # Handle the remaining text (after the last RX line)
                    remaining = txt[last_end:]
                    if remaining.strip():
                        dots_only = ''.join(c for c in remaining if c == '.')
                        if len(dots_only) == len(remaining.strip()):
                            current_dots += dots_only
                        else:
                            if current_dots:
                                formatted_parts.append(("dots", current_dots))
                                current_dots = ""
                            formatted_parts.append(("rx", remaining))
                else:
                    # No RX lines found, process as normal (dots, etc.)
                    lines = txt.split('\n')
                    for line in lines:
                        line_clean = line.replace('\n', '').replace('\r', '')
                        if line_clean.strip() == '.' or line_clean == '.':
                            current_dots += '.'
                        elif line_clean:
                            if current_dots:
                                formatted_parts.append(("dots", current_dots))
                                current_dots = ""
                            formatted_parts.append(("rx", line_clean))
                
                # Add any remaining dots (will be shown, but may be removed later)
                if current_dots:
                    formatted_parts.append(("dots", current_dots))
                
                # Send all parts to queue
                for part_type, part_text in formatted_parts:
                    if part_type == "rx":
                        self._dbg(f"SoftARQ RX: '{str(part_text)[:120]}'")
                    self.text_queue.put((part_type, part_text))

    def start_css(self):
        """Start CSS/HFCSS modem."""
        if self.CSS_running:
            return
        if not CSS_AVAILABLE:
            messagebox.showerror("Error", "CSS modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if hasattr(self, "css_sf_var"):
            choice = (self.css_sf_var.get() or "").strip().upper()
            if choice == "7V":
                config.CSS_SPREADING_FACTOR = 7
                config.CSS_FEC_VARIANT = "VITERBI"
            else:
                try:
                    sf = int(choice)
                    if sf in (6, 7):
                        config.CSS_SPREADING_FACTOR = sf
                        config.CSS_FEC_VARIANT = "RS"
                except (ValueError, TypeError):
                    pass

        # Ensure CSS runs as an independent single active system.
        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            try:
                with open(self.css_log_file, "w", encoding="utf-8") as _f:
                    _f.write("")
            except Exception:
                pass
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            debug_mode = bool(getattr(config, "CSS_DEBUG", False))
            self.CSS_modem = CSSModem(config_obj=config, debug=debug_mode)
            self.CSS_protocol = self.CSS_modem.proto if hasattr(self.CSS_modem, "proto") else None
            if self.CSS_protocol is not None:
                self.CSS_protocol.crc_check_enabled = self.css_crc_enabled
            self._cancel_css_sync_clear_job()
            self._css_sync_clear_token += 1
            self._css_log(f"start_css in_dev={in_dev} out_dev={out_dev} sr={getattr(config,'CSS_SAMPLE_RATE',48000)} block={getattr(self.CSS_modem,'samples_per_symbol',-1)}")

            # Center/RX/TX frequency setup
            initial_freq = 1500.0
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, 'r') as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                except Exception:
                    pass

            if self.tx_freq_locked:
                # Locked mode: keep both TX/RX on 1500 Hz to avoid split-offset loss.
                self.CSS_modem.set_rx_freq(1500.0)
                self.CSS_modem.set_tx_freq(1500.0)
            else:
                self.CSS_modem.set_center_freq(initial_freq)

            def on_sync_status(synced: bool, score: float, protocol: str = "", freq_hz: float | None = None):
                self._css_log(f"sync synced={bool(synced)} score={float(score):.3f} proto={protocol} freq={freq_hz}")
                def update_gui():
                    if synced:
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            if "\u2716" in (protocol or ""):
                                # CRC-fail notice (moved out of the receive
                                # window): "[mode] \u2716 Decode failed (CRC)"
                                # in red, cleared by the normal hold timer.
                                base, _, err = protocol.partition(" \u2716 ")
                                self.sync_indicator_label.config(
                                    text=f"[{base}] \u2716 {err}",
                                    foreground="red",
                                )
                            elif score <= 0.0:
                                # v158: the modem's activity gate opened -
                                # audio above the noise floor is arriving,
                                # ~11 s before the acquisition can lock.
                                self.sync_indicator_label.config(
                                    text=f"SIGNAL [{protocol.split(' ▸')[0]}]",
                                    foreground="#E08000",
                                )
                            else:
                                sync_text_parts = [f"OK SYNC: {score:.2f}"]
                                if protocol:
                                    sync_text_parts.append(f"[{protocol}]")
                                if freq_hz is not None:
                                    sync_text_parts.append(f"@{freq_hz:.1f}Hz")
                                self.sync_indicator_label.config(
                                    text=" ".join(sync_text_parts),
                                    foreground="green",
                                )
                        # v158: SIGNAL and "decoding..." are ended by the modem
                        # (gate closed / decode finished), not by the hold
                        # timer - the modem thread is busy inside the
                        # acquisition FFT or the RS decode for longer than the
                        # 3-s hold, and the label must not go dark while the
                        # receiver is still working on the peer's text.
                        _p = protocol or ""
                        if (score <= 0.0 and "✖" not in _p) or "decoding" in _p:
                            self._cancel_css_sync_clear_job()
                            self._css_sync_clear_token += 1
                        else:
                            self._schedule_css_sync_clear()
                    else:
                        self._cancel_css_sync_clear_job()
                        self._css_sync_clear_token += 1
                        if hasattr(self, "sync_indicator_frame"):
                            self._hide_sync_indicator()
                        self.set_rx_status("")
                self.root.after(0, update_gui)

            self.CSS_modem.set_sync_callback(on_sync_status)

            # v160: live preview - the modem hands out the payload bytes of
            # every complete interleave group (blue, not CRC-checked) while
            # the frame is still coming in; the CRC-checked text arrives
            # through process_buffer and replaces them (see CSS_rx_worker).
            def on_preview(kind, text):
                if kind == "preview":
                    self._css_log(f"preview +{len(text)} {text!r}")
                    self._rxview.emit(text, replace="preview")
                else:
                    self._css_log(f"preview {kind}")
                    # "end": frame over without a CRC-checked decode - the
                    # blue text stays, the region closes.
                    self._rxview.emit("", replace="preview_final")

            if hasattr(self.CSS_modem, "set_preview_callback"):
                self.CSS_modem.set_preview_callback(on_preview)

            # Setup radio PTT/CAT (same strategy as Olivia/SoftARQ)
            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    if cat_addr_str.startswith("0x") or cat_addr_str.startswith("0X"):
                        cat_address = int(cat_addr_str, 16)
                    else:
                        try:
                            cat_address = int(cat_addr_str, 16)
                        except ValueError:
                            cat_address = int(cat_addr_str, 10)
                except ValueError:
                    cat_address = config.DEFAULT_CAT_ADDR_INT

            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD

            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "PTT" and ptt_port:
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try:
                            self.ptt.close()
                        except Exception:
                            pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
                elif self.ptt and not getattr(self.ptt, 'enabled', False):
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
            elif active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, 'port', None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try:
                            self.cat.close()
                        except Exception:
                            pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
                elif self.cat and not getattr(self.cat, 'enabled', False):
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            else:
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None

            # 4x the shared queue depth for CSS only: one preamble search costs
            # up to ~13 s on a 12 s signal buffer (measured), which
            # alone overflows the shared 12.8 s queue and drops audio blocks
            # MID-SIGNAL - each dropped block is exactly one CSS symbol, so the
            # rest of the frame demodulates shifted and decodes as garbage.
            # 51 s of headroom rides out a search; the worker then drains the
            # backlog far faster than real time. Verified in offline real-time
            # simulation: 50 blocks lost 12-51 blocks and garbled the text,
            # 200 blocks lost none and decoded clean at 1x-4x CPU load.
            self.CSS_audio_queue = queue.Queue(maxsize=4 * int(config.AUDIO_QUEUE_MAX_BLOCKS))
            self.CSS_transmitting = False
            self.CSS_rx_mute_until = 0.0
            self._css_queue_drop_count = 0

            css_block_size = int(getattr(self.CSS_modem, "samples_per_symbol", 12288))
            # v132: through the shared opener (rt_capture's process when CSS is
            # named in config.AUDIO_CAPTURE_PROCESS_MODES, else the in-process
            # stream as before).
            self.CSS_audio_stream = self._open_input(
                "CSS", self.CSS_audio_callback, in_dev,
                float(getattr(config, "CSS_SAMPLE_RATE", 48000)), css_block_size,
                config.AUDIO_INPUT_LATENCY)
            self._css_log("rx_stream_started")

            self.CSS_running = True
            self.CSS_rx_thread = threading.Thread(target=self.CSS_rx_worker, daemon=True)
            self.CSS_rx_thread.start()

            self._dbg(f"CSS start: in_dev={in_dev} sr={getattr(config,'CSS_SAMPLE_RATE',48000)} SF={getattr(config,'CSS_SPREADING_FACTOR',7)}")
            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("HFCSS running")
            self._update_mode_summary()

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            error_msg = f"Could not start HFCSS: {e}\n\nDetails:\n{traceback.format_exc()}"
            messagebox.showerror("Error", error_msg)
            self.stop_css()

    def stop_css(self):
        """Stop CSS/HFCSS modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping HFCSS...")
        self._cancel_css_sync_clear_job()
        self._css_sync_clear_token += 1
        self.set_rx_status("")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.CSS_running
        self.CSS_running = False
        if not was_running and not self.CSS_modem:
            self.status_var.set("Stopped")
            return

        try:
            # v132: closes an in-process stream; keeps a capture process
            # paused for the next start_css (on_closing ends it).
            self._release_input("CSS", self.CSS_audio_stream)
        except Exception:
            pass
        self.CSS_audio_stream = None

        if self.CSS_modem is not None:
            try:
                self.CSS_modem._reset()
                self._dbg("CSS modem reset on stop")
            except Exception:
                pass
        self.CSS_modem = None
        self.CSS_protocol = None
        old_q = self.CSS_audio_queue
        self.CSS_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.CSS_rx_thread and self.CSS_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("CSS", {}).get("rx_join_timeout", 0.5)
            self.CSS_rx_thread.join(timeout=float(_jt))
        self.CSS_transmitting = False
        self.CSS_rx_mute_until = 0.0

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._update_mode_summary()

    def CSS_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for CSS/HFCSS.

        v132: with CSS in config.AUDIO_CAPTURE_PROCESS_MODES this runs on
        rt_capture's reader thread with now = the capture process's clock
        (see VGR4FSK_audio_callback); otherwise PortAudio calls it, now=None.
        """
        self._audio_cb_health("CSS", frames,
                              getattr(config, "CSS_SAMPLE_RATE", 48000), status,
                              now=now)
        if status:
            self._css_log(f"audio_status {status}")
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            return
        if self._wav_playback_active:
            return
        css_rx_while_tx = bool(getattr(config, "CSS_RX_WHILE_TX", True))
        if (not css_rx_while_tx) and self.CSS_transmitting:
            return
        # The mute gates this feed in BOTH rx_while_tx modes: after every own
        # TX the radio's post-PTT noise burst must not reach the acquisition
        # search (false "Sync acquired" measured live; see
        # CSS_POST_TX_ACQ_MUTE_S). The RSID tap above already ran.
        if time.time() < self.CSS_rx_mute_until:
            return
        q = self.CSS_audio_queue
        if q is None:
            return
        block = indata[:, 0].copy()
        if not np.isfinite(block).all():
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
        self._css_audio_block_count += 1
        if (self._css_audio_block_count % 25) == 0:
            rms = float(np.sqrt(np.mean(block * block))) if len(block) else 0.0
            self._css_log(f"audio_block n={self._css_audio_block_count} frames={frames} rms={rms:.6f}")
        if self.signal_polarity_inverted:
            block *= -1.0
        try:
            q.put_nowait(block)
        except (queue.Full, AttributeError):
            self._css_queue_drop_count += 1
            if (self._css_queue_drop_count % 25) == 1:
                self._css_log(f"audio_queue_full_drop_oldest count={self._css_queue_drop_count}")
            try:
                q.get_nowait()
            except (queue.Empty, AttributeError):
                pass
            try:
                q.put_nowait(block)
            except (queue.Full, AttributeError):
                pass

    def CSS_rx_worker(self):
        """RX worker thread for CSS/HFCSS."""

        while self.CSS_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.CSS_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(config.QUEUE_GET_TIMEOUT_S))
            except queue.Empty:
                continue

            if not self.CSS_running:
                break

            css_rx_while_tx = bool(getattr(config, "CSS_RX_WHILE_TX", True))
            if self.CSS_transmitting and not css_rx_while_tx:
                continue
            modem = self.CSS_modem
            if modem is None:
                continue

            chunks = [block]
            try:
                while q is not None:
                    extra = q.get_nowait()
                    chunks.append(extra)
            except (queue.Empty, AttributeError, Exception):
                pass
            if len(chunks) > 1:
                block = np.concatenate(chunks)

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.CSS_running:
                    print(f"[HFCSS RX Error] {e}")
                    self._css_log(f"rx_error {e}")
                continue

            if not txt:
                continue

            # De-duplicate repeated burst frames (same decoded text within a short window).
            now = time.time()
            dedup_window = float(getattr(config, "CSS_RX_DEDUP_WINDOW_S", 4.0) or 4.0)
            if txt == self.CSS_last_rx_text and (now - float(self.CSS_last_rx_ts)) < dedup_window:
                continue
            self.CSS_last_rx_text = txt
            self.CSS_last_rx_ts = now
            self._css_log(f"rx_txt {txt[:120].replace(chr(10),' ').replace(chr(13),' ')}")

            self.set_rx_status("CSS received")
            self._schedule_css_sync_clear()

            self._dbg(f"CSS RX: '{txt[:120]}'")
            # v160: "preview_final" - replaces the blue live preview of this
            # frame when one is on the screen, plain insert otherwise (the
            # separator newline, a frame received with the preview off).
            if bool(getattr(config, "CSS_TIMESTAMP_ENABLE", False)):
                from datetime import datetime
                lines = [ln for ln in txt.splitlines() if ln.strip()]
                if lines:
                    ts = datetime.now().strftime("[%H:%M:%S] ")
                    self._rxview.emit("\n".join(ts + ln for ln in lines),
                                      replace="preview_final")
            else:
                self._rxview.emit(txt, replace="preview_final")

    def _pause_css_rx_stream_for_tx(self) -> bool:
        """Temporarily stop local CSS RX stream during TX to avoid virtual audio cable multi-client contention."""
        if not getattr(self, "CSS_running", False):
            return False
        if getattr(self, "CSS_audio_stream", None) is None:
            return False
        try:
            # v132: a capture process is paused and kept, an in-process
            # stream is closed and the attribute becomes None.
            self.CSS_audio_stream = self._pause_input(self.CSS_audio_stream)
        except Exception:
            pass
        self._audio_cb_reset("CSS")
        # v158: the activity gate's hang counter counts SAMPLES, so a gate
        # opened before the transmission stayed open across the pause and the
        # sender's own screen kept SIGNAL (and the RX view's dots) through
        # its whole transmission (seen in a test run: SIGNAL 9 s before TX, OFF
        # 13 s after it).  Close the gate here.
        try:
            if self.CSS_modem is not None:
                self.CSS_modem.rx_paused_for_tx()
        except Exception:
            pass
        self._css_log("pause_css_rx_stream ok")
        return True

    def _resume_css_rx_stream_after_tx(self) -> None:
        """Re-open CSS RX stream after TX if CSS is still running."""
        if not getattr(self, "CSS_running", False):
            return
        stream = getattr(self, "CSS_audio_stream", None)
        if stream is not None and not isinstance(stream, rt_capture.CaptureStream):
            return          # in-process stream still open, as before v132

        def reopen():
            in_dev = self.get_selected_in_device()
            if in_dev is None:
                return None
            css_block_size = int(getattr(self.CSS_modem, "samples_per_symbol", 12288)) if self.CSS_modem else 12288
            return self._open_input(
                "CSS", self.CSS_audio_callback, in_dev,
                float(getattr(config, "CSS_SAMPLE_RATE", 48000)), css_block_size,
                config.AUDIO_INPUT_LATENCY)

        # v132: resumes a paused capture process (~0.2 s), reopens a closed
        # in-process stream through reopen().
        self.CSS_audio_stream = self._resume_input(stream, reopen)
        if self.CSS_audio_stream is not None:
            self._css_log("resume_css_rx_stream ok")

    # ================================================================
    # FHSS modem start / stop / audio
    # ================================================================

    def _cancel_fhss_sync_clear_job(self):
        if self._fhss_sync_clear_job is not None:
            self.root.after_cancel(self._fhss_sync_clear_job)
            self._fhss_sync_clear_job = None

    def _schedule_fhss_sync_clear(self):
        self._cancel_fhss_sync_clear_job()
        self._fhss_sync_clear_token += 1
        token = self._fhss_sync_clear_token
        hold_s = float(getattr(config, "FHSS_RX_SYNC_HOLD_S", 10.0))
        self._fhss_sync_clear_job = self.root.after(
            int(hold_s * 1000), lambda: self._clear_fhss_sync_if_stale(token)
        )

    def _clear_fhss_sync_if_stale(self, token):
        if token != self._fhss_sync_clear_token:
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def start_fhss(self):
        """Start FHSS modem."""
        if self.FHSS_running:
            return
        if not FHSS_AVAILABLE:
            messagebox.showerror("Error", "FHSS modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            _fhss_dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
            fhss_cfg = config
            if getattr(self, 'system_var', None) and self.system_var.get() == "FHSS8":
                fhss_cfg = _build_fhss8_config(config)
            self.FHSS_modem = FHSSModem(config_obj=fhss_cfg, debug=_fhss_dbg)
            self.FHSS_protocol = self.FHSS_modem.proto if hasattr(self.FHSS_modem, "proto") else None
            if self.FHSS_protocol is not None:
                self.FHSS_protocol.crc_check_enabled = self.fhss_crc_enabled
            self.FHSS_modem._rs_outer_enable = self.fhss_rs_enabled
            self._cancel_fhss_sync_clear_job()
            self._fhss_sync_clear_token += 1
            if self._fhss_sync_off_job is not None:
                self.root.after_cancel(self._fhss_sync_off_job)
                self._fhss_sync_off_job = None

            _fhss_dot_state = {"active": False, "count": 0}

            def on_sync_status(synced, score, protocol="", freq_hz=None):
                def update_gui():
                    if synced:
                        if self._fhss_sync_off_job is not None:
                            self.root.after_cancel(self._fhss_sync_off_job)
                            self._fhss_sync_off_job = None
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            parts = [f"OK SYNC: {score:.2f}"]
                            if protocol:
                                parts.append(f"[{protocol}]")
                            if freq_hz is not None:
                                parts.append(f"@{freq_hz:.1f}Hz")
                            self.sync_indicator_label.config(
                                text=" ".join(parts), foreground="green",
                            )
                        self._schedule_fhss_sync_clear()
                        if not _fhss_dot_state["active"]:
                            _fhss_dot_state["active"] = True
                            _fhss_dot_state["count"] = 0
                            self._rxview.emit("\n")
                        _fhss_dot_state["count"] += 1
                        if _fhss_dot_state["count"] % 3 == 0:
                            self.text_queue.put(("dots", "."))
                    else:
                        if _fhss_dot_state["active"]:
                            _fhss_dot_state["active"] = False
                            _fhss_dot_state["count"] = 0
                            self.text_queue.put(("remove_dots", ""))
                        if self._fhss_sync_off_job is None:
                            def _do_hide():
                                self._fhss_sync_off_job = None
                                self._cancel_fhss_sync_clear_job()
                                if hasattr(self, "sync_indicator_frame"):
                                    self._hide_sync_indicator()
                            self._fhss_sync_off_job = self.root.after(2500, _do_hide)
                self.root.after(0, update_gui)

            self.FHSS_modem.set_sync_callback(on_sync_status)

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    cat_address = int(cat_addr_str, 16) if cat_addr_str.startswith(("0x","0X")) else int(cat_addr_str, 16)
                except ValueError:
                    try:
                        cat_address = int(cat_addr_str, 10)
                    except ValueError:
                        cat_address = config.DEFAULT_CAT_ADDR_INT
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD
            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, 'port', None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try: self.cat.close()
                        except Exception: pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            elif active_tab == "PTT" and ptt_port:
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try: self.ptt.close()
                        except Exception: pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)

            self._fhss_dropped_blocks = 0
            self.FHSS_audio_queue = queue.Queue(maxsize=int(getattr(
                config, "FHSS_AUDIO_QUEUE_MAX_BLOCKS", 600)))   # v136
            self.FHSS_transmitting = False
            self.FHSS_rx_mute_until = 0.0

            fhss_block = int(getattr(self.FHSS_modem, "samples_per_symbol", 3072))
            # v136: through the shared opener (rt_capture's process when FHSS
            # is named in config.AUDIO_CAPTURE_PROCESS_MODES, else the
            # in-process stream as before).  FHSS8 runs on this same stream
            # with its own block size, so the tag "FHSS" covers both.
            self.FHSS_audio_stream = self._open_input(
                "FHSS", self.FHSS_audio_callback, in_dev,
                float(getattr(config, "FHSS_SAMPLE_RATE", 48000)), fhss_block,
                config.AUDIO_INPUT_LATENCY)

            self.FHSS_running = True
            self.FHSS_rx_thread = threading.Thread(target=self.FHSS_rx_worker, daemon=True)
            self.FHSS_rx_thread.start()

            self._dbg(f"FHSS start: in_dev={in_dev} sr={getattr(config,'FHSS_SAMPLE_RATE',48000)} sym_len={getattr(config,'FHSS_SYMBOL_LEN',3072)}")
            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("FHSS running")
            self._update_mode_summary()

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            messagebox.showerror("Error", f"Could not start FHSS: {e}\n\n{traceback.format_exc()}")
            self.stop_fhss()

    def stop_fhss(self):
        """Stop FHSS modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping FHSS...")
        self._cancel_fhss_sync_clear_job()
        self._fhss_sync_clear_token += 1
        if self._fhss_sync_off_job is not None:
            self.root.after_cancel(self._fhss_sync_off_job)
            self._fhss_sync_off_job = None
        self.set_rx_status("")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.FHSS_running
        self.FHSS_running = False
        if not was_running and not self.FHSS_modem:
            self.status_var.set("Stopped")
            return

        try:
            # v136: closes an in-process stream; keeps a capture process
            # paused for the next start_fhss (on_closing ends it).
            self._release_input("FHSS", self.FHSS_audio_stream)
        except Exception:
            pass
        self.FHSS_audio_stream = None

        if self.FHSS_modem is not None:
            try:
                self.FHSS_modem._reset()
                self._dbg("FHSS modem reset on stop")
            except Exception:
                pass
        self.FHSS_modem = None
        self.FHSS_protocol = None
        old_q = self.FHSS_audio_queue
        self.FHSS_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.FHSS_rx_thread and self.FHSS_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("FHSS", {}).get("rx_join_timeout", 0.5)
            self.FHSS_rx_thread.join(timeout=float(_jt))
        self.FHSS_transmitting = False
        self.FHSS_rx_mute_until = 0.0

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._update_mode_summary()

    def FHSS_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for FHSS."""
        # Shared with FHSS8; the log tag stays "FHSS" because the stream is the
        # same one, and which variant was running is on the mode line above it.
        self._audio_cb_health("FHSS", frames,
                              getattr(config, "FHSS_SAMPLE_RATE", 48000), status, now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            return
        if self._wav_playback_active:
            return
        fhss_rx_while_tx = bool(getattr(config, "FHSS_RX_WHILE_TX", False))
        if (not fhss_rx_while_tx) and (self.FHSS_transmitting or time.time() < self.FHSS_rx_mute_until):
            return
        q = self.FHSS_audio_queue
        if q is None:
            return
        block = indata[:, 0].copy()
        if not np.isfinite(block).all():
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
        if self.signal_polarity_inverted:
            block *= -1.0
        try:
            q.put_nowait(block)
        except (queue.Full, AttributeError):
            # v136: the same silent failure VGR4FSK, IFKP and BS already
            # count: one dropped block shifts the hop grid and the frame in
            # flight is lost.  Keep dropping the OLDEST block, but say so.
            self._fhss_dropped_blocks = getattr(self, "_fhss_dropped_blocks", 0) + 1
            if (self._fhss_dropped_blocks <= 3
                    or self._fhss_dropped_blocks % 10 == 0):
                self._dbg(f"FHSS RX queue overflow: dropped "
                          f"{self._fhss_dropped_blocks} block(s) - a frame in "
                          f"flight cannot decode")
            try:
                q.get_nowait()
            except (queue.Empty, AttributeError):
                pass
            try:
                q.put_nowait(block)
            except (queue.Full, AttributeError):
                pass

    def FHSS_rx_worker(self):
        """RX worker thread for FHSS."""

        while self.FHSS_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.FHSS_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(config.QUEUE_GET_TIMEOUT_S))
            except queue.Empty:
                continue

            if not self.FHSS_running:
                break

            fhss_rx_while_tx = bool(getattr(config, "FHSS_RX_WHILE_TX", False))
            if self.FHSS_transmitting and not fhss_rx_while_tx:
                continue
            modem = self.FHSS_modem
            if modem is None:
                continue

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.FHSS_running:
                    print(f"[FHSS RX Error] {e}")
                continue

            if not txt:
                continue

            now = time.time()
            _fhss_dup = (txt == self.FHSS_last_rx_text and (now - float(self.FHSS_last_rx_ts)) < 4.0)
            # DIAGNOSTIC (no behaviour change): process_buffer returned non-empty
            # text. Shows whether the decoded payload reaches rx_text or is eaten
            # by the 4 s dedup. If this line never appears, the decoded text never
            # came back from the modem (lost upstream of the worker).
            self._dbg(f"FHSS-RXW: process_buffer -> txt={txt[:50]!r} dup={_fhss_dup} "
                      f"-> {'SKIPPED(dedup)' if _fhss_dup else 'sending to rx_text'}")
            if _fhss_dup:
                continue
            self.FHSS_last_rx_text = txt
            self.FHSS_last_rx_ts = now

            self._dbg(f"FHSS RX: '{txt[:120]}'")
            self.set_rx_status("FHSS received")
            self._schedule_fhss_sync_clear()

            self.text_queue.put(("remove_dots", ""))
            self._rxview.emit(txt)

    def _pause_fhss_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "FHSS_running", False):
            return False
        if getattr(self, "FHSS_audio_stream", None) is None:
            return False
        try:
            # v136: a capture process is paused and kept, an in-process
            # stream is closed and the attribute becomes None.
            self.FHSS_audio_stream = self._pause_input(self.FHSS_audio_stream)
        except Exception:
            pass
        self._audio_cb_reset("FHSS")
        self._dbg("FHSS RX stream PAUSED for TX")
        return True

    def _resume_fhss_rx_stream_after_tx(self) -> None:
        if not getattr(self, "FHSS_running", False):
            return
        stream = getattr(self, "FHSS_audio_stream", None)
        if stream is not None and not isinstance(stream, rt_capture.CaptureStream):
            return          # in-process stream still open, as before v136

        def reopen():
            in_dev = self.get_selected_in_device()
            if in_dev is None:
                return None
            fhss_block = int(getattr(self.FHSS_modem, "samples_per_symbol", 3072)) if self.FHSS_modem else 3072
            return self._open_input(
                "FHSS", self.FHSS_audio_callback, in_dev,
                float(getattr(config, "FHSS_SAMPLE_RATE", 48000)), fhss_block,
                config.AUDIO_INPUT_LATENCY)

        # v136: resumes a paused capture process (~0.2 s), reopens a closed
        # in-process stream through reopen().
        self.FHSS_audio_stream = self._resume_input(stream, reopen)
        if self.FHSS_audio_stream is not None:
            self._dbg("FHSS RX stream RESUMED after TX")

    def _pause_olivia_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "Olivia_running", False):
            return False
        if getattr(self, "Olivia_audio_stream", None) is None:
            self._dbg("Olivia RX stream pause: already None")
            return False
        try:
            # v139: a capture process is paused and kept, an in-process
            # stream is closed and the attribute becomes None.
            self.Olivia_audio_stream = self._pause_input(self.Olivia_audio_stream)
            self._audio_cb_reset("Olivia")
            self._dbg("Olivia RX stream PAUSED for TX")
            return True
        except Exception:
            return False

    def _resume_olivia_rx_stream_after_tx(self) -> None:
        if not getattr(self, "Olivia_running", False):
            return
        stream = getattr(self, "Olivia_audio_stream", None)
        if stream is not None and not isinstance(stream, rt_capture.CaptureStream):
            return          # in-process stream still open, as before v139

        def reopen():
            in_dev = self.get_selected_in_device()
            if in_dev is None:
                return None
            olivia_block_size = int(config.OLIVIA_SAMPLE_RATE / config.OLIVIA_BAUD_RATE * config.AUDIO_BLOCK_SYMBOLS)
            return self._open_input(
                "OLIVIA", self.Olivia_audio_callback, in_dev,
                config.OLIVIA_SAMPLE_RATE, olivia_block_size,
                config.AUDIO_INPUT_LATENCY)

        try:
            # v139: resumes a paused capture process (~0.2 s), reopens a closed
            # in-process stream through reopen().
            self.Olivia_audio_stream = self._resume_input(stream, reopen)
        except Exception as e:
            print(f"[Olivia RX Resume Error] {e}")
            return
        if self.Olivia_audio_stream is not None:
            self._dbg("Olivia RX stream RESUMED after TX")

    def _pause_softarq_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "SoftARQ_running", False):
            return False
        if getattr(self, "SoftARQ_audio_stream", None) is None:
            self._dbg("SoftARQ RX stream pause: already None")
            return False
        try:
            self.SoftARQ_audio_stream.stop()
            self.SoftARQ_audio_stream.close()
        except Exception:
            pass
        self.SoftARQ_audio_stream = None
        self._audio_cb_reset("SoftARQ")
        self._dbg("SoftARQ RX stream PAUSED for TX")
        return True

    def _resume_softarq_rx_stream_after_tx(self) -> None:
        if not getattr(self, "SoftARQ_running", False):
            return
        if getattr(self, "SoftARQ_audio_stream", None) is not None:
            return
        in_dev = self.get_selected_in_device()
        if in_dev is None:
            return
        block_size = int(config.SAMPLE_RATE / config.BAUD_RATE * config.AUDIO_BLOCK_SYMBOLS)
        self.SoftARQ_audio_stream = sd.InputStream(
            callback=self.SoftARQ_audio_callback,
            channels=1,
            samplerate=config.SAMPLE_RATE,
            blocksize=block_size,
            device=in_dev,
            dtype='float32',
            latency=config.AUDIO_INPUT_LATENCY,
        )
        self.SoftARQ_audio_stream.start()
        self._dbg("SoftARQ RX stream RESUMED after TX")

    def _pause_bs_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "BS_running", False):
            return False
        if getattr(self, "BS_audio_stream", None) is None:
            self._dbg("BS RX stream pause: already None")
            return False
        try:
            # v135: a capture process is paused and kept, an in-process
            # stream is closed and the attribute becomes None.
            self.BS_audio_stream = self._pause_input(self.BS_audio_stream)
        except Exception:
            pass
        self._audio_cb_reset("BitSchreiber")
        self._dbg("BS RX stream PAUSED for TX")
        return True

    def _resume_bs_rx_stream_after_tx(self) -> None:
        if not getattr(self, "BS_running", False):
            return
        stream = getattr(self, "BS_audio_stream", None)
        if stream is not None and not isinstance(stream, rt_capture.CaptureStream):
            return          # in-process stream still open, as before v135

        def reopen():
            in_dev = self.get_selected_in_device()
            if in_dev is None:
                return None
            bs_block_size = int(getattr(self.BS_modem, "samples_per_pixel", 240)) * 56 if self.BS_modem else 240 * 56
            return self._open_input(
                "BS", self.BS_audio_callback, in_dev,
                float(getattr(config, "BS_SAMPLE_RATE", 48000)), bs_block_size,
                config.AUDIO_INPUT_LATENCY)

        # v135: resumes a paused capture process (~0.2 s), reopens a closed
        # in-process stream through reopen().
        self.BS_audio_stream = self._resume_input(stream, reopen)
        if self.BS_audio_stream is not None:
            self._dbg("BS RX stream RESUMED after TX")

    def start_ifkp(self):
        """Start IFKP+ modem."""
        if self.IFKP_running:
            return
        if not IFKP_AVAILABLE:
            messagebox.showerror("Error", "IFKP modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)
        self._apply_ifkp_fec_config()
        self._cancel_ifkp_sync_clear_job()
        self._ifkp_sync_clear_token += 1
        self._hide_ifkp_psk_badge()
        self._hide_ifkp_relaxed_badge()

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            debug_mode = bool(getattr(config, "IFKP_DEBUG", False))
            self.IFKP_modem = IFKPModem(config_obj=config, debug=debug_mode)
            self.IFKP_protocol = self.IFKP_modem.proto if hasattr(self.IFKP_modem, "proto") else None
            # Apply current GUI CRC-toggle to the freshly-created protocol
            # so the user's "CRC: Off" choice survives a mode restart.
            if self.IFKP_protocol is not None and hasattr(self, "ifkp_crc_enabled"):
                self.IFKP_protocol.crc_check_enabled = bool(self.ifkp_crc_enabled)
            # Route IFKP/PSK internal diagnostics through the shared
            # _debug.log so the operator can inspect what the overlay
            # is doing at run time (timing-offset estimate, soft-bit
            # statistics, decoder source for each frame, post-decode
            # raw BER, etc.).
            try:
                if hasattr(self.IFKP_modem, "set_debug_logger"):
                    self.IFKP_modem.set_debug_logger(self._dbg)
            except Exception:
                pass

            # Wire the PSK signature: install the GUI callback for
            # received signatures, and push the current TX-side
            # signature into the modem so the next transmission carries
            # it.
            try:
                if hasattr(self.IFKP_modem, "set_psk_signature_callback"):
                    self.IFKP_modem.set_psk_signature_callback(
                        self._on_ifkp_psk_signature
                    )
            except Exception:
                pass
            try:
                self._apply_ifkp_signature()
            except Exception:
                pass

            initial_freq = 1500.0
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, 'r') as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                except Exception:
                    pass

            if self.tx_freq_locked:
                self.IFKP_modem.set_center_freq(1500.0)
                self.IFKP_modem.set_rx_freq(1500.0)
                self.IFKP_modem.set_tx_freq(1500.0)
            else:
                self.IFKP_modem.set_center_freq(initial_freq)

            def on_sync_status(synced: bool, score: float, protocol: str = "", freq_hz: float | None = None):
                def update_gui():
                    # Detect the special decode-source labels emitted by
                    # the modem at frame completion.
                    proto_str = str(protocol or "")
                    proto_lc = proto_str.lower()
                    is_psk_recovery = "psk-recovered" in proto_lc
                    is_mfsk_relaxed = "mfsk-relaxed" in proto_lc

                    if synced:
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            sync_text_parts = [f"OK SYNC: {score:.2f}"]
                            protocol_label = proto_str.strip()
                            if protocol_label:
                                up = protocol_label.upper()
                                if up.startswith("OLIVIA"):
                                    protocol_label = ""
                                elif not up.startswith("IFKP"):
                                    protocol_label = f"IFKP/{protocol_label}"
                            if not protocol_label:
                                fec_name = str(getattr(config, "IFKP_FEC_NAME", "") or "").strip().upper()
                                protocol_label = f"IFKP/{fec_name}" if fec_name else "IFKP"
                            sync_text_parts.append(f"[{protocol_label}]")
                            if freq_hz is not None:
                                sync_text_parts.append(f"@{freq_hz:.1f}Hz")
                            # Color the indicator by decode source: PSK
                            # = orange, MFSK-relaxed = amber, otherwise
                            # green.  Operator gets immediate visual cue
                            # of the level of trust in the displayed text.
                            if is_psk_recovery:
                                fg = "#B84F00"  # dark orange
                            elif is_mfsk_relaxed:
                                fg = "#B8860B"  # dark goldenrod (amber)
                            else:
                                fg = "green"
                            self.sync_indicator_label.config(
                                text=" ".join(sync_text_parts),
                                foreground=fg,
                            )
                        self._schedule_ifkp_sync_clear()
                        if is_psk_recovery:
                            # Parse optional "#N" count from the label and show
                            # the persistent PSK badge.
                            count = 1
                            try:
                                for tok in proto_str.split():
                                    if tok.startswith("#"):
                                        count = int(tok[1:])
                                        break
                            except Exception:
                                pass
                            self._show_ifkp_psk_badge(count)
                        elif is_mfsk_relaxed:
                            self._show_ifkp_relaxed_badge()
                    else:
                        self._cancel_ifkp_sync_clear_job()
                        self._ifkp_sync_clear_token += 1
                        if hasattr(self, "sync_indicator_frame"):
                            self._hide_sync_indicator()
                        self.set_rx_status("")
                self.root.after(0, update_gui)

            self.IFKP_modem.set_sync_callback(on_sync_status)

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    if cat_addr_str.startswith("0x") or cat_addr_str.startswith("0X"):
                        cat_address = int(cat_addr_str, 16)
                    else:
                        try:
                            cat_address = int(cat_addr_str, 16)
                        except ValueError:
                            cat_address = int(cat_addr_str, 10)
                except ValueError:
                    cat_address = config.DEFAULT_CAT_ADDR_INT

            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD

            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "PTT" and ptt_port:
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try:
                            self.ptt.close()
                        except Exception:
                            pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
                elif self.ptt and not getattr(self.ptt, 'enabled', False):
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
            elif active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, 'port', None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try:
                            self.cat.close()
                        except Exception:
                            pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
                elif self.cat and not getattr(self.cat, 'enabled', False):
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            else:
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None

            # Dedicated, deeper IFKP RX queue (isolated from the shared
            # AUDIO_QUEUE_MAX_BLOCKS so other modems are unaffected).  A too-
            # shallow queue drops blocks when the worker briefly lags, and one
            # dropped block = one lost symbol = corrupted (differential) frame.
            self._ifkp_dropped_blocks = 0
            ifkp_queue_blocks = int(getattr(config, "IFKP_AUDIO_QUEUE_MAX_BLOCKS",
                                            config.AUDIO_QUEUE_MAX_BLOCKS))
            self.IFKP_audio_queue = queue.Queue(maxsize=ifkp_queue_blocks)
            self.IFKP_transmitting = False
            self.IFKP_rx_mute_until = 0.0

            ifkp_block_size = int(getattr(self.IFKP_modem, "samples_per_symbol", 3072))
            # v127: through the shared opener (rt_capture's process when IFKP
            # is named in config.AUDIO_CAPTURE_PROCESS_MODES, else the
            # in-process stream as before).  IFKP keeps its input open while
            # it transmits (the callback discards), so there is no pause/resume.
            self.IFKP_audio_stream = self._open_input(
                "IFKP", self.IFKP_audio_callback, in_dev,
                float(getattr(config, "IFKP_SAMPLE_RATE", 48000)), ifkp_block_size,
                config.AUDIO_INPUT_LATENCY)

            self.IFKP_running = True
            self.IFKP_rx_thread = threading.Thread(target=self.IFKP_rx_worker, daemon=True)
            self.IFKP_rx_thread.start()

            psk_tx = bool(getattr(config, "IFKP_PSK_OVERLAY_TX", False))
            psk_rx = bool(getattr(config, "IFKP_PSK_OVERLAY_RX", True))
            psk_mod = getattr(config, "IFKP_PSK_FEC_MODULE", None) or "(none)"
            psk_kw = getattr(config, "IFKP_PSK_FEC_KWARGS", {}) or {}
            psk_rate = ""
            if isinstance(psk_kw, dict) and "rate_num" in psk_kw and "rate_den" in psk_kw:
                psk_rate = f" rate={psk_kw['rate_num']}/{psk_kw['rate_den']}"
            self._dbg(
                f"IFKP start: in_dev={in_dev} "
                f"sr={getattr(config,'IFKP_SAMPLE_RATE',48000)} "
                f"FEC={self.ifkp_fec_var.get() if hasattr(self,'ifkp_fec_var') else '?'} "
                f"PSK_TX={'ON' if psk_tx else 'OFF'} "
                f"PSK_RX={'ON' if psk_rx else 'OFF'} "
                f"PSK_FEC={psk_mod}{psk_rate}"
            )
            if not psk_tx:
                self._dbg(
                    "IFKP start: NOTE - PSK_TX is OFF, your transmissions "
                    "will be plain MFSK (legacy-compatible).  Set "
                    "IFKP_PSK_OVERLAY_TX=True in config.py to add the "
                    "DBPSK redundancy overlay (still legacy-compatible)."
                )
            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("IFKP running")
            self._update_mode_summary()

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            error_msg = f"Could not start IFKP: {e}\n\nDetails:\n{traceback.format_exc()}"
            messagebox.showerror("Error", error_msg)
            self.stop_ifkp()

    def stop_ifkp(self):
        """Stop IFKP+ modem."""
        self._cancel_ifkp_sync_clear_job()
        self._ifkp_sync_clear_token += 1
        self._hide_ifkp_psk_badge()
        self._hide_ifkp_relaxed_badge()
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping IFKP...")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.set_rx_status("")
        self.root.update_idletasks()

        was_running = self.IFKP_running
        self.IFKP_running = False
        if not was_running and not self.IFKP_modem:
            self.status_var.set("Stopped")
            return

        try:
            self._release_input("IFKP", self.IFKP_audio_stream)   # v127
        except Exception:
            pass
        self.IFKP_audio_stream = None

        if self.IFKP_rx_thread and self.IFKP_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("IFKP", {}).get("rx_join_timeout", 0.5)
            self.IFKP_rx_thread.join(timeout=float(_jt))

        if self.IFKP_modem is not None:
            try:
                self.IFKP_modem._reset()
                self._dbg("IFKP modem reset on stop")
            except Exception:
                pass
        self.IFKP_modem = None
        self.IFKP_protocol = None
        old_q = self.IFKP_audio_queue
        self.IFKP_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass
        self.IFKP_transmitting = False
        self.IFKP_rx_mute_until = 0.0

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._update_mode_summary()

    _ifkp_rsid_feed_count = 0

    def IFKP_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for IFKP+.

        v127: with IFKP in config.AUDIO_CAPTURE_PROCESS_MODES this runs on
        rt_capture's reader thread with now = the capture process's clock
        (see VGR4FSK_audio_callback); otherwise PortAudio calls it, now=None.
        """
        # IFKP kept its own overflow counter - the same fault,
        # found separately, reported in its own wording.  Two spellings of one
        # measurement is what made the fleet sweep unreadable, so the count is
        # the shared helper's now and IFKP gains the gap timing it never had.
        self._audio_cb_health("IFKP", frames,
                              getattr(config, "IFKP_SAMPLE_RATE", 48000), status,
                              now=now)
        self._wav_record_tap(indata)
        self._ifkp_rsid_feed_count += 1
        if self._ifkp_rsid_feed_count == 1:
            self._dbg(f"IFKP audio cb FIRST: rsid_receiver={self._rsid_receiver is not None} enabled={self.rsid_enabled}")
        elif self._ifkp_rsid_feed_count % 500 == 0:
            rr = self._rsid_receiver
            running = getattr(rr, '_running', '?') if rr else 'None'
            qsize = rr._queue.qsize() if rr and hasattr(rr, '_queue') else '?'
            self._dbg(f"IFKP audio cb #{self._ifkp_rsid_feed_count}: rsid_running={running} qsize={qsize}")
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            return
        if self._wav_playback_active:
            return
        ifkp_rx_while_tx = bool(getattr(config, "IFKP_RX_WHILE_TX", True))
        if (not ifkp_rx_while_tx) and (self.IFKP_transmitting or time.time() < self.IFKP_rx_mute_until):
            return
        if self.IFKP_audio_queue is None:
            return
        block = indata[:, 0].copy()
        if self.signal_polarity_inverted:
            block *= -1.0
        try:
            self.IFKP_audio_queue.put_nowait(block)
        except queue.Full:
            # Queue overflow: the RX worker fell behind real time and we are
            # forced to drop the OLDEST block.  Each block is one full symbol,
            # so a drop shifts every later symbol by one position and breaks
            # the (differential) decode -> CRC fail.  Count + log drops so this
            # silent failure mode is visible in the debug log.
            self._ifkp_dropped_blocks = getattr(self, "_ifkp_dropped_blocks", 0) + 1
            try:
                _ = self.IFKP_audio_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.IFKP_audio_queue.put_nowait(block)
            except queue.Full:
                pass
            if self._ifkp_dropped_blocks == 1 or self._ifkp_dropped_blocks % 10 == 0:
                self._dbg(
                    f"IFKP RX WARNING: audio queue overflow, dropped block "
                    f"#{self._ifkp_dropped_blocks} (RX worker behind real time "
                    f"-> symbol slip -> likely CRC fail)"
                )

    def IFKP_rx_worker(self):
        """RX worker thread for IFKP+."""

        # Live per-block cost meter.  A failed live test measured this
        # worker consuming ~0.18x
        # real time on radio noise while the SAME acquisition scan costs 0.22x
        # real time offline (~25x gap, root unknown).  Wall time vs CPU time
        # (time.thread_time) per process_buffer call separates "the code got
        # slower live" (cpu ~= wall, both high) from "the thread is starved of
        # CPU/GIL" (wall >> cpu).  One _dbg line per ~5 s; the measurement
        # itself is two clock reads per block (~us), far below the 64 ms
        # block budget.
        _prof_win_t0 = time.perf_counter()
        _prof_n = 0
        _prof_wall = 0.0
        _prof_cpu = 0.0
        _prof_wall_max = 0.0

        while self.IFKP_running:
            # While the RSID handler holds _rsid_buffering, WAIT
            # without consuming.  The old check sat AFTER queue.get(), so in
            # the ~40 ms buffering window at an RSID re-detection this loop
            # drained and DISCARDED the queue's whole backlog — up to 600
            # blocks (38 s) when the worker was behind real time, including
            # the preamble of the transmission being detected (measured:
            # the 260-char message then never acquired, NEAR-MISS forever).
            # Waiting here keeps the backlog; the buffered window audio is
            # replayed behind it in order by _replay_rsid_switch_buffer.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                if self.IFKP_audio_queue is None:
                    time.sleep(0.1)
                    continue
                block = self.IFKP_audio_queue.get(timeout=float(config.QUEUE_GET_TIMEOUT_S))
            except queue.Empty:
                continue

            ifkp_rx_while_tx = bool(getattr(config, "IFKP_RX_WHILE_TX", True))
            if self.IFKP_transmitting and not ifkp_rx_while_tx:
                continue
            if self.IFKP_modem is None:
                continue

            try:
                _prof_t1 = time.perf_counter()
                _prof_c1 = time.thread_time()
                txt = self.IFKP_modem.process_buffer(block)
                _prof_dt = time.perf_counter() - _prof_t1
                _prof_n += 1
                _prof_wall += _prof_dt
                _prof_cpu += time.thread_time() - _prof_c1
                if _prof_dt > _prof_wall_max:
                    _prof_wall_max = _prof_dt
                _prof_now = time.perf_counter()
                if _prof_now - _prof_win_t0 >= 5.0:
                    try:
                        _prof_q = (self.IFKP_audio_queue.qsize()
                                   if self.IFKP_audio_queue is not None else -1)
                    except Exception:
                        _prof_q = -1
                    self._dbg(
                        f"IFKP RX PROF: {_prof_n} blocks in "
                        f"{_prof_now - _prof_win_t0:.1f}s "
                        f"wall avg={1000.0 * _prof_wall / _prof_n:.1f}ms "
                        f"max={1000.0 * _prof_wall_max:.1f}ms "
                        f"cpu avg={1000.0 * _prof_cpu / _prof_n:.1f}ms "
                        f"queue={_prof_q} "
                        f"dropped={getattr(self, '_ifkp_dropped_blocks', 0)}"
                    )
                    _prof_win_t0 = _prof_now
                    _prof_n = 0
                    _prof_wall = 0.0
                    _prof_cpu = 0.0
                    _prof_wall_max = 0.0
            except Exception as e:
                print(f"[IFKP RX Error] {e}")
                continue

            if not txt:
                continue

            now = time.time()
            dedup_window = float(getattr(config, "IFKP_RX_DEDUP_WINDOW_S", 4.0) or 4.0)
            is_full_frame_msg = txt.endswith("\n")
            if is_full_frame_msg:
                if txt == self.IFKP_last_rx_text and (now - float(self.IFKP_last_rx_ts)) < dedup_window:
                    continue
                self.IFKP_last_rx_text = txt
                self.IFKP_last_rx_ts = now

            self.set_rx_status("IFKP received")
            self._schedule_ifkp_sync_clear()

            self._dbg(f"IFKP RX: '{txt[:120]}'")
            if not is_full_frame_msg:
                # v160: the modem's live preview is back (incremental, one
                # FEC block at a time) - partial text of the frame being
                # received, shown in blue until the whole frame replaces it.
                self._rxview.emit(txt, replace="preview")
            else:
                out = txt
                if bool(getattr(config, "IFKP_TIMESTAMP_ENABLE", False)):
                    from datetime import datetime
                    lines = [ln for ln in txt.splitlines() if ln.strip()]
                    if lines:
                        ts = datetime.now().strftime("[%H:%M:%S] ")
                        out = "\n".join(ts + ln for ln in lines) + "\n"
                self._rxview.emit(out, replace="preview_final")

    # ------------------------------------------------------------------
    # BitSchreiber (Hellschreiber-inspired OOK)
    # ------------------------------------------------------------------

    def start_bs(self):
        """Start BitSchreiber OOK modem."""
        if self.BS_running:
            return
        if not BS_AVAILABLE:
            messagebox.showerror("Error", "BitSchreiber modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            debug_mode = self.SoftARQ_debug_var.get() if hasattr(self, 'SoftARQ_debug_var') else False
            self.BS_modem = BSModem(config_obj=config, debug=debug_mode)
            self.BS_protocol = self.BS_modem.proto if hasattr(self.BS_modem, "proto") else None
            fec_type = self.bs_fec_var.get() if hasattr(self, "bs_fec_var") else "OOK"
            if self.BS_protocol is not None:
                self.BS_protocol.crc_check_enabled = self.bs_crc_enabled
                self.BS_protocol.fec_type = fec_type
            if hasattr(self.BS_modem, "_rx"):
                self.BS_modem._rx.crc_check_enabled = False

            self._cancel_bs_sync_clear_job()
            self._bs_sync_clear_token += 1

            initial_freq = float(getattr(config, "BS_CENTER_FREQ", 1500.0))
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, 'r') as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                except Exception:
                    pass

            bs_default_freq = float(getattr(config, "BS_CENTER_FREQ", 1500.0))
            if self.tx_freq_locked:
                self.BS_modem.set_rx_freq(bs_default_freq)
                self.BS_modem.set_tx_freq(bs_default_freq)
            else:
                self.BS_modem.set_center_freq(initial_freq)

            _bs_dot_state = {"active": False}

            def on_sync_status(synced: bool, score: float, protocol: str = "", freq_hz: float | None = None):
                def update_gui():
                    if synced:
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            sync_text_parts = [f"OK SYNC: {score:.2f}"]
                            if protocol:
                                sync_text_parts.append(f"[{protocol}]")
                            if freq_hz is not None:
                                sync_text_parts.append(f"@{freq_hz:.1f}Hz")
                            self.sync_indicator_label.config(
                                text=" ".join(sync_text_parts),
                                foreground="green",
                            )
                        self._schedule_bs_sync_clear()
                        if not _bs_dot_state["active"]:
                            _bs_dot_state["active"] = True
                            self._rxview.emit("\n")
                        self.text_queue.put(("dots", "."))
                    else:
                        if _bs_dot_state["active"]:
                            _bs_dot_state["active"] = False
                            self.text_queue.put(("remove_dots", ""))
                        self._cancel_bs_sync_clear_job()
                        self._bs_sync_clear_token += 1
                        if hasattr(self, "sync_indicator_frame"):
                            self._hide_sync_indicator()
                        self.set_rx_status("")
                self.root.after(0, update_gui)

            self.BS_modem.set_sync_callback(on_sync_status)

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    if cat_addr_str.startswith("0x") or cat_addr_str.startswith("0X"):
                        cat_address = int(cat_addr_str, 16)
                    else:
                        try:
                            cat_address = int(cat_addr_str, 16)
                        except ValueError:
                            cat_address = int(cat_addr_str, 10)
                except ValueError:
                    cat_address = config.DEFAULT_CAT_ADDR_INT

            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD

            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "PTT" and ptt_port:
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try:
                            self.ptt.close()
                        except Exception:
                            pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
            elif active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, 'port', None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try:
                            self.cat.close()
                        except Exception:
                            pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            else:
                if self.ptt:
                    try:
                        self.ptt.close()
                    except Exception:
                        pass
                    self.ptt = None
                if self.cat:
                    try:
                        self.cat.close()
                    except Exception:
                        pass
                    self.cat = None

            self._bs_dropped_blocks = 0
            self.BS_audio_queue = queue.Queue(maxsize=int(getattr(
                config, "BS_AUDIO_QUEUE_MAX_BLOCKS", 600)))
            self.BS_transmitting = False
            self.BS_rx_mute_until = 0.0

            bs_block_size = int(getattr(self.BS_modem, "samples_per_pixel", 240)) * 56
            # v135: through the shared opener (rt_capture's process when BS
            # is named in config.AUDIO_CAPTURE_PROCESS_MODES, else the
            # in-process stream as before).
            self.BS_audio_stream = self._open_input(
                "BS", self.BS_audio_callback, in_dev,
                float(getattr(config, "BS_SAMPLE_RATE", 48000)), bs_block_size,
                config.AUDIO_INPUT_LATENCY)

            self.BS_running = True
            self.BS_rx_thread = threading.Thread(target=self.BS_rx_worker, daemon=True)
            self.BS_rx_thread.start()

            self._dbg(f"BS start: in_dev={in_dev} sr={getattr(config,'BS_SAMPLE_RATE',48000)} FEC={self.bs_fec_var.get() if hasattr(self,'bs_fec_var') else '?'}")
            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("BitSchreiber running")
            self._update_mode_summary()

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            error_msg = f"Could not start BitSchreiber: {e}\n\nDetails:\n{traceback.format_exc()}"
            messagebox.showerror("Error", error_msg)
            self.stop_bs()

    def stop_bs(self):
        """Stop BitSchreiber OOK modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping BitSchreiber...")
        self._cancel_bs_sync_clear_job()
        self._bs_sync_clear_token += 1
        self.set_rx_status("")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.BS_running
        self.BS_running = False
        if not was_running and not self.BS_modem:
            self.status_var.set("Stopped")
            return

        try:
            # v135: closes an in-process stream; keeps a capture process
            # paused for the next start_bs (on_closing ends it).
            self._release_input("BS", self.BS_audio_stream)
        except Exception:
            pass
        self.BS_audio_stream = None

        if self.BS_modem is not None:
            try:
                self.BS_modem._reset()
                self._dbg("BitSchreiber modem reset on stop")
            except Exception:
                pass
        self.BS_modem = None
        self.BS_protocol = None
        old_q = self.BS_audio_queue
        self.BS_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.BS_rx_thread and self.BS_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("BITSCHREIBER", {}).get("rx_join_timeout", 0.5)
            self.BS_rx_thread.join(timeout=float(_jt))
        self.BS_transmitting = False
        self.BS_rx_mute_until = 0.0

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._update_mode_summary()

    def BS_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for BitSchreiber."""
        self._audio_cb_health("BitSchreiber", frames,
                              getattr(config, "BS_SAMPLE_RATE", 48000), status, now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            return
        if self._wav_playback_active:
            return
        bs_rx_while_tx = bool(getattr(config, "BS_RX_WHILE_TX", False))
        if (not bs_rx_while_tx) and (self.BS_transmitting or time.time() < self.BS_rx_mute_until):
            return
        q = self.BS_audio_queue
        if q is None:
            return
        block = indata[:, 0].copy()
        if not np.isfinite(block).all():
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
        if self.signal_polarity_inverted:
            block *= -1.0
        try:
            q.put_nowait(block)
        except (queue.Full, AttributeError):
            # Same silent failure VGR4FSK and IFKP already count: one dropped
            # block shifts the Manchester grid and no FEC can undo the rest
            # of the frame.  Keep dropping the OLDEST block, but say so.
            self._bs_dropped_blocks = getattr(self, "_bs_dropped_blocks", 0) + 1
            if (self._bs_dropped_blocks <= 3
                    or self._bs_dropped_blocks % 10 == 0):
                self._dbg(f"BS RX queue overflow: dropped "
                          f"{self._bs_dropped_blocks} block(s) - a frame in "
                          f"flight cannot decode")
            try:
                q.get_nowait()
            except (queue.Empty, AttributeError):
                pass
            try:
                q.put_nowait(block)
            except (queue.Full, AttributeError):
                pass

    def BS_rx_worker(self):
        """RX worker thread for BitSchreiber."""

        while self.BS_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.BS_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(config.QUEUE_GET_TIMEOUT_S))
            except queue.Empty:
                continue

            if not self.BS_running:
                break

            bs_rx_while_tx = bool(getattr(config, "BS_RX_WHILE_TX", False))
            if self.BS_transmitting and not bs_rx_while_tx:
                continue
            modem = self.BS_modem
            if modem is None:
                continue

            chunks = [block]
            try:
                while q is not None:
                    extra = q.get_nowait()
                    chunks.append(extra)
            except (queue.Empty, AttributeError, Exception):
                pass
            if len(chunks) > 1:
                block = np.concatenate(chunks)

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.BS_running:
                    print(f"[BitSchreiber RX Error] {e}")
                continue

            if not txt:
                continue

            now = time.time()
            dedup_window = float(getattr(config, "BS_RX_DEDUP_WINDOW_S", 2.0) or 2.0)
            if txt == self.BS_last_rx_text and (now - float(self.BS_last_rx_ts)) < dedup_window:
                continue
            self.BS_last_rx_text = txt
            self.BS_last_rx_ts = now

            self._dbg(f"BS RX: '{txt[:120]}'")
            self.set_rx_status("BitSchreiber received")
            self._schedule_bs_sync_clear()

            self.text_queue.put(("remove_dots", ""))
            if bool(getattr(config, "BS_TIMESTAMP_ENABLE", False)):
                from datetime import datetime
                lines = [ln for ln in txt.splitlines() if ln.strip()]
                if lines:
                    ts = datetime.now().strftime("[%H:%M:%S] ")
                    self._rxview.emit("\n".join(ts + ln for ln in lines))
            else:
                self._rxview.emit(txt)

    def reset_bs_sync_manual(self) -> None:
        """Manual reset for BitSchreiber sync state."""
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "BITSCHREIBER":
            return
        if not self.BS_running or not self.BS_modem:
            return
        if self.BS_audio_queue is not None:
            try:
                while True:
                    self.BS_audio_queue.get_nowait()
            except queue.Empty:
                pass
        self.BS_modem._reset()
        self.BS_last_rx_text = ""
        self.BS_last_rx_ts = 0.0
        self._cancel_bs_sync_clear_job()
        self._bs_sync_clear_token += 1
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def _schedule_bs_sync_clear(self) -> None:
        hold_s = float(getattr(config, "BS_RX_SYNC_HOLD_S", 5.0) or 5.0)

        def _arm():
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                fec_name = str(getattr(config, "BS_FEC_TYPE", "") or "").strip().upper()
                label = f"BS/{fec_name}" if fec_name else "BS"
                cur_text = self.sync_indicator_label.cget("text") if hasattr(self, "sync_indicator_label") else ""
                if not cur_text.startswith("OK SYNC"):
                    self.sync_indicator_label.config(
                        text=f"OK SYNC [{label}]", foreground="green")
            self._cancel_bs_sync_clear_job()
            self._bs_sync_clear_token += 1
            token = self._bs_sync_clear_token

            def _clear():
                self._bs_sync_clear_job = None
                if token != self._bs_sync_clear_token:
                    return
                self._clear_bs_sync_if_stale(token)

            self._bs_sync_clear_job = self.root.after(int(hold_s * 1000), _clear)

        if hasattr(self, "root") and self.root:
            self.root.after(0, _arm)

    def _cancel_bs_sync_clear_job(self) -> None:
        if self._bs_sync_clear_job is not None:
            try:
                self.root.after_cancel(self._bs_sync_clear_job)
            except Exception:
                pass
            self._bs_sync_clear_job = None

    def _clear_bs_sync_if_stale(self, token: int) -> None:
        if token != self._bs_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "BITSCHREIBER":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    # ------------------------------------------------------------------
    #  Rattlegram COFDM modem
    # ------------------------------------------------------------------

    def start_rattlegram(self):
        """Start Rattlegram COFDM modem."""
        if self.RATTLEGRAM_running:
            return
        if not RATTLEGRAM_AVAILABLE:
            messagebox.showerror("Error", "Rattlegram modules are not available.\nCheck that rattlegram_modem.py exists.")
            return

        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()
        self.start_stop_button.config(text="Stop", state=tk.NORMAL)
        self.send_button.config(state=tk.NORMAL)
        self.status_var.set("Starting Rattlegram...")
        self.root.update_idletasks()

        try:
            from rattlegram_modem import RattlegramModem
            from rattlegram_protocol import RattlegramProtocol

            self.RATTLEGRAM_modem = RattlegramModem(config)
            self.RATTLEGRAM_protocol = RattlegramProtocol()
            self.RATTLEGRAM_modem.crc_check_enabled = self.rattlegram_crc_enabled
            self.RATTLEGRAM_modem.soft_combine = self.rattlegram_combine_enabled
            if hasattr(self, 'callsign_var'):
                cs = self.callsign_var.get().strip()
                if cs:
                    self.RATTLEGRAM_modem._call_sign = cs

            # Rattlegram ignores the waterfall click frequency: the COFDM
            # decoder (ours and the Rattlegram app) only locks on a coarse
            # carrier grid, and RX is wideband so retuning has no purpose.
            initial_freq = float(getattr(config, "RATTLEGRAM_CENTER_FREQ", 1500.0))
            self.RATTLEGRAM_modem.set_center_freq(initial_freq)
            self.RATTLEGRAM_modem.set_sync_callback(self.on_rattlegram_sync_status)
            self.RATTLEGRAM_modem.debug = bool(
                getattr(self, 'SoftARQ_debug_var', None)
                and self.SoftARQ_debug_var.get()
            )

            cat_port = self.cat_port_var.get() if hasattr(self, 'cat_port_var') else ""
            if cat_port and cat_port != "None":
                try:
                    from cat_control import CatControl
                    cat_baud = int(self.cat_baud_var.get()) if hasattr(self, 'cat_baud_var') else config.DEFAULT_CAT_BAUD
                    cat_addr = int(self.cat_addr_var.get(), 16) if hasattr(self, 'cat_addr_var') else config.DEFAULT_CAT_ADDR_INT
                    if not self.cat:
                        self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_addr)
                except Exception:
                    pass

            ptt_port = self.ptt_port_var.get() if hasattr(self, 'ptt_port_var') else ""
            if ptt_port and ptt_port != "None":
                try:
                    from com_ptt import ComPttControl
                    ptt_baud = int(self.ptt_baud_var.get()) if hasattr(self, 'ptt_baud_var') else config.DEFAULT_PTT_BAUD
                    ptt_line = self.ptt_line_var.get() if hasattr(self, 'ptt_line_var') else config.DEFAULT_PTT_LINE
                    ptt_invert = bool(getattr(self, 'ptt_invert_var', None) and self.ptt_invert_var.get())
                    if not self.ptt:
                        self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
                except Exception:
                    pass

            self._rattlegram_dropped_blocks = 0   # step 6: counted drops, queue size unchanged
            self.RATTLEGRAM_audio_queue = queue.Queue(maxsize=int(config.AUDIO_QUEUE_MAX_BLOCKS))
            self.RATTLEGRAM_transmitting = False
            self.RATTLEGRAM_rx_mute_until = 0.0

            in_dev = self.get_selected_in_device()
            rattlegram_block = int(getattr(self.RATTLEGRAM_modem, "samples_per_symbol", 8640))
            self.RATTLEGRAM_audio_stream = sd.InputStream(
                callback=self.RATTLEGRAM_audio_callback,
                channels=1,
                samplerate=float(getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000)),
                blocksize=rattlegram_block,
                device=in_dev,
                dtype='float32',
                latency=config.AUDIO_INPUT_LATENCY,
            )
            self.RATTLEGRAM_audio_stream.start()

            self.RATTLEGRAM_running = True
            self.RATTLEGRAM_rx_thread = threading.Thread(target=self.RATTLEGRAM_rx_worker, daemon=True)
            self.RATTLEGRAM_rx_thread.start()

            self.status_var.set("Rattlegram Running")
            self._write_waterfall_offset()
            self._update_mode_summary()

        except Exception as e:
            import traceback
            messagebox.showerror("Error", f"Could not start Rattlegram: {e}\n\n{traceback.format_exc()}")
            self.stop_rattlegram()

    def stop_rattlegram(self):
        """Stop Rattlegram COFDM modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping Rattlegram...")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.RATTLEGRAM_running
        self.RATTLEGRAM_running = False
        if not was_running and not self.RATTLEGRAM_modem:
            self.status_var.set("Stopped")
            return

        try:
            if self.RATTLEGRAM_audio_stream:
                self.RATTLEGRAM_audio_stream.stop()
                self.RATTLEGRAM_audio_stream.close()
        except Exception:
            pass
        self.RATTLEGRAM_audio_stream = None

        if self.RATTLEGRAM_modem is not None:
            try:
                self.RATTLEGRAM_modem._reset()
                self._dbg("Rattlegram modem reset on stop")
            except Exception:
                pass
        self.RATTLEGRAM_modem = None
        self.RATTLEGRAM_protocol = None
        old_q = self.RATTLEGRAM_audio_queue
        self.RATTLEGRAM_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.RATTLEGRAM_rx_thread and self.RATTLEGRAM_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("RATTLEGRAM", {}).get("rx_join_timeout", 0.5)
            self.RATTLEGRAM_rx_thread.join(timeout=float(_jt))
        self.RATTLEGRAM_transmitting = False

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RGHF_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._write_waterfall_offset()
        self._update_mode_summary()
        self.set_rx_status("")

    def RATTLEGRAM_audio_callback(self, indata, frames, time_info, status):
        """Audio callback for Rattlegram."""
        self._audio_cb_health("Rattlegram", frames,
                              getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000), status)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._wav_playback_active:
            return
        rattlegram_rx_while_tx = bool(getattr(config, "RATTLEGRAM_RX_WHILE_TX", False))
        if (not rattlegram_rx_while_tx) and (self.RATTLEGRAM_transmitting or time.time() < self.RATTLEGRAM_rx_mute_until):
            return
        q = self.RATTLEGRAM_audio_queue
        if q is None:
            return
        try:
            mono = indata[:, 0].copy()
            if not q.full():
                q.put_nowait(mono)
            else:
                # Step 6: receive-side count and log only; the NEWEST block is
                # still discarded as before (no change to what the modem gets).
                self._rattlegram_dropped_blocks = getattr(self, "_rattlegram_dropped_blocks", 0) + 1
                self._dbg(f"Rattlegram RX queue overflow: dropped {self._rattlegram_dropped_blocks} "
                          f"block(s) (queue {q.maxsize}) - the newest block is discarded")
        except Exception:
            pass

    def RATTLEGRAM_rx_worker(self):
        """RX worker thread for Rattlegram."""

        while self.RATTLEGRAM_running:
            try:
                q = self.RATTLEGRAM_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(getattr(config, "QUEUE_GET_TIMEOUT_S", 0.1)))
            except queue.Empty:
                continue

            if not self.RATTLEGRAM_running:
                break

            modem = self.RATTLEGRAM_modem
            if modem is None:
                continue

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.RATTLEGRAM_running:
                    print(f"[Rattlegram RX Error] {e}")
                    import traceback; traceback.print_exc()
                continue

            if txt:
                ts_enable = bool(getattr(config, "RATTLEGRAM_TIMESTAMP_ENABLE", False))
                if ts_enable:
                    import datetime
                    ts = datetime.datetime.now().strftime("[%H:%M:%S] ")
                    txt = ts + txt
                self._rxview.emit(f"\n{txt}\n")

    def on_rattlegram_sync_status(self, synced, score, protocol="RATTLEGRAM", freq_hz=None):
        """Sync callback for Rattlegram modem."""
        if not self.RATTLEGRAM_running or not self.RATTLEGRAM_modem:
            return
        if synced:
            self._schedule_rattlegram_sync_clear()
        else:
            pass

    def _schedule_rattlegram_sync_clear(self) -> None:
        hold_s = float(getattr(config, "RATTLEGRAM_RX_SYNC_HOLD_S", 8.0) or 8.0)

        def _arm():
            try:
                current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            except Exception:
                current = ""
            if current != "RATTLEGRAM":
                return
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                cur_text = self.sync_indicator_label.cget("text") if hasattr(self, "sync_indicator_label") else ""
                if not cur_text.startswith("OK SYNC"):
                    self.sync_indicator_label.config(
                        text="OK SYNC [RATTLEGRAM]", foreground="green")
            self.set_rx_status("Rattlegram: RATTLEGRAM")
            self._cancel_rattlegram_sync_clear_job()
            self._rattlegram_sync_clear_token += 1
            token = self._rattlegram_sync_clear_token

            def _clear():
                self._rattlegram_sync_clear_job = None
                if token != self._rattlegram_sync_clear_token:
                    return
                self._clear_rattlegram_sync_if_stale(token)

            self._rattlegram_sync_clear_job = self.root.after(int(hold_s * 1000), _clear)

        if hasattr(self, "root") and self.root:
            self.root.after(0, _arm)

    def _cancel_rattlegram_sync_clear_job(self) -> None:
        if self._rattlegram_sync_clear_job is not None:
            try:
                self.root.after_cancel(self._rattlegram_sync_clear_job)
            except Exception:
                pass
            self._rattlegram_sync_clear_job = None

    def _clear_rattlegram_sync_if_stale(self, token: int) -> None:
        if token != self._rattlegram_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "RATTLEGRAM":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    # ------------------------------------------------------------------
    #  Rattlegram-HF (RGHF) COFDM modem
    # ------------------------------------------------------------------

    def start_rghf(self):
        """Start Rattlegram-HF COFDM modem."""
        if self.RGHF_running:
            return
        if not RGHF_AVAILABLE:
            messagebox.showerror("Error", "Rattlegram-HF modules are not available.\nCheck that rghf_modem.py exists.")
            return

        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()
        self.start_stop_button.config(text="Stop", state=tk.NORMAL)
        self.send_button.config(state=tk.NORMAL)
        self.status_var.set("Starting Rattlegram-HF...")
        self.root.update_idletasks()

        try:
            from rghf_modem import RGHFModem
            from rghf_protocol import RGHFProtocol

            self.RGHF_modem = RGHFModem(config)
            self.RGHF_protocol = RGHFProtocol()
            self.RGHF_modem.crc_check_enabled = self.rghf_crc_enabled
            self.RGHF_modem.soft_combine = self.rghf_combine_enabled
            if hasattr(self, 'callsign_var'):
                cs = self.callsign_var.get().strip()
                if cs:
                    self.RGHF_modem._call_sign = cs

            # Same as Rattlegram: the COFDM decoder locks on a coarse carrier
            # grid and RX is wideband, so a waterfall click must not retune TX.
            initial_freq = float(getattr(config, "RGHF_CENTER_FREQ", 1500.0))
            self.RGHF_modem.set_center_freq(initial_freq)
            self.RGHF_modem.set_sync_callback(self.on_rghf_sync_status)
            self.RGHF_modem.debug = bool(
                getattr(self, 'SoftARQ_debug_var', None)
                and self.SoftARQ_debug_var.get()
            )

            cat_port = self.cat_port_var.get() if hasattr(self, 'cat_port_var') else ""
            if cat_port and cat_port != "None":
                try:
                    from cat_control import CatControl
                    cat_baud = int(self.cat_baud_var.get()) if hasattr(self, 'cat_baud_var') else config.DEFAULT_CAT_BAUD
                    cat_addr = int(self.cat_addr_var.get(), 16) if hasattr(self, 'cat_addr_var') else config.DEFAULT_CAT_ADDR_INT
                    if not self.cat:
                        self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_addr)
                except Exception:
                    pass

            ptt_port = self.ptt_port_var.get() if hasattr(self, 'ptt_port_var') else ""
            if ptt_port and ptt_port != "None":
                try:
                    from com_ptt import ComPttControl
                    ptt_baud = int(self.ptt_baud_var.get()) if hasattr(self, 'ptt_baud_var') else config.DEFAULT_PTT_BAUD
                    ptt_line = self.ptt_line_var.get() if hasattr(self, 'ptt_line_var') else config.DEFAULT_PTT_LINE
                    ptt_invert = bool(getattr(self, 'ptt_invert_var', None) and self.ptt_invert_var.get())
                    if not self.ptt:
                        self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)
                except Exception:
                    pass

            self._rghf_dropped_blocks = 0   # step 6: counted drops, queue size unchanged
            self.RGHF_audio_queue = queue.Queue(maxsize=int(config.AUDIO_QUEUE_MAX_BLOCKS))
            self.RGHF_transmitting = False
            self.RGHF_rx_mute_until = 0.0

            in_dev = self.get_selected_in_device()
            rghf_block = int(getattr(self.RGHF_modem, "samples_per_symbol", 8640))
            # v142: through the shared opener (rt_capture's process when RGHF
            # is named in config.AUDIO_CAPTURE_PROCESS_MODES, else the
            # in-process stream as before).  RGHF keeps its input open while
            # it transmits (the callback discards), so there is no pause/resume.
            self.RGHF_audio_stream = self._open_input(
                "RGHF", self.RGHF_audio_callback, in_dev,
                float(getattr(config, "RGHF_SAMPLE_RATE", 48000)), rghf_block,
                config.AUDIO_INPUT_LATENCY)

            self.RGHF_running = True
            self.RGHF_rx_thread = threading.Thread(target=self.RGHF_rx_worker, daemon=True)
            self.RGHF_rx_thread.start()

            self.status_var.set("Rattlegram-HF Running")
            self._write_waterfall_offset()
            self._update_mode_summary()

        except Exception as e:
            import traceback
            messagebox.showerror("Error", f"Could not start Rattlegram-HF: {e}\n\n{traceback.format_exc()}")
            self.stop_rghf()

    def stop_rghf(self):
        """Stop Rattlegram-HF COFDM modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping Rattlegram-HF...")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.RGHF_running
        self.RGHF_running = False
        if not was_running and not self.RGHF_modem:
            self.status_var.set("Stopped")
            return

        try:
            self._release_input("RGHF", self.RGHF_audio_stream)   # v142
        except Exception:
            pass
        self.RGHF_audio_stream = None

        if self.RGHF_modem is not None:
            try:
                self.RGHF_modem._reset()
                self._dbg("Rattlegram-HF modem reset on stop")
            except Exception:
                pass
        self.RGHF_modem = None
        self.RGHF_protocol = None
        old_q = self.RGHF_audio_queue
        self.RGHF_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.RGHF_rx_thread and self.RGHF_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("RGHF", {}).get("rx_join_timeout", 0.5)
            self.RGHF_rx_thread.join(timeout=float(_jt))
        self.RGHF_transmitting = False

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._write_waterfall_offset()
        self._update_mode_summary()
        self.set_rx_status("")

    def RGHF_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for Rattlegram-HF."""
        self._audio_cb_health("RGHF", frames,
                              getattr(config, "RGHF_SAMPLE_RATE", 48000), status, now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._wav_playback_active:
            return
        rghf_rx_while_tx = bool(getattr(config, "RGHF_RX_WHILE_TX", False))
        if (not rghf_rx_while_tx) and (self.RGHF_transmitting or time.time() < self.RGHF_rx_mute_until):
            return
        q = self.RGHF_audio_queue
        if q is None:
            return
        try:
            mono = indata[:, 0].copy()
            if not q.full():
                q.put_nowait(mono)
            else:
                # Step 6: count and log only; the NEWEST block is still discarded as before.
                self._rghf_dropped_blocks = getattr(self, "_rghf_dropped_blocks", 0) + 1
                self._dbg(f"RGHF RX queue overflow: dropped {self._rghf_dropped_blocks} "
                          f"block(s) (queue {q.maxsize}) - the newest block is discarded")
        except Exception:
            pass

    def RGHF_rx_worker(self):
        """RX worker thread for Rattlegram-HF."""

        while self.RGHF_running:
            try:
                q = self.RGHF_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(getattr(config, "QUEUE_GET_TIMEOUT_S", 0.1)))
            except queue.Empty:
                continue

            if not self.RGHF_running:
                break

            modem = self.RGHF_modem
            if modem is None:
                continue

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.RGHF_running:
                    print(f"[Rattlegram-HF RX Error] {e}")
                    import traceback; traceback.print_exc()
                continue

            if txt:
                ts_enable = bool(getattr(config, "RGHF_TIMESTAMP_ENABLE", False))
                if ts_enable:
                    import datetime
                    ts = datetime.datetime.now().strftime("[%H:%M:%S] ")
                    txt = ts + txt
                self._rxview.emit(f"\n{txt}\n")

    def on_rghf_sync_status(self, synced, score, protocol="RGHF", freq_hz=None):
        """Sync callback for Rattlegram-HF modem."""
        if not self.RGHF_running or not self.RGHF_modem:
            return
        if synced:
            self._schedule_rghf_sync_clear()
        else:
            pass

    def _schedule_rghf_sync_clear(self) -> None:
        hold_s = float(getattr(config, "RGHF_RX_SYNC_HOLD_S", 8.0) or 8.0)

        def _arm():
            try:
                current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            except Exception:
                current = ""
            if current != "RGHF":
                return
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                cur_text = self.sync_indicator_label.cget("text") if hasattr(self, "sync_indicator_label") else ""
                if not cur_text.startswith("OK SYNC"):
                    self.sync_indicator_label.config(
                        text="OK SYNC [RGHF]", foreground="green")
            self.set_rx_status("Rattlegram-HF: RGHF")
            self._cancel_rghf_sync_clear_job()
            self._rghf_sync_clear_token += 1
            token = self._rghf_sync_clear_token

            def _clear():
                self._rghf_sync_clear_job = None
                if token != self._rghf_sync_clear_token:
                    return
                self._clear_rghf_sync_if_stale(token)

            self._rghf_sync_clear_job = self.root.after(int(hold_s * 1000), _clear)

        if hasattr(self, "root") and self.root:
            self.root.after(0, _arm)

    def _cancel_rghf_sync_clear_job(self) -> None:
        if self._rghf_sync_clear_job is not None:
            try:
                self.root.after_cancel(self._rghf_sync_clear_job)
            except Exception:
                pass
            self._rghf_sync_clear_job = None

    def _clear_rghf_sync_if_stale(self, token: int) -> None:
        if token != self._rghf_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "RGHF":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    # =================================================================
    #  VGR4FSK  start / stop / audio / rx
    # =================================================================

    def start_vgr4fsk(self):
        """Start VGR4FSK modem."""
        if self.VGR4FSK_running:
            return
        if not VGR4FSK_AVAILABLE:
            messagebox.showerror("Error", "VGR4FSK modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            # v123: the modem reads config.VGR4FSK_FEC_VARIANT at construction
            # (settings key 'vgr4fsk_fec_variant', the FEC combo's trace, or
            # an RSID via fec_config_attr all write it before this point).
            _vgr_dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
            self.VGR4FSK_modem = VGR4FSKModem(config_obj=config, debug=_vgr_dbg)
            self.VGR4FSK_protocol = self.VGR4FSK_modem.proto
            if hasattr(self, "vgr4fsk_crc_enabled"):
                self.VGR4FSK_protocol.crc_check_enabled = self.vgr4fsk_crc_enabled

            initial_freq = float(getattr(config, "VGR4FSK_CENTER_FREQ", 1500.0))
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, 'r') as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                except (ValueError, IOError):
                    pass
            self.VGR4FSK_modem.set_center_freq(initial_freq)

            self._cancel_vgr4fsk_sync_clear_job()
            self._vgr4fsk_sync_clear_token += 1
            if self._vgr4fsk_sync_off_job is not None:
                self.root.after_cancel(self._vgr4fsk_sync_off_job)
                self._vgr4fsk_sync_off_job = None

            def on_sync_status(synced, score, protocol="", freq_hz=None):
                def update_gui():
                    if synced:
                        if self._vgr4fsk_sync_off_job is not None:
                            self.root.after_cancel(self._vgr4fsk_sync_off_job)
                            self._vgr4fsk_sync_off_job = None
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            parts = [f"OK SYNC: {score:.2f}"]
                            if protocol:
                                parts.append(f"[{protocol}]")
                            if freq_hz is not None:
                                parts.append(f"@{freq_hz:.1f}Hz")
                            self.sync_indicator_label.config(
                                text=" ".join(parts), foreground="green",
                            )
                        self._schedule_vgr4fsk_sync_clear()
                    else:
                        if self._vgr4fsk_sync_off_job is None:
                            def _do_hide():
                                self._vgr4fsk_sync_off_job = None
                                self._cancel_vgr4fsk_sync_clear_job()
                                if hasattr(self, "sync_indicator_frame"):
                                    self._hide_sync_indicator()
                            self._vgr4fsk_sync_off_job = self.root.after(2500, _do_hide)
                self.root.after(0, update_gui)

            self.VGR4FSK_modem.set_sync_callback(on_sync_status)

            # v124: "retract" (sent by the modem right before "done" when a
            # slip REPAIR rewrote characters that were already shown) is the
            # number of trailing characters to take back; the corrected text
            # then replaces them in place - same mechanism as RTTY's "done".
            _vgr_retract = [0]

            def on_progress(event, data=""):
                if event == "start":
                    _vgr_retract[0] = 0
                    self._rxview.emit("\n")
                elif event == "dot":
                    self.text_queue.put(("dots", "."))
                elif event == "text":
                    self.text_queue.put(("remove_dots", ""))
                    self._rxview.emit(data)
                elif event == "retract":
                    try:
                        _vgr_retract[0] = int(data or 0)
                    except (TypeError, ValueError):
                        _vgr_retract[0] = 0
                elif event == "done":
                    n_remove = _vgr_retract[0]
                    _vgr_retract[0] = 0
                    self.text_queue.put(("remove_dots", ""))
                    if data and n_remove > 0:
                        self._rxview.emit((n_remove, data), replace="inplace")
                    elif data:
                        self._rxview.emit(data)

            self.VGR4FSK_modem.set_progress_callback(on_progress)

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    cat_address = int(cat_addr_str, 16) if cat_addr_str.startswith(("0x","0X")) else int(cat_addr_str, 16)
                except ValueError:
                    try:
                        cat_address = int(cat_addr_str, 10)
                    except ValueError:
                        cat_address = config.DEFAULT_CAT_ADDR_INT
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD
            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, 'port', None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try: self.cat.close()
                        except Exception: pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            elif active_tab == "PTT" and ptt_port:
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try: self.ptt.close()
                        except Exception: pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)

            # Dedicated, deeper queue, as IFKP already has: the shared
            # AUDIO_QUEUE_MAX_BLOCKS is shallow enough to drop a block when the
            # worker briefly lags, and one dropped block breaks every symbol
            # after it.
            self._vgr4fsk_dropped_blocks = 0
            self._audio_cb_reset("VGR4FSK")
            self.VGR4FSK_audio_queue = queue.Queue(maxsize=int(getattr(
                config, "VGR4FSK_AUDIO_QUEUE_MAX_BLOCKS", 600)))
            self.VGR4FSK_transmitting = False
            self.VGR4FSK_rx_mute_until = 0.0

            vgr_block = int(getattr(self.VGR4FSK_modem, "samples_per_symbol", 960))
            # v126: the shared opener (_open_input) decides between rt_capture's
            # process (config.AUDIO_CAPTURE_PROCESS_MODES, VGR4FSK since v125)
            # and the in-process sd.InputStream, and resumes a paused process.
            self.VGR4FSK_audio_stream = self._open_input(
                "VGR4FSK", self.VGR4FSK_audio_callback, in_dev,
                float(getattr(config, "VGR4FSK_SAMPLE_RATE", 48000)), vgr_block,
                getattr(config, "VGR4FSK_AUDIO_INPUT_LATENCY", config.AUDIO_INPUT_LATENCY))

            self.VGR4FSK_running = True
            self.VGR4FSK_rx_thread = threading.Thread(target=self.VGR4FSK_rx_worker, daemon=True)
            self.VGR4FSK_rx_thread.start()

            self._dbg(f"VGR4FSK start: in_dev={in_dev} sr={getattr(config,'VGR4FSK_SAMPLE_RATE',48000)} baud={getattr(config,'VGR4FSK_BAUD_RATE',50)}")
            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("VGR4FSK running")
            self._write_waterfall_offset()
            self._update_mode_summary()

            if self.rsid_enabled:
                self._start_rsid_receiver()
        except Exception as e:
            import traceback
            traceback.print_exc()
            messagebox.showerror("Error", f"Could not start VGR4FSK: {e}")
            self.status_var.set("Error starting VGR4FSK")

    def stop_vgr4fsk(self):
        """Stop VGR4FSK modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping VGR4FSK...")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.VGR4FSK_running
        self.VGR4FSK_running = False
        if not was_running and not self.VGR4FSK_modem:
            self.status_var.set("Stopped")
            return

        try:
            # v126: closes an in-process stream; keeps a capture process
            # paused for the next start_vgr4fsk (on_closing ends it).
            self._release_input("VGR4FSK", self.VGR4FSK_audio_stream)
        except Exception:
            pass
        self.VGR4FSK_audio_stream = None

        if self.VGR4FSK_modem is not None:
            try:
                self.VGR4FSK_modem._reset()
                self._dbg("VGR4FSK modem reset on stop")
            except Exception:
                pass
        self.VGR4FSK_modem = None
        self.VGR4FSK_protocol = None
        old_q = self.VGR4FSK_audio_queue
        self.VGR4FSK_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.VGR4FSK_rx_thread and self.VGR4FSK_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("VGR4FSK", {}).get("rx_join_timeout", 0.5)
            self.VGR4FSK_rx_thread.join(timeout=float(_jt))
        self.VGR4FSK_transmitting = False

        if not self.running and not self.SoftARQ_running and not self.Olivia_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
        self._write_waterfall_offset()
        self._update_mode_summary()
        self.set_rx_status("")

    def VGR4FSK_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for VGR4FSK.

        v125: called on rt_capture's reader thread with now = the capture
        process's perf_counter (same clock), so the gap below measures the
        capture, not this process's lateness in reading the pipe; with
        VGR4FSK left out of config.AUDIO_CAPTURE_PROCESS_MODES PortAudio
        calls it directly, now=None.
        """
        # How LONG the callback was away matters more than the fact that it
        # was.  PortAudio holds 0.040 s of input on the test PC and will not be
        # persuaded to hold more than 0.100 s whatever latency is asked for, so
        # the gap says directly how much audio the driver had to throw away.
        # Three separate suspects - the FEC round, the RSID search on this
        # thread, and a live-sized heap - each failed to reproduce the stall in
        # an offline test, so the live path has to be the
        # one that reports it.  An overflow costs a captured reception exactly
        # 0.20 s - one sound-card period - 400 s into a 530 s transmission,
        # and every symbol after it was displaced: the message decoded
        # perfectly to character 469 and was garbage from there.
        #
        # This measurement was once inline here and it over-reported.  It
        # has no reset, and _pause_vgr4fsk_rx_stream_for_tx closes the stream
        # for the whole transmission, so a sweep logged gaps of
        # 32 s, 37 s, 44 s, 69 s and 566 s - each one a STREAM DONE to the
        # second, none of them a stall.  _audio_cb_health is the same
        # measurement with the reset the inline copy lacked.
        self._audio_cb_health("VGR4FSK", frames,
                              getattr(config, "VGR4FSK_SAMPLE_RATE", 48000), status,
                              now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            return
        if self._wav_playback_active:
            return
        if self.VGR4FSK_transmitting:
            return
        if time.time() < self.VGR4FSK_rx_mute_until:
            return
        q = self.VGR4FSK_audio_queue
        if q is not None:
            try:
                q.put_nowait(indata.copy())
            except queue.Full:
                # Same silent failure the IFKP path already counts: a dropped
                # block is a lost symbol, and one lost symbol displaces every
                # symbol after it, which no FEC in the chain can undo.
                self._vgr4fsk_dropped_blocks = getattr(self, "_vgr4fsk_dropped_blocks", 0) + 1
                if (self._vgr4fsk_dropped_blocks <= 3
                        or self._vgr4fsk_dropped_blocks % 10 == 0):
                    self._dbg(f"VGR4FSK RX queue overflow: dropped "
                              f"{self._vgr4fsk_dropped_blocks} block(s) - the rest of "
                              f"this message cannot decode")

    def VGR4FSK_rx_worker(self):
        """RX worker thread for VGR4FSK."""
        while self.VGR4FSK_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.VGR4FSK_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(getattr(config, "QUEUE_GET_TIMEOUT_S", 0.1)))
            except queue.Empty:
                continue

            if not self.VGR4FSK_running:
                break

            modem = self.VGR4FSK_modem
            if modem is None:
                continue

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.VGR4FSK_running:
                    print(f"[VGR4FSK RX Error] {e}")
                continue

            if txt:
                self._rxview.emit("\n")

    def _schedule_vgr4fsk_sync_clear(self) -> None:
        hold_s = float(getattr(config, "VGR4FSK_RX_SYNC_HOLD_S", 8.0) or 8.0)

        def _arm():
            try:
                current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            except Exception:
                current = ""
            if current != "VGR4FSK":
                return
            if hasattr(self, "sync_indicator_frame"):
                self.sync_indicator_frame.pack(side=tk.LEFT)
                cur_text = self.sync_indicator_label.cget("text") if hasattr(self, "sync_indicator_label") else ""
                if not cur_text.startswith("OK SYNC"):
                    self.sync_indicator_label.config(
                        text="OK SYNC [VGR4FSK]", foreground="green")
            self.set_rx_status("VGR4FSK: V+G+RS")
            self._cancel_vgr4fsk_sync_clear_job()
            self._vgr4fsk_sync_clear_token += 1
            token = self._vgr4fsk_sync_clear_token

            def _clear():
                self._vgr4fsk_sync_clear_job = None
                if token != self._vgr4fsk_sync_clear_token:
                    return
                self._clear_vgr4fsk_sync_if_stale(token)

            self._vgr4fsk_sync_clear_job = self.root.after(int(hold_s * 1000), _clear)

        if hasattr(self, "root") and self.root:
            self.root.after(0, _arm)

    def _cancel_vgr4fsk_sync_clear_job(self) -> None:
        if self._vgr4fsk_sync_clear_job is not None:
            try:
                self.root.after_cancel(self._vgr4fsk_sync_clear_job)
            except Exception:
                pass
            self._vgr4fsk_sync_clear_job = None

    def _clear_vgr4fsk_sync_if_stale(self, token: int) -> None:
        if token != self._vgr4fsk_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "VGR4FSK":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def _pause_vgr4fsk_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "VGR4FSK_running", False):
            return False
        if getattr(self, "VGR4FSK_audio_stream", None) is None:
            return False
        try:
            # v126: a capture process is paused and kept (None-free), an
            # in-process stream is closed and the attribute becomes None.
            self.VGR4FSK_audio_stream = self._pause_input(self.VGR4FSK_audio_stream)
            self._audio_cb_reset("VGR4FSK")
            return True
        except Exception:
            return False

    def _resume_vgr4fsk_rx_stream_after_tx(self) -> None:
        if not getattr(self, "VGR4FSK_running", False):
            return

        def reopen():
            in_dev = self.get_selected_in_device()
            vgr_block = int(getattr(self.VGR4FSK_modem, "samples_per_symbol", 960)) if self.VGR4FSK_modem else 960
            return self._open_input(
                "VGR4FSK", self.VGR4FSK_audio_callback, in_dev,
                float(getattr(config, "VGR4FSK_SAMPLE_RATE", 48000)), vgr_block,
                getattr(config, "VGR4FSK_AUDIO_INPUT_LATENCY", config.AUDIO_INPUT_LATENCY))

        try:
            # v126: resumes a paused capture process, reopens a closed
            # in-process stream, leaves an open one alone.
            self.VGR4FSK_audio_stream = self._resume_input(
                getattr(self, "VGR4FSK_audio_stream", None), reopen)
        except Exception as e:
            print(f"[VGR4FSK RX Resume Error] {e}")

    # ===================================================================
    #  RTTY — Baudot FSK with AM-FEC (Legacy)
    # ===================================================================

    def start_rtty(self):
        """Start RTTY modem."""
        if self.RTTY_running:
            return
        if not RTTY_AVAILABLE:
            messagebox.showerror("Error", "RTTY modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()
        if self.WINTOR_running:
            self.stop_wintor()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            _rtty_dbg = bool(getattr(self, 'SoftARQ_debug_var', None) and self.SoftARQ_debug_var.get())
            self.RTTY_modem = RTTYModem(config_obj=config, debug=_rtty_dbg)

            initial_freq = (self.RTTY_modem.mark_freq + self.RTTY_modem.space_freq) / 2.0
            if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
                try:
                    with open(self.waterfall_freq_file, 'r') as f:
                        content = f.read().strip()
                        if content:
                            initial_freq = float(content)
                except (ValueError, IOError):
                    pass
            self.RTTY_modem.set_center_freq(initial_freq)
            self._rtty_tx_center = initial_freq

            self._cancel_rtty_sync_clear_job()
            self._rtty_sync_clear_token += 1
            if self._rtty_sync_off_job is not None:
                self.root.after_cancel(self._rtty_sync_off_job)
                self._rtty_sync_off_job = None

            def on_sync_status(synced, score, protocol="", freq_hz=None):
                def update_gui():
                    if synced:
                        if self._rtty_sync_off_job is not None:
                            self.root.after_cancel(self._rtty_sync_off_job)
                            self._rtty_sync_off_job = None
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            parts = [f"OK SYNC: {score:.2f}"]
                            if protocol:
                                parts.append(f"[{protocol}]")
                            if freq_hz is not None:
                                parts.append(f"@{freq_hz:.1f}Hz")
                            self.sync_indicator_label.config(
                                text=" ".join(parts), foreground="green",
                            )
                        self._schedule_rtty_sync_clear()
                    else:
                        if self._rtty_sync_off_job is None:
                            def _do_hide():
                                self._rtty_sync_off_job = None
                                self._cancel_rtty_sync_clear_job()
                                if hasattr(self, "sync_indicator_frame"):
                                    self._hide_sync_indicator()
                                self.set_rx_status("")
                            self._rtty_sync_off_job = self.root.after(1500, _do_hide)
                try:
                    self.root.after(0, update_gui)
                except Exception:
                    pass

            self.RTTY_modem.set_sync_callback(on_sync_status)

            _rtty_rx_progress_chars = [0]

            def on_progress(event, data=""):
                if event == "start":
                    _rtty_rx_progress_chars[0] = 0
                    self._rxview.emit("\n")
                elif event == "dot":
                    self.text_queue.put(("dots", "."))
                elif event == "text":
                    self.text_queue.put(("remove_dots", ""))
                    self._rxview.emit(data)
                    _rtty_rx_progress_chars[0] += len(data)
                elif event == "done":
                    n_remove = _rtty_rx_progress_chars[0]
                    _rtty_rx_progress_chars[0] = 0
                    self.text_queue.put(("remove_dots", ""))
                    if data and n_remove > 0:
                        self._rxview.emit((n_remove, data), replace="inplace")
                    elif data:
                        self._rxview.emit(data, status="green")

            self.RTTY_modem.set_progress_callback(on_progress)

            rtty_sr = float(getattr(config, "RTTY_SAMPLE_RATE", 44100))
            rtty_block = int(rtty_sr * 0.02)

            self._rtty_dropped_blocks = 0
            self.RTTY_audio_queue = queue.Queue(maxsize=int(getattr(
                config, "RTTY_AUDIO_QUEUE_MAX_BLOCKS", 600)))   # v164
            self.RTTY_running = True

            # v137: through the shared opener (rt_capture's process when RTTY
            # is named in config.AUDIO_CAPTURE_PROCESS_MODES, else the
            # in-process stream as before).  RTTY runs at RTTY_SAMPLE_RATE
            # (44100), not 48000: the child opens at the rate it is given.
            self.RTTY_audio_stream = self._open_input(
                "RTTY", self.RTTY_audio_callback, in_dev, rtty_sr, rtty_block,
                config.AUDIO_INPUT_LATENCY)

            self.RTTY_rx_thread = threading.Thread(
                target=self.RTTY_rx_worker, daemon=True, name="RTTY_RX"
            )
            self.RTTY_rx_thread.start()

            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("RTTY running")

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    cat_address = int(cat_addr_str, 16) if cat_addr_str.startswith(("0x","0X")) else int(cat_addr_str, 16)
                except ValueError:
                    try:
                        cat_address = int(cat_addr_str, 10)
                    except ValueError:
                        cat_address = config.DEFAULT_CAT_ADDR_INT
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD
            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, 'ptt_invert_var') else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, 'port', None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try: self.cat.close()
                        except Exception: pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            elif active_tab == "PTT" and ptt_port:
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, 'port', None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try: self.ptt.close()
                        except Exception: pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)

            self._start_rsid_receiver()

            self._write_waterfall_offset()
            self._update_mode_summary()

        except Exception as e:
            self.RTTY_running = False
            messagebox.showerror("RTTY Error", f"Failed to start RTTY:\n{e}")
            import traceback
            traceback.print_exc()

    def stop_rtty(self):
        """Stop RTTY modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping RTTY...")
        if hasattr(self, 'sync_indicator_frame'):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.RTTY_running
        self.RTTY_running = False
        if not was_running and not self.RTTY_modem:
            self.status_var.set("Stopped")
            return

        try:
            # v137: closes an in-process stream; keeps a capture process
            # paused for the next start_rtty (on_closing ends it).
            self._release_input("RTTY", self.RTTY_audio_stream)
        except Exception:
            pass
        self.RTTY_audio_stream = None

        if self.RTTY_modem is not None:
            try:
                self.RTTY_modem._reset()
            except Exception:
                pass
        self.RTTY_modem = None
        old_q = self.RTTY_audio_queue
        self.RTTY_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.RTTY_rx_thread and self.RTTY_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("RTTY", {}).get("rx_join_timeout", 0.5)
            self.RTTY_rx_thread.join(timeout=float(_jt))
        self.RTTY_transmitting = False

        if (not self.running and not self.SoftARQ_running and not self.Olivia_running
                and not self.CSS_running and not self.FHSS_running and not self.IFKP_running
                and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running
                and not self.VGR4FSK_running and not self.RTTY_running
                and not self.LIGHTFHSS_running):
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()
        self.status_var.set("Stopped")
        self._update_mode_summary()

    def RTTY_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for RTTY."""
        self._audio_cb_health("RTTY", frames,
                              getattr(config, "RTTY_SAMPLE_RATE", 44100), status, now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            return
        if self._wav_playback_active:
            return
        if self.RTTY_transmitting:
            return
        if time.time() < self.RTTY_rx_mute_until:
            return
        q = self.RTTY_audio_queue
        if q is not None:
            block = indata.copy()
            try:
                q.put_nowait(block)
            except queue.Full:
                # v164: the FHSS v136 pattern - count and log the drop and keep
                # the NEWEST block (drop the oldest), so a log can say "0 queue
                # drops" or name the loss; before, the block was dropped silently.
                self._rtty_dropped_blocks = getattr(self, "_rtty_dropped_blocks", 0) + 1
                if (self._rtty_dropped_blocks <= 3
                        or self._rtty_dropped_blocks % 10 == 0):
                    self._dbg(f"RTTY RX queue overflow: dropped "
                              f"{self._rtty_dropped_blocks} block(s) - the characters in flight are lost")
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(block)
                except queue.Full:
                    pass

    def RTTY_rx_worker(self):
        """RX worker thread for RTTY."""
        while self.RTTY_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.RTTY_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(getattr(config, "QUEUE_GET_TIMEOUT_S", 0.1)))
            except queue.Empty:
                continue

            if not self.RTTY_running:
                break

            modem = self.RTTY_modem
            if modem is None:
                continue

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.RTTY_running:
                    print(f"[RTTY RX Error] {e}")
                continue

            # RTTY_SHOW_LINE_BREAKS: a text that already ends with its line break gets no second one
            if txt and not (getattr(modem, "show_line_breaks", False) and txt.endswith("\n")):
                self._rxview.emit("\n")

    def _schedule_rtty_sync_clear(self) -> None:
        hold_s = float(getattr(config, "RTTY_RX_SYNC_HOLD_S", 8.0) or 8.0)

        def _arm():
            try:
                current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            except Exception:
                current = ""
            if current != "RTTY":
                return
            self._cancel_rtty_sync_clear_job()
            self._rtty_sync_clear_token += 1
            tok = self._rtty_sync_clear_token
            self._rtty_sync_clear_job = self.root.after(
                int(hold_s * 1000),
                lambda: self._clear_rtty_sync_if_stale(tok),
            )

        try:
            self.root.after(0, _arm)
        except Exception:
            pass

    def _cancel_rtty_sync_clear_job(self):
        job = self._rtty_sync_clear_job
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
            self._rtty_sync_clear_job = None

    def _clear_rtty_sync_if_stale(self, token: int) -> None:
        if token != self._rtty_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "RTTY":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def _pause_rtty_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "RTTY_running", False):
            return False
        if getattr(self, "RTTY_audio_stream", None) is None:
            return False
        try:
            # v137: a capture process is paused and kept, an in-process
            # stream is closed and the attribute becomes None.
            self.RTTY_audio_stream = self._pause_input(self.RTTY_audio_stream)
            self._audio_cb_reset("RTTY")
            self._dbg("RTTY RX stream PAUSED for TX")
            return True
        except Exception:
            return False

    def _resume_rtty_rx_stream_after_tx(self) -> None:
        if not getattr(self, "RTTY_running", False):
            return
        stream = getattr(self, "RTTY_audio_stream", None)
        if stream is not None and not isinstance(stream, rt_capture.CaptureStream):
            return          # in-process stream still open, as before v137

        def reopen():
            in_dev = self.get_selected_in_device()
            if in_dev is None:
                return None
            rtty_sr = float(getattr(config, "RTTY_SAMPLE_RATE", 44100))
            return self._open_input(
                "RTTY", self.RTTY_audio_callback, in_dev, rtty_sr,
                int(rtty_sr * 0.02), config.AUDIO_INPUT_LATENCY)

        try:
            # v137: resumes a paused capture process (~0.2 s), reopens a closed
            # in-process stream through reopen().
            self.RTTY_audio_stream = self._resume_input(stream, reopen)
        except Exception as e:
            print(f"[RTTY RX Resume Error] {e}")
            return
        if self.RTTY_audio_stream is not None:
            self._dbg("RTTY RX stream RESUMED after TX")

    # ── LightFHSS ──────────────────────────────────────────────────────────────

    def start_lightfhss(self):
        """Start LightFHSS modem."""
        if self.LIGHTFHSS_running:
            return
        if not LIGHTFHSS_AVAILABLE:
            messagebox.showerror("Error", "LightFHSS modules are not available")
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            _lfhss_dbg = bool(getattr(self, "SoftARQ_debug_var", None) and self.SoftARQ_debug_var.get())
            _lfhss_cf  = float(getattr(config, "LIGHTFHSS_CENTER_FREQ", 1500.0))
            _lfhss_sr  = int(getattr(config, "LIGHTFHSS_SAMPLE_RATE", 44100))

            self.LIGHTFHSS_modem = LightFHSSModem(
                center_freq=_lfhss_cf,
                sample_rate=_lfhss_sr,
                debug=_lfhss_dbg,
            )

            self._cancel_lightfhss_sync_clear_job()
            self._lightfhss_sync_clear_token += 1
            if self._lightfhss_sync_off_job is not None:
                self.root.after_cancel(self._lightfhss_sync_off_job)
                self._lightfhss_sync_off_job = None

            def on_sync_status(synced, score, protocol="", freq_hz=None):
                def update_gui():
                    if synced:
                        if self._lightfhss_sync_off_job is not None:
                            self.root.after_cancel(self._lightfhss_sync_off_job)
                            self._lightfhss_sync_off_job = None
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            parts = [f"OK SYNC: {score:.2f}"]
                            if protocol:
                                parts.append(f"[{protocol}]")
                            if freq_hz is not None:
                                parts.append(f"@{freq_hz:.1f}Hz")
                            self.sync_indicator_label.config(
                                text=" ".join(parts), foreground="green",
                            )
                        self._schedule_lightfhss_sync_clear()
                    else:
                        if self._lightfhss_sync_off_job is None:
                            def _do_hide():
                                self._lightfhss_sync_off_job = None
                                self._cancel_lightfhss_sync_clear_job()
                                if hasattr(self, "sync_indicator_frame"):
                                    self._hide_sync_indicator()
                                self.set_rx_status("")
                            self._lightfhss_sync_off_job = self.root.after(1500, _do_hide)
                try:
                    self.root.after(0, update_gui)
                except Exception:
                    pass

            self.LIGHTFHSS_modem.set_sync_callback(on_sync_status)

            def on_rx(text, crc_ok, fec_mode):
                indicator = " [CRC OK]" if crc_ok else " [CRC FAIL]"
                self._rxview.emit("\n")
                self._rxview.emit(text + indicator, status="green" if crc_ok else "rx")

            self.LIGHTFHSS_modem.set_rx_callback(on_rx)

            if _lfhss_dbg:
                def on_dbg(msg):
                    print(msg)
                self.LIGHTFHSS_modem.set_dbg_callback(on_dbg)

            _lfhss_block = int(_lfhss_sr * 0.02)

            self._lightfhss_dropped_blocks = 0
            self.LIGHTFHSS_audio_queue = queue.Queue(maxsize=int(getattr(
                config, "LIGHTFHSS_AUDIO_QUEUE_MAX_BLOCKS", 600)))   # v164
            self.LIGHTFHSS_running = True

            # v143: through the shared opener (rt_capture's process when
            # LIGHTFHSS is named in config.AUDIO_CAPTURE_PROCESS_MODES, else
            # the in-process stream as before).
            self.LIGHTFHSS_audio_stream = self._open_input(
                "LIGHTFHSS", self.LIGHTFHSS_audio_callback, in_dev,
                float(_lfhss_sr), _lfhss_block, config.AUDIO_INPUT_LATENCY)

            self.LIGHTFHSS_rx_thread = threading.Thread(
                target=self.LIGHTFHSS_rx_worker, daemon=True, name="LIGHTFHSS_RX"
            )
            self.LIGHTFHSS_rx_thread.start()

            self.send_button.config(state=tk.NORMAL)
            self.status_var.set("LightFHSS running")

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    cat_address = int(cat_addr_str, 16) if cat_addr_str.startswith(("0x", "0X")) else int(cat_addr_str, 16)
                except ValueError:
                    try:
                        cat_address = int(cat_addr_str, 10)
                    except ValueError:
                        cat_address = config.DEFAULT_CAT_ADDR_INT
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD
            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, "ptt_invert_var") else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, "port", None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try: self.cat.close()
                        except Exception: pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            elif active_tab == "PTT" and ptt_port:
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, "port", None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try: self.ptt.close()
                        except Exception: pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)

            self._start_rsid_receiver()
            self._write_waterfall_offset()
            self._update_mode_summary()

        except Exception as e:
            self.LIGHTFHSS_running = False
            messagebox.showerror("LightFHSS Error", f"Failed to start LightFHSS:\n{e}")
            import traceback
            traceback.print_exc()

    def stop_lightfhss(self):
        """Stop LightFHSS modem."""
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping LightFHSS...")
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.LIGHTFHSS_running
        self.LIGHTFHSS_running = False
        if not was_running and not self.LIGHTFHSS_modem:
            self.status_var.set("Stopped")
            return

        try:
            self._release_input("LIGHTFHSS", self.LIGHTFHSS_audio_stream)   # v143
        except Exception:
            pass
        self.LIGHTFHSS_audio_stream = None

        if self.LIGHTFHSS_modem is not None:
            try:
                self.LIGHTFHSS_modem._reset()
            except Exception:
                pass
        self.LIGHTFHSS_modem = None
        old_q = self.LIGHTFHSS_audio_queue
        self.LIGHTFHSS_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.LIGHTFHSS_rx_thread and self.LIGHTFHSS_rx_thread.is_alive():
            self.LIGHTFHSS_rx_thread.join(timeout=0.5)
        self.LIGHTFHSS_transmitting = False

        if (not self.running and not self.SoftARQ_running and not self.Olivia_running
                and not self.CSS_running and not self.FHSS_running and not self.IFKP_running
                and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running
                and not self.VGR4FSK_running and not self.RTTY_running
                and not self.LIGHTFHSS_running):
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()
        self.status_var.set("Stopped")
        self._update_mode_summary()

    def LIGHTFHSS_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for LightFHSS."""
        self._audio_cb_health("LightFHSS", frames,
                              getattr(config, "LIGHTFHSS_SAMPLE_RATE", 48000), status, now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        if self._rsid_buffering:
            cnt = getattr(self, '_lfhss_rsid_drop_cnt', 0) + 1
            self._lfhss_rsid_drop_cnt = cnt
            if cnt == 1:
                sync = getattr(getattr(self, 'LIGHTFHSS_modem', None), '_sync', None)
                syms = len(getattr(sync, 'fec_rx_syms', []))
                pilot = bool(getattr(sync, '_pilot_sustained', False))
                print(f"[LFHSS:RSID] audio buffering started — "
                      f"pilot_sustained={pilot} syms_buffered={syms}")
            return
        if getattr(self, '_lfhss_rsid_drop_cnt', 0) > 0:
            elapsed = self._lfhss_rsid_drop_cnt * 0.02
            print(f"[LFHSS:RSID] audio buffering ended — "
                  f"dropped {self._lfhss_rsid_drop_cnt} blocks ({elapsed:.2f}s muted)")
            self._lfhss_rsid_drop_cnt = 0
        if self._wav_playback_active:
            return
        if self.LIGHTFHSS_transmitting:
            return
        if time.time() < self.LIGHTFHSS_rx_mute_until:
            return
        q = self.LIGHTFHSS_audio_queue
        if q is not None:
            block = indata.copy()
            try:
                q.put_nowait(block)
            except queue.Full:
                # v164: the FHSS v136 pattern - count and log the drop and keep
                # the NEWEST block (drop the oldest), so a log can say "0 queue
                # drops" or name the loss; before, the block was dropped silently.
                self._lightfhss_dropped_blocks = getattr(self, "_lightfhss_dropped_blocks", 0) + 1
                if (self._lightfhss_dropped_blocks <= 3
                        or self._lightfhss_dropped_blocks % 10 == 0):
                    self._dbg(f"LIGHTFHSS RX queue overflow: dropped "
                              f"{self._lightfhss_dropped_blocks} block(s) - the frame in flight cannot decode")
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(block)
                except queue.Full:
                    pass

    def LIGHTFHSS_rx_worker(self):
        """RX worker thread for LightFHSS."""
        while self.LIGHTFHSS_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.LIGHTFHSS_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(getattr(config, "QUEUE_GET_TIMEOUT_S", 0.1)))
            except queue.Empty:
                continue

            if not self.LIGHTFHSS_running:
                break

            modem = self.LIGHTFHSS_modem
            if modem is None:
                continue

            try:
                modem.process_audio_block(block[:, 0] if block.ndim > 1 else block.flatten())
            except Exception as e:
                if self.LIGHTFHSS_running:
                    print(f"[LightFHSS RX Error] {e}")

    def _schedule_lightfhss_sync_clear(self) -> None:
        hold_s = float(getattr(config, "LIGHTFHSS_RX_SYNC_HOLD_S", 5.0) or 5.0)

        def _arm():
            try:
                current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            except Exception:
                current = ""
            if current != "LIGHTFHSS":
                return
            self._cancel_lightfhss_sync_clear_job()
            self._lightfhss_sync_clear_token += 1
            tok = self._lightfhss_sync_clear_token
            self._lightfhss_sync_clear_job = self.root.after(
                int(hold_s * 1000),
                lambda: self._clear_lightfhss_sync_if_stale(tok),
            )

        try:
            self.root.after(0, _arm)
        except Exception:
            pass

    def _cancel_lightfhss_sync_clear_job(self):
        job = self._lightfhss_sync_clear_job
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
            self._lightfhss_sync_clear_job = None

    def _clear_lightfhss_sync_if_stale(self, token: int) -> None:
        if token != self._lightfhss_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current != "LIGHTFHSS":
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def _pause_lightfhss_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "LIGHTFHSS_running", False):
            return False
        if getattr(self, "LIGHTFHSS_audio_stream", None) is None:
            return False
        try:
            # v143: a capture process is paused and kept, an in-process
            # stream is closed and the attribute becomes None.
            self.LIGHTFHSS_audio_stream = self._pause_input(self.LIGHTFHSS_audio_stream)
            self._audio_cb_reset("LightFHSS")
            self._dbg("LightFHSS RX stream PAUSED for TX")
            return True
        except Exception:
            return False

    def _resume_lightfhss_rx_stream_after_tx(self) -> None:
        if not getattr(self, "LIGHTFHSS_running", False):
            return
        stream = getattr(self, "LIGHTFHSS_audio_stream", None)
        if stream is not None and not isinstance(stream, rt_capture.CaptureStream):
            return          # in-process stream still open, as before v143

        def reopen():
            in_dev = self.get_selected_in_device()
            if in_dev is None:
                return None
            _lfhss_sr = int(getattr(config, "LIGHTFHSS_SAMPLE_RATE", 44100))
            return self._open_input(
                "LIGHTFHSS", self.LIGHTFHSS_audio_callback, in_dev,
                float(_lfhss_sr), int(_lfhss_sr * 0.02), config.AUDIO_INPUT_LATENCY)

        try:
            # v143: resumes a paused capture process (~0.2 s), reopens a closed
            # in-process stream through reopen().
            self.LIGHTFHSS_audio_stream = self._resume_input(stream, reopen)
            if self.LIGHTFHSS_modem is not None:
                self.LIGHTFHSS_modem._reset()
        except Exception as e:
            print(f"[LightFHSS RX Resume Error] {e}")
            return
        if self.LIGHTFHSS_audio_stream is not None:
            self._dbg("LightFHSS RX stream RESUMED after TX")

    # ── WinTOR mode (full ARQ, V2 PHY) ──
    def _wintor_selected_variant(self) -> str:
        """Which member of the ARQ family the System menu currently selects.

        Returns "WINTORFEC", "RGHFARQ" or "WINTOR". Anything unrecognised
        falls back to plain WinTOR, so a stale saved setting can never leave
        the mode unstartable.
        """
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if current in ("WINTORFEC", "RGHFARQ"):
            return current
        return "WINTOR"

    def _wintor_backend_available(self, variant=None) -> bool:
        """True when the modules behind the given ARQ variant imported."""
        variant = (variant or self._wintor_selected_variant()).upper().strip()
        if variant == "WINTORFEC":
            return bool(WINTORFEC_AVAILABLE)
        if variant == "RGHFARQ":
            return bool(RGHFARQ_AVAILABLE)
        return bool(WINTOR_AVAILABLE)

    def _arq_phase_note(self, phase_up, prev_phase, peer_call, linked) -> str:
        """One line for the Received Text window on a real ARQ phase change.

        Kept out of the link callback so it can be checked without a GUI. The
        wording matters more than it looks: connect() only reports that a CALL
        STARTED, so nothing here may imply a link exists before the peer has
        actually answered.
        """
        if linked:
            self._arq_calling_peer = ""
            # An answering WinTOR station can be linked without a name (the
            # CONN frame names only the called station): still linked, so
            # never "link down".
            return f"--- linked to {peer_call} ---" if peer_call else "--- linked ---"
        if phase_up == "CALLING" and peer_call:
            self._arq_calling_peer = peer_call
            return f"--- calling {peer_call} ---"
        if phase_up == "DISCONNECTING":
            return "--- disconnecting ---"
        if prev_phase == "CALLING":
            # Calling, then idle, without ever reaching linked: nobody
            # answered. "link down" would suggest a link once existed.
            who = getattr(self, "_arq_calling_peer", "") or "the peer"
            self._arq_calling_peer = ""
            return f"--- no answer from {who} ---"
        return "--- link down ---"

    def _arq_display_name(self, variant=None) -> str:
        """Menu label for an ARQ-family variant, for user-facing messages."""
        variant = (variant or self._wintor_selected_variant()).upper().strip()
        card = config.RSID_MODE_REGISTRY.get(variant) or {}
        return card.get("display_name", "WinTOR")

    def _arq_cfg(self, suffix, default):
        """Read a per-variant config value for the selected ARQ mode.

        The family shares one set of workers, so the workers cannot hardcode
        WINTOR_*. `_arq_cfg("SAMPLE_RATE", 48000)` reads WINTOR_SAMPLE_RATE,
        WINTORFEC_SAMPLE_RATE or RGHFARQ_SAMPLE_RATE depending on what the
        System menu has selected, and falls back to the WinTOR value so a
        variant that never defined the setting behaves as before.
        """
        variant = self._wintor_selected_variant()
        value = getattr(config, f"{variant}_{suffix}", None)
        if value is None:
            value = getattr(config, f"WINTOR_{suffix}", default)
        return default if value is None else value

    def start_wintor(self):
        """Start a WinTOR-family modem (2-tone FSK, V2 PHY, full R38 ARQ session).

        Serves both System-menu entries. "WinTOR" builds the original modem;
        "WinTOR-FEC" builds the forward-error-corrected one. From here on
        every worker, stream and widget is shared -- the two modems present
        the same API, so nothing downstream needs to know which is running.
        """
        if self.WINTOR_running:
            return
        _wt_variant = self._wintor_selected_variant()
        if not self._wintor_backend_available(_wt_variant):
            messagebox.showerror(
                "Error",
                {
                    "WINTORFEC": "WinTOR-FEC modules are not available",
                    "RGHFARQ": "Rattlegram-HF-ARQ modules are not available",
                }.get(_wt_variant, "WinTOR modules are not available"),
            )
            return
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available")
            return
        # Re-arm the audio callback for this WinTOR session. The flag is set
        # True by stop_wintor as a shutdown gate; clearing it here lets the
        # fresh InputStream actually deliver audio when it fires.
        self._wintor_callback_disabled = False
        # Forget the last phase marker printed to the Received Text window, so
        # a fresh session opens with its own "link down" line rather than
        # suppressing it as unchanged.
        self._arq_last_note_phase = None
        self._arq_calling_peer = ""

        if self.running:
            self.stop_modem(keep_waterfall=True)
        if self.SoftARQ_running:
            self.stop_SoftARQ()
        if self.Olivia_running:
            self.stop_Olivia()
        if self.CSS_running:
            self.stop_css()
        if self.FHSS_running:
            self.stop_fhss()
        if self.IFKP_running:
            self.stop_ifkp()
        if self.BS_running:
            self.stop_bs()
        if self.RATTLEGRAM_running:
            self.stop_rattlegram()
        if self.RGHF_running:
            self.stop_rghf()
        if self.VGR4FSK_running:
            self.stop_vgr4fsk()
        if self.RTTY_running:
            self.stop_rtty()
        if self.LIGHTFHSS_running:
            self.stop_lightfhss()

        self.start_stop_button.config(text="Stop", state=tk.NORMAL)

        try:
            in_dev = self.get_selected_in_device()
            out_dev = self.get_selected_out_device()
            if in_dev is None or out_dev is None:
                messagebox.showwarning("Warning", "Select both input and output devices")
                return

            _wt_dbg = bool(getattr(self, "SoftARQ_debug_var", None) and self.SoftARQ_debug_var.get())
            # The FEC variant reads its own centre frequency and sample rate
            # so it can be retuned independently, but both default to the
            # WinTOR values -- the audio stream setup below is shared and
            # must agree with whichever modem was built.
            if _wt_variant == "RGHFARQ":
                _wt_cf = float(getattr(config, "RGHFARQ_CENTER_FREQ", 1500.0))
                _wt_sr = int(getattr(config, "RGHFARQ_SAMPLE_RATE", 48000))
                _wt_phy = "cofdm"
            elif _wt_variant == "WINTORFEC":
                _wt_cf = float(getattr(config, "WINTORFEC_CENTER_FREQ", 1500.0))
                _wt_sr = int(getattr(config, "WINTORFEC_SAMPLE_RATE", 48000))
                _wt_phy = "fec"
            else:
                _wt_cf  = float(getattr(config, "WINTOR_CENTER_FREQ", 1500.0))
                _wt_sr  = int(getattr(config, "WINTOR_SAMPLE_RATE", 48000))
                _wt_phy = str(getattr(config, "WINTOR_PHY_VERSION", "v2"))
            _wt_call = (self.callsign_var.get() if hasattr(self, "callsign_var") else "NOCALL") or "NOCALL"

            # PTT timing read from GUI's PTT lead/tail vars; fall back to R38 defaults.
            try:
                _wt_lead = int(self.ptt_lead_var.get()) / 1000.0
            except (ValueError, AttributeError):
                _wt_lead = 0.15
            try:
                _wt_tail = int(self.ptt_tail_var.get()) / 1000.0
            except (ValueError, AttributeError):
                _wt_tail = 0.50

            # Per-callsign cal cache (mark/space at last AUTO-CAL).
            # Filename: cal_<callsign-lower>.json next to the exe.
            cal_path = f"cal_{_wt_call.lower()}.json"

            _wt_harq = False
            try:
                _wt_harq = bool(self.wintor_harq_var.get())
            except Exception:
                pass
            # The only place the family members differ. The two WinTOR
            # constructors take the same keyword arguments; WinTORFecModem
            # ignores phy_version (its PHY is always the FEC receiver) and
            # forces 200 baud, because its 100-baud frame is too small to
            # carry the 8-byte call-sync payload.
            #
            # RGHFARQ takes a smaller set: it is a COFDM burst modem, so there
            # is no baud to negotiate, no tones to calibrate and no HARQ
            # buffer. Everything past this point is shared again -- it
            # presents the same API as the other two.
            if _wt_variant == "RGHFARQ":
                self.WINTOR_modem = RGHFARQModem(
                    mycall=_wt_call,
                    sample_rate=_wt_sr,
                    center_freq=_wt_cf,
                    debug=_wt_dbg,
                    ptt_lead_s=_wt_lead,
                    ptt_tail_s=_wt_tail,
                    config=config,
                )
                # Construction read the config.py default; the Setup toggle
                # (persisted in settings) wins.
                try:
                    self.WINTOR_modem.set_soft_combine_enabled(
                        bool(self.rghfarq_combine_var.get()))
                except Exception:
                    pass
            elif _wt_variant == "WINTORFEC":
                self.WINTOR_modem = WinTORFecModem(
                    mycall=_wt_call,
                    sample_rate=_wt_sr,
                    center_freq=_wt_cf,
                    debug=_wt_dbg,
                    start_200baud=True,
                    auto_speedup=True,
                    ptt_lead_s=_wt_lead,
                    ptt_tail_s=_wt_tail,
                    cal_cache_path=cal_path,
                    harq_enabled=_wt_harq,
                    fec_list_size=int(getattr(config, "WINTORFEC_LIST_SIZE", 8)),
                    fec_sps_candidates=int(getattr(config, "WINTORFEC_SPS_CANDIDATES", 1)),
                    fec_rice_weight=float(getattr(config, "WINTORFEC_RICE_WEIGHT", 0.0)),
                    fec_fade_window=int(getattr(config, "WINTORFEC_FADE_WINDOW", 8)),
                )
            else:
                self.WINTOR_modem = WinTORModem(
                    mycall=_wt_call,
                    sample_rate=_wt_sr,
                    center_freq=_wt_cf,
                    debug=_wt_dbg,
                    phy_version=_wt_phy,
                    start_200baud=True,
                    auto_speedup=True,
                    ptt_lead_s=_wt_lead,
                    ptt_tail_s=_wt_tail,
                    cal_cache_path=cal_path,
                    harq_enabled=_wt_harq,
                )

            # WinTOR's CONN frame names only the CALLED station, so an
            # answering WinTOR / WinTOR-FEC link never learns the caller's
            # sign from the wire (RGHFARQ frames carry it). Give the link the
            # peer the operator entered, so its "linked to <call>" can name
            # someone on that side too. RGHFARQ's link has no such field.
            _wt_runner = getattr(self.WINTOR_modem, "runner", None)
            if hasattr(_wt_runner, "peer_hint"):
                _wt_runner.peer_hint = (self.wintor_peer_var.get() or "").strip().upper()

            self._cancel_wintor_sync_clear_job()
            self._wintor_sync_clear_token += 1
            if self._wintor_sync_off_job is not None:
                self.root.after_cancel(self._wintor_sync_off_job)
                self._wintor_sync_off_job = None

            def on_sync_status(synced, score, protocol="", freq_hz=None):
                def update_gui():
                    if synced:
                        if self._wintor_sync_off_job is not None:
                            self.root.after_cancel(self._wintor_sync_off_job)
                            self._wintor_sync_off_job = None
                        if hasattr(self, "sync_indicator_frame"):
                            self.sync_indicator_frame.pack(side=tk.LEFT)
                            parts = [f"OK SYNC: {score:.2f}"]
                            if protocol:
                                parts.append(f"[{protocol}]")
                            if freq_hz is not None:
                                parts.append(f"@{freq_hz:.1f}Hz")
                            self.sync_indicator_label.config(
                                text=" ".join(parts), foreground="green",
                            )
                        self._schedule_wintor_sync_clear()
                    else:
                        if self._wintor_sync_off_job is None:
                            def _do_hide():
                                self._wintor_sync_off_job = None
                                self._cancel_wintor_sync_clear_job()
                                if hasattr(self, "sync_indicator_frame"):
                                    self._hide_sync_indicator()
                                self.set_rx_status("")
                            self._wintor_sync_off_job = self.root.after(1500, _do_hide)
                try:
                    self.root.after(0, update_gui)
                except Exception:
                    pass

            self.WINTOR_modem.set_sync_callback(on_sync_status)

            def on_rx(text, crc_ok, fec_mode):
                # Emit the decoded text inline (no newline, no "[CRC OK]"
                # marker between frames) so consecutive frames concatenate
                # smoothly. CRC confirmation lives in a separate badge
                # next to the "Received Text" header that flashes after
                # each successful decode.
                if text:
                    self._rxview.emit(text, status="green" if crc_ok else "rx")
                if crc_ok:
                    try:
                        self.root.after(0, self._show_wintor_crc_badge)
                    except Exception:
                        pass

            self.WINTOR_modem.set_rx_callback(on_rx)

            def on_link(phase, role, peer_call, linked):
                # ARQ phase change handler. Push status to the GUI status bar
                # (top-of-window) and rebuild mode-summary.
                phase_up = (phase or "").upper()
                # Name the mode that is actually running -- the ARQ family
                # shares this handler, so a hardcoded "WinTOR" here shows up
                # in the RX window while Rattlegram-HF-ARQ is on the air.
                _name = self._arq_display_name(_wt_variant)
                if linked:
                    txt = f"{_name} LINKED with {peer_call or '?'} ({role})"
                elif phase_up == "CALLING" and peer_call:
                    txt = f"{_name} calling {peer_call}..."
                elif phase_up == "DISCONNECTING":
                    txt = f"{_name} disconnecting..."
                else:
                    txt = f"{_name} idle / listening"
                try:
                    # Status bar carries the full live state, role included.
                    # It is a single line that overwrites itself, so it can
                    # change as often as the link does without any cost.
                    self.root.after(0, lambda t=txt: self.status_var.set(t))

                    # The Received Text window gets GENUINE PHASE CHANGES only.
                    # The role alternates tx/rx on every ARQ cycle by design,
                    # so echoing role swaps here buries the decoded text in a
                    # wall of status lines - which is exactly what an operator
                    # reported. One marker per real transition, on its own
                    # line, and a trailing newline so the next decoded text
                    # starts clean instead of being appended to the marker.
                    _prev = getattr(self, "_arq_last_note_phase", None)
                    if phase_up != _prev:
                        self._arq_last_note_phase = phase_up
                        note = self._arq_phase_note(phase_up, _prev, peer_call, linked)
                        self._rxview.emit(f"\n{note}\n",
                                          status="green" if linked else "rx")
                except Exception:
                    pass

            self.WINTOR_modem.set_link_callback(on_link)

            if _wt_dbg:
                def on_dbg(msg):
                    print(msg)
                self.WINTOR_modem.set_dbg_callback(on_dbg)

            _wt_block = int(_wt_sr * 0.02)

            self._wintor_dropped_blocks = 0
            self.WINTOR_audio_queue = queue.Queue(maxsize=int(getattr(
                config, "WINTOR_AUDIO_QUEUE_MAX_BLOCKS", 600)))   # v164
            self.WINTOR_running = True

            # v145: the input comes from the shared opener - rt_capture's
            # process when "WINTOR" (the one tag of the whole ARQ family) is
            # named in config.AUDIO_CAPTURE_PROCESS_MODES, the in-process
            # stream otherwise.  Start/stop only: the family keeps its input
            # open while it transmits (the callback drops on
            # WINTOR_transmitting / WINTOR_rx_mute_until), so there is no
            # pause/resume.  The persistent output stream below stays here.
            self.WINTOR_audio_stream = self._open_input(
                "WINTOR", self.WINTOR_audio_callback, in_dev, float(_wt_sr),
                _wt_block, config.AUDIO_INPUT_LATENCY)

            # Persistent OutputStream at the chosen sample rate. Opens ONE
            # stream at the modem's native rate (48000) and keeps it open
            # for the modem's lifetime.
            # Using sd.play() per burst would reopen the device each call,
            # which on Windows MME shared mode silently picks up the OS audio
            # mixer's default rate (44100). The resulting 48->44.1 kHz
            # resampling shifts the FSK tones by ~9% (1600 Hz -> 1470 Hz)
            # and stretches symbol timing — audible to a human, but wrecks
            # the matched-filter sync at the receiver.
            self.WINTOR_output_stream = sd.OutputStream(
                samplerate=_wt_sr,
                channels=2,
                dtype="float32",
                device=out_dev,
                latency=getattr(config, "AUDIO_OUTPUT_LATENCY", "low"),
            )
            self.WINTOR_output_stream.start()

            self.WINTOR_rx_thread = threading.Thread(
                target=self.WINTOR_rx_worker, daemon=True, name="WINTOR_RX"
            )
            self.WINTOR_rx_thread.start()

            # R38 step-loop thread — drives modem.step() at the modem's
            # phase-dependent cadence (50 ms LINKED / 500 ms IDLE).
            self.WINTOR_step_thread = threading.Thread(
                target=self.WINTOR_step_worker, daemon=True, name="WINTOR_STEP"
            )
            self.WINTOR_step_thread.start()

            # TX-burst-pump thread — pops audio bursts from the modem,
            # keys PTT (lead), plays audio, releases PTT (tail).
            self.WINTOR_tx_pump_thread = threading.Thread(
                target=self.WINTOR_tx_pump_worker, daemon=True, name="WINTOR_TX_PUMP"
            )
            self.WINTOR_tx_pump_thread.start()

            self.send_button.config(state=tk.NORMAL)
            # WinTOR TX is asynchronous (ARQ runner retransmits etc.), so
            # the Abort button is meaningful for the entire session lifetime,
            # not just while a particular send_text call is in flight.
            self._set_abort_button_state(True)
            self.status_var.set(f"{self._arq_display_name(_wt_variant)} idle / listening")
            # Note: previously this kicked off a 5 s periodic HARQ-stats
            # refresh on the Tk main thread (root.after chain). Removed
            # after a main-thread freeze ("Not Responding")
            # observed shortly after LINKED. Cause unproven, but the
            # periodic job was the newest piece of mainthread work and
            # the simplest thing to back out. Stats are still queryable
            # programmatically via WINTOR_modem.harq_stats() and from
            # the Help menu's "WinTOR HARQ stats" item.

            # Always-on startup confirmation so we can verify thread health
            # in the log even when the SoftARQ debug checkbox is off.
            try:
                self._dbg(
                    f"WinTOR ready: phy={_wt_phy} mycall={_wt_call} sr={_wt_sr} "
                    f"baud={int(getattr(config, 'WINTOR_BAUD', 200))} "
                    f"ptt_lead={_wt_lead*1000:.0f}ms ptt_tail={_wt_tail*1000:.0f}ms "
                    f"in_dev={in_dev} out_dev={out_dev} "
                    f"rx_alive={self.WINTOR_rx_thread.is_alive()} "
                    f"step_alive={self.WINTOR_step_thread.is_alive()} "
                    f"tx_pump_alive={self.WINTOR_tx_pump_thread.is_alive()}"
                )
            except Exception:
                pass

            cat_port = self.cat_port_var.get() if self.cat_port_var.get() else None
            cat_addr_str = self.cat_addr_var.get().strip()
            cat_address = config.DEFAULT_CAT_ADDR_INT
            if cat_addr_str:
                try:
                    cat_address = int(cat_addr_str, 16) if cat_addr_str.startswith(("0x", "0X")) else int(cat_addr_str, 16)
                except ValueError:
                    try:
                        cat_address = int(cat_addr_str, 10)
                    except ValueError:
                        cat_address = config.DEFAULT_CAT_ADDR_INT
            try:
                cat_baud = int(self.cat_baud_var.get())
            except (ValueError, AttributeError):
                cat_baud = config.DEFAULT_CAT_BAUD
            ptt_port = self.ptt_port_var.get() if self.ptt_port_var.get() else None
            try:
                ptt_baud = int(self.ptt_baud_var.get())
            except (ValueError, AttributeError):
                ptt_baud = config.DEFAULT_PTT_BAUD
            ptt_line = self.ptt_line_var.get() if self.ptt_line_var.get() else config.DEFAULT_PTT_LINE
            ptt_invert = self.ptt_invert_var.get() if hasattr(self, "ptt_invert_var") else False
            active_tab = self._active_radio_mode(cat_port, ptt_port)

            if active_tab == "CAT" and cat_port:
                import time as _time
                if self.ptt:
                    try: self.ptt.close()
                    except Exception: pass
                    self.ptt = None
                    _time.sleep(0.3)
                current_cat_port = getattr(self.cat, "port", None) if self.cat else None
                if cat_port != current_cat_port:
                    if self.cat:
                        try: self.cat.close()
                        except Exception: pass
                        self.cat = None
                        _time.sleep(0.3)
                    self.cat = CatControl(port=cat_port, baud=cat_baud, address=cat_address)
            elif active_tab == "PTT" and ptt_port:
                if self.cat:
                    try: self.cat.close()
                    except Exception: pass
                    self.cat = None
                current_ptt_port = getattr(self.ptt, "port", None) if self.ptt else None
                if ptt_port != current_ptt_port:
                    if self.ptt:
                        try: self.ptt.close()
                        except Exception: pass
                        self.ptt = None
                    self.ptt = ComPttControl(port=ptt_port, baud=ptt_baud, line=ptt_line, invert=ptt_invert)

            # WinTOR deliberately does NOT use RSID. Stop the receiver so its
            # periodic secondary-code FFT search (every ~30 s) does not eat
            # audio-callback CPU and starve the WinTOR runner of fresh samples.
            # Observed in lab tests: each RSID heartbeat correlated with a
            # 9-17 s gap in slave ACKs (slave runner falling behind because
            # the audio callback was delayed by RSID processing).
            self._stop_rsid_receiver()
            self._write_waterfall_offset()
            self._update_mode_summary()

        except Exception as e:
            self.WINTOR_running = False
            messagebox.showerror("WinTOR Error", f"Failed to start WinTOR:\n{e}")
            import traceback
            traceback.print_exc()

    def stop_wintor(self):
        """Stop WinTOR modem."""
        # Gate the audio callback FIRST. PortAudio's InputStream callback can
        # already be inside _wrap_callback (one or two blocks in flight) when
        # abort()/close() runs below; with this flag set those late callbacks
        # short-circuit instead of touching state the next mode will reassign.
        self._wintor_callback_disabled = True
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self._set_abort_button_state(False)
        self.status_var.set("Stopping WinTOR...")
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.root.update_idletasks()

        was_running = self.WINTOR_running
        self.WINTOR_running = False
        if not was_running and not self.WINTOR_modem:
            self.status_var.set("Stopped")
            return

        # Safety: release PTT before tearing down the audio + CAT stack.
        # If the modem was mid-burst (TX-pump thread inside stream.write),
        # the stop sequence below will close audio devices and may close
        # the CAT port, leaving PTT physically held if not explicitly
        # released here.
        try:
            self._set_ptt(False)
        except Exception as e:
            self._dbg(f"stop_wintor: _set_ptt(False) raised: {e}")
            try:
                if getattr(self, "cat", None) and getattr(self.cat, "set_ptt", None):
                    self.cat.set_ptt(False)
            except Exception:
                pass

        # Tear down PortAudio streams with abort() before stop()/close().
        # WinTOR is unique among modes in keeping BOTH a persistent InputStream
        # AND a persistent OutputStream open for its entire lifetime — all
        # other modes use sd.play() for one-shot TX bursts, which sidesteps
        # PortAudio's dual-stream-close race on Windows. Order matters:
        # output first (it owns the playback queue), then input.
        try:
            if self.WINTOR_output_stream:
                try:
                    self.WINTOR_output_stream.abort()
                except Exception:
                    pass
                self.WINTOR_output_stream.close()
        except Exception:
            pass
        self.WINTOR_output_stream = None

        # v145: the input goes back through the shared opener (a capture
        # process is paused and kept for the family's next start; an
        # in-process stream is stopped and closed).
        try:
            self._release_input("WINTOR", self.WINTOR_audio_stream)
        except Exception:
            pass
        self.WINTOR_audio_stream = None

        # Global PortAudio stop. After many rapid WinTOR<->X switches the
        # PortAudio internal buffer pool degrades — the next mode's
        # InputStream ends up receiving indata buffers that point at
        # freed/uninitialised memory, producing NaN samples and
        # eventually a C-level access violation in the audio callback.
        # sd.stop() forces PortAudio to release whatever cached
        # buffers/threads it has from the just-closed WinTOR streams
        # before the next mode opens a fresh InputStream.
        try:
            sd.stop()
        except Exception:
            pass

        if self.WINTOR_modem is not None:
            try:
                self.WINTOR_modem._reset()
            except Exception:
                pass
        self.WINTOR_modem = None
        old_q = self.WINTOR_audio_queue
        self.WINTOR_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass

        if self.WINTOR_rx_thread and self.WINTOR_rx_thread.is_alive():
            self.WINTOR_rx_thread.join(timeout=0.5)
        if self.WINTOR_step_thread and self.WINTOR_step_thread.is_alive():
            self.WINTOR_step_thread.join(timeout=1.0)
        if self.WINTOR_tx_pump_thread and self.WINTOR_tx_pump_thread.is_alive():
            self.WINTOR_tx_pump_thread.join(timeout=1.0)
        self.WINTOR_rx_thread = None
        self.WINTOR_step_thread = None
        self.WINTOR_tx_pump_thread = None
        self.WINTOR_transmitting = False

        if (not self.running and not self.SoftARQ_running and not self.Olivia_running
                and not self.CSS_running and not self.FHSS_running and not self.IFKP_running
                and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running
                and not self.VGR4FSK_running and not self.RTTY_running
                and not self.LIGHTFHSS_running and not self.WINTOR_running):
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass

        self._rsid_buffering = False
        self._stop_rsid_receiver()
        self.status_var.set("Stopped")
        self._update_mode_summary()

    def WINTOR_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for WinTOR."""
        if self._wintor_callback_disabled:
            # Stale callback from a stream that's mid-shutdown. Touching
            # anything past this point (wav_record, RSID feed, queue.put)
            # races with the next mode's startup and triggers a C-level
            # crash. Return fast and let PortAudio drain on its own.
            return
        # Below the shutdown gate on purpose: the stream is already dying up
        # there and _dbg reaches the GUI.  Shared by the whole ARQ family
        # (WinTOR, WinTOR-FEC, Rattlegram-HF-ARQ) - one stream, one tag.
        self._audio_cb_health("WinTOR", frames,
                              getattr(config, "WINTOR_SAMPLE_RATE", 48000), status, now=now)
        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)
        # One-shot audit of the RX path. A mode that hears nothing looks
        # exactly like a decoder that cannot decode, so name the gate that
        # swallowed the audio rather than leaving the log silent (the debug
        # log must show what fails).
        _gate = None
        if self._rsid_buffering:
            _gate = "RSID buffering"
        elif self._wav_playback_active:
            _gate = "WAV playback active"
        elif self.WINTOR_transmitting:
            _gate = "own TX in progress"
        elif time.time() < self.WINTOR_rx_mute_until:
            _gate = "post-TX RX mute"
        elif self.WINTOR_audio_queue is None:
            _gate = "no audio queue"
        if not getattr(self, "_wintor_rx_audit_done", False):
            try:
                import numpy as _np
                _rms = float(_np.sqrt(_np.mean(_np.asarray(indata, dtype=_np.float64) ** 2)))
            except Exception:
                _rms = -1.0
            if _gate is None:
                self._wintor_rx_audit_done = True
                self._dbg(f"ARQ: RX audio flowing (first block rms={_rms:.4f}, "
                          f"{getattr(indata, 'shape', '?')})")
            else:
                # Only report a gate once per gate so a long mute does not spam.
                _seen = getattr(self, "_wintor_rx_gates_seen", None)
                if _seen is None:
                    _seen = self._wintor_rx_gates_seen = set()
                if _gate not in _seen:
                    _seen.add(_gate)
                    self._dbg(f"ARQ: RX audio dropped ({_gate}, rms={_rms:.4f})")
        if _gate is not None:
            return
        q = self.WINTOR_audio_queue
        if q is not None:
            block = indata.copy()
            try:
                q.put_nowait(block)
            except queue.Full:
                # v164: the FHSS v136 pattern - count and log the drop and keep
                # the NEWEST block (drop the oldest), so a log can say "0 queue
                # drops" or name the loss; before, the block was dropped silently.
                self._wintor_dropped_blocks = getattr(self, "_wintor_dropped_blocks", 0) + 1
                if (self._wintor_dropped_blocks <= 3
                        or self._wintor_dropped_blocks % 10 == 0):
                    self._dbg(f"WINTOR RX queue overflow: dropped "
                              f"{self._wintor_dropped_blocks} block(s) - the burst in flight cannot decode")
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(block)
                except queue.Full:
                    pass

    def WINTOR_rx_worker(self):
        """RX worker — drains audio queue, feeds runner via modem.feed_audio_block."""
        while self.WINTOR_running:
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.WINTOR_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(getattr(config, "QUEUE_GET_TIMEOUT_S", 0.1)))
            except queue.Empty:
                continue

            if not self.WINTOR_running:
                break

            modem = self.WINTOR_modem
            if modem is None:
                continue

            try:
                modem.feed_audio_block(block[:, 0] if block.ndim > 1 else block.flatten())
            except Exception as e:
                if self.WINTOR_running:
                    print(f"[WinTOR RX Error] {e}")

    def WINTOR_step_worker(self):
        """R38 step-loop — ticks modem.step() at phase-dependent cadence."""
        while self.WINTOR_running:
            modem = self.WINTOR_modem
            if modem is None:
                time.sleep(0.1)
                continue
            try:
                modem.step()
            except Exception as e:
                if self.WINTOR_running:
                    print(f"[WinTOR STEP Error] {e}")
                time.sleep(0.1)
                continue
            # phase-dependent sleep: 50 ms LINKED/CALLING, 500 ms IDLE
            try:
                tick = float(modem.tick_interval_s)
            except Exception:
                tick = 0.05
            time.sleep(max(0.01, min(0.5, tick)))

    def WINTOR_tx_pump_worker(self):
        """TX pump — pops bursts from the modem, keys PTT, plays audio, releases PTT.

        Each burst is (audio, ptt_off_t, played_event). PTT is asserted before
        audio starts (lead time already baked into the modem's own-TX window)
        and released after the audio has finished plus the configured tail.
        """
        try:
            ptt_lead_ms = int(self.ptt_lead_var.get())
        except (ValueError, AttributeError):
            ptt_lead_ms = 200
        try:
            ptt_tail_ms = int(self.ptt_tail_var.get())
        except (ValueError, AttributeError):
            ptt_tail_ms = 200
        sr = int(getattr(self.WINTOR_modem, "sample_rate", 0)
                 or self._arq_cfg("SAMPLE_RATE", 48000))
        out_dev = self.get_selected_out_device()
        # Minimum gap between consecutive PTT cycles to avoid back-to-back
        # keying that some PTT relays/CAT interfaces don't like and that
        # also wastes channel time (~47 ms back-to-back observed in long
        # tests). 250 ms is enough to be safely above any radio's PTT
        # debounce window while keeping protocol turnaround tight.
        _last_ptt_off_t = 0.0
        _min_ptt_gap_s = 0.25

        while self.WINTOR_running:
            modem = self.WINTOR_modem
            if modem is None:
                time.sleep(0.1)
                continue
            burst = modem.pop_tx_burst()
            if burst is None:
                time.sleep(0.02)
                continue
            # Enforce minimum gap since previous PTT_OFF
            now_m = time.monotonic()
            need_wait = (_last_ptt_off_t + _min_ptt_gap_s) - now_m
            if need_wait > 0:
                time.sleep(need_wait)
            audio, ptt_off_t, played_event = burst
            # Track whether PTT was actually keyed so the finally block can
            # guarantee release without spamming the CAT/relay when PTT was
            # never asserted in this burst.
            _ptt_keyed_this_burst = False
            ptt_on = False
            try:
                # Apply TX volume, master TX-level slider, and polarity.
                # WINTOR_TX_VOLUME=1.0 keeps the internal amplitude
                # (cfg.amplitude=0.5) without extra scaling, since over-air
                # tests confirm 0.5 is sufficient for modulation. Other modes
                # default to 0.8.
                #
                # The master TX-level slider (self.tx_output_scale, 0..1) is the
                # same GUI control every other mode honours: sd.play modes apply
                # it in _play_tx_audio at play-time, SCAMP/Olivia via the engine
                # callback. WinTOR drives its own persistent OutputStream here,
                # so the master scale has to be applied on this path too — read
                # LIVE per burst so the level set before/between bursts is what
                # goes out. Polarity stays polarity-only (no double-scale).
                tx_vol = float(self._arq_cfg("TX_VOLUME", 1.0))
                master_scale = float(getattr(self, "tx_output_scale", 1.0))
                audio = (audio * tx_vol * master_scale).astype("float32")
                audio = self._apply_signal_polarity_to_tx(audio)

                # AUTOTEST ONLY: pass the burst through a Watterson HF channel
                # before it goes out. A wired test link is a virtual cable, which
                # is a perfect channel, so a mode can pass every wired test and
                # still fall over on the air. With --auto-test-channel the
                # cable carries an already-faded signal, giving real sound
                # cards and real timing with an ionosphere in between.
                #
                # Armed only by the --auto-test-channel argument, so normal
                # operation can never reach it. Never enable this on a radio.
                _at_ch = getattr(self, "_autotest_tx_channel", None)
                if _at_ch is not None:
                    try:
                        audio = _at_ch.process(audio)
                    except Exception as e:
                        self._dbg(f"ARQ: autotest TX channel raised {e}")

                play_s = audio.size / float(sr) if sr > 0 else 0.0

                # Broadcast mono → stereo (both channels carry the same
                # signal). Some USB CODEC radio interfaces (e.g. IC-7300/7600)
                # only modulate the transmit signal when BOTH stereo
                # channels carry audio; sd.play() with a 1-D array writes
                # only channel 1 on some host APIs, leaving the radio's
                # modulator silent.
                audio_out = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1, 1)
                audio_out = np.repeat(audio_out, 2, axis=1)
                # v152: PortAudio's blocking MME write hands the LAST PARTIAL host buffer
                # (0-12 ms on the test PC) to the device only when the next write arrives
                # or the stream stops, so the final symbol(s) of every burst left the radio
                # at the START of the next burst and ~10 % of plain-WinTOR frames failed
                # their CRC on the last bit (linkprobe_2026-09-13: burst_forensics.py,
                # pa_tail_test.py). Trailing silence INSIDE the same write puts that
                # remainder in the padding instead of in the frame.
                _pad_n = int(round(float(getattr(config, "WINTOR_TX_TAIL_PAD_S", 0.05)) * float(sr)))
                if _pad_n > 0:
                    audio_out = np.concatenate(
                        [audio_out, np.zeros((_pad_n, audio_out.shape[1]), dtype=np.float32)]
                    )

                # WinTOR does NOT use RSID — AUTO-CAL conflicts with the
                # RSID MFSK tones inside the 1100-1700 Hz band. All other
                # modes' RSID handling is unaffected.

                ptt_on = self._ptt_enabled()
                self._dbg(
                    f"ARQ: TX burst {audio.size}samp ({play_s:.2f}s) "
                    f"dev={out_dev} ch=2 ptt_enabled={ptt_on} "
                    f"phase={getattr(self.WINTOR_modem.runner, 'phase', '?')}"
                )

                self.WINTOR_transmitting = True
                self.WINTOR_modem.runner.tx_inhibit = True   # paranoia; modem already suppresses

                # Key PTT (only with PTT hardware), then sleep the lead.
                # The lead and tail sleeps are OUTSIDE the PTT condition on
                # purpose: the modem's own-TX window (_flush_pending_tx)
                # counts lead + play + tail whether or not PTT is enabled,
                # so a PTT-less station that skipped them played 0.4 s early
                # and was still deaf when the peer replied (seen on a wired test link).
                if ptt_on:
                    self._set_ptt(True)
                    _ptt_keyed_this_burst = True
                    if self.cat and getattr(self.cat, "enabled", False):
                        time.sleep(0.2)
                time.sleep(ptt_lead_ms / 1000.0)

                # Write directly into the persistent OutputStream (opened at the
                # right sample rate in start_wintor). stream.write() blocks while
                # transferring samples to the device's ring buffer; we then wait
                # for the remaining buffered samples to drain before declaring
                # the burst done. NEVER use sd.play() here — it reopens the
                # device with potentially-resampled host-API negotiation.
                stream = self.WINTOR_output_stream
                if stream is None:
                    raise RuntimeError("WINTOR_output_stream is not open")
                self._wav_record_tx_audio(audio)
                # TX-playback EXCEPTION (card field tx_playback="wintor_stream"):
                # WinTOR writes to its persistent real-time ARQ OutputStream, already
                # scaled above via master_scale. New modes should NOT copy this — use
                # the shared _stream_play_audio player so the scale can't be bypassed.
                self._tx_note_peak(float(np.max(np.abs(audio_out))))
                stream.write(audio_out)
                # Buffer drain: estimate ~2 × default_low_output_latency, capped
                # to a reasonable upper bound. Without this the next pop_tx_burst
                # could key PTT off before the last buffered samples reach the
                # radio.
                drain_s = max(0.05, float(getattr(stream, 'latency', (0.1, 0.1))[0]) * 2.0
                              if isinstance(getattr(stream, 'latency', None), (tuple, list))
                              else 0.10)
                time.sleep(min(0.30, drain_s))
                self._dbg(f"ARQ: TX done ({play_s:.2f}s) -> releasing PTT")

                time.sleep(ptt_tail_ms / 1000.0)
                _last_ptt_off_t = time.monotonic()

                self.WINTOR_rx_mute_until = time.time() + float(getattr(config, "POST_TX_RX_MUTE", 0.05))
            except Exception as e:
                if self.WINTOR_running:
                    print(f"[WinTOR TX Error] {type(e).__name__}: {e}")
                    import traceback; traceback.print_exc()
            finally:
                # CRITICAL: always release PTT if we asserted it. Previously
                # PTT-OFF lived inside the try block, so any exception raised
                # by stream.write() / drain / wav-record left the radio
                # keyed indefinitely (reported: stuck PTT requiring
                # physical power-cycle of the radio).
                if _ptt_keyed_this_burst:
                    try:
                        self._set_ptt(False)
                    except Exception as ptt_e:
                        # Last-ditch direct CAT call — if _set_ptt() raised
                        # because of an internal indirection bug, go straight
                        # to the underlying CAT object. Worst case the radio
                        # stays keyed and the operator sees the error, but we
                        # tried twice.
                        try:
                            if self.cat and getattr(self.cat, "set_ptt", None):
                                self.cat.set_ptt(False)
                        except Exception:
                            pass
                        print(f"[WinTOR TX PTT-OFF ERROR] {type(ptt_e).__name__}: {ptt_e}")
                self.WINTOR_transmitting = False
                try:
                    played_event.set()
                except Exception:
                    pass

    def _schedule_wintor_sync_clear(self) -> None:
        hold_s = float(self._arq_cfg("RX_SYNC_HOLD_S", 5.0) or 5.0)

        def _arm():
            try:
                current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
            except Exception:
                current = ""
            if not _is_arq_mode(current):
                return
            self._cancel_wintor_sync_clear_job()
            self._wintor_sync_clear_token += 1
            tok = self._wintor_sync_clear_token
            self._wintor_sync_clear_job = self.root.after(
                int(hold_s * 1000),
                lambda: self._clear_wintor_sync_if_stale(tok),
            )

        try:
            self.root.after(0, _arm)
        except Exception:
            pass

    def _cancel_wintor_sync_clear_job(self):
        job = self._wintor_sync_clear_job
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
            self._wintor_sync_clear_job = None

    def _clear_wintor_sync_if_stale(self, token: int) -> None:
        if token != self._wintor_sync_clear_token:
            return
        try:
            current = (self.system_var.get() if hasattr(self, "system_var") else "").upper().strip()
        except Exception:
            current = ""
        if not _is_arq_mode(current):
            return
        if hasattr(self, "sync_indicator_frame"):
            self._hide_sync_indicator()
        self.set_rx_status("")

    def _pause_wintor_rx_stream_for_tx(self) -> bool:
        if not getattr(self, "WINTOR_running", False):
            return False
        if getattr(self, "WINTOR_audio_stream", None) is None:
            return False
        try:
            self.WINTOR_audio_stream.stop()
            self.WINTOR_audio_stream.close()
            self.WINTOR_audio_stream = None
            self._audio_cb_reset("WinTOR")
            return True
        except Exception:
            return False

    def _resume_wintor_rx_stream_after_tx(self) -> None:
        if not getattr(self, "WINTOR_running", False):
            return
        if getattr(self, "WINTOR_audio_stream", None) is not None:
            return
        try:
            in_dev = self.get_selected_in_device()
            # Take the rate from the modem that is actually running, not from
            # the WinTOR config constant: the FEC variant has its own
            # WINTORFEC_SAMPLE_RATE, and reopening the input stream at the
            # wrong rate after a transmission would silently break RX.
            _wt_sr = int(getattr(self.WINTOR_modem, "sample_rate", 0)
                         or getattr(config, "WINTOR_SAMPLE_RATE", 48000))
            _wt_block = int(_wt_sr * 0.02)
            self.WINTOR_audio_stream = sd.InputStream(
                callback=self.WINTOR_audio_callback,
                channels=1,
                samplerate=_wt_sr,
                blocksize=_wt_block,
                device=in_dev,
                dtype="float32",
                latency=config.AUDIO_INPUT_LATENCY,
            )
            self.WINTOR_audio_stream.start()
            if self.WINTOR_modem is not None:
                self.WINTOR_modem._reset()
        except Exception as e:
            print(f"[WinTOR RX Resume Error] {e}")


    def stop_Olivia(self):
        """Stop Olivia (fldigi-compatible) modem"""
        # Restore original stdout if it was replaced for debug
        if hasattr(self, 'original_stdout'):
            sys.stdout = self.original_stdout
            delattr(self, 'original_stdout')
        
        # Update UI immediately
        self.start_stop_button.config(text="Start", state=tk.NORMAL)
        self.send_button.config(state=tk.DISABLED)
        self.status_var.set("Stopping Olivia...")
        # Olivia does not use sync indicators (like SCAMP)
        self.root.update_idletasks()
        
        was_running = self.Olivia_running
        self.Olivia_running = False
        stop_ev = getattr(self, "_olivia_rx_stop", None)
        if stop_ev is not None:
            stop_ev.set()

        if not was_running and not self.Olivia_modem:
            self.status_var.set("Stopped")
            return
        
        # Stop audio stream
        try:
            # v139: closes an in-process stream; keeps a capture process
            # paused for the next start_Olivia (on_closing ends it).
            self._release_input("OLIVIA", self.Olivia_audio_stream)
        except Exception:
            pass
        self.Olivia_audio_stream = None
        
        # Cleanup modem and queue BEFORE join so worker exits promptly
        if self.Olivia_modem is not None:
            try:
                self.Olivia_modem._reset()
                self._dbg("Olivia modem reset on stop")
            except Exception:
                pass
        self.Olivia_modem = None
        self.Olivia_protocol = None
        old_q = self.Olivia_audio_queue
        self.Olivia_audio_queue = None
        if old_q is not None:
            try:
                while not old_q.empty():
                    old_q.get_nowait()
            except Exception:
                pass
        
        # Wait for RX thread to finish
        if self.Olivia_rx_thread and self.Olivia_rx_thread.is_alive():
            _jt = getattr(config, "RSID_MODE_REGISTRY", {}).get("OLIVIA", {}).get("rx_join_timeout", 0.5)
            self.Olivia_rx_thread.join(timeout=float(_jt))
        self.Olivia_transmitting = False
        
        # Only close radio if no other modem stack is active
        if not self.running and not self.SoftARQ_running and not self.CSS_running and not self.FHSS_running and not self.IFKP_running and not self.BS_running and not self.RATTLEGRAM_running and not self.RGHF_running and not self.VGR4FSK_running and not self.RTTY_running and not self.LIGHTFHSS_running and not self.WINTOR_running:
            try:
                if self.cat:
                    self.cat.close()
                    self.cat = None
            except Exception:
                pass
            try:
                if self.ptt:
                    self.ptt.close()
                    self.ptt = None
            except Exception:
                pass
        
        self._rsid_buffering = False
        self._stop_rsid_receiver()

        self.status_var.set("Stopped")
    
    _olivia_audio_cb_count = 0

    def Olivia_audio_callback(self, indata, frames, time_info, status, now=None):
        """Audio callback for Olivia"""
        self._audio_cb_health("Olivia", frames,
                              getattr(config, "OLIVIA_SAMPLE_RATE", 48000), status, now=now)

        self._olivia_audio_cb_count += 1
        if self._olivia_audio_cb_count == 1:
            self._dbg(f"Olivia audio callback FIRST CALL: frames={frames} rsid_enabled={self.rsid_enabled} receiver={self._rsid_receiver is not None}")
        elif self._olivia_audio_cb_count % 500 == 0:
            self._dbg(f"Olivia audio callback #{self._olivia_audio_cb_count}: rsid_receiver={self._rsid_receiver is not None} buffering={self._rsid_buffering}")

        self._wav_record_tap(indata)
        self._feed_rsid_rx(indata)

        if self._rsid_buffering:
            return

        if self._wav_playback_active:
            return
        
        # Don't process RX audio during TX or mute period
        if self.Olivia_transmitting or time.time() < self.Olivia_rx_mute_until:
            return
        
        q = self.Olivia_audio_queue
        if q is None:
            return
        
        block = indata[:, 0].copy()
        if self.signal_polarity_inverted:
            block *= -1.0
        try:
            q.put_nowait(block)
        except (queue.Full, AttributeError):
            # Step 6: count and log EVERY dropped block (the oldest is dropped,
            # the newest kept, as before), so a log can say "0 queue drops" or
            # name the loss; before, the block was dropped silently.
            self._olivia_dropped_blocks = getattr(self, "_olivia_dropped_blocks", 0) + 1
            self._dbg(f"Olivia RX queue overflow: dropped {self._olivia_dropped_blocks} block(s) "
                      f"(queue {q.maxsize}, {getattr(config, 'OLIVIA_SPEED_MODE', '?')} "
                      f"{getattr(config, 'OLIVIA_FEC_NAME', '?')}) - the FEC block in flight is lost")
            try:
                q.get_nowait()
            except (queue.Empty, AttributeError):
                pass
            try:
                q.put_nowait(block)
            except (queue.Full, AttributeError):
                pass

    def Olivia_rx_worker(self):
        """RX worker thread for Olivia - filters sync info like SCAMP.

        stop_ev is this thread's own stop signal (step 8, F1): start_Olivia
        puts it on the thread object, stop_Olivia sets it.
        """
        stop_ev = threading.current_thread().olivia_stop_ev
        while self.Olivia_running and not stop_ev.is_set():
            # All queue-driven workers: while the RSID handler
            # holds _rsid_buffering, WAIT without consuming.  The old check
            # sat AFTER queue.get(), so the ~40 ms buffering window at an
            # RSID re-detection drained and DISCARDED the queue's whole
            # backlog, including the preamble of the transmission being
            # detected.  Same fix as IFKP_rx_worker; see the note
            # there.  The callback already stops feeding during the window.
            if self._rsid_buffering:
                time.sleep(0.02)
                continue
            try:
                q = self.Olivia_audio_queue
                if q is None:
                    time.sleep(0.1)
                    continue
                block = q.get(timeout=float(config.QUEUE_GET_TIMEOUT_S))
            except queue.Empty:
                continue
            
            if not self.Olivia_running or stop_ev.is_set():
                break

            if self.Olivia_transmitting:
                continue

            modem = self.Olivia_modem
            if modem is None or stop_ev.is_set():
                continue

            try:
                txt = modem.process_buffer(block)
            except Exception as e:
                if self.Olivia_running:
                    print(f"[Olivia RX Error] {e}")
                continue

            if not txt:
                continue
            # A stopped session's text is not shown.
            if stop_ev.is_set():
                break

            # Filter out sync information like SCAMP does - only show clean text
            import re
            # Remove "[... RX]:" prefix without eating real message whitespace.
            # Important: Do NOT use "\s*" after "]:" and do NOT .strip() the whole chunk,
            # otherwise leading spaces at chunk boundaries get removed and words glue together.
            txt_clean, _rx_subs = re.subn(r'\n?\[[^\]]+\s*RX\]:', '', txt)
            # Modem output typically includes exactly one separator space after ']:'.
            # Remove only ONE leading whitespace char (preserves intentional leading spaces).
            # Only do this if we actually stripped an RX prefix (otherwise we might delete real whitespace).
            if _rx_subs and txt_clean and txt_clean[0] in (' ', '\t'):
                txt_clean = txt_clean[1:]
            # Only trim line breaks introduced by framing/debug output.
            # Keep spaces so multi-chunk messages keep correct word spacing.
            txt_clean = txt_clean.strip("\r\n")
            
            if self._rsid_buffering:
                continue
            # Only send to queue if there's actual text left after filtering
            if txt_clean:
                self._dbg(f"Olivia RX: '{txt_clean}'")
                self._rxview.emit(txt_clean)
    
    def SoftARQ_send_id(self, delay=0.0):
        """Send callsign ID for SoftARQ"""
        if not self.SoftARQ_running or not self.SoftARQ_modem:
            return
        
        callsign = self.callsign_var.get().strip()
        if not callsign:
            return
        
        if delay > 0:
            time.sleep(delay)
        
        cw_text = f"DE {callsign}"
        self.SoftARQ_transmitting = True
        
        try:
            audio = self.SoftARQ_modem.modulate_cw(cw_text)
            audio = self._apply_signal_polarity_to_tx(audio)
            if self._ptt_enabled():
                self._set_ptt(True)
                # Use CW pre-silence from config
                cw_pre_silence = config.CW_PRE_SILENCE_S
                time.sleep(cw_pre_silence)
            self._wav_record_tx_audio(audio)
            self._stream_play_audio(audio, config.SAMPLE_RATE, self.get_selected_out_device())
        except Exception as e:
            print(f"[CW Err] {e}")
        finally:
            if self._ptt_enabled():
                # Use CW post-silence from config
                cw_post_silence = config.CW_POST_SILENCE_S
                time.sleep(cw_post_silence)
                self._set_ptt(False)
            
            self.SoftARQ_transmitting = False
            self.SoftARQ_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
            if self.SoftARQ_modem:
                self.SoftARQ_modem._reset()

    def _build_callsign_id_payload(self) -> str:
        callsign = self.callsign_var.get().strip() if hasattr(self, "callsign_var") else ""
        return f"DE {callsign}" if callsign else ""

    def _generate_cw_audio(self, text: str, sample_rate: float, tone_hz: float, tx_gain: float) -> np.ndarray:
        """Generate plain CW (Morse) audio for any modem/system."""
        morse_code = {
            'A': '.-', 'B': '-...', 'C': '-.-.', 'D': '-..', 'E': '.', 'F': '..-.',
            'G': '--.', 'H': '....', 'I': '..', 'J': '.---', 'K': '-.-', 'L': '.-..',
            'M': '--', 'N': '-.', 'O': '---', 'P': '.--.', 'Q': '--.-', 'R': '.-.',
            'S': '...', 'T': '-', 'U': '..-', 'V': '...-', 'W': '.--', 'X': '-..-',
            'Y': '-.--', 'Z': '--..', '0': '-----', '1': '.----', '2': '..---',
            '3': '...--', '4': '....-', '5': '.....', '6': '-....', '7': '--...',
            '8': '---..', '9': '----.', '/': '-..-.', '?': '..--..', '.': '.-.-.-',
            ',': '--..--', '=': '-...-'
        }

        s = str(text or "").upper().strip()
        if not s:
            return np.zeros(0, dtype=np.float32)

        sr = max(2000.0, float(sample_rate))
        # Keep CW tone safely inside audio passband
        f = max(250.0, min(0.45 * sr, float(tone_hz)))
        try:
            wpm = int(getattr(config, "CW_DEFAULT_WPM", 20) or 20)
        except Exception:
            wpm = 20
        wpm = max(5, min(60, wpm))

        dot_len = 1.2 / float(wpm)
        dash_len = 3.0 * dot_len
        sym_space = dot_len
        char_space = 3.0 * dot_len
        word_space = 7.0 * dot_len
        ramp_s = max(0.0, float(getattr(config, "CW_RAMP_S", 0.005) or 0.0))
        pre_s = max(0.0, float(getattr(config, "CW_PRE_SILENCE_S", 0.5) or 0.0))
        post_s = max(0.0, float(getattr(config, "CW_POST_SILENCE_S", 0.2) or 0.0))
        gain = max(0.001, min(1.0, float(tx_gain)))

        segments: list[np.ndarray] = []

        def add_silence(duration: float) -> None:
            n = max(0, int(round(float(duration) * sr)))
            if n > 0:
                segments.append(np.zeros(n, dtype=np.float32))

        def add_tone(duration: float) -> None:
            n = max(1, int(round(float(duration) * sr)))
            t = np.arange(n, dtype=np.float32) / float(sr)
            y = np.sin(2.0 * np.pi * float(f) * t).astype(np.float32)
            rlen = min(n // 2, int(round(ramp_s * sr)))
            if rlen > 0:
                ramp = np.linspace(0.0, 1.0, rlen, dtype=np.float32)
                y[:rlen] *= ramp
                y[-rlen:] *= ramp[::-1]
            segments.append(y)

        add_silence(pre_s)
        for ch in s:
            if ch == " ":
                add_silence(word_space)
                continue
            code = morse_code.get(ch, "")
            if not code:
                continue
            for i, symbol in enumerate(code):
                if symbol == ".":
                    add_tone(dot_len)
                elif symbol == "-":
                    add_tone(dash_len)
                if i < len(code) - 1:
                    add_silence(sym_space)
            add_silence(char_space)
        add_silence(post_s)

        if not segments:
            return np.zeros(0, dtype=np.float32)
        out = np.concatenate(segments).astype(np.float32, copy=False)
        out *= gain
        return out
    
    # Methods used by ArqHandler
    def send_id(self, delay=0.0):
        """Send callsign ID in the currently selected system.

        If the active mode's modem is running, uses that mode's TX path.
        Otherwise falls back to a standalone CW sender that only needs
        an audio output device and PTT – no modem required.
        """
        payload = self._build_callsign_id_payload()
        if not payload:
            messagebox.showwarning("Warning", "Set callsign first (System -> Set Callsign...).")
            return

        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA") or "OLIVIA"
        sync_name = sync_name.upper().strip()

        if sync_name == "SOFTARQ":
            if self.SoftARQ_running and self.SoftARQ_modem:
                self.SoftARQ_send_id(delay)
                return

        if sync_name == "SCAMP":
            if SCAMP_AVAILABLE and self.running and self.modem and self.engine:
                def do_send_id_scamp():
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        sr = float(getattr(getattr(self.modem, "cfg", None), "sample_rate", 48000))
                        tx_freq = getattr(self.modem, "_tx_freq_hz", None)
                        if tx_freq is None:
                            tx_freq = float(getattr(getattr(self.modem, "cfg", None), "center_freq_hz", 1500.0))
                        try:
                            tx_volume = float(getattr(config, "SCAMP_TX_VOLUME", getattr(config, "TX_VOLUME", 0.2)))
                        except Exception:
                            tx_volume = 0.2
                        samples = self._generate_cw_audio(payload, sr, float(tx_freq), tx_volume)
                        if samples.size == 0:
                            return
                        samples = self._apply_signal_polarity_to_tx(samples)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        self.transmitting = True
                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        # Master TX scale applied LIVE in engine callback.
                        if self.engine is not None and hasattr(self.engine, "set_tx_scale"):
                            self.engine.set_tx_scale(float(getattr(self, "tx_output_scale", 1.0)))

                        self._engine_enqueue_tx(samples, sr)
                        self.engine.wait_tx_done()
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.transmitting = False
                        self.rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.modem:
                            self.modem.reset_rx()

                threading.Thread(target=do_send_id_scamp, daemon=True).start()
                return

        if sync_name == "CSS":
            if CSS_AVAILABLE and self.CSS_running and self.CSS_modem:
                def do_send_id_css():
                    paused_rx_stream = False
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        if bool(getattr(config, "CSS_RELEASE_RX_STREAM_DURING_TX", True)):
                            paused_rx_stream = self._pause_css_rx_stream_for_tx()
                            if paused_rx_stream:
                                try:
                                    settle_s = float(getattr(config, "CSS_RX_STREAM_RELEASE_SETTLE_S", 0.12))
                                except Exception:
                                    settle_s = 0.12
                                if settle_s > 0.0:
                                    time.sleep(settle_s)
                        self.CSS_transmitting = True
                        css_sr = float(getattr(self.CSS_modem, "sample_rate", getattr(config, "CSS_SAMPLE_RATE", 48000)))
                        tx_freq = getattr(self.CSS_modem, "_tx_freq", None)
                        if tx_freq is None:
                            tx_freq = float(getattr(self.CSS_modem, "center_freq", 1500.0))
                        try:
                            tx_volume = float(getattr(config, "CSS_TX_VOLUME", getattr(config, "TX_VOLUME", 0.2)))
                        except Exception:
                            tx_volume = 0.2
                        audio = self._generate_cw_audio(payload, css_sr, float(tx_freq), tx_volume)
                        if audio.size == 0:
                            return
                        audio = self._apply_signal_polarity_to_tx(audio)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        self._stream_play_audio(audio, css_sr, self.get_selected_out_device())
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.CSS_transmitting = False
                        css_rx_while_tx = bool(getattr(config, "CSS_RX_WHILE_TX", True))
                        if css_rx_while_tx:
                            # Post-PTT noise burst; see CSS_POST_TX_ACQ_MUTE_S.
                            self.CSS_rx_mute_until = time.time() + float(
                                getattr(config, "CSS_POST_TX_ACQ_MUTE_S", 6.0))
                            if self.CSS_modem:
                                self.CSS_modem._reset()
                        else:
                            self.CSS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                            if self.CSS_modem:
                                self.CSS_modem._reset()
                        if paused_rx_stream:
                            try:
                                self._resume_css_rx_stream_after_tx()
                            except Exception:
                                pass

                threading.Thread(target=do_send_id_css, daemon=True).start()
                return

        if sync_name in ("FHSS", "FHSS8"):
            if FHSS_AVAILABLE and self.FHSS_running and self.FHSS_modem:
                def do_send_id_fhss():
                    paused_rx_stream = False
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        if bool(getattr(config, "FHSS_RELEASE_RX_STREAM_DURING_TX", True)):
                            paused_rx_stream = self._pause_fhss_rx_stream_for_tx()
                            if paused_rx_stream:
                                settle_s = float(getattr(config, "FHSS_RX_STREAM_RELEASE_SETTLE_S", 0.12))
                                if settle_s > 0.0:
                                    time.sleep(settle_s)
                        self.FHSS_transmitting = True
                        fhss_sr = float(getattr(self.FHSS_modem, "sample_rate", getattr(config, "FHSS_SAMPLE_RATE", 48000)))
                        tx_freq = getattr(self.FHSS_modem, "_tx_freq", None)
                        if tx_freq is None:
                            tx_freq = float(getattr(self.FHSS_modem, "center_freq", 1500.0))
                        try:
                            tx_volume = float(getattr(config, "FHSS_TX_VOLUME", getattr(config, "TX_VOLUME", 0.2)))
                        except Exception:
                            tx_volume = 0.2
                        audio = self._generate_cw_audio(payload, fhss_sr, float(tx_freq), tx_volume)
                        if audio.size == 0:
                            return
                        audio = self._apply_signal_polarity_to_tx(audio)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        self._wav_record_tx_audio(audio)
                        self._stream_play_audio(audio, fhss_sr, self.get_selected_out_device())
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.FHSS_transmitting = False
                        self.FHSS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.FHSS_modem:
                            self.FHSS_modem._reset()
                        if paused_rx_stream:
                            try:
                                self._resume_fhss_rx_stream_after_tx()
                            except Exception:
                                pass

                threading.Thread(target=do_send_id_fhss, daemon=True).start()
                return

        if sync_name == "VGR4FSK":
            if VGR4FSK_AVAILABLE and self.VGR4FSK_running and self.VGR4FSK_modem:
                def do_send_id_vgr4fsk():
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        paused_rx_stream = False
                        if bool(getattr(config, "VGR4FSK_RELEASE_RX_STREAM_DURING_TX", True)):
                            paused_rx_stream = self._pause_vgr4fsk_rx_stream_for_tx()
                            if paused_rx_stream:
                                time.sleep(0.12)
                        self.VGR4FSK_transmitting = True
                        vgr_sr = float(getattr(config, "VGR4FSK_SAMPLE_RATE", 48000))
                        tx_freq = getattr(self.VGR4FSK_modem, "_tx_freq", None)
                        if tx_freq is None:
                            tx_freq = float(getattr(self.VGR4FSK_modem, "center_freq", 1500.0))
                        try:
                            tx_volume = float(getattr(config, "VGR4FSK_TX_VOLUME", getattr(config, "TX_VOLUME", 0.2)))
                        except Exception:
                            tx_volume = 0.2
                        audio = self._generate_cw_audio(payload, vgr_sr, float(tx_freq), tx_volume)
                        if audio.size == 0:
                            return
                        audio = self._apply_signal_polarity_to_tx(audio)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        self._wav_record_tx_audio(audio)
                        self._stream_play_audio(audio, vgr_sr, self.get_selected_out_device())
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.VGR4FSK_transmitting = False
                        self.VGR4FSK_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.VGR4FSK_modem:
                            self.VGR4FSK_modem._reset()
                        if paused_rx_stream:
                            try:
                                self._resume_vgr4fsk_rx_stream_after_tx()
                            except Exception:
                                pass

                threading.Thread(target=do_send_id_vgr4fsk, daemon=True).start()
                return

        if sync_name == "IFKP":
            if IFKP_AVAILABLE and self.IFKP_running and self.IFKP_modem:
                def do_send_id_ifkp():
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        self.IFKP_transmitting = True
                        ifkp_sr = float(getattr(self.IFKP_modem, "sample_rate", getattr(config, "IFKP_SAMPLE_RATE", 48000)))
                        tx_freq = getattr(self.IFKP_modem, "_tx_freq", None)
                        if tx_freq is None:
                            tx_freq = float(getattr(self.IFKP_modem, "center_freq", 1500.0))
                        try:
                            tx_volume = float(getattr(config, "IFKP_TX_VOLUME", getattr(config, "TX_VOLUME", 0.2)))
                        except Exception:
                            tx_volume = 0.2
                        audio = self._generate_cw_audio(payload, ifkp_sr, float(tx_freq), tx_volume)
                        if audio.size == 0:
                            return
                        audio = self._apply_signal_polarity_to_tx(audio)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        self._wav_record_tx_audio(audio)
                        self._stream_play_audio(audio, ifkp_sr, self.get_selected_out_device())
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.IFKP_transmitting = False
                        self.IFKP_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.IFKP_modem:
                            self.IFKP_modem._reset()

                threading.Thread(target=do_send_id_ifkp, daemon=True).start()
                return

        if sync_name == "BITSCHREIBER":
            if BS_AVAILABLE and self.BS_running and self.BS_modem:
                def do_send_id_bs():
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        self.BS_transmitting = True
                        bs_sr = float(getattr(config, "BS_SAMPLE_RATE", 48000))
                        tx_freq = getattr(self.BS_modem, "_tx_freq", None)
                        if tx_freq is None:
                            tx_freq = float(getattr(self.BS_modem, "center_freq", 1500.0))
                        try:
                            tx_volume = float(getattr(config, "BS_TX_VOLUME", 0.2))
                        except Exception:
                            tx_volume = 0.2
                        audio = self._generate_cw_audio(payload, bs_sr, float(tx_freq), tx_volume)
                        if audio.size == 0:
                            return
                        audio = self._apply_signal_polarity_to_tx(audio)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        self._wav_record_tx_audio(audio)
                        self._stream_play_audio(audio, bs_sr, self.get_selected_out_device())
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.BS_transmitting = False
                        self.BS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.BS_modem:
                            self.BS_modem._reset()

                threading.Thread(target=do_send_id_bs, daemon=True).start()
                return

        if sync_name == "OLIVIA":
            if OLIVIA_FLDIGI_AVAILABLE and self.Olivia_running and self.Olivia_modem:
                def do_send_id_olivia():
                    ptt_lead_ms = 200
                    ptt_tail_ms = 200
                    try:
                        if delay > 0:
                            time.sleep(delay)
                        self.Olivia_transmitting = True
                        olivia_sr = float(getattr(config, "OLIVIA_SAMPLE_RATE", getattr(config, "SAMPLE_RATE", 48000)))
                        tx_freq = float(getattr(self.Olivia_modem, "center_freq", getattr(config, "CENTER_FREQ", 1500.0)))
                        try:
                            tx_volume = float(getattr(config, "OLIVIA_TX_VOLUME", getattr(config, "TX_VOLUME", 0.2)))
                        except Exception:
                            tx_volume = 0.2
                        audio = self._generate_cw_audio(payload, olivia_sr, tx_freq, tx_volume)
                        if audio.size == 0:
                            return
                        audio = self._apply_signal_polarity_to_tx(audio)

                        try:
                            ptt_lead_ms = int(self.ptt_lead_var.get())
                        except (ValueError, AttributeError):
                            ptt_lead_ms = 200
                        try:
                            ptt_tail_ms = int(self.ptt_tail_var.get())
                        except (ValueError, AttributeError):
                            ptt_tail_ms = 200

                        if self._ptt_enabled():
                            self._set_ptt(True)
                            if self.cat and getattr(self.cat, "enabled", False):
                                time.sleep(0.2)
                            time.sleep(ptt_lead_ms / 1000.0)
                            time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)

                        self._wav_record_tx_audio(audio)
                        self._stream_play_audio(audio, olivia_sr, self.get_selected_out_device())
                        self.status_var.set("ID sent")
                    except Exception as e:
                        self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
                    finally:
                        try:
                            if self._ptt_enabled():
                                time.sleep(ptt_tail_ms / 1000.0)
                                self._set_ptt(False)
                        except Exception:
                            pass
                        self.Olivia_transmitting = False
                        self.Olivia_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.Olivia_modem:
                            self.Olivia_modem._reset()

                threading.Thread(target=do_send_id_olivia, daemon=True).start()
                return

        self._send_id_standalone(payload, delay)

    def _send_id_standalone(self, payload: str, delay: float = 0.0):
        """Standalone CW-ID sender – works regardless of active mode.

        Uses _generate_cw_audio + sd.play directly with default config
        parameters.  Only requires an audio output device (and PTT if
        configured).
        """
        out_dev = self.get_selected_out_device()
        if out_dev is None:
            messagebox.showwarning("Warning", "Select an audio output device first.")
            return

        def do_send_id_standalone():
            ptt_lead_ms = 200
            ptt_tail_ms = 200
            try:
                if delay > 0:
                    time.sleep(delay)
                sr = float(getattr(config, "SAMPLE_RATE", 48000))
                tx_freq = float(getattr(config, "CENTER_FREQ", 1500.0))
                try:
                    tx_volume = float(getattr(config, "TX_VOLUME", 0.2))
                except Exception:
                    tx_volume = 0.2
                audio = self._generate_cw_audio(payload, sr, tx_freq, tx_volume)
                if audio.size == 0:
                    return
                audio = self._apply_signal_polarity_to_tx(audio)

                try:
                    ptt_lead_ms = int(self.ptt_lead_var.get())
                except (ValueError, AttributeError):
                    ptt_lead_ms = 200
                try:
                    ptt_tail_ms = int(self.ptt_tail_var.get())
                except (ValueError, AttributeError):
                    ptt_tail_ms = 200

                if self._ptt_enabled():
                    self._set_ptt(True)
                    if self.cat and getattr(self.cat, "enabled", False):
                        time.sleep(0.2)
                    time.sleep(ptt_lead_ms / 1000.0)

                self._wav_record_tx_audio(audio)
                self._stream_play_audio(audio, sr, out_dev)
                self.status_var.set("ID sent")
            except Exception as e:
                self.root.after(0, lambda msg=str(e): messagebox.showerror("Error", f"Could not send ID: {msg}"))
            finally:
                try:
                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)
                except Exception:
                    pass

        threading.Thread(target=do_send_id_standalone, daemon=True).start()
    
    def physical_transmit(self, text_or_bytes, fec_type):
        """Physical transmission - used by ArqHandler"""
        if not self.SoftARQ_running or not self.SoftARQ_modem:
            return

        paused_rx_stream = self._pause_softarq_rx_stream_for_tx()
        if paused_rx_stream:
            time.sleep(0.12)
        self.SoftARQ_transmitting = True

        try:
            data_audio = self.SoftARQ_modem.modulate(text_or_bytes, fec_type=fec_type)
            data_audio = self._apply_signal_polarity_to_tx(data_audio)
            arq_sr = float(config.SAMPLE_RATE)
            self._dbg(f"SoftARQ TX: {len(data_audio)} samples ({len(data_audio)/arq_sr:.2f}s) FEC={fec_type}")

            arq_center = float(getattr(self.SoftARQ_modem, 'center_freq', config.OLIVIA_CENTER_FREQ))
            # ARQ frames never include RSID. For control frames (ACK/NACK/EOT) it would
            # trigger the remote RSID detector → ~10s buffering → frame missed. For data
            # frames it wastes 10s per packet; both stations already negotiate ARQ mode
            # before the session, so RSID adds no information.
            _is_arq_frame = fec_type.upper() in (
                "ARQ_ACK", "ARQ_NACK", "ARQ_EOT", "ARQ_DATA",
                "ARQ_LINK_REQ", "ARQ_LINK_ACK", "ARQ_DISC_REQ", "ARQ_DISC_ACK",
            )
            rsid_audio = None if _is_arq_frame else self._get_rsid_tx_audio(arq_sr, arq_center)
            if rsid_audio is not None:
                rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

            if self._ptt_enabled():
                self._set_ptt(True)
                tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                if self.cat and getattr(self.cat, 'enabled', False):
                    time.sleep(0.2)
                time.sleep(tx_vis_duration + tx_vis_silence)
            self._play_tx_audio(rsid_audio, data_audio, arq_sr, self.get_selected_out_device(), "SoftARQ")
        except Exception as e:
            print(f"[TX Err] {e}")
        finally:
            if self._ptt_enabled():
                time.sleep(0.1)
                self._set_ptt(False)

            self.SoftARQ_transmitting = False
            self.SoftARQ_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
            if self.SoftARQ_modem:
                self.SoftARQ_modem._reset()
            if paused_rx_stream:
                try:
                    self._resume_softarq_rx_stream_after_tx()
                except Exception:
                    pass
    
    @property
    def selected_fec(self):
        """Selected FEC type - used by ArqHandler"""
        if not self.SoftARQ_running or not self.SoftARQ_modem:
            return None
        fec_type = self.shared_fec_var.get() if hasattr(self, "shared_fec_var") else "RS"
        fec_type = fec_type or "RS"
        return self.SoftARQ_modem.fec_from_name(fec_type)
    
    def send_text(self):
        """Send only new text (after tx_sent_end) from the send window. Incremental sending."""
        text = self.tx_text.get("1.0", tk.END).strip()
        if not text:
            return
        old_end = min(getattr(self, "tx_sent_end", 0), len(text))
        payload = text[old_end:]
        if not payload:
            payload = text
            old_end = 0
        new_end = len(text)
        self.tx_abort_requested = False
        self._set_abort_button_state(True)

        # First check which system is selected in the dropdown menu
        sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA") or "OLIVIA"
        sync_name = sync_name.upper().strip()
        
        self._dbg(f"send_text: system='{sync_name}' payload='{payload[:60]}' SCAMP={self.running} Olivia={getattr(self,'Olivia_running',False)} CSS={getattr(self,'CSS_running',False)} FHSS={getattr(self,'FHSS_running',False)} IFKP={getattr(self,'IFKP_running',False)} BS={getattr(self,'BS_running',False)}")
    
        # Check if the selected system is actually running
        if sync_name == "SCAMP":
            if not SCAMP_AVAILABLE:
                messagebox.showerror("Error", "SCAMP modules are not available")
                return
            if not (self.running and self.modem and self.engine):
                messagebox.showwarning("Warning", "SCAMP is not started. Start SCAMP first.")
                return
        elif sync_name == "CSS":
            if not CSS_AVAILABLE:
                messagebox.showerror("Error", "HFCSS modules are not available")
                return
            if not (self.CSS_running and self.CSS_modem):
                messagebox.showwarning("Warning", "HFCSS is not started. Start HFCSS first.")
                return
        elif sync_name in ("FHSS", "FHSS8"):
            if not FHSS_AVAILABLE:
                messagebox.showerror("Error", "FHSS modules are not available")
                return
            if not (self.FHSS_running and self.FHSS_modem):
                messagebox.showwarning("Warning", "FHSS is not started. Start FHSS first.")
                return
        elif sync_name == "IFKP":
            if not IFKP_AVAILABLE:
                messagebox.showerror("Error", "IFKP modules are not available")
                return
            if not (self.IFKP_running and self.IFKP_modem):
                messagebox.showwarning("Warning", "IFKP is not started. Start IFKP first.")
                return
        elif sync_name == "BITSCHREIBER":
            if not BS_AVAILABLE:
                messagebox.showerror("Error", "BitSchreiber modules are not available")
                return
            if not (self.BS_running and self.BS_modem):
                messagebox.showwarning("Warning", "BitSchreiber is not started. Start BitSchreiber first.")
                return
        elif sync_name == "RATTLEGRAM":
            if not RATTLEGRAM_AVAILABLE:
                messagebox.showerror("Error", "Rattlegram modules are not available")
                return
            if not (self.RATTLEGRAM_running and self.RATTLEGRAM_modem):
                messagebox.showwarning("Warning", "Rattlegram is not started. Start Rattlegram first.")
                return
        elif sync_name == "RGHF":
            if not RGHF_AVAILABLE:
                messagebox.showerror("Error", "Rattlegram-HF modules are not available")
                return
            if not (self.RGHF_running and self.RGHF_modem):
                messagebox.showwarning("Warning", "Rattlegram-HF is not started. Start Rattlegram-HF first.")
                return
        elif sync_name == "VGR4FSK":
            if not VGR4FSK_AVAILABLE:
                messagebox.showerror("Error", "VGR4FSK modules are not available")
                return
            if not (self.VGR4FSK_running and self.VGR4FSK_modem):
                messagebox.showwarning("Warning", "VGR4FSK is not started. Start VGR4FSK first.")
                return
        elif sync_name == "RTTY":
            if not RTTY_AVAILABLE:
                messagebox.showerror("Error", "RTTY modules are not available")
                return
            if not (self.RTTY_running and self.RTTY_modem):
                messagebox.showwarning("Warning", "RTTY is not started. Start RTTY first.")
                return
        elif sync_name == "LIGHTFHSS":
            if not LIGHTFHSS_AVAILABLE:
                messagebox.showerror("Error", "LightFHSS modules are not available")
                return
            if not (self.LIGHTFHSS_running and self.LIGHTFHSS_modem):
                messagebox.showwarning("Warning", "LightFHSS is not started. Start LightFHSS first.")
                return
        elif _is_arq_mode(sync_name):
            _label = self._arq_display_name(sync_name)
            if not self._wintor_backend_available(sync_name):
                messagebox.showerror("Error", f"{_label} modules are not available")
                return
            if not (self.WINTOR_running and self.WINTOR_modem):
                messagebox.showwarning("Warning", f"{_label} is not started. Start {_label} first.")
                return
        elif sync_name == "OLIVIA":
            # Olivia (fldigi-compatible) – no FEC/ARQ
            if not OLIVIA_FLDIGI_AVAILABLE:
                messagebox.showerror("Error", "Olivia (fldigi-compatible) modules are not available")
                return
            if not (self.Olivia_running and self.Olivia_modem):
                messagebox.showwarning("Warning", "Olivia is not started. Start Olivia first.")
                return
        else:  # SoftARQ
            if not OLIVIA_AVAILABLE or not FEC_ARQ_AVAILABLE:
                if not OLIVIA_AVAILABLE:
                    messagebox.showerror("Error", "SoftARQ modules are not available")
                else:
                    messagebox.showerror("Error", "FEC/ARQ modules are not available")
                return
            if not (self.SoftARQ_running and self.SoftARQ_modem):
                messagebox.showwarning("Warning", "SoftARQ is not started. Start SoftARQ first.")
                return
    
        # Send via selected system based on dropdown choice, not on which is currently running
        if sync_name == "SCAMP":
            # SCAMP send – transmits only the payload (new text)
            def do_send_scamp():
                try:
                    self.fec_var.get() or "golay"
                    
                    frames = self.modem.text_to_frames(payload, append_cr=True)
                    samples = self.modem.frames_to_audio(frames)
                    
                    try:
                        tx_volume = float(getattr(config, "SCAMP_TX_VOLUME",
                                                  getattr(config, "TX_VOLUME", 0.2)))
                        samples = samples * tx_volume
                    except (AttributeError, ValueError):
                        samples = samples * 0.2

                    scamp_sample_rate = 48000
                    # RSID must ride the SAME frequency the modem transmits data at,
                    # so RSID and data are never announced on different centres.
                    scamp_center = self.modem.effective_tx_freq() if self.modem else 1500.0

                    rsid_audio = self._get_rsid_tx_audio(scamp_sample_rate, scamp_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)
                        samples = np.concatenate([rsid_audio, samples])

                    # Apply TX effects (scale + polarity) to data audio before enqueue
                    samples = self._apply_signal_polarity_to_tx(samples)

                    audio_duration = len(samples) / scamp_sample_rate
                    
                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200
                    
                    audio_latency_margin = max(0.2, audio_duration * 0.15)
                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + audio_latency_margin
                    
                    self._start_tx_countdown(estimated_total, 0, 0)
                    
                    self.transmitting = True
                    
                    if self.tx_abort_requested:
                        self.transmitting = False
                        self._tx_abort_cleanup("SCAMP")
                        return
                    
                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(config.TX_VIS_TONE_DURATION_S + config.TX_VIS_SILENCE_AFTER_S)
                    
                    if self.tx_abort_requested:
                        self.transmitting = False
                        self._tx_abort_cleanup("SCAMP")
                        return

                    # Master TX scale is applied LIVE in the engine callback
                    # (engine.set_tx_scale), so the slider regulates amplitude in
                    # real time during the whole transmission. Sync current value
                    # now; _on_tx_level_change keeps it updated while sending.
                    if self.engine is not None and hasattr(self.engine, "set_tx_scale"):
                        self.engine.set_tx_scale(float(getattr(self, "tx_output_scale", 1.0)))

                    self._wav_record_tx_audio(samples)
                    self._dbg(f"SCAMP TX: Enqueuing {len(samples)} samples ({len(samples)/scamp_sample_rate:.2f}s) @ {scamp_sample_rate} Hz")
                    self._engine_enqueue_tx(samples, scamp_sample_rate)
                    self.engine.wait_tx_done()
                    self._dbg("SCAMP TX: done")
                    
                    if self.tx_abort_requested:
                        self.transmitting = False
                        self._tx_abort_cleanup("SCAMP")
                        return
                    
                    # Release PTT
                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)
                    
                    # Stop countdown and hide progress indicator
                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    
                    self.transmitting = False
                    self.rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.modem:
                        self.modem.reset_rx()
                    
                    # Mark the entire payload as sent
                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                    
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
            
            threading.Thread(target=do_send_scamp, daemon=True).start()
            return

        if sync_name == "CSS":
            def do_send_css():
                paused_rx_stream = False
                try:
                    self._css_log(f"tx_begin payload_len={len(payload)}")
                    if bool(getattr(config, "CSS_RELEASE_RX_STREAM_DURING_TX", True)):
                        paused_rx_stream = self._pause_css_rx_stream_for_tx()
                        if paused_rx_stream:
                            self._css_log("tx_pause_local_rx_stream")
                            try:
                                settle_s = float(getattr(config, "CSS_RX_STREAM_RELEASE_SETTLE_S", 0.12))
                            except Exception:
                                settle_s = 0.12
                            if settle_s > 0.0:
                                time.sleep(settle_s)
                    self.CSS_transmitting = True
                    # Long texts go out as SEVERAL standard frames in one PTT
                    # session instead of one monolithic frame. Measured
                    # live: a 611-char reply is a 370 s frame, and the
                    # sample-clock/VFO drift between the stations (~16-25 ppm)
                    # slides the receiver's symbol window half a chip off after
                    # ~60 s - the tail of the frame decodes as garbage. At 48
                    # chars (~33 s) per frame each frame re-syncs fresh and
                    # decoded 99.8 % under the same measured drift offline.
                    # The receiver needs no changes: it re-acquires every
                    # preamble; repeated sync notices are suppressed in
                    # css_modem so the text chunks join cleanly.
                    try:
                        _max_chars = int(getattr(config, "CSS_TX_MAX_FRAME_CHARS", 0) or 0)
                    except Exception:
                        _max_chars = 0
                    # v159: the LAST frame carries the end-of-message mark
                    # (config CSS_END_OF_MESSAGE_MARK) so the receiver can
                    # tell that nothing follows; appended after the slicing,
                    # so the last frame may hold _max_chars + 1 chars (same
                    # symbol count as _max_chars in every variant).
                    _eom = str(getattr(config, "CSS_END_OF_MESSAGE_MARK", "") or "")
                    if _max_chars > 0 and len(payload) > _max_chars:
                        _gap_s = float(getattr(config, "CSS_TX_REPEAT_GAP_S", 0.35) or 0.35)
                        _gap = np.zeros(int(max(0.0, _gap_s) * float(getattr(config, "CSS_SAMPLE_RATE", 48000))), dtype=np.float32)
                        _pieces = []
                        _chunks = [payload[_off:_off + _max_chars] for _off in range(0, len(payload), _max_chars)]
                        _chunks[-1] += _eom
                        for _chunk in _chunks:
                            if _pieces and _gap.size:
                                _pieces.append(_gap)
                            _pieces.append(self.CSS_modem.modulate(_chunk, fec_type="RS"))
                        audio = np.concatenate(_pieces).astype(np.float32, copy=False)
                        self._css_log(f"tx_chunked frames={len(_chunks)} max_chars={_max_chars} end_mark={bool(_eom)}")
                    else:
                        audio = self.CSS_modem.modulate(payload + _eom, fec_type="RS")
                        self._css_log(f"tx_single_frame chars={len(payload)} end_mark={bool(_eom)}")
                    # Repeat CSS burst for robustness over virtual-cable multi-client setups.
                    try:
                        tx_repeat = int(getattr(config, "CSS_TX_REPEAT", 1) or 1)
                    except Exception:
                        tx_repeat = 1
                    tx_repeat = max(1, min(4, tx_repeat))
                    self._css_log(f"tx_cfg repeat={tx_repeat}")
                    if tx_repeat > 1:
                        try:
                            gap_s = float(getattr(config, "CSS_TX_REPEAT_GAP_S", 0.35) or 0.35)
                        except Exception:
                            gap_s = 0.35
                        gap_n = int(max(0.0, gap_s) * float(getattr(config, "CSS_SAMPLE_RATE", 48000)))
                        gap = np.zeros(gap_n, dtype=np.float32) if gap_n > 0 else np.zeros(0, dtype=np.float32)
                        chunks = []
                        for i in range(tx_repeat):
                            chunks.append(audio)
                            if i != (tx_repeat - 1) and gap_n > 0:
                                chunks.append(gap)
                        audio = np.concatenate(chunks).astype(np.float32, copy=False)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    css_sr = float(getattr(config, "CSS_SAMPLE_RATE", 48000))

                    # RSID rides the SAME frequency the modem transmits data at.
                    css_center = (self.CSS_modem.effective_tx_freq() if self.CSS_modem
                                  else float(getattr(config, "CSS_CENTER_FREQ", 1500.0)))
                    rsid_audio = self._get_rsid_tx_audio(css_sr, css_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / css_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / css_sr
                    audio_duration = rsid_len_s + data_len_s
                    self._dbg(f"CSS TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s total={audio_duration:.2f}s @ {css_sr} Hz")
                    self._css_log(f"tx_audio rsid={rsid_len_s:.3f}s data={data_len_s:.3f}s total={audio_duration:.3f}s sr={css_sr}")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.CSS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_css_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("CSS")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.CSS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_css_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("CSS")
                        return

                    self._play_tx_audio(rsid_audio, audio, css_sr, self.get_selected_out_device(), "CSS")
                    self._css_log("tx_play_done")

                    if self.tx_abort_requested:
                        self.CSS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_css_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("CSS")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.CSS_transmitting = False
                    css_rx_while_tx = bool(getattr(config, "CSS_RX_WHILE_TX", True))
                    if css_rx_while_tx:
                        # Post-PTT noise burst (measured live: false sync
                        # 4.7 s after PTT off ate the peer's whole reply);
                        # see CSS_POST_TX_ACQ_MUTE_S.
                        self.CSS_rx_mute_until = time.time() + float(
                            getattr(config, "CSS_POST_TX_ACQ_MUTE_S", 6.0))
                        if self.CSS_modem:
                            self.CSS_modem._reset()
                    else:
                        self.CSS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                        if self.CSS_modem:
                            self.CSS_modem._reset()
                    if paused_rx_stream:
                        try:
                            self._resume_css_rx_stream_after_tx()
                            self._css_log("tx_resume_local_rx_stream")
                        except Exception as e:
                            print(f"[HFCSS RX Resume Error] {e}")

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.CSS_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_css_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_css, daemon=True).start()
            return

        if sync_name == "BITSCHREIBER":
            def do_send_bs():
                paused_rx_stream = False
                try:
                    paused_rx_stream = self._pause_bs_rx_stream_for_tx()
                    if paused_rx_stream:
                        time.sleep(0.12)
                    self.BS_transmitting = True
                    bs_fec = self.bs_fec_var.get() if hasattr(self, "bs_fec_var") else "OOK"
                    audio = self.BS_modem.modulate(payload, fec_type=bs_fec)
                    try:
                        tx_repeat = int(getattr(config, "BS_TX_REPEAT", 1) or 1)
                    except Exception:
                        tx_repeat = 1
                    tx_repeat = max(1, min(4, tx_repeat))
                    if tx_repeat > 1:
                        try:
                            gap_s = float(getattr(config, "BS_TX_REPEAT_GAP_S", 0.5) or 0.5)
                        except Exception:
                            gap_s = 0.5
                        gap_n = int(max(0.0, gap_s) * float(getattr(config, "BS_SAMPLE_RATE", 48000)))
                        gap = np.zeros(gap_n, dtype=np.float32) if gap_n > 0 else np.zeros(0, dtype=np.float32)
                        chunks = []
                        for i in range(tx_repeat):
                            chunks.append(audio)
                            if i != (tx_repeat - 1) and gap_n > 0:
                                chunks.append(gap)
                        audio = np.concatenate(chunks).astype(np.float32, copy=False)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    bs_sr = float(getattr(config, "BS_SAMPLE_RATE", 48000))

                    # RSID rides the SAME frequency the modem transmits data at.
                    bs_center = (self.BS_modem.effective_tx_freq() if self.BS_modem
                                 else float(getattr(config, "BS_CENTER_FREQ", 1500.0)))
                    rsid_audio = self._get_rsid_tx_audio(bs_sr, bs_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / bs_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / bs_sr
                    audio_duration = rsid_len_s + data_len_s
                    self._dbg(f"BS TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s total={audio_duration:.2f}s @ {bs_sr} Hz")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.BS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_bs_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("BitSchreiber")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.BS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_bs_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("BitSchreiber")
                        return

                    self._play_tx_audio(rsid_audio, audio, bs_sr, self.get_selected_out_device(), "BS")

                    if self.tx_abort_requested:
                        self.BS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_bs_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("BitSchreiber")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.BS_transmitting = False
                    self.BS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.BS_modem:
                        self.BS_modem._reset()

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                finally:
                    self.BS_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_bs_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_bs, daemon=True).start()
            return

        if sync_name == "RATTLEGRAM":
            def do_send_rattlegram():
                try:
                    self.RATTLEGRAM_transmitting = True
                    if hasattr(self, 'callsign_var'):
                        cs = self.callsign_var.get().strip()
                        if cs:
                            self.RATTLEGRAM_modem._call_sign = cs
                    audio = self.RATTLEGRAM_modem.modulate(payload)
                    try:
                        tx_repeat = int(getattr(config, "RATTLEGRAM_TX_REPEAT", 1) or 1)
                    except Exception:
                        tx_repeat = 1
                    if self.rattlegram_combine_enabled:
                        tx_repeat = max(tx_repeat, 2)
                    tx_repeat = max(1, min(4, tx_repeat))
                    if tx_repeat > 1:
                        try:
                            gap_s = float(getattr(config, "RATTLEGRAM_TX_REPEAT_GAP_S", 0.5) or 0.5)
                        except Exception:
                            gap_s = 0.5
                        gap_n = int(max(0.0, gap_s) * float(getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000)))
                        gap = np.zeros(gap_n, dtype=np.float32)
                        chunks = []
                        for i in range(tx_repeat):
                            chunks.append(audio)
                            if i != (tx_repeat - 1) and gap_n > 0:
                                chunks.append(gap)
                        audio = np.concatenate(chunks).astype(np.float32, copy=False)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    rg_sr = float(getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000))

                    rg_center = float(getattr(self.RATTLEGRAM_modem, 'center_freq', getattr(config, "RATTLEGRAM_CENTER_FREQ", 1500.0)))
                    rsid_audio = self._get_rsid_tx_audio(rg_sr, rg_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / rg_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / rg_sr
                    audio_duration = rsid_len_s + data_len_s
                    self._dbg(f"Rattlegram TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s total={audio_duration:.2f}s @ {rg_sr} Hz")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.RATTLEGRAM_transmitting = False
                        self._tx_abort_cleanup("Rattlegram")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.RATTLEGRAM_transmitting = False
                        self._tx_abort_cleanup("Rattlegram")
                        return

                    self._play_tx_audio(rsid_audio, audio, rg_sr, self.get_selected_out_device(), "Rattlegram")

                    if self.tx_abort_requested:
                        self.RATTLEGRAM_transmitting = False
                        self._tx_abort_cleanup("Rattlegram")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.RATTLEGRAM_transmitting = False
                    self.RATTLEGRAM_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.RATTLEGRAM_modem:
                        self.RATTLEGRAM_modem._reset()

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                finally:
                    self.RATTLEGRAM_transmitting = False

            threading.Thread(target=do_send_rattlegram, daemon=True).start()
            return

        if sync_name == "RGHF":
            def do_send_rghf():
                try:
                    self.RGHF_transmitting = True
                    if hasattr(self, 'callsign_var'):
                        cs = self.callsign_var.get().strip()
                        if cs:
                            self.RGHF_modem._call_sign = cs
                    audio = self.RGHF_modem.modulate(payload)
                    try:
                        tx_repeat = int(getattr(config, "RGHF_TX_REPEAT", 1) or 1)
                    except Exception:
                        tx_repeat = 1
                    if self.rghf_combine_enabled:
                        tx_repeat = max(tx_repeat, 2)
                    tx_repeat = max(1, min(4, tx_repeat))
                    if tx_repeat > 1:
                        try:
                            gap_s = float(getattr(config, "RGHF_TX_REPEAT_GAP_S", 0.5) or 0.5)
                        except Exception:
                            gap_s = 0.5
                        gap_n = int(max(0.0, gap_s) * float(getattr(config, "RGHF_SAMPLE_RATE", 48000)))
                        gap = np.zeros(gap_n, dtype=np.float32)
                        chunks = []
                        for i in range(tx_repeat):
                            chunks.append(audio)
                            if i != (tx_repeat - 1) and gap_n > 0:
                                chunks.append(gap)
                        audio = np.concatenate(chunks).astype(np.float32, copy=False)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    rg_sr = float(getattr(config, "RGHF_SAMPLE_RATE", 48000))

                    rg_center = float(getattr(self.RGHF_modem, 'center_freq', getattr(config, "RGHF_CENTER_FREQ", 1500.0)))
                    rsid_audio = self._get_rsid_tx_audio(rg_sr, rg_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / rg_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / rg_sr
                    audio_duration = rsid_len_s + data_len_s
                    self._dbg(f"Rattlegram-HF TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s total={audio_duration:.2f}s @ {rg_sr} Hz")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.RGHF_transmitting = False
                        self._tx_abort_cleanup("Rattlegram-HF")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.RGHF_transmitting = False
                        self._tx_abort_cleanup("Rattlegram-HF")
                        return

                    self._play_tx_audio(rsid_audio, audio, rg_sr, self.get_selected_out_device(), "Rattlegram-HF")

                    if self.tx_abort_requested:
                        self.RGHF_transmitting = False
                        self._tx_abort_cleanup("Rattlegram-HF")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.RGHF_transmitting = False
                    self.RGHF_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.RGHF_modem:
                        self.RGHF_modem._reset()

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                finally:
                    self.RGHF_transmitting = False

            threading.Thread(target=do_send_rghf, daemon=True).start()
            return

        if sync_name in ("FHSS", "FHSS8"):
            def do_send_fhss():
                paused_rx_stream = False
                try:
                    if bool(getattr(config, "FHSS_RELEASE_RX_STREAM_DURING_TX", True)):
                        paused_rx_stream = self._pause_fhss_rx_stream_for_tx()
                        if paused_rx_stream:
                            settle_s = float(getattr(config, "FHSS_RX_STREAM_RELEASE_SETTLE_S", 0.12))
                            if settle_s > 0.0:
                                time.sleep(settle_s)
                    self.FHSS_transmitting = True
                    audio = self.FHSS_modem.modulate(payload, fec_type="RS")
                    try:
                        tx_repeat = max(1, min(4, int(getattr(config, "FHSS_TX_REPEAT", 1) or 1)))
                    except Exception:
                        tx_repeat = 1
                    if tx_repeat > 1:
                        gap_s = float(getattr(config, "FHSS_TX_REPEAT_GAP_S", 0.35) or 0.35)
                        gap_n = int(max(0.0, gap_s) * float(getattr(config, "FHSS_SAMPLE_RATE", 48000)))
                        gap = np.zeros(gap_n, dtype=np.float32) if gap_n > 0 else np.zeros(0, dtype=np.float32)
                        chunks = []
                        for i in range(tx_repeat):
                            chunks.append(audio)
                            if i < tx_repeat - 1 and gap_n > 0:
                                chunks.append(gap)
                        audio = np.concatenate(chunks).astype(np.float32, copy=False)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    fhss_sr = float(getattr(config, "FHSS_SAMPLE_RATE", 48000))

                    fhss_center = float(getattr(self.FHSS_modem, 'center_freq', 1500.0))
                    rsid_audio = self._get_rsid_tx_audio(fhss_sr, fhss_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / fhss_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / fhss_sr
                    audio_duration = rsid_len_s + data_len_s
                    self._dbg(f"FHSS TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s total={audio_duration:.2f}s @ {fhss_sr} Hz")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.FHSS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_fhss_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("FHSS")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.FHSS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_fhss_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("FHSS")
                        return

                    self._play_tx_audio(rsid_audio, audio, fhss_sr, self.get_selected_out_device(), "FHSS")

                    if self.tx_abort_requested:
                        self.FHSS_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_fhss_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("FHSS")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.FHSS_transmitting = False
                    self.FHSS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.FHSS_modem:
                        self.FHSS_modem._reset()
                    if paused_rx_stream:
                        try:
                            self._resume_fhss_rx_stream_after_tx()
                        except Exception as e:
                            print(f"[FHSS RX Resume Error] {e}")

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.FHSS_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_fhss_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_fhss, daemon=True).start()
            return

        if sync_name == "VGR4FSK":
            def do_send_vgr4fsk():
                paused_rx_stream = False
                try:
                    if bool(getattr(config, "VGR4FSK_RELEASE_RX_STREAM_DURING_TX", True)):
                        paused_rx_stream = self._pause_vgr4fsk_rx_stream_for_tx()
                        if paused_rx_stream:
                            time.sleep(0.12)
                    self.VGR4FSK_transmitting = True
                    audio = self.VGR4FSK_modem.modulate(
                        payload, fec_type=self._get_active_fec_for_rsid("VGR4FSK"))
                    audio = self._apply_signal_polarity_to_tx(audio)
                    vgr_sr = float(getattr(config, "VGR4FSK_SAMPLE_RATE", 48000))

                    vgr_center = float(getattr(self.VGR4FSK_modem, 'center_freq', 1500.0))
                    rsid_audio = self._get_rsid_tx_audio(vgr_sr, vgr_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / vgr_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / vgr_sr
                    audio_duration = rsid_len_s + data_len_s
                    self._dbg(f"VGR4FSK TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s total={audio_duration:.2f}s @ {vgr_sr} Hz")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.VGR4FSK_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_vgr4fsk_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("VGR4FSK")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.VGR4FSK_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_vgr4fsk_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("VGR4FSK")
                        return

                    self._play_tx_audio(rsid_audio, audio, vgr_sr, self.get_selected_out_device(), "VGR4FSK")

                    if self.tx_abort_requested:
                        self.VGR4FSK_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_vgr4fsk_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("VGR4FSK")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.VGR4FSK_transmitting = False
                    self.VGR4FSK_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.VGR4FSK_modem:
                        self.VGR4FSK_modem._reset()
                    if paused_rx_stream:
                        try:
                            self._resume_vgr4fsk_rx_stream_after_tx()
                        except Exception as e:
                            print(f"[VGR4FSK RX Resume Error] {e}")

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.VGR4FSK_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_vgr4fsk_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_vgr4fsk, daemon=True).start()
            return

        if sync_name == "RTTY":
            def do_send_rtty():
                paused_rx_stream = False
                try:
                    if bool(getattr(config, "RTTY_RELEASE_RX_STREAM_DURING_TX", True)):
                        paused_rx_stream = self._pause_rtty_rx_stream_for_tx()
                        if paused_rx_stream:
                            time.sleep(0.12)
                    self.RTTY_transmitting = True
                    # TX centre = the operator's waterfall click (update_modem_freq), 1500 Hz while Lock TX is on;
                    # the mark/space shift stays the modem's own.
                    _c = 1500.0 if self.tx_freq_locked else getattr(self, '_rtty_tx_center', None)
                    if _c is not None:
                        _half = (self.RTTY_modem._tx_mark_freq - self.RTTY_modem._tx_space_freq) / 2.0
                        self.RTTY_modem._tx_mark_freq = _c + _half
                        self.RTTY_modem._tx_space_freq = _c - _half
                    audio = self.RTTY_modem.modulate(payload)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    rtty_sr = float(getattr(config, "RTTY_SAMPLE_RATE", 44100))

                    # RSID and data share one centre: the ANCHORED TX pair
                    # (RTTY retune is RX-only; see rtty_modem.set_center_freq).
                    rtty_center = float((getattr(self.RTTY_modem, '_tx_mark_freq', 1585.0)
                                         + getattr(self.RTTY_modem, '_tx_space_freq', 1415.0)) / 2.0)
                    rsid_audio = self._get_rsid_tx_audio(rtty_sr, rtty_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / rtty_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / rtty_sr
                    audio_duration = rsid_len_s + data_len_s

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.RTTY_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_rtty_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("RTTY")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.RTTY_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_rtty_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("RTTY")
                        return

                    self._play_tx_audio(rsid_audio, audio, rtty_sr, self.get_selected_out_device(), "RTTY")

                    if self.tx_abort_requested:
                        self.RTTY_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_rtty_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("RTTY")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.RTTY_transmitting = False
                    self.RTTY_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.RTTY_modem:
                        self.RTTY_modem._reset()
                    if paused_rx_stream:
                        try:
                            self._resume_rtty_rx_stream_after_tx()
                        except Exception as e:
                            print(f"[RTTY RX Resume Error] {e}")

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.RTTY_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_rtty_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_rtty, daemon=True).start()
            return

        if sync_name == "LIGHTFHSS":
            def do_send_lightfhss():
                paused_rx_stream = False
                try:
                    if bool(getattr(config, "LIGHTFHSS_RELEASE_RX_STREAM_DURING_TX", True)):
                        paused_rx_stream = self._pause_lightfhss_rx_stream_for_tx()
                        if paused_rx_stream:
                            time.sleep(0.12)
                    self.LIGHTFHSS_transmitting = True
                    if self.LIGHTFHSS_modem is not None:
                        self.LIGHTFHSS_modem.is_transmitting = True
                    audio, n_syms, n_blocks, fec_name = self.LIGHTFHSS_modem.modulate(payload)
                    tx_vol = float(getattr(config, "LIGHTFHSS_TX_VOLUME", 0.8))
                    audio = (audio * tx_vol).astype("float32")
                    audio = self._apply_signal_polarity_to_tx(audio)
                    _lfhss_sr = float(getattr(config, "LIGHTFHSS_SAMPLE_RATE", 44100))

                    _lfhss_cf = float(getattr(config, "LIGHTFHSS_CENTER_FREQ", 1500.0))
                    rsid_audio = self._get_rsid_tx_audio(_lfhss_sr, _lfhss_cf)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / _lfhss_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / _lfhss_sr
                    audio_duration = rsid_len_s + data_len_s

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, "enabled", False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, n_syms, n_blocks)

                    if self.tx_abort_requested:
                        self.LIGHTFHSS_transmitting = False
                        if self.LIGHTFHSS_modem is not None:
                            self.LIGHTFHSS_modem.is_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_lightfhss_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("LightFHSS")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, "enabled", False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.LIGHTFHSS_transmitting = False
                        if self.LIGHTFHSS_modem is not None:
                            self.LIGHTFHSS_modem.is_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_lightfhss_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("LightFHSS")
                        return

                    self._play_tx_audio(rsid_audio, audio, _lfhss_sr, self.get_selected_out_device(), "LightFHSS")

                    if self.tx_abort_requested:
                        self.LIGHTFHSS_transmitting = False
                        if self.LIGHTFHSS_modem is not None:
                            self.LIGHTFHSS_modem.is_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_lightfhss_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("LightFHSS")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.LIGHTFHSS_transmitting = False
                    if self.LIGHTFHSS_modem is not None:
                        self.LIGHTFHSS_modem.is_transmitting = False
                    self.LIGHTFHSS_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if paused_rx_stream:
                        try:
                            self._resume_lightfhss_rx_stream_after_tx()
                        except Exception as e:
                            print(f"[LightFHSS RX Resume Error] {e}")

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.LIGHTFHSS_transmitting = False
                    if self.LIGHTFHSS_modem is not None:
                        self.LIGHTFHSS_modem.is_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_lightfhss_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_lightfhss, daemon=True).start()
            return

        if _is_arq_mode(sync_name):
            # WinTOR ARQ: Send button does NOT modulate audio directly.
            # We dispatch local commands (/connect, /disconnect, /cancel)
            # to the runner, otherwise the payload is queued in the ARQ
            # text buffer. The step-loop thread renders + transmits frames
            # at the right time (gated by peer-carrier-clear).
            payload_text = payload if isinstance(payload, str) else payload.decode("utf-8", errors="replace")
            stripped = payload_text.strip()
            modem = self.WINTOR_modem
            if modem is None:
                messagebox.showwarning("Warning", "WinTOR is not started.")
                return

            lower = stripped.lower()
            try:
                if lower.startswith("/connect"):
                    parts = stripped.split(None, 1)
                    if len(parts) < 2 or not parts[1].strip():
                        self._rxview.emit("\nUsage: /connect <callsign>")
                    else:
                        peer = parts[1].strip().upper()
                        ok = modem.connect(peer)
                        self._dbg(
                            f"ARQ: /connect {peer} -> ok={ok} "
                            f"phase={modem.runner.phase} is_master={modem.runner.is_master}"
                        )
                        # Not "OK", and not green: connect() reports only that
                        # the call started. The peer may be switched off. Green
                        # is reserved for the "linked to <call>" marker, which
                        # appears when the peer has actually answered.
                        if ok:
                            msg = f"\n/connect {peer} -> calling, waiting for an answer"
                        else:
                            msg = (f"\n/connect {peer} -> REJECTED "
                                   f"(already {getattr(modem.runner, 'phase', '?')})")
                        self._rxview.emit(msg, status="rx")
                elif lower in ("/disconnect", "/qrt"):
                    ok = modem.disconnect()
                    self._dbg(f"ARQ: /disconnect -> ok={ok} phase={modem.runner.phase}")
                    self._rxview.emit(
                        f"\n/disconnect -> {'queued' if ok else 'REJECTED (not linked)'}",
                        status="green" if ok else "rx")
                elif lower == "/cancel":
                    modem.cancel()
                    self._dbg(f"ARQ: /cancel -> phase={modem.runner.phase}")
                    self._rxview.emit("\n/cancel -> back to IDLE")
                else:
                    # Plain text — queue into the runner. If we're not
                    # linked/calling, the runner buffer just sits idle until
                    # /connect succeeds and the link comes up.
                    modem.queue_text(payload_text)
                    self._dbg(f"ARQ: queue_text({len(payload_text)} chars), phase={modem.runner.phase}")
                    self._rxview.emit(f"\n[queued] {payload_text}", status="tx")
                self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
            except Exception as e:
                messagebox.showerror("WinTOR Error", f"WinTOR command failed: {e}")
            return

        if sync_name == "IFKP":
            def do_send_ifkp():
                try:
                    self.IFKP_transmitting = True
                    fec_name = self.ifkp_fec_var.get() if hasattr(self, "ifkp_fec_var") else "VITERBI"
                    audio = self.IFKP_modem.modulate(payload, fec_type=fec_name)
                    audio = self._apply_signal_polarity_to_tx(audio)
                    ifkp_sr = float(getattr(config, "IFKP_SAMPLE_RATE", 48000))

                    # RSID rides the SAME frequency the modem transmits data at.
                    ifkp_center = (self.IFKP_modem.effective_tx_freq() if self.IFKP_modem
                                   else float(getattr(config, "IFKP_CENTER_FREQ", 1500.0)))
                    rsid_audio = self._get_rsid_tx_audio(ifkp_sr, ifkp_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    rsid_len_s = len(rsid_audio) / ifkp_sr if rsid_audio is not None else 0.0
                    data_len_s = len(audio) / ifkp_sr
                    audio_duration = rsid_len_s + data_len_s
                    psk_tx_on = bool(getattr(config, "IFKP_PSK_OVERLAY_TX", False))
                    self._dbg(
                        f"IFKP TX: rsid={rsid_len_s:.2f}s data={data_len_s:.2f}s "
                        f"total={audio_duration:.2f}s @ {ifkp_sr} Hz, FEC={fec_name}, "
                        f"PSK_TX={'ON (overlay added to phase)' if psk_tx_on else 'OFF (legacy MFSK only)'}"
                    )
                    _ifkp_txf = getattr(self.IFKP_modem, '_tx_freq', None)
                    _ifkp_data_freq = float(_ifkp_txf) if _ifkp_txf is not None else float(ifkp_center)
                    self._dbg(
                        f"IFKP TX FREQ: data tx_freq={_ifkp_data_freq:.1f}Hz "
                        f"(modem center_freq={ifkp_center:.1f}Hz, _tx_freq={_ifkp_txf}), "
                        f"RSID center={ifkp_center:.1f}Hz"
                    )

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = audio_duration + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence
                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.IFKP_transmitting = False
                        self._tx_abort_cleanup("IFKP")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.IFKP_transmitting = False
                        self._tx_abort_cleanup("IFKP")
                        return

                    self._play_tx_audio(rsid_audio, audio, ifkp_sr, self.get_selected_out_device(), "IFKP")

                    if self.tx_abort_requested:
                        self.IFKP_transmitting = False
                        self._tx_abort_cleanup("IFKP")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")
                    self.IFKP_transmitting = False
                    self.IFKP_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.IFKP_modem:
                        self.IFKP_modem._reset()

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.IFKP_transmitting = False
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass

            threading.Thread(target=do_send_ifkp, daemon=True).start()
            return

        # Olivia (fldigi-compatible) sending - continuous without chunks
        if sync_name == "OLIVIA":
            _olivia_tx_id = id(self)
            def do_send_Olivia():
                paused_rx_stream = False
                try:
                    self._dbg(f"do_send_Olivia ENTER thread={threading.current_thread().name} obj={_olivia_tx_id}")
                    if self.Olivia_transmitting:
                        self._dbg(f"do_send_Olivia ABORT: already transmitting!")
                        return
                    paused_rx_stream = self._pause_olivia_rx_stream_for_tx()
                    if paused_rx_stream:
                        time.sleep(0.12)
                    self.Olivia_transmitting = True

                    fec_tx_name = type(self.Olivia_modem.proto.fec_handler).__name__
                    self.root.after(0, lambda: self.status_var.set(
                        f"TX Olivia FEC: {getattr(config, 'OLIVIA_FEC_NAME', '?')} ({fec_tx_name})"))

                    olivia_sr = float(config.OLIVIA_SAMPLE_RATE)
                    # v140: the RSID announces the canonical centre of the TX bin
                    # (effective_tx_freq), never the centre variable - the data
                    # tones sit on the 15.625-Hz FirstCarrier grid.
                    olivia_center = float(self.Olivia_modem.effective_tx_freq())
                    out_dev = self.get_selected_out_device()

                    rsid_audio = self._get_rsid_tx_audio(olivia_sr, olivia_center)
                    if rsid_audio is not None:
                        rsid_audio = self._apply_signal_polarity_to_tx(rsid_audio)

                    data_audio = self.Olivia_modem.modulate(payload, fec_type="")
                    data_audio = self._apply_signal_polarity_to_tx(data_audio)

                    rsid_len_s = len(rsid_audio) / olivia_sr if rsid_audio is not None else 0.0
                    data_len_s = len(data_audio) / olivia_sr
                    total_s = rsid_len_s + data_len_s
                    self._dbg(f"Olivia TX: RSID={rsid_len_s:.1f}s + DATA={data_len_s:.1f}s = {total_s:.1f}s, FEC={getattr(config, 'OLIVIA_FEC_NAME', '?')}")

                    try:
                        ptt_lead_ms = int(self.ptt_lead_var.get())
                    except (ValueError, AttributeError):
                        ptt_lead_ms = 200
                    try:
                        ptt_tail_ms = int(self.ptt_tail_var.get())
                    except (ValueError, AttributeError):
                        ptt_tail_ms = 200

                    ptt_delay = 0.2 if (self.cat and getattr(self.cat, 'enabled', False)) else 0.0
                    tx_vis_duration = config.TX_VIS_TONE_DURATION_S
                    tx_vis_silence = config.TX_VIS_SILENCE_AFTER_S
                    estimated_total = total_s + (ptt_lead_ms / 1000.0) + (ptt_tail_ms / 1000.0) + ptt_delay + tx_vis_duration + tx_vis_silence

                    self._start_tx_countdown(estimated_total, 0, 0)

                    if self.tx_abort_requested:
                        self.Olivia_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_olivia_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("Olivia")
                        return

                    if self._ptt_enabled():
                        self._set_ptt(True)
                        if self.cat and getattr(self.cat, 'enabled', False):
                            time.sleep(0.2)
                        time.sleep(ptt_lead_ms / 1000.0)
                        time.sleep(tx_vis_duration + tx_vis_silence)

                    if self.tx_abort_requested:
                        self.Olivia_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_olivia_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("Olivia")
                        return

                    if rsid_audio is not None:
                        self._dbg(f"do_send_Olivia: RSID START ({rsid_len_s:.1f}s) dev={out_dev}")
                        self._wav_record_tx_audio(rsid_audio)
                        # Use the master-scaled streaming player (applies tx_output_scale
                        # per chunk in real time) so the TX-level slider regulates Olivia
                        # like every other mode — was raw sd.play, which bypassed the scale.
                        self._stream_play_audio(rsid_audio, olivia_sr, out_dev)
                        self._dbg(f"do_send_Olivia: RSID DONE")

                    if self.tx_abort_requested:
                        self.Olivia_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_olivia_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("Olivia")
                        return

                    self._dbg(f"do_send_Olivia: DATA START ({data_len_s:.1f}s) dev={out_dev}")
                    self._wav_record_tx_audio(data_audio)
                    self._stream_play_audio(data_audio, olivia_sr, out_dev)
                    self._dbg(f"do_send_Olivia: DATA DONE")

                    if self.tx_abort_requested:
                        self.Olivia_transmitting = False
                        if paused_rx_stream:
                            try: self._resume_olivia_rx_stream_after_tx()
                            except Exception: pass
                        self._tx_abort_cleanup("Olivia")
                        return

                    if self._ptt_enabled():
                        time.sleep(ptt_tail_ms / 1000.0)
                        self._set_ptt(False)

                    self._stop_tx_countdown()
                    self._update_tx_progress("")

                    self.Olivia_transmitting = False
                    self.Olivia_rx_mute_until = time.time() + float(config.POST_TX_RX_MUTE)
                    if self.Olivia_modem:
                        self.Olivia_modem._reset()
                    if paused_rx_stream:
                        self._resume_olivia_rx_stream_after_tx()

                    self.root.after(0, lambda o=old_end, n=new_end: self._mark_tx_sent(o, n))
                    self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))

                except Exception as e:
                    error_msg = str(e)
                    self._stop_tx_countdown()
                    self._set_abort_button_state(False)
                    self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                    self._update_tx_progress("")
                    self.Olivia_transmitting = False
                    if paused_rx_stream:
                        try:
                            self._resume_olivia_rx_stream_after_tx()
                        except Exception:
                            pass
                    try:
                        if self._ptt_enabled():
                            self._set_ptt(False)
                    except Exception:
                        pass
            
            self._dbg(f"send_text OLIVIA: launching do_send_Olivia thread, payload_len={len(payload)}")
            threading.Thread(target=do_send_Olivia, daemon=True, name="OliviaTX").start()
            return
        
        # SoftARQ send – transmits only the payload (new text)
        # At this point sync_name == "SOFTARQ" and SoftARQ is confirmed running (checked above)
        def do_send_SoftARQ():
            try:
                if not self.SoftARQ_arq:
                    raise RuntimeError("SoftARQ requires ARQ handler, but it is not initialized")
                if hasattr(self, "SoftARQ_arq_var") and not self.SoftARQ_arq_var.get():
                    self.SoftARQ_arq_var.set(True)
                self._arq_send_old_end = old_end
                self._arq_send_new_end = new_end
                self.SoftARQ_arq.send_reliable(payload)

                self._update_tx_progress("")
                self._set_abort_button_state(False)
                
            except Exception as e:
                error_msg = str(e)
                self._stop_tx_countdown()
                self._set_abort_button_state(False)
                self.root.after(0, lambda msg=error_msg: messagebox.showerror("Error", f"Could not send: {msg}"))
                self._update_tx_progress("")
        
        threading.Thread(target=do_send_SoftARQ, daemon=True).start()
        return
        
        # If we reach this point, something is wrong – the selected system is not running
        # This should not happen since we check above, but show a warning if it does
    
    def _mark_tx_sent(self, start_char: int, end_char: int):
        """Mark characters [start_char, end_char) in Send Text as sent (green/bold). Called from main thread."""
        try:
            self.tx_text.tag_add(
                "sent",
                f"1.0+{start_char}c",
                f"1.0+{end_char}c",
            )
        except Exception:
            pass
    
    def _on_arq_chunk_sent(self, start_offset: int, end_offset: int):
        """Called from ArqHandler when an ARQ chunk is sent and ACKed. Marks chunk as sent (bold/dark green).
        start_offset/end_offset are relative to the start of this transmission (payload)."""
        base = getattr(self, "_arq_send_old_end", 0)
        s, e = base + start_offset, base + end_offset
        if hasattr(self, "root") and self.root:
            self.root.after(0, lambda s=s, e=e: self._mark_tx_sent(s, e))
    
    def _on_arq_send_complete(self):
        """Called from ArqHandler when the full ARQ transmission is complete. Updates tx_sent_end and status (like _on_send_done)."""
        self.set_SoftARQ_tx_status("")  # Clear TX status when sending is complete
        # Also remove sync indicator and RX status when sending is complete
        self.clear_SoftARQ_arq_sync_display()
        old_end = getattr(self, "_arq_send_old_end", 0)
        new_end = getattr(self, "_arq_send_new_end", 0)
        if hasattr(self, "root") and self.root:
            self.root.after(0, lambda o=old_end, n=new_end: self._on_send_done(o, n))
    
    def _on_send_done(self, old_end: int, new_end: int):
        """Update sent-text boundary and mark the new part green/bold. Called from the main thread."""
        self._mark_tx_sent(old_end, new_end)
        self.tx_sent_end = 0
        self._set_abort_button_state(False)
        self.status_var.set("Text sent")

    def abort_tx(self):
        """Abort an ongoing transmission. Sets the abort flag and stops audio playback."""
        self._dbg("ABORT_TX: User requested abort — stopping audio playback")
        self.tx_abort_requested = True
        try:
            sd.stop()
        except Exception:
            pass
        if hasattr(self, 'engine') and self.engine:
            try:
                self.engine.abort_tx()
                self._dbg("ABORT_TX: SCAMP engine TX queue flushed")
            except Exception:
                pass
        if hasattr(self, 'SoftARQ_arq') and self.SoftARQ_arq:
            try:
                self.SoftARQ_arq.stats["tx_abort"] += 1
                self._dbg("ABORT_TX: SoftARQ tx_abort flag incremented")
            except Exception:
                pass
        # WinTOR: tear down the ARQ session and drop all queued state so
        # the user breaks out of a stuck link or a runaway retransmit loop
        # without waiting for QRT/watchdog.
        if getattr(self, 'WINTOR_running', False) and getattr(self, 'WINTOR_modem', None) is not None:
            try:
                self.WINTOR_modem.abort()
                self._dbg("ABORT_TX: WinTOR runner forced to IDLE, queues drained")
            except Exception as e:
                self._dbg(f"ABORT_TX: WinTOR abort raised: {e}")
            try:
                self.WINTOR_modem.runner.tx_inhibit = True
            except Exception:
                pass
        # Belt-and-suspenders: force PTT off no matter which mode was
        # transmitting. If the operator hit Abort because PTT got stuck,
        # this is the FAST PATH to unkey the radio — don't wait for the
        # mode-specific finally block to run.
        try:
            self._set_ptt(False)
            self._dbg("ABORT_TX: PTT forced off")
        except Exception as ptt_e:
            self._dbg(f"ABORT_TX: _set_ptt(False) raised: {ptt_e}")
            # Direct CAT fall-back if the wrapper failed.
            try:
                if getattr(self, "cat", None) and getattr(self.cat, "set_ptt", None):
                    self.cat.set_ptt(False)
            except Exception:
                pass
        self.status_var.set("Transmission aborted")

    def _set_abort_button_state(self, active: bool):
        """Enable or disable the Abort button from any thread via root.after."""
        def _update():
            try:
                self.abort_button.config(state=tk.NORMAL if active else tk.DISABLED)
            except Exception:
                pass
        if hasattr(self, "root") and self.root:
            self.root.after(0, _update)

    def _tx_abort_cleanup(self, mode_label: str):
        """Common cleanup after an aborted transmission."""
        self._dbg(f"ABORT_TX: {mode_label} transmission aborted — cleanup started")
        self._stop_tx_countdown()
        self._update_tx_progress("")
        try:
            if self._ptt_enabled():
                self._set_ptt(False)
                self._dbg(f"ABORT_TX: {mode_label} PTT released")
        except Exception:
            pass
        self._set_abort_button_state(False)
        self.tx_abort_requested = False
        self._dbg(f"ABORT_TX: {mode_label} cleanup complete")
        self.root.after(0, lambda: self.status_var.set(f"{mode_label} transmission aborted"))

    def _update_tx_progress(self, message: str):
        """Update transmission progress indicator"""
        def update():
            try:
                if message and message.strip():
                    # Show progress indicator
                    if hasattr(self, 'tx_progress_label') and self.tx_progress_label:
                        self.tx_progress_label.grid()
                    if hasattr(self, 'tx_progress_var') and self.tx_progress_var:
                        self.tx_progress_var.set(message)
                else:
                    # Hide progress indicator
                    if hasattr(self, 'tx_progress_label') and self.tx_progress_label:
                        self.tx_progress_label.grid_remove()
                    if hasattr(self, 'tx_progress_var') and self.tx_progress_var:
                        self.tx_progress_var.set("")
            except Exception:
                # Silently ignore errors in GUI update
                pass
        # Ensure GUI update happens on main thread
        if hasattr(self, 'root') and self.root:
            self.root.after(0, update)
    
    def _start_tx_countdown(self, estimated_total_seconds: float, total_chunks: int = 0, current_chunk: int = 0):
        """Start transmission countdown"""
        self.tx_countdown_active = True
        self.tx_countdown_start_time = time.time()
        self.tx_countdown_estimated_total = estimated_total_seconds
        self.tx_countdown_total_chunks = total_chunks
        self.tx_countdown_current_chunk = current_chunk
        
        def update_countdown():
            if not self.tx_countdown_active:
                return
            
            elapsed = time.time() - self.tx_countdown_start_time
            remaining = max(0, self.tx_countdown_estimated_total - elapsed)
            
            if remaining > 0:
                # Update progress with countdown
                if self.tx_countdown_total_chunks > 0:
                    self._update_tx_progress(f"Sending: {self.tx_countdown_current_chunk}/{self.tx_countdown_total_chunks} chunks, {remaining:.0f}s left")
                else:
                    self._update_tx_progress(f"Sending: {remaining:.0f}s left")
                
                # Schedule next update in 0.1 seconds for smooth countdown
                self.tx_countdown_id = self.root.after(100, update_countdown)
            else:
                # Countdown finished
                self.tx_countdown_active = False
                if self.tx_countdown_total_chunks > 0:
                    self._update_tx_progress(f"Sending: {self.tx_countdown_total_chunks}/{self.tx_countdown_total_chunks} chunks, done...")
                else:
                    self._update_tx_progress("Done...")
        
        # Start countdown immediately
        update_countdown()
    
    def _stop_tx_countdown(self):
        """Stop the transmit countdown"""
        self.tx_countdown_active = False
        if hasattr(self, 'tx_countdown_id') and self.tx_countdown_id:
            try:
                self.root.after_cancel(self.tx_countdown_id)
            except:
                pass
        self.tx_countdown_id = None
    
    def clear_tx(self):
        """Clear send window and reset boundary for incremental sending"""
        self.tx_text.delete("1.0", tk.END)
        self.tx_sent_end = 0
    
    def clear_rx(self):
        """Clear receive window"""
        self.rx_text.config(state=tk.NORMAL)
        self.rx_text.delete("1.0", tk.END)
        self.rx_text.config(state=tk.DISABLED)
        # v158: the view's progress-dot counter must follow the widget, or the
        # next dot removal finds a tail that is not "its" dots and leaves them
        # in front of the next message (seen once: nine dots stayed).
        self._rxview._rx_engine_dots = 0
    
    def show_hex_data(self):
        """Show received HEX values in a new window"""
        if not hasattr(self, 'SoftARQ_modem') or self.SoftARQ_modem is None:
            messagebox.showinfo("No data", "SoftARQ modem is not active.")
            return
        
        # Get history of all received frames
        hex_history = getattr(self.SoftARQ_modem, 'rx_hex_history', [])
        
        if not hex_history:
            # Fallback to last received frame
            hex_data = getattr(self.SoftARQ_modem, 'last_rx_hex_data', [])
            hex_mode = getattr(self.SoftARQ_modem, 'last_rx_hex_mode', None)
            if not hex_data:
                messagebox.showinfo("No data", "No received HEX data to show.")
                return
            hex_history = [{'mode': hex_mode, 'data': hex_data, 'timestamp': 0}]
        
        # Create new window
        hex_window = tk.Toplevel(self.root)
        hex_window.title(f"Received HEX values - {len(hex_history)} frame(s)")
        hex_window.geometry("900x700")
        
        # Create text widget with scrollbar
        text_frame = ttk.Frame(hex_window, padding="5")
        text_frame.pack(fill=tk.BOTH, expand=True)
        
        hex_text = scrolledtext.ScrolledText(text_frame, font=("Consolas", 9), wrap=tk.NONE)
        hex_text.pack(fill=tk.BOTH, expand=True)
        
        # Format HEX data for all frames
        hex_lines = []
        hex_lines.append(f"Total received frames: {len(hex_history)}\n")
        hex_lines.append("=" * 80 + "\n\n")
        
        for frame_idx, frame_info in enumerate(hex_history, 1):
            hex_data = frame_info.get('data', [])
            hex_mode = frame_info.get('mode', 'Unknown')
            frame_info.get('timestamp', 0)
            
            hex_lines.append(f"\n{'='*80}\n")
            hex_lines.append(f"FRAME {frame_idx} of {len(hex_history)}\n")
            hex_lines.append(f"Mode: {hex_mode or 'Unknown'}\n")
            hex_lines.append(f"Byte count: {len(hex_data)}\n")
            
            if len(hex_data) > 0:
                start_byte = hex_data[0] if len(hex_data) > 0 else None
                if start_byte is not None:
                    hex_lines.append(f"Start byte: 0x{start_byte:02X}\n")
                if len(hex_data) >= 3:
                    len_val = ((hex_data[1] & 0xFF) << 8) | (hex_data[2] & 0xFF)
                    hex_lines.append(f"Length header: 0x{hex_data[1]:02X} 0x{hex_data[2]:02X} ({len_val} bytes)\n")
                    hex_lines.append(f"Payload bytes: {len(hex_data) - 3}\n")
            
            # Try to decode this frame (optional - if it fails, just show HEX data)
            decoded_text = None
            decode_error = None
            if hex_mode and hasattr(self, 'proto') and self.proto and hasattr(self.proto, 'decode_fec_packet'):
                try:
                    payload = hex_data
                    if len(hex_data) >= 3:
                        payload = hex_data[3:]  # Skip start byte + len header
                    
                    decoded_bytes = self.proto.decode_fec_packet(payload, hex_mode)
                    if decoded_bytes:
                        trimmed = list(decoded_bytes)
                        while trimmed and (trimmed[-1] & 0xFF) == 0:
                            trimmed.pop()
                        try:
                            raw_text = bytes(trimmed).decode("cp1252", errors="replace").replace("\u00A0", " ")
                            decoded_text = raw_text
                        except Exception as e:
                            decode_error = f"Text decode error: {e}"
                except Exception as e:
                    # Store error for display
                    decode_error = f"Decode error: {e}"
                    decoded_text = None
            
            if decoded_text:
                hex_lines.append(f"\nDecoded text:\n{repr(decoded_text)}\n")
            elif decode_error:
                hex_lines.append(f"\n[Decoding error: {decode_error}]\n")
            
            hex_lines.append("-" * 80 + "\n")
            
            # Format as HEX with 16 bytes per line
            for i in range(0, len(hex_data), 16):
                chunk = hex_data[i:i+16]
                hex_str = " ".join(f"{b:02X}" for b in chunk)
                ascii_str = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
                hex_lines.append(f"{i:04X}:  {hex_str:<48}  {ascii_str}\n")
            
            hex_lines.append("\n")
        
        hex_text.insert("1.0", "".join(hex_lines))
        hex_text.config(state=tk.DISABLED)
        
        # Add close button
        button_frame = ttk.Frame(hex_window)
        button_frame.pack(fill=tk.X, padx=5, pady=5)
        ttk.Button(button_frame, text="Close", command=hex_window.destroy).pack(side=tk.RIGHT)
    
    def _get_active_system_bandwidth_info(self) -> tuple:
        """Return (center_freq, half_bandwidth) for the active system.

        center_freq=0.0 means 'don't override' — let the waterfall keep
        the user's clicked position.  A nonzero center is used for modes
        with a fixed, non-movable center (e.g. FHSS at 1600 Hz)."""
        if self.running:
            return (0.0, 60.0)
        if self.Olivia_running:
            nt = getattr(config, "OLIVIA_NUM_TONES", getattr(config, "NUM_TONES", 8))
            ts = getattr(config, "OLIVIA_TONE_SPACING", getattr(config, "TONE_SPACING", 31.25))
            return (0.0, ((nt - 1) / 2.0) * ts)
        if self.SoftARQ_running:
            nt = getattr(config, "OLIVIA_NUM_TONES", getattr(config, "NUM_TONES", 8))
            ts = getattr(config, "OLIVIA_TONE_SPACING", getattr(config, "TONE_SPACING", 31.25))
            return (0.0, ((nt - 1) / 2.0) * ts)
        if self.CSS_running:
            bw = float(getattr(config, "CSS_BANDWIDTH_HZ", 500.0))
            return (0.0, bw / 2.0)
        if self.IFKP_running:
            bw = float(getattr(config, "IFKP_BANDWIDTH_HZ", 250.0))
            return (0.0, bw / 2.0)
        if self.BS_running:
            bw = float(getattr(config, "BS_BANDWIDTH_HZ", 200.0))
            return (0.0, bw / 2.0)
        if self.RATTLEGRAM_running:
            bw = float(getattr(config, "RATTLEGRAM_BANDWIDTH_HZ", 1600.0))
            return (0.0, bw / 2.0)
        if self.RGHF_running:
            bw = float(getattr(config, "RGHF_BANDWIDTH_HZ", 1600.0))
            return (0.0, bw / 2.0)
        if self.FHSS_running:
            cfg = config
            if getattr(self, 'system_var', None) and self.system_var.get() == "FHSS8":
                cfg = _build_fhss8_config(config)
            first = float(getattr(cfg, "FHSS_FIRST_CHANNEL_FREQ", 600.0))
            n_ch = int(getattr(cfg, "FHSS_NUM_CHANNELS", 21))
            spacing = float(getattr(cfg, "FHSS_CHANNEL_SPACING", 100.0))
            last = first + (n_ch - 1) * spacing
            center = (first + last) / 2.0
            return (center, 1035.0)
        if self.VGR4FSK_running:
            ts = float(getattr(config, "VGR4FSK_TONE_SPACING", 150.0))
            half_bw = 1.5 * ts + float(getattr(config, "VGR4FSK_BP_MARGIN_HZ", 100.0))
            return (0.0, half_bw)
        if self.RTTY_running:
            half_bw = abs(float(getattr(config, "RTTY_MARK_FREQ", 1585.0))
                          - float(getattr(config, "RTTY_SPACE_FREQ", 1415.0))) / 2.0 + 50.0
            return (0.0, half_bw)
        return (0.0, ((getattr(config, "NUM_TONES", 8) - 1) / 2.0) * getattr(config, "TONE_SPACING", 30))

    def _write_waterfall_offset(self):
        """Write center freq and half-bandwidth to file for waterfall_monitor."""
        try:
            center, offset = self._get_active_system_bandwidth_info()
            with open(self.waterfall_offset_file, 'w') as f:
                f.write(f"{center:.2f}\n{offset:.2f}\n")
        except Exception:
            pass

    def toggle_waterfall(self):
        """Show/hide waterfall window - starts waterfall_monitor.py"""
        if self.waterfall_process and self.waterfall_process.poll() is None:
            # Process is running, stop it
            if self._wf_redock_job is not None:
                try:
                    self.root.after_cancel(self._wf_redock_job)
                except Exception:
                    pass
                self._wf_redock_job = None
            try:
                self.waterfall_process.terminate()
                self.waterfall_process.wait(timeout=2)
            except Exception:
                try:
                    self.waterfall_process.kill()
                except Exception:
                    pass
            self.waterfall_process = None
            self.waterfall_active = False
            self._wf_hwnd = 0
            # Reset to default frequency when waterfall closes
            self.update_modem_freq(1500.0)
        else:
            # Start waterfall_monitor.py
            try:
                # A frequency file left over from a previous session is a phantom
                # click: the 200 ms poll reads it as soon as waterfall_active goes
                # True - BEFORE the new monitor has booted and overwritten it - and
                # retunes every running modem to a frequency nobody chose.
                try:
                    os.remove(self.waterfall_freq_file)
                except OSError:
                    pass
                self.last_waterfall_freq = None
                # Get selected input device
                in_dev = self.get_selected_in_device()
                dock_x, dock_y, dock_w, dock_h = self._compute_waterfall_dock_geometry()
                wf_mode = "docked" if self.waterfall_docked else "floating"
                self._dbg(f"Waterfall start: mode={wf_mode} dock=({dock_x},{dock_y},{dock_w},{dock_h}) frozen={getattr(sys, 'frozen', False)}")

                # Check if running as PyInstaller exe
                if getattr(sys, 'frozen', False):
                    # Running as exe (PyInstaller)
                    # In PyInstaller, waterfall_monitor.py must be bundled as a separate exe
                    # Find the folder where the exe file is located
                    if hasattr(sys, '_MEIPASS'):
                        # Under PyInstaller, sys.executable is the exe file
                        exe_dir = os.path.dirname(sys.executable)
                    else:
                        exe_dir = os.path.dirname(os.path.abspath(sys.executable))

                    waterfall_exe = os.path.join(exe_dir, "waterfall_monitor.exe")

                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Running as exe: {getattr(sys, 'frozen', False)}")
                    # print(f"[DEBUG] sys.executable: {sys.executable}")
                    # print(f"[DEBUG] exe_dir: {exe_dir}")
                    # print(f"[DEBUG] Searching for: {waterfall_exe}")
                    # print(f"[DEBUG] File exists: {os.path.exists(waterfall_exe)}")

                    if not os.path.exists(waterfall_exe):
                        # Also try the current working directory
                        cwd_exe = os.path.join(os.getcwd(), "waterfall_monitor.exe")
                        # Decode info hidden – do not print to terminal
                        # print(f"[DEBUG] Also trying: {cwd_exe}")
                        if os.path.exists(cwd_exe):
                            waterfall_exe = cwd_exe
                            # Decode info hidden – do not print to terminal
                            # print(f"[DEBUG] Found waterfall_monitor.exe in CWD")
                            pass
                        else:
                            error_msg = (
                                f"waterfall_monitor.exe not found!\n\n"
                                f"Searched in: {exe_dir}\n"
                                f"Current dir: {os.getcwd()}\n\n"
                                f"To use waterfall in the exe version, you must:\n\n"
                                f"1. Bundle waterfall_monitor.py as a separate exe:\n"
                                f"   pyinstaller --onefile --clean --noconfirm --name waterfall_monitor waterfall_monitor.py\n\n"
                                f"2. Copy waterfall_monitor.exe to the same folder as radioterminal.exe"
                            )
                            messagebox.showerror("Error", error_msg)
                            return

                    cmd = [waterfall_exe]
                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Starting: {cmd}")
                else:
                    # Running as Python script (not exe)
                    script_path = os.path.join(os.path.dirname(__file__), "waterfall_monitor.py")
                    if not os.path.exists(script_path):
                        messagebox.showerror("Error", f"waterfall_monitor.py not found: {script_path}")
                        return
                    cmd = [sys.executable, script_path]
                cmd.extend(["--dock-x", str(dock_x), "--dock-y", str(dock_y), "--dock-w", str(dock_w), "--dock-h", str(dock_h)])
                cmd.extend(["--mode", "docked" if self.waterfall_docked else "floating"])
                
                if in_dev is not None:
                    cmd.extend(["--in", str(in_dev)])
                
                # Start process
                # Decode info hidden – do not print to terminal
                # print(f"[DEBUG] Starting waterfall with command: {cmd}")
                # print(f"[DEBUG] Working directory: {os.getcwd()}")

                # For exe, set working directory to the exe folder
                process_cwd = None
                if getattr(sys, 'frozen', False):
                    if hasattr(sys, '_MEIPASS'):
                        exe_dir = os.path.dirname(sys.executable)
                    else:
                        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
                    process_cwd = exe_dir
                    # Decode info hidden – do not print to terminal
                    # print(f"[DEBUG] Setting process working directory to: {process_cwd}")
                
                # DEVNULL, not PIPE: nothing ever read these pipes, and the
                # monitor prints ~146 bytes of debug per waterfall click. Once
                # the unread pipe filled (~16 KB, about 110 clicks) the child's
                # print() blocked its Qt GUI thread and the waterfall froze for
                # good. Reproduced and bisected; DEVNULL can never
                # block.
                self.waterfall_process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    cwd=process_cwd
                )
                try:
                    if self.waterfall_process is not None and self.waterfall_process.pid:
                        self._dock_external_process_window(
                            int(self.waterfall_process.pid),
                            dock_x,
                            dock_y,
                            dock_w,
                            dock_h,
                        )
                except Exception:
                    pass
                
                # Decode info hidden – do not print to terminal
                # print(f"[DEBUG] Waterfall process started: PID={self.waterfall_process.pid}")
                self.waterfall_active = True
            except Exception as e:
                error_msg = f"Could not start waterfall monitor: {e}"
                print(f"[ERROR] {error_msg}")
                import traceback
                traceback.print_exc()
                messagebox.showerror("Error", error_msg)
                self.waterfall_process = None
                self.waterfall_active = False
    
    def _toggle_waterfall_dock_mode(self):
        """Toggle between docked and floating waterfall mode."""
        self.waterfall_docked = not self.waterfall_docked
        label = "Waterfall: Docked" if self.waterfall_docked else "Waterfall: Floating"
        self._dbg(f"Waterfall dock mode changed to: {'Docked' if self.waterfall_docked else 'Floating'}")
        try:
            setup_idx = None
            menubar = self.root.nametowidget(self.root.cget("menu"))
            for i in range(menubar.index("end") + 1):
                if menubar.type(i) == "cascade":
                    try:
                        if menubar.entrycget(i, "label") == "Setup":
                            setup_idx = i
                            break
                    except Exception:
                        pass
            if setup_idx is not None:
                sub = menubar.nametowidget(menubar.entrycget(setup_idx, "menu"))
                for j in range(sub.index("end") + 1):
                    try:
                        if sub.type(j) == "command" and "Waterfall:" in sub.entrycget(j, "label"):
                            sub.entryconfigure(j, label=label)
                            break
                    except Exception:
                        pass
        except Exception:
            pass
        if self.waterfall_docked and self.waterfall_active and self.waterfall_process:
            self._redock_running_waterfall()
        self.status_var.set(label)

    def _on_root_configure(self, _event=None):
        """When main window moves/resizes, keep waterfall docked under it."""
        if not self.waterfall_docked:
            return
        if not self.waterfall_active or self.waterfall_process is None:
            return
        try:
            if self.waterfall_process.poll() is not None:
                return
        except Exception:
            return
        if self._wf_redock_job is not None:
            try:
                self.root.after_cancel(self._wf_redock_job)
            except Exception:
                pass
        self._wf_redock_job = self.root.after(120, self._redock_running_waterfall)
    
    def _redock_running_waterfall(self):
        self._wf_redock_job = None
        if self.waterfall_process is None or not self.waterfall_active:
            self._dbg("redock: skipped (no process or not active)")
            return
        try:
            if self.waterfall_process.poll() is not None:
                self._dbg("redock: skipped (process has exited)")
                return
        except Exception:
            return
        dock_x, dock_y, dock_w, dock_h = self._compute_waterfall_dock_geometry()
        self._dbg(
            f"redock: target=({dock_x},{dock_y},{dock_w},{dock_h}) "
            f"pid={self.waterfall_process.pid} cached_hwnd={self._wf_hwnd}"
        )
        # retry=True so we tolerate a still-cold window after Floating
        # mode (Qt may have re-created the top-level on user drag) and
        # so background polling can recover the hwnd if the cached one
        # is no longer valid. The background worker only runs when the
        # synchronous path returns no hwnd, so this is cheap on the
        # common case.
        try:
            self._dock_external_process_window(
                int(self.waterfall_process.pid),
                dock_x,
                dock_y,
                dock_w,
                dock_h,
                retry=True,
            )
        except Exception as e:
            self._dbg(f"redock: _dock_external_process_window raised: {e}")
    
    def _compute_waterfall_dock_geometry(self) -> tuple[int, int, int, int]:
        """Compute waterfall geometry docked only below RadioTerminal."""
        self.root.update_idletasks()
        root_x = int(self.root.winfo_rootx())
        root_y = int(self.root.winfo_rooty())
        root_w = int(self.root.winfo_width())
        root_h = int(self.root.winfo_height())
        screen_w = int(self.root.winfo_screenwidth())
        wf_w = max(700, root_w)
        wf_h = 340
        wf_x = root_x
        if wf_x + wf_w > screen_w - 10:
            wf_x = max(0, screen_w - wf_w - 10)
        wf_y = root_y + root_h + 6
        return int(wf_x), int(wf_y), int(wf_w), int(wf_h)
    
    def _dock_external_process_window(self, pid: int, x: int, y: int, w: int, h: int, retry: bool = True) -> None:
        """Force-place external waterfall window by PID (Windows)."""
        if sys.platform != "win32":
            return
    
        import ctypes
        import threading
        import time as _time
        from ctypes import wintypes
    
        user32 = ctypes.windll.user32
    
        EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SW_RESTORE = 9
    
        def find_descendant_pids(parent_pid: int) -> list:
            """Find all descendant PIDs (children, grandchildren, ...) via
            CreateToolhelp32Snapshot. Necessary because PyInstaller --onefile
            on Windows can spawn an intermediate extractor process, so the
            actual GUI-owning interpreter is the grandchild of the PID that
            subprocess.Popen returns. The previous version only looked at
            direct children and missed the window in --onefile builds."""
            TH32CS_SNAPPROCESS = 0x00000002
            kernel32 = ctypes.windll.kernel32

            class PROCESSENTRY32(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_char * 260),
                ]

            # Build the full PID -> parent_PID map in one snapshot pass,
            # then walk down from parent_pid breadth-first. This handles
            # arbitrary depth (--onefile in some PyInstaller versions
            # nests 2 levels deep) without taking multiple snapshots.
            ppid_map: dict[int, int] = {}
            try:
                snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
                if snapshot in (0, -1):
                    return []
                try:
                    entry = PROCESSENTRY32()
                    entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
                    if kernel32.Process32First(snapshot, ctypes.byref(entry)):
                        while True:
                            ppid_map[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                            if not kernel32.Process32Next(snapshot, ctypes.byref(entry)):
                                break
                finally:
                    kernel32.CloseHandle(snapshot)
            except Exception:
                return []

            descendants: list[int] = []
            frontier = [parent_pid]
            seen = {parent_pid}
            # Bound at 8 levels to be safe against bogus PPID cycles (PID
            # reuse can produce phantom parent loops on Windows).
            for _depth in range(8):
                next_frontier: list[int] = []
                for pid in frontier:
                    for cpid, ppid in ppid_map.items():
                        if ppid == pid and cpid not in seen:
                            seen.add(cpid)
                            descendants.append(cpid)
                            next_frontier.append(cpid)
                if not next_frontier:
                    break
                frontier = next_frontier
            return descendants

        def find_hwnd_for_pid(target_pid: int) -> int:
            descendants = find_descendant_pids(target_pid)
            valid_pids = {target_pid}
            valid_pids.update(descendants)
            if descendants:
                self._dbg(f"redock: pid={target_pid} descendants={descendants}")
            found = {"hwnd": 0}
    
            @EnumWindowsProc
            def enum_cb(hwnd, _lparam):
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid_out = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_out))
                if int(pid_out.value) in valid_pids:
                    found["hwnd"] = int(hwnd)
                    return False
                return True
    
            user32.EnumWindows(enum_cb, 0)
            return int(found["hwnd"])
    
        def move_hwnd(hwnd: int) -> bool:
            try:
                user32.ShowWindow(wintypes.HWND(hwnd), SW_RESTORE)
            except Exception:
                pass
            ok = user32.SetWindowPos(
                wintypes.HWND(hwnd),
                wintypes.HWND(0),
                int(x),
                int(y),
                int(w),
                int(h),
                SWP_NOZORDER | SWP_NOACTIVATE,
            )
            if not ok:
                self._dbg(f"redock: SetWindowPos hwnd={hwnd} FAILED (returned 0)")
                return False
            self._dbg(f"redock: SetWindowPos hwnd={hwnd} -> ({x},{y},{w},{h}) OK")
            return True

        if self._wf_hwnd:
            try:
                if user32.IsWindow(wintypes.HWND(self._wf_hwnd)):
                    if move_hwnd(self._wf_hwnd):
                        return
                    # SetWindowPos failed despite the window existing —
                    # drop the cache and fall through to a fresh hwnd
                    # lookup. The cached handle may be a stale
                    # bootloader / splash window that PyInstaller
                    # destroyed once the real GUI came up.
                    self._wf_hwnd = 0
                else:
                    self._dbg(f"redock: cached hwnd={self._wf_hwnd} no longer a window, refreshing")
                    self._wf_hwnd = 0
            except Exception as e:
                self._dbg(f"redock: cached hwnd check raised: {e}")
                self._wf_hwnd = 0

        hwnd_now = find_hwnd_for_pid(pid)
        if hwnd_now:
            self._wf_hwnd = int(hwnd_now)
            if move_hwnd(self._wf_hwnd):
                return
            # Same as above — fall through to retry-worker so we can
            # land on a later-created top-level if Qt is mid-restart.
            self._wf_hwnd = 0
        else:
            self._dbg(f"redock: no visible hwnd found for pid={pid} (incl. children); will retry={retry}")

        if not retry:
            return

        def worker():
            for i in range(35):
                hwnd = find_hwnd_for_pid(pid)
                if hwnd:
                    self._wf_hwnd = int(hwnd)
                    if move_hwnd(self._wf_hwnd):
                        self._dbg(f"redock: worker found hwnd after {i+1} polls")
                        return
                    self._wf_hwnd = 0
                _time.sleep(0.12)
            self._dbg(f"redock: worker gave up after {35*0.12:.1f}s without a movable hwnd")

        threading.Thread(target=worker, name="WF-Dock", daemon=True).start()
    
    def _apply_dynamic_default_geometry(self):
        """Set a dynamic default window geometry based on current screen size."""
        self.root.update_idletasks()
        screen_w = int(self.root.winfo_screenwidth())
        screen_h = int(self.root.winfo_screenheight())
        width = max(980, min(int(screen_w * 0.78), screen_w - 40))
        height = max(700, min(int(screen_h * 0.84), screen_h - 80))
        pos_x = max(10, (screen_w - width) // 2)
        pos_y = max(10, (screen_h - height) // 5)
        self.root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
    
    def send_waterfall_id(self):
        """Send WF-ID: text visible in the waterfall (waterfall text ID).

        Generates audio that draws text in the frequency dimension so that it
        becomes visible as readable text in a spectrogram/waterfall.
        """
        if not WF_ID_AVAILABLE:
            messagebox.showerror("Error", "waterfall_id module is not available.")
            return
        
        if sd is None:
            messagebox.showerror("Error", "sounddevice is not available.")
            return
        
        # Build text: callsign + selected system
        callsign = ""
        if hasattr(self, 'callsign_var'):
            callsign = self.callsign_var.get().strip()
        
        system = ""
        if hasattr(self, 'system_var'):
            system = self.system_var.get().strip()
        
        wf_text = build_wf_id_text(callsign, system)
        
        # Determine center frequency: use waterfall frequency if available
        center_freq = config.CENTER_FREQ
        if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
            try:
                with open(self.waterfall_freq_file, 'r') as f:
                    content = f.read().strip()
                    if content:
                        center_freq = float(content)
            except (ValueError, IOError):
                pass
        
        # Disable the button while transmitting
        if hasattr(self, 'wf_id_button'):
            self.wf_id_button.config(state=tk.DISABLED)
        
        def _do_send_wf_id():
            try:
                # Generate audio
                audio = generate_waterfall_text(
                    text=wf_text,
                    center_freq=center_freq,
                    sample_rate=config.SAMPLE_RATE,
                )
                audio = self._apply_signal_polarity_to_tx(audio)
                
                # PTT lead
                ptt_lead_ms = 200
                ptt_tail_ms = 200
                try:
                    ptt_lead_ms = int(self.ptt_lead_var.get())
                except (ValueError, AttributeError):
                    pass
                try:
                    ptt_tail_ms = int(self.ptt_tail_var.get())
                except (ValueError, AttributeError):
                    pass
                
                # Activate PTT
                if self._ptt_enabled():
                    self._set_ptt(True)
                    if self.cat and getattr(self.cat, 'enabled', False):
                        time.sleep(0.2)  # Extra delay for CAT/IC7300
                    time.sleep(ptt_lead_ms / 1000.0)
                
                self._wav_record_tx_audio(audio)
                self._stream_play_audio(audio, config.SAMPLE_RATE, self.get_selected_out_device())
                
                # PTT tail
                if self._ptt_enabled():
                    time.sleep(ptt_tail_ms / 1000.0)
                    self._set_ptt(False)
                    
            except Exception as e:
                print(f"[WF-ID Err] {e}")
                # Ensure PTT is released on error
                try:
                    if self._ptt_enabled():
                        self._set_ptt(False)
                except Exception:
                    pass
            finally:
                # Re-enable the button in the GUI thread
                if hasattr(self, 'wf_id_button'):
                    self.root.after(0, lambda: self.wf_id_button.config(state=tk.NORMAL))
        
        # Run in its own thread to avoid blocking the GUI
        wf_thread = threading.Thread(target=_do_send_wf_id, daemon=True)
        wf_thread.start()
    
    def check_waterfall_freq(self):
        """Check if the frequency from the waterfall has changed and update the modem."""
        # Check if the waterfall process is still running
        if self.waterfall_process is not None:
            if self.waterfall_process.poll() is not None:
                # The process has stopped
                self.waterfall_process = None
                self.waterfall_active = False
                # Reset to default frequency
                self.update_modem_freq(1500.0)
                self.last_waterfall_freq = None
        
        if self.waterfall_active and os.path.exists(self.waterfall_freq_file):
            try:
                with open(self.waterfall_freq_file, 'r') as f:
                    content = f.read().strip()
                    if content:
                        new_freq = float(content)
                        new_freq = max(float(getattr(config, "WATERFALL_F_MIN", 0)),
                                       min(float(getattr(config, "WATERFALL_F_MAX", 3000)), new_freq))
                        # Update only if the frequency has changed
                        if self.last_waterfall_freq is None or abs(new_freq - self.last_waterfall_freq) > 0.1:
                            # Update all running modems (SCAMP, SoftARQ, Olivia, HFCSS, IFKP)
                            self.update_modem_freq(new_freq)
                            self.last_waterfall_freq = new_freq
            except (ValueError, IOError):
                # File may be temporarily unavailable or contain invalid data
                pass
        
        # Schedule next check
        self.root.after(200, self.check_waterfall_freq)
    
    def toggle_tx_lock(self):
        """Toggle TX frequency lock to 1500 Hz"""
        self.tx_freq_locked = not self.tx_freq_locked
        
        if self.tx_freq_locked:
            # Lock TX to 1500 Hz
            self.tx_lock_button.config(text="Lock TX: 1500 Hz [LOCKED]")
            # Set TX frequency to 1500 Hz for all modems
            if self.modem is not None and self.running:
                try:
                    self.modem.set_tx_freq(1500.0)
                except Exception as e:
                    print(f"[ERROR] Could not lock SCAMP TX frequency: {e}")
            if self.SoftARQ_modem is not None and self.SoftARQ_running:
                try:
                    self.SoftARQ_modem.set_tx_freq(1500.0)
                except Exception as e:
                    print(f"[ERROR] Could not lock SoftARQ TX frequency: {e}")
            if self.Olivia_modem is not None and self.Olivia_running:
                try:
                    self.Olivia_modem.set_tx_freq(1500.0)
                except Exception as e:
                    print(f"[ERROR] Could not lock Olivia TX frequency: {e}")
            if self.CSS_modem is not None and self.CSS_running:
                try:
                    self.CSS_modem.set_rx_freq(1500.0)
                    self.CSS_modem.set_tx_freq(1500.0)
                except Exception as e:
                    print(f"[ERROR] Could not lock HFCSS TX frequency: {e}")
            if self.IFKP_modem is not None and self.IFKP_running:
                try:
                    self.IFKP_modem.set_center_freq(1500.0)
                    self.IFKP_modem.set_rx_freq(1500.0)
                    self.IFKP_modem.set_tx_freq(1500.0)
                except Exception as e:
                    print(f"[ERROR] Could not lock IFKP TX frequency: {e}")
            if self.BS_modem is not None and self.BS_running:
                try:
                    _bs_freq = float(getattr(config, "BS_CENTER_FREQ", 1500.0))
                    self.BS_modem.set_rx_freq(_bs_freq)
                    self.BS_modem.set_tx_freq(_bs_freq)
                except Exception as e:
                    print(f"[ERROR] Could not lock BitSchreiber TX frequency: {e}")
        else:
            # Unlock TX - let it follow RX
            self.tx_lock_button.config(text="Lock TX: 1500 Hz")
            # Unlock TX frequency (let it follow RX)
            if self.modem is not None and self.running:
                try:
                    self.modem.set_tx_freq(None)
                    # Update to current RX frequency
                    if self.last_waterfall_freq is not None:
                        self.modem.set_center_freq(self.last_waterfall_freq)
                except Exception as e:
                    print(f"[ERROR] Could not unlock SCAMP TX frequency: {e}")
            if self.SoftARQ_modem is not None and self.SoftARQ_running:
                try:
                    self.SoftARQ_modem.set_tx_freq(None)
                    # Update to current RX frequency
                    if self.last_waterfall_freq is not None:
                        self.SoftARQ_modem.set_center_freq(self.last_waterfall_freq)
                except Exception as e:
                    print(f"[ERROR] Could not unlock SoftARQ TX frequency: {e}")
            if self.Olivia_modem is not None and self.Olivia_running:
                try:
                    # Olivia modem has shared RX/TX center frequency (no split TX lock state).
                    target = self.last_waterfall_freq if self.last_waterfall_freq is not None else 1500.0
                    self.Olivia_modem.set_center_freq(target)
                except Exception as e:
                    print(f"[ERROR] Could not unlock Olivia TX frequency: {e}")
            if self.CSS_modem is not None and self.CSS_running:
                try:
                    self.CSS_modem.set_tx_freq(None)
                    if self.last_waterfall_freq is not None:
                        self.CSS_modem.set_center_freq(self.last_waterfall_freq)
                except Exception as e:
                    print(f"[ERROR] Could not unlock HFCSS TX frequency: {e}")
            if self.IFKP_modem is not None and self.IFKP_running:
                try:
                    self.IFKP_modem.set_tx_freq(None)
                    if self.last_waterfall_freq is not None:
                        self.IFKP_modem.set_center_freq(self.last_waterfall_freq)
                except Exception as e:
                    print(f"[ERROR] Could not unlock IFKP TX frequency: {e}")
            if self.BS_modem is not None and self.BS_running:
                try:
                    self.BS_modem.set_tx_freq(None)
                    if self.last_waterfall_freq is not None:
                        self.BS_modem.set_center_freq(self.last_waterfall_freq)
                except Exception as e:
                    print(f"[ERROR] Could not unlock BitSchreiber TX frequency: {e}")
        self._update_mode_summary()
    
    def update_modem_freq(self, center_freq: float, rsid_retune: bool = False):
        """Update modem with new center frequency (for SCAMP, SoftARQ, Olivia, HFCSS and IFKP).

        rsid_retune=True marks the RSID retune path (_apply_rsid_detected_freq).
        Only Olivia reads it today (v140): its receiver follows, its TX bin stays."""
        center_freq = max(float(getattr(config, "WATERFALL_F_MIN", 0)),
                          min(float(getattr(config, "WATERFALL_F_MAX", 3000)), float(center_freq)))
        self._rsid_cooldown_freq = center_freq
        
        # SCAMP
        if self.modem is not None and self.running:
            try:
                if self.tx_freq_locked:
                    # TX is locked, only update RX frequency
                    self.modem.set_rx_freq(center_freq)
                else:
                    # TX is not locked, update both RX and TX
                    self.modem.set_center_freq(center_freq)
            except Exception as e:
                print(f"[ERROR] Could not update SCAMP frequency: {e}")
        
        # SoftARQ
        if self.SoftARQ_modem is not None and self.SoftARQ_running:
            try:
                if self.tx_freq_locked:
                    # TX is locked to 1500 Hz
                    # IMPORTANT: For ARQ to work, RX must also be on 1500 Hz
                    # If waterfall wants a different frequency, ignore it and keep RX on 1500 Hz
                    self.SoftARQ_modem.set_rx_freq(1500.0)
                    # Verify TX is still locked to 1500 Hz
                    if hasattr(self.SoftARQ_modem, '_tx_freq') and self.SoftARQ_modem._tx_freq != 1500.0:
                        print(f"[ARQ WARNING] TX freq is {self.SoftARQ_modem._tx_freq:.2f} Hz, expected 1500.0 Hz. Re-locking...")
                        self.SoftARQ_modem.set_tx_freq(1500.0)
                else:
                    # TX is not locked, update both RX and TX
                    self.SoftARQ_modem.set_center_freq(center_freq)
            except Exception as e:
                print(f"[ERROR] Could not update SoftARQ frequency: {e}")
        
        # Olivia (fldigi-compatible)
        if self.Olivia_modem is not None and self.Olivia_running:
            try:
                if rsid_retune:
                    # v140: an RSID retune moves only the receiver. The TX bin
                    # stays where the operator put it, so the sender's tones
                    # never walk away from the centre its own RSID announces
                    # (grid defect: B one bin under its RSID, A deaf).
                    # Step 13: the receiver's tones follow center_freq exactly,
                    # between the bins (OliviaModem.set_rx_freq).
                    self.Olivia_modem.set_rx_freq(center_freq)
                elif self.tx_freq_locked:
                    # TX locked at 1500: a waterfall click moves RX and TX back
                    # to 1500 together (pre-v140 behaviour, unchanged).
                    self.Olivia_modem.set_center_freq(1500.0)
                else:
                    # TX is not locked, update both RX and TX
                    self.Olivia_modem.set_center_freq(center_freq)
            except Exception as e:
                print(f"[ERROR] Could not update Olivia frequency: {e}")

        # HFCSS/CSS
        if self.CSS_modem is not None and self.CSS_running:
            try:
                if self.tx_freq_locked:
                    self.CSS_modem.set_rx_freq(1500.0)
                    self.CSS_modem.set_tx_freq(1500.0)
                else:
                    self.CSS_modem.set_center_freq(center_freq)
            except Exception as e:
                print(f"[ERROR] Could not update HFCSS frequency: {e}")

        # BitSchreiber
        if self.BS_modem is not None and self.BS_running:
            try:
                _bs_freq = float(getattr(config, "BS_CENTER_FREQ", 1500.0))
                if self.tx_freq_locked:
                    self.BS_modem.set_rx_freq(_bs_freq)
                    self.BS_modem.set_tx_freq(_bs_freq)
                else:
                    self.BS_modem.set_center_freq(center_freq)
            except Exception as e:
                print(f"[ERROR] Could not update BitSchreiber frequency: {e}")

        # Rattlegram: waterfall clicks must not move the TX carrier - the
        # COFDM decoder only locks on a coarse carrier grid, and RX is
        # wideband so retuning has no purpose. Keep the configured carrier.
        if self.RATTLEGRAM_modem is not None and self.RATTLEGRAM_running:
            try:
                rg_freq = float(getattr(config, "RATTLEGRAM_CENTER_FREQ", 1500.0))
                if float(getattr(self.RATTLEGRAM_modem, "center_freq", rg_freq)) != rg_freq:
                    self.RATTLEGRAM_modem.set_center_freq(rg_freq)
            except Exception as e:
                print(f"[ERROR] Could not update Rattlegram frequency: {e}")

        # Rattlegram-HF: same rule, the burst is pinned to its configured centre.
        if self.RGHF_modem is not None and self.RGHF_running:
            try:
                rghf_freq = float(getattr(config, "RGHF_CENTER_FREQ", 1500.0))
                if float(getattr(self.RGHF_modem, "center_freq", rghf_freq)) != rghf_freq:
                    self.RGHF_modem.set_center_freq(rghf_freq)
            except Exception as e:
                print(f"[ERROR] Could not update Rattlegram-HF frequency: {e}")

        # IFKP+
        if self.IFKP_modem is not None and self.IFKP_running:
            try:
                if self.tx_freq_locked:
                    self.IFKP_modem.set_center_freq(1500.0)
                    self.IFKP_modem.set_rx_freq(1500.0)
                    self.IFKP_modem.set_tx_freq(1500.0)
                else:
                    self.IFKP_modem.set_center_freq(center_freq)
                self._dbg(
                    f"IFKP RX FREQ: requested center={center_freq:.1f}Hz -> "
                    f"modem center_freq={getattr(self.IFKP_modem,'center_freq',0):.1f}Hz "
                    f"rx_freq={getattr(self.IFKP_modem,'_rx_freq',0):.1f}Hz "
                    f"tx_freq={getattr(self.IFKP_modem,'_tx_freq',None)}"
                )
            except Exception as e:
                print(f"[ERROR] Could not update IFKP frequency: {e}")

        # VGR4FSK
        if self.VGR4FSK_modem is not None and self.VGR4FSK_running:
            try:
                if self.tx_freq_locked:
                    self.VGR4FSK_modem.set_rx_freq(center_freq)
                else:
                    self.VGR4FSK_modem.set_center_freq(center_freq)
            except Exception as e:
                print(f"[ERROR] Could not update VGR4FSK frequency: {e}")

        # RTTY
        if self.RTTY_modem is not None and self.RTTY_running:
            try:
                if self.tx_freq_locked:
                    self.RTTY_modem.set_rx_freq(center_freq)
                else:
                    self.RTTY_modem.set_center_freq(center_freq)
                if not rsid_retune:
                    # Waterfall click / reset: do_send_rtty sends here (as Olivia); an RSID retune moves RX only.
                    self._rtty_tx_center = center_freq
            except Exception as e:
                print(f"[ERROR] Could not update RTTY frequency: {e}")

    def start_waterfall(self, device_id: Optional[int]):
        """Start waterfall audio stream"""
        if self.waterfall_running or sd is None:
            return
        
        try:
            self.waterfall_stream = sd.InputStream(
                device=device_id,
                channels=1,
                samplerate=self.waterfall_fs,
                blocksize=self.waterfall_chunk_size,
                callback=self.waterfall_audio_callback
            )
            self.waterfall_stream.start()
            self.waterfall_running = True
            
            # Start update timer
            self.update_waterfall_plot()
        except Exception as e:
            messagebox.showerror("Error", f"Could not start waterfall: {e}")
    
    def stop_waterfall(self):
        """Stop waterfall audio stream"""
        self.waterfall_running = False
        if self.waterfall_stream:
            try:
                self.waterfall_stream.stop()
                self.waterfall_stream.close()
            except Exception:
                pass
            self.waterfall_stream = None
            self._audio_cb_reset("waterfall")
    
    def waterfall_audio_callback(self, indata, frames, time_info, status):
        """Audio callback for waterfall"""
        # Display-only path, but it is a second reader on the same device: if
        # the waterfall stream starves while a mode's does not, the contention
        # is the sound card, not the decoder.
        self._audio_cb_health("waterfall", frames, self.waterfall_fs, status)
        if indata is not None and indata.size > 0:
            with self.waterfall_lock:
                self.waterfall_latest_chunk = indata[:, 0].copy()
    
    def update_waterfall_plot(self):
        """Update waterfall plots"""
        if not self.waterfall_running or not self.waterfall_window:
            return
        
        if not self.waterfall_window.winfo_exists():
            self.stop_waterfall()
            return
        
        with self.waterfall_lock:
            if self.waterfall_latest_chunk is None:
                self.root.after(30, self.update_waterfall_plot)
                return
            
            chunk = self.waterfall_latest_chunk.copy()
            self.waterfall_latest_chunk = None
        
        # Update audio buffer
        self.waterfall_audio_buffer = np.roll(self.waterfall_audio_buffer, -len(chunk))
        self.waterfall_audio_buffer[-len(chunk):] = chunk
        
        # Get gain and contrast
        gain = self.waterfall_gain_var.get()
        contrast = self.waterfall_contrast_var.get()
        
        # FFT
        window = np.blackman(len(self.waterfall_audio_buffer))
        fft_res = np.abs(np.fft.rfft(self.waterfall_audio_buffer * window))
        fft_roi = fft_res[self.waterfall_idx_min:self.waterfall_idx_max]
        
        # Convert to dB and scale
        db_data = 20 * np.log10(fft_roi + 1e-9)
        pixel_vals = db_data + gain
        pixel_vals = pixel_vals * (contrast / 10.0)
        pixel_vals = np.clip(pixel_vals, 0, 255).astype(np.uint8)
        
        # Update waterfall data (roll up)
        self.waterfall_data[:-1, :] = self.waterfall_data[1:, :]
        self.waterfall_data[-1, :] = pixel_vals
        
        # Update plots
        self.waterfall_spectrum_line.set_data(self.waterfall_freq_axis, pixel_vals)
        self.waterfall_img.set_array(self.waterfall_data)
        
        # Update VU meter
        rms = np.sqrt(np.mean(chunk**2))
        vu_val = int(np.clip(20 * np.log10(rms + 1e-9) + 60, 0, 100) * 2)
        self.waterfall_vu_var.set(vu_val)
        
        # Redraw
        self.waterfall_canvas1.draw()
        self.waterfall_canvas2.draw()
        
        # Schedule next update
        self.root.after(30, self.update_waterfall_plot)
    
    # ------------------------------------------------------------------
    # WAV Record / Playback
    # ------------------------------------------------------------------

    @property
    def _wav_recording(self) -> bool:
        # Recording state now lives in WavController; exposed read-only so the
        # many RX/TX audio callbacks that test this flag keep working unchanged.
        return self._wav.recording

    def _wav_record_tap(self, indata: np.ndarray) -> None:
        """Called from audio callbacks to capture raw samples when recording.

        Skips the input capture while THIS station is transmitting (and the
        brief post-TX mute period) so we don't double-record the TX audio:
        TX is already captured directly via _wav_record_tx_audio() before
        sd.play(), so any input arriving during TX is either (a) loop-back
        of our own signal via a virtual cable / radio sidetone, or
        (b) silence.  Capturing it would produce two identical copies of
        each transmission in the recorded WAV.  After TX ends and the
        mute timer expires, normal RX capture resumes — so responses from
        other stations are still recorded.

        v162: also feeds the 'Peak in' meter - this is the ONE chokepoint every
        RX callback (all twelve modes, the ARQ family and the SCAMP engine's tap)
        passes on the audio thread, so no modem file needs a meter path.
        """
        self._wav.record_rx(indata)
        try:
            pk = float(np.max(np.abs(indata))) if getattr(indata, "size", 0) else 0.0
            if pk > float(getattr(self, "_rx_last_peak", 0.0)):
                self._rx_last_peak = pk
        except Exception:
            pass

    def _is_self_transmitting(self) -> bool:
        """True iff any active modem is currently transmitting or in the
        post-TX mute window.  Used by _wav_record_tap to avoid recording
        loop-back of our own TX (which is already captured separately via
        _wav_record_tx_audio).  Each modem keeps its own transmitting
        flag and rx_mute_until timestamp; we OR them all together so the
        check works regardless of which mode is currently selected."""
        now = time.time()
        # SCAMP keeps its TX state on the bare attributes.
        if getattr(self, "transmitting", False):
            return True
        if now < float(getattr(self, "rx_mute_until", 0.0) or 0.0):
            return True
        for prefix in (
            "SoftARQ", "Olivia", "CSS", "FHSS",
            "IFKP", "BS", "RATTLEGRAM", "RGHF", "VGR4FSK", "RTTY",
            "LIGHTFHSS", "WINTOR",
        ):
            if getattr(self, f"{prefix}_transmitting", False):
                return True
            if now < float(getattr(self, f"{prefix}_rx_mute_until", 0.0) or 0.0):
                return True
        return False

    def _tx_note_peak(self, pk):
        """Feed the TX meter its latest peak (used by the shared TX player)."""
        if pk > float(getattr(self, "_tx_last_peak", 0.0)):
            self._tx_last_peak = pk

    def _play_tx_audio(self, rsid_audio, data_audio, samplerate: float, device, label: str = "TX") -> None:
        """Play optional RSID + data audio at the live TX level.

        Thin delegator: the shared TX player lives in rt_txplay.py. RSID + data
        are concatenated and streamed as one continuous, live-scaled buffer (the master
        scale is applied LIVE per chunk inside the streamer, not here). Streaming is
        routed through self._stream_play_audio so it stays mockable in tests.
        """
        rt_txplay.play_tx_audio(
            rsid_audio, data_audio, samplerate, device, label,
            scale_getter=lambda: float(getattr(self, "tx_output_scale", 1.0)),
            dbg=self._dbg,
            report_peak=self._tx_note_peak,
            wav_record=self._wav_record_tx_audio,
            stream_fn=self._stream_play_audio,
        )

    def _autotest_fade_tx(self, audio: np.ndarray, samplerate: float) -> np.ndarray:
        """AUTOTEST ONLY: fade transmit audio through the armed HF channel.

        Same simulator, and the same warning, as the ARQ TX pump: armed only by
        --auto-test-channel, so normal operation can never reach it, and never
        to be enabled with a radio connected. The ARQ family fades inside its
        own pump because it writes to its persistent OutputStream and never
        comes past here; every other mode transmits through the shared player,
        so this is the one place that gives the other twelve modes the same
        impaired-signal test instead of the perfect wired link.

        A simulator is built for one sample rate and the modes do not share one,
        so a rate other than the armed one gets its own, made once and reused
        (a new simulator per burst would also restart the fading sequence).

        A transmission here is one long buffer, not an ARQ burst: the whole
        611-character reply is minutes of audio, and LightFHSS is over an hour.
        The simulator's FFTs cost roughly 8 MB of working set per second of
        audio (measured: 600 s needs 5 GB), so the buffer is faded in 30 s
        slices. That bounds it at about 0.5 GB, at the price of one fading
        realisation per slice - a step in level at the seam every 30 s, which
        is rarer than the fading itself and never leaves the test setup. Fading a
        10-minute transmission also costs about 25 s of CPU before the first
        sample is played, so allow for that in an autotest timeout.
        """
        sim = getattr(self, "_autotest_tx_channel", None)
        if sim is None or audio is None or len(audio) == 0:
            return audio
        sr = int(round(float(samplerate)))
        try:
            if sr != sim.sample_rate:
                by_rate = getattr(self, "_autotest_tx_channel_by_rate", None)
                if by_rate is None:
                    by_rate = {}
                    self._autotest_tx_channel_by_rate = by_rate
                if sr not in by_rate:
                    from hf_channel import ChannelSimulator
                    by_rate[sr] = ChannelSimulator(profile=sim.profile,
                                                   snr_db=sim.snr_db,
                                                   sample_rate=sr,
                                                   peak_limit=sim.peak_limit)
                sim = by_rate[sr]
            src = np.ascontiguousarray(audio, dtype=np.float32).reshape(-1)
            block = sr * 30
            out = np.concatenate([sim.process(src[i:i + block])
                                  for i in range(0, src.size, block)])
        except Exception as e:
            # Say it loudly: a silent fall-through would hand back a CLEAN
            # signal and the run would look like a pass over a bad channel.
            self._dbg(f"AUTOTEST TX channel FAILED ({e}) - audio sent UNFADED")
            print(f"[AUTOTEST] TX channel FAILED ({e}) - audio sent UNFADED", flush=True)
            return audio
        self._dbg("AUTOTEST TX channel: %s, %.1f s at %d Hz (burst %d, %d limited)"
                  % (sim.describe(), len(audio) / float(sr), sr,
                     sim.bursts, sim.limited))
        return out

    def _engine_enqueue_tx(self, samples: np.ndarray, samplerate: float) -> None:
        """Queue transmit audio on SCAMP's duplex engine - faded under autotest.

        SCAMP is the one non-ARQ mode that does NOT transmit through
        _stream_play_audio: it owns a full-duplex AudioDuplexEngine and applies
        the master TX scale in its own callback, a documented exception.
        That exception is also how it slipped past the autotest fade point.
        _autotest_fade_tx was called from the shared player only, so every
        --auto-test-channel run of SCAMP went out over a PERFECT cable while the
        sweep reported it as "moderate at 16 dB" - and SCAMP was the mode an
        earlier sweep singled out as the most robust of the twelve. It had
        simply never been tested. Proof: a control run at -30 dB SNR, noise 30 dB
        ABOVE the signal, still passed 3/3 with 99 % of the text recovered.

        Every caller of engine.enqueue_tx routes through here, so a third one
        cannot repeat it.
        """
        if self.engine is None:
            return
        self.engine.enqueue_tx(self._autotest_fade_tx(samples, samplerate))

    def _stream_play_audio(self, audio: np.ndarray, samplerate: float, device) -> None:
        """Stream audio at the live TX level via the shared player (rt_txplay.py).

        Thin delegator: one continuous sd.OutputStream, 200 ms chunked writes with the
        master scale (tx_output_scale) read LIVE per chunk and a short anti-click ramp,
        tx_abort_requested polled per chunk. This is the single place the TX level is
        applied; polarity is already applied upstream. (The only no-bypass-whitelisted
        function that streams; the actual sd.OutputStream lives in rt_txplay.)
        """
        audio = self._autotest_fade_tx(audio, samplerate)
        rt_txplay.stream_play_audio(
            audio, samplerate, device,
            scale_getter=lambda: float(getattr(self, "tx_output_scale", 1.0)),
            abort_getter=lambda: self.tx_abort_requested,
            dbg=self._dbg,
            report_peak=self._tx_note_peak,
        )

    def _wav_record_tx_audio(self, audio: np.ndarray) -> None:
        """Capture TX audio into the recording buffer so transmitted signals are saved."""
        self._wav.record_tx(audio)

    def _get_active_sample_rate(self) -> float:
        """Return the sample rate of whichever modem is currently running."""
        if self.running:
            return 48000.0
        if self.CSS_running:
            return float(getattr(config, "CSS_SAMPLE_RATE", 48000))
        if self.FHSS_running:
            return float(getattr(config, "FHSS_SAMPLE_RATE", 48000))
        if self.IFKP_running:
            return float(getattr(config, "IFKP_SAMPLE_RATE", 48000))
        if self.BS_running:
            return float(getattr(config, "BS_SAMPLE_RATE", 48000))
        if self.RATTLEGRAM_running:
            return float(getattr(config, "RATTLEGRAM_SAMPLE_RATE", 48000))
        if self.RGHF_running:
            return float(getattr(config, "RGHF_SAMPLE_RATE", 48000))
        if self.VGR4FSK_running:
            return float(getattr(config, "VGR4FSK_SAMPLE_RATE", 48000))
        if self.RTTY_running:
            return float(getattr(config, "RTTY_SAMPLE_RATE", 44100))
        if self.Olivia_running:
            return float(getattr(config, "OLIVIA_SAMPLE_RATE", 48000))
        if self.LIGHTFHSS_running:
            return float(getattr(config, "LIGHTFHSS_SAMPLE_RATE", 48000))
        if self.WINTOR_running:
            return float(getattr(config, "WINTOR_SAMPLE_RATE", 48000))
        return float(getattr(config, "SAMPLE_RATE", 48000))

    def _toggle_wav_recording(self) -> None:
        self._wav.toggle()

    def wav_start_recording(self) -> None:
        self._wav.start()

    def wav_stop_recording(self) -> None:
        self._wav.stop()

    @staticmethod
    def _write_wav(path: str, samples: np.ndarray, sample_rate: int) -> None:
        WavController.write_wav(path, samples, sample_rate)

    def wav_play_file(self) -> None:
        if self._wav_playback_active:
            messagebox.showinfo("Playback", "Already playing a file.")
            return
        if not (self.running or self.SoftARQ_running or self.Olivia_running or self.CSS_running or self.IFKP_running or self.FHSS_running or self.BS_running or self.RATTLEGRAM_running or self.RGHF_running or self.VGR4FSK_running or self.RTTY_running):
            messagebox.showwarning("Playback", "Start a modem first.")
            return
        path = filedialog.askopenfilename(
            title="Open WAV File for RX Decode",
            filetypes=[("WAV files", "*.wav"), ("All files", "*.*")],
            parent=self.root,
        )
        if not path:
            return
        try:
            sr_target = self._get_active_sample_rate()
            audio = self._read_wav(path, sr_target)
        except Exception as e:
            messagebox.showerror("WAV Read Error", str(e), parent=self.root)
            return
        self._wav_playback_stop.clear()
        self._wav_playback_active = True
        self._build_menubar()
        t = threading.Thread(target=self._wav_playback_worker, args=(audio, sr_target), daemon=True)
        t.start()

    def wav_stop_playback(self) -> None:
        self._wav_playback_stop.set()

    @staticmethod
    def _read_wav(path: str, target_sr: float) -> np.ndarray:
        # Try soundfile first — it transparently handles every PCM bit
        # depth (8/16/24/32), float WAVs, and also other formats like
        # FLAC/OGG.  Fall back to the stdlib wave module for plain PCM
        # WAVs when soundfile is not installed.
        try:
            import soundfile as sf  # type: ignore
            samples, sr = sf.read(path, dtype="float32", always_2d=False)
            if isinstance(samples, np.ndarray) and samples.ndim > 1:
                samples = samples[:, 0]
        except Exception:
            with wave.open(path, "rb") as wf:
                nch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
            if sw == 2:
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 1:
                samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
            elif sw == 3:
                # 24-bit PCM: 3 bytes per sample, little-endian, signed.
                # Pad each 3-byte sample to 4 bytes so we can view as
                # int32, then arithmetic-shift right by 8 to sign-extend.
                if len(raw) % 3 != 0:
                    raw = raw[: len(raw) - (len(raw) % 3)]
                arr = np.frombuffer(raw, dtype=np.uint8)
                arr = arr.reshape(-1, 3)
                # Build int32 from 3 LE bytes: byte0 | (byte1<<8) | (byte2<<16)
                # then sign-extend by left-shifting and arithmetic right-shift.
                pad = np.zeros((arr.shape[0], 1), dtype=np.uint8)
                packed = np.concatenate([pad, arr], axis=1).reshape(-1).view(np.int32)
                samples = (packed.astype(np.int32) >> 8).astype(np.float32) / 8388608.0
            elif sw == 4:
                samples = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                raise ValueError(f"Unsupported sample width: {sw}")
            if nch > 1:
                samples = samples.reshape(-1, nch)[:, 0]
        samples = np.asarray(samples, dtype=np.float32)
        if abs(float(sr) - float(target_sr)) > 1.0:
            from scipy.signal import resample
            n_out = int(len(samples) * float(target_sr) / float(sr))
            samples = resample(samples, n_out).astype(np.float32)
        return samples

    def _wav_playback_worker(self, audio: np.ndarray, sr: float) -> None:
        scamp_muted = False
        try:
            # SCAMP: feed audio directly through the modem's RX path
            if self.running and self.engine and self.modem:
                block_size = 256
                self.engine._mute_rx = True
                scamp_muted = True
                self._rxview.emit(f"\n[WAV] Playing {len(audio)/sr:.1f}s into RX (SCAMP)...\n")
                block_duration = block_size / sr
                polarity = self.engine._signal_polarity
                pos = 0
                while pos < len(audio) and not self._wav_playback_stop.is_set():
                    chunk = audio[pos:pos + block_size].astype(np.float32)
                    # Let a played file trigger RSID like on-air audio.
                    self._feed_rsid_rx(chunk, from_wav_playback=True)
                    mono = chunk * polarity
                    rx_bytes = self.modem.process_audio_block(mono)
                    if rx_bytes:
                        self.engine.on_rx_bytes(rx_bytes)
                    pos += block_size
                    time.sleep(block_duration)
                if self._wav_playback_stop.is_set():
                    self._rxview.emit("\n[WAV] Playback stopped.\n")
                else:
                    self._rxview.emit("\n[WAV] Playback finished.\n")
                return

            q = None
            block_size = 1024
            if self.CSS_running and self.CSS_audio_queue is not None:
                q = self.CSS_audio_queue
                block_size = int(getattr(self.CSS_modem, "samples_per_symbol", 12288)) if self.CSS_modem else 12288
            elif self.FHSS_running and self.FHSS_audio_queue is not None:
                q = self.FHSS_audio_queue
                block_size = int(getattr(self.FHSS_modem, "samples_per_symbol", 3072)) if self.FHSS_modem else 3072
            elif self.IFKP_running and self.IFKP_audio_queue is not None:
                q = self.IFKP_audio_queue
                block_size = int(getattr(self.IFKP_modem, "samples_per_symbol", 3072)) if self.IFKP_modem else 3072
            elif self.BS_running and self.BS_audio_queue is not None:
                q = self.BS_audio_queue
                block_size = int(getattr(self.BS_modem, "samples_per_pixel", 240)) * 56 if self.BS_modem else 240 * 56
            elif self.Olivia_running and self.Olivia_audio_queue is not None:
                q = self.Olivia_audio_queue
                sr_ol = float(getattr(config, "OLIVIA_SAMPLE_RATE", 48000))
                baud = float(getattr(config, "OLIVIA_BAUD_RATE", 31.25))
                block_sym = int(getattr(config, "AUDIO_BLOCK_SYMBOLS", 4))
                block_size = int(sr_ol / baud * block_sym)
            elif self.SoftARQ_running and self.SoftARQ_audio_queue is not None:
                q = self.SoftARQ_audio_queue
                block_size = int(getattr(config, "BLOCK_SIZE", 2048))
            elif self.RATTLEGRAM_running and self.RATTLEGRAM_audio_queue is not None:
                q = self.RATTLEGRAM_audio_queue
                block_size = int(getattr(self.RATTLEGRAM_modem, "samples_per_symbol", 8640)) if self.RATTLEGRAM_modem else 8640
            elif self.RGHF_running and self.RGHF_audio_queue is not None:
                q = self.RGHF_audio_queue
                block_size = int(getattr(self.RGHF_modem, "samples_per_symbol", 8640)) if self.RGHF_modem else 8640
            elif self.VGR4FSK_running and self.VGR4FSK_audio_queue is not None:
                q = self.VGR4FSK_audio_queue
                block_size = int(getattr(self.VGR4FSK_modem, "samples_per_symbol", 960)) if self.VGR4FSK_modem else 960
            elif self.RTTY_running and self.RTTY_audio_queue is not None:
                q = self.RTTY_audio_queue
                rtty_sr = float(getattr(config, "RTTY_SAMPLE_RATE", 44100))
                block_size = int(rtty_sr * 0.02)

            if q is None:
                self._rxview.emit("\n[WAV] No active modem queue.\n")
                return

            is_fhss = self.FHSS_running and self.FHSS_modem is not None

            if is_fhss:
                self._rxview.emit(f"\n[WAV] Playing {len(audio)/sr:.1f}s into RX...\n")
                block_duration = block_size / sr

                # Feed audio through queue for waterfall and sync indicator
                pos = 0
                while pos < len(audio) and not self._wav_playback_stop.is_set():
                    chunk = audio[pos:pos + block_size]
                    if len(chunk) < block_size:
                        chunk = np.pad(chunk, (0, block_size - len(chunk)))
                    # Let a played file trigger RSID like on-air audio.
                    self._feed_rsid_rx(chunk, from_wav_playback=True)
                    try:
                        q.put(chunk, timeout=1.0)
                    except queue.Full:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass
                        q.put_nowait(chunk)
                    pos += block_size
                    time.sleep(block_duration)

                if not self._wav_playback_stop.is_set():
                    # Wait for any running background decode to finish
                    for _ in range(100):
                        if not getattr(self.FHSS_modem, '_decode_running', False):
                            break
                        time.sleep(0.1)

                    # Check if streaming decode already succeeded
                    with self.FHSS_modem._decode_result_lock:
                        already = self.FHSS_modem._decode_result

                    if already is None:
                        # Offline fallback: decode the full audio directly
                        self.FHSS_modem._reset()
                        result = self.FHSS_modem._decode_full(audio)
                        if result:
                            txt = f"\n{result}\n"
                            self._rxview.emit(txt)
                            self.FHSS_modem._emit_sync(True, 0.95)

            else:
                self._rxview.emit(f"\n[WAV] Playing {len(audio)/sr:.1f}s into RX...\n")
                block_duration = block_size / sr
                pos = 0
                while pos < len(audio) and not self._wav_playback_stop.is_set():
                    chunk = audio[pos:pos + block_size]
                    if len(chunk) < block_size:
                        chunk = np.pad(chunk, (0, block_size - len(chunk)))
                    # Let a played file trigger RSID like on-air audio.
                    self._feed_rsid_rx(chunk, from_wav_playback=True)
                    try:
                        q.put(chunk, timeout=1.0)
                    except queue.Full:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            pass
                        q.put_nowait(chunk)
                    pos += block_size
                    time.sleep(block_duration)

            if self._wav_playback_stop.is_set():
                self._rxview.emit("\n[WAV] Playback stopped.\n")
            else:
                self._rxview.emit("\n[WAV] Playback finished.\n")
        except Exception as e:
            self._rxview.emit(f"\n[WAV] Playback error: {e}\n")
        finally:
            if scamp_muted and self.engine:
                self.engine._mute_rx = False
            self._wav_playback_active = False
            self.root.after(0, self._build_menubar)

    def load_all_settings(self):
        """Load all saved settings"""
        try:
            self.loading_settings = True
            if os.path.exists(self.settings_file):
                with open(self.settings_file, 'r', encoding='utf-8') as f:
                    settings = json.load(f)
                    
                    # Load window geometry
                    geometry = settings.get('geometry')
                    if geometry:
                        self.root.geometry(geometry)
                    else:
                        self._apply_dynamic_default_geometry()
                    
                    # Load audio device settings (with robust index-renumbering support)
                    in_device = settings.get('in_device')
                    if in_device and hasattr(self, 'in_device_var'):
                        self.in_device_var.set(in_device)
                        if self._resolve_device(in_device, self.in_device_map) is None:
                            matched = self._find_current_device_name(in_device, self.in_device_map)
                            if matched:
                                self.in_device_var.set(matched)

                    out_device = settings.get('out_device')
                    if out_device and hasattr(self, 'out_device_var'):
                        self.out_device_var.set(out_device)
                        if self._resolve_device(out_device, self.out_device_map) is None:
                            matched = self._find_current_device_name(out_device, self.out_device_map)
                            if matched:
                                self.out_device_var.set(matched)

                    # Load TX output level (master scale 0..1)
                    txs = settings.get('tx_output_scale')
                    if txs is not None:
                        try:
                            self.tx_output_scale = max(0.0, min(1.0, float(txs)))
                            if hasattr(self, "tx_level_scale"):
                                self.tx_level_scale.set(self.tx_output_scale * 100.0)
                            elif hasattr(self, "tx_level_label"):
                                self.tx_level_label.config(
                                    text=f"{int(round(self.tx_output_scale * 100))} %")
                        except Exception:
                            pass

                    # Load test-tone frequency
                    ttf = settings.get('test_tone_freq')
                    if ttf is not None:
                        try:
                            self.test_tone_freq_var.set(max(100.0, min(3000.0, float(ttf))))
                            if hasattr(self, "test_tone_freq_label"):
                                self.test_tone_freq_label.config(text=f"{int(float(ttf))} Hz")
                        except Exception:
                            pass

                    # Load selected system
                    selected_system = settings.get('selected_system') or settings.get('SoftARQ_sync') or settings.get('sync_system')
                    if selected_system and hasattr(self, 'system_var'):
                        sel = str(selected_system).strip()
                        sel_up = sel.upper()
                        if sel_up == "HFCSS":
                            sel = "CSS"
                        if sel_up == "IFKP+":
                            sel = "IFKP"
                        self.system_var.set(sel)

                    # Load mode
                    mode = settings.get('mode')
                    if mode and hasattr(self, 'mode_var'):
                        self.mode_var.set(mode)
                    scamp_mode = settings.get('scamp_mode')
                    if scamp_mode and hasattr(self, 'mode_var'):
                        self.mode_var.set(scamp_mode)
                    
                    # Load FEC
                    fec = settings.get('fec')
                    if fec and hasattr(self, 'fec_var'):
                        self.fec_var.set(fec)
                    scamp_fec = settings.get('scamp_fec')
                    if scamp_fec and hasattr(self, 'fec_var'):
                        self.fec_var.set(scamp_fec)
                    
                    # Load CAT settings
                    cat_port = settings.get('cat_port')
                    if cat_port and hasattr(self, 'cat_port_var'):
                        self.cat_port_var.set(cat_port)
                    
                    cat_addr = settings.get('cat_addr')
                    if cat_addr and hasattr(self, 'cat_addr_var'):
                        self.cat_addr_var.set(cat_addr)
                    
                    cat_baud = settings.get('cat_baud')
                    if cat_baud and hasattr(self, 'cat_baud_var'):
                        self.cat_baud_var.set(cat_baud)
                    
                    # Load PTT settings
                    ptt_port = settings.get('ptt_port')
                    if ptt_port and hasattr(self, 'ptt_port_var'):
                        self.ptt_port_var.set(ptt_port)
                    
                    ptt_baud = settings.get('ptt_baud')
                    if ptt_baud and hasattr(self, 'ptt_baud_var'):
                        self.ptt_baud_var.set(ptt_baud)
                    
                    ptt_line = settings.get('ptt_line')
                    if ptt_line and hasattr(self, 'ptt_line_var'):
                        self.ptt_line_var.set(ptt_line)
                    
                    ptt_invert = settings.get('ptt_invert', False)
                    if hasattr(self, 'ptt_invert_var'):
                        self.ptt_invert_var.set(ptt_invert)
                    
                    ptt_lead = settings.get('ptt_lead')
                    if ptt_lead and hasattr(self, 'ptt_lead_var'):
                        self.ptt_lead_var.set(ptt_lead)
                    
                    ptt_tail = settings.get('ptt_tail')
                    if ptt_tail and hasattr(self, 'ptt_tail_var'):
                        self.ptt_tail_var.set(ptt_tail)
                    
                    # Load CAT/PTT debug setting
                    cat_ptt_debug = settings.get('cat_ptt_debug', False)
                    if hasattr(self, 'cat_ptt_debug_var'):
                        self.cat_ptt_debug_var.set(cat_ptt_debug)
                    
                    radio_control_mode = settings.get('radio_control_mode')
                    if radio_control_mode and hasattr(self, 'radio_control_var'):
                        self.radio_control_var.set(str(radio_control_mode).upper())
                    
                    # Load shared (non-IFKP) FEC settings, with backward compat.
                    shared_fec = (
                        settings.get('shared_fec')
                        or settings.get('SoftARQ_fec')
                    )
                    if shared_fec and hasattr(self, 'shared_fec_var'):
                        self.shared_fec_var.set(shared_fec)

                    # Load IFKP-specific FEC setting (hard-isolated from shared FEC).
                    ifkp_fec = settings.get('IFKP_fec')
                    if ifkp_fec and hasattr(self, 'ifkp_fec_var'):
                        self.ifkp_fec_var.set(str(ifkp_fec).upper())

                    # IFKP+ PSK signature: sourced from callsign_var,
                    # which is already loaded from 'SoftARQ_callsign'
                    # above — no separate load needed.
                    
                    SoftARQ_arq = settings.get('SoftARQ_arq', False)
                    if hasattr(self, 'SoftARQ_arq_var'):
                        self.SoftARQ_arq_var.set(SoftARQ_arq)
                    
                    saved_callsign = settings.get('SoftARQ_callsign')
                    if saved_callsign and hasattr(self, 'callsign_var'):
                        self.callsign_var.set(saved_callsign)
                    
                    SoftARQ_ts = settings.get('SoftARQ_ts', False)
                    if hasattr(self, 'SoftARQ_ts_var'):
                        self.SoftARQ_ts_var.set(SoftARQ_ts)
                    
                    SoftARQ_debug = settings.get('SoftARQ_debug', False)
                    if hasattr(self, 'SoftARQ_debug_var'):
                        self.SoftARQ_debug_var.set(SoftARQ_debug)
                    
                    # Load HFCSS spreading factor
                    css_sf = settings.get('css_spreading_factor')
                    if css_sf and hasattr(self, 'css_sf_var'):
                        sf_str = str(css_sf).strip().upper()
                        if sf_str in ("6", "7", "7V"):
                            self.css_sf_var.set(sf_str)
                            try:
                                config.CSS_SPREADING_FACTOR = 7 if sf_str == "7V" else int(sf_str)
                                config.CSS_FEC_VARIANT = "VITERBI" if sf_str == "7V" else "RS"
                            except Exception:
                                pass

                    # Load the VGR4FSK FEC/interleave variant (v123)
                    vgr_variant = settings.get('vgr4fsk_fec_variant')
                    if vgr_variant:
                        config.VGR4FSK_FEC_VARIANT = (
                            "DI" if str(vgr_variant).strip().upper() == "DI" else "VGR")

                    # Load Olivia speed mode
                    olivia_speed = settings.get('olivia_speed_mode')
                    if olivia_speed and hasattr(self, 'olivia_speed_var'):
                        speed_str = str(olivia_speed).strip()
                        valid_speeds = list(getattr(config, "OLIVIA_SPEED_PRESETS", {}).keys())
                        if speed_str in valid_speeds:
                            self.olivia_speed_var.set(speed_str)
                            self._apply_olivia_speed_mode()

                    # Load TX lock state
                    tx_freq_locked = settings.get('tx_freq_locked', False)
                    self.tx_freq_locked = tx_freq_locked
                    if hasattr(self, 'tx_lock_button'):
                        if self.tx_freq_locked:
                            self.tx_lock_button.config(text="Lock TX: 1500 Hz [LOCKED]")
                        else:
                            self.tx_lock_button.config(text="Lock TX: 1500 Hz")

                    # Load signal polarity state
                    self.signal_polarity_inverted = bool(settings.get('signal_polarity_inverted', False))
                    self._apply_runtime_signal_polarity()

                    # Load RSID state (supports old two-flag format)
                    if 'rsid_enabled' in settings:
                        self.rsid_enabled = bool(settings['rsid_enabled'])
                    elif 'rsid_tx_enabled' in settings or 'rsid_rx_enabled' in settings:
                        self.rsid_enabled = bool(settings.get('rsid_tx_enabled', False)) or bool(settings.get('rsid_rx_enabled', False))
                    self._refresh_rsid_button()

                    # Load Debug-logging state
                    if 'debug_logging_enabled' in settings:
                        try:
                            self.debug_log_var.set(bool(settings['debug_logging_enabled']))
                        except Exception:
                            pass

                    if 'wintor_harq_enabled' in settings:
                        try:
                            self.wintor_harq_var.set(bool(settings['wintor_harq_enabled']))
                        except Exception:
                            pass

                    if 'rghfarq_soft_combine_enabled' in settings:
                        try:
                            self.rghfarq_combine_var.set(
                                bool(settings['rghfarq_soft_combine_enabled']))
                        except Exception:
                            pass

                    if 'wintor_peer' in settings:
                        try:
                            self.wintor_peer_var.set(str(settings['wintor_peer']).upper())
                        except Exception:
                            pass

                    # Load waterfall dock mode
                    self.waterfall_docked = bool(settings.get('waterfall_docked', True))
                    
                    # Load PanedWindow sash position
                    sash_pos = settings.get('paned_sash_position')
                    if sash_pos is not None and hasattr(self, 'text_paned'):
                        # Set sash position (0 is top, higher values move separator down)
                        # Validate sash position to ensure both windows are visible
                        try:
                            # Get the height of the PanedWindow
                            self.root.update_idletasks()  # Ensure geometry is calculated
                            paned_height = self.text_paned.winfo_height()
                            
                            # Validate sash position: must be between 20% and 80% of height
                            # This ensures both RX and TX windows are visible
                            if paned_height > 100:  # Only if window is reasonably sized
                                min_pos = int(paned_height * 0.2)  # At least 20% for RX
                                max_pos = int(paned_height * 0.8)  # At least 20% for TX
                                
                                # Clamp sash position to valid range
                                if sash_pos < min_pos or sash_pos > max_pos:
                                    # Invalid position, use default (70% for RX, 30% for TX)
                                    sash_pos = int(paned_height * 0.7)
                                
                                self.text_paned.sashpos(0, sash_pos)
                            else:
                                # Window too small, try again later
                                self.root.after(100, self.load_paned_sash_position)
                        except Exception as e:
                            print(f"Could not set PanedWindow position: {e}")
                self._update_ui_for_sync()
                self._last_sync_name = (self.system_var.get() if hasattr(self, "system_var") else "OLIVIA").upper().strip()
                self._update_mode_summary()
                self.root.after(250, self._auto_start_selected_system_once)
        except Exception as e:
            print(f"Could not load settings: {e}")
            # Default geometry if something goes wrong
            self._apply_dynamic_default_geometry()
            self.root.after(250, self._auto_start_selected_system_once)
        finally:
            self.loading_settings = False
    
    def load_paned_sash_position(self):
        """Load saved PanedWindow sash position"""
        try:
            if os.path.exists(self.settings_file):
                with open(self.settings_file, 'r', encoding='utf-8') as f:
                    settings = json.load(f)
                    sash_pos = settings.get('paned_sash_position')
                    if sash_pos is not None and hasattr(self, 'text_paned'):
                        # Set sash position (0 is top, higher values move separator down)
                        # Validate sash position to ensure both windows are visible
                        try:
                            # Get the height of the PanedWindow
                            self.root.update_idletasks()  # Ensure geometry is calculated
                            paned_height = self.text_paned.winfo_height()
                            
                            # Validate sash position: must be between 20% and 80% of height
                            # This ensures both RX and TX windows are visible
                            if paned_height > 100:  # Only if window is reasonably sized
                                min_pos = int(paned_height * 0.2)  # At least 20% for RX
                                max_pos = int(paned_height * 0.8)  # At least 20% for TX
                                
                                # Clamp sash position to valid range
                                if sash_pos < min_pos or sash_pos > max_pos:
                                    # Invalid position, use default (70% for RX, 30% for TX)
                                    sash_pos = int(paned_height * 0.7)
                                
                                self.text_paned.sashpos(0, sash_pos)
                            else:
                                # Window too small, try again later
                                self.root.after(100, self.load_paned_sash_position)
                        except Exception as e:
                            print(f"Could not set PanedWindow position: {e}")
        except Exception as e:
            print(f"Could not load PanedWindow position: {e}")
    
    def save_all_settings(self):
        """Save all settings"""
        try:
            settings = {}
            
            # Save window geometry
            geometry = self.root.geometry()
            settings['geometry'] = geometry
            
            # Save PanedWindow sash position if available
            if hasattr(self, 'text_paned'):
                try:
                    sash_pos = self.text_paned.sashpos(0)
                    settings['paned_sash_position'] = sash_pos
                except Exception:
                    pass
            
            # Save audio device settings
            if hasattr(self, 'in_device_var'):
                settings['in_device'] = self.in_device_var.get()
            
            if hasattr(self, 'out_device_var'):
                settings['out_device'] = self.out_device_var.get()
            
            # Save mode
            if hasattr(self, 'mode_var'):
                settings['mode'] = self.mode_var.get()
                settings['scamp_mode'] = self.mode_var.get()
            
            # Save FEC
            if hasattr(self, 'fec_var'):
                settings['fec'] = self.fec_var.get()
                settings['scamp_fec'] = self.fec_var.get()

            # Save selected modem/system
            if hasattr(self, 'system_var'):
                settings['selected_system'] = self.system_var.get()
                settings['sync_system'] = self.system_var.get()
            
            # Save CAT settings
            if hasattr(self, 'cat_port_var'):
                settings['cat_port'] = self.cat_port_var.get()
            
            if hasattr(self, 'cat_addr_var'):
                settings['cat_addr'] = self.cat_addr_var.get()
            
            if hasattr(self, 'cat_baud_var'):
                settings['cat_baud'] = self.cat_baud_var.get()
            
            # Save PTT settings
            if hasattr(self, 'ptt_port_var'):
                settings['ptt_port'] = self.ptt_port_var.get()
            
            if hasattr(self, 'ptt_baud_var'):
                settings['ptt_baud'] = self.ptt_baud_var.get()
            
            if hasattr(self, 'ptt_line_var'):
                settings['ptt_line'] = self.ptt_line_var.get()
            
            if hasattr(self, 'ptt_invert_var'):
                settings['ptt_invert'] = self.ptt_invert_var.get()
            
            if hasattr(self, 'ptt_lead_var'):
                settings['ptt_lead'] = self.ptt_lead_var.get()
            
            if hasattr(self, 'ptt_tail_var'):
                settings['ptt_tail'] = self.ptt_tail_var.get()
            
            # Save CAT/PTT debug setting
            if hasattr(self, 'cat_ptt_debug_var'):
                settings['cat_ptt_debug'] = self.cat_ptt_debug_var.get()
            if hasattr(self, 'radio_control_var'):
                settings['radio_control_mode'] = self.radio_control_var.get()
            
            # Save shared/non-IFKP FEC settings (plus legacy key for compatibility).
            if hasattr(self, 'shared_fec_var'):
                settings['shared_fec'] = self.shared_fec_var.get()
                settings['SoftARQ_fec'] = self.shared_fec_var.get()

            # Save IFKP-isolated FEC setting.
            if hasattr(self, 'ifkp_fec_var'):
                settings['IFKP_fec'] = self.ifkp_fec_var.get()

            # IFKP+ PSK signature: sourced from the shared callsign_var
            # (System → Set Callsign), already persisted as
            # 'SoftARQ_callsign' above — no separate key needed.
            
            if hasattr(self, 'SoftARQ_arq_var'):
                settings['SoftARQ_arq'] = self.SoftARQ_arq_var.get()
            
            if hasattr(self, 'callsign_var'):
                settings['SoftARQ_callsign'] = self.callsign_var.get()
            
            # Save SoftARQ options
            if hasattr(self, 'SoftARQ_ts_var'):
                settings['SoftARQ_ts'] = self.SoftARQ_ts_var.get()
            
            if hasattr(self, 'SoftARQ_debug_var'):
                settings['SoftARQ_debug'] = self.SoftARQ_debug_var.get()
            
            # Save HFCSS spreading factor
            if hasattr(self, 'css_sf_var'):
                settings['css_spreading_factor'] = self.css_sf_var.get()

            # Save the VGR4FSK FEC/interleave variant (v123) - its own key, not
            # the shared FEC label, which other modes overwrite on their way in.
            settings['vgr4fsk_fec_variant'] = str(
                getattr(config, "VGR4FSK_FEC_VARIANT", "VGR") or "VGR").upper()

            # Save Olivia speed mode
            if hasattr(self, 'olivia_speed_var'):
                settings['olivia_speed_mode'] = self.olivia_speed_var.get()

            # Save TX lock state
            settings['tx_freq_locked'] = self.tx_freq_locked
            settings['signal_polarity_inverted'] = self.signal_polarity_inverted
            settings['tx_output_scale'] = float(getattr(self, "tx_output_scale", 1.0))
            settings['test_tone_freq'] = float(getattr(self, "test_tone_freq_var", tk.DoubleVar(value=1500.0)).get())

            # Save RSID state
            settings['rsid_enabled'] = self.rsid_enabled

            # Save Debug-logging state
            try:
                settings['debug_logging_enabled'] = bool(self.debug_log_var.get())
            except Exception:
                pass

            # Save WinTOR HARQ state (chase combining toggle)
            try:
                settings['wintor_harq_enabled'] = bool(self.wintor_harq_var.get())
            except Exception:
                pass

            # Save RGHFARQ soft-combine state (chase combining toggle)
            try:
                settings['rghfarq_soft_combine_enabled'] = bool(self.rghfarq_combine_var.get())
            except Exception:
                pass

            # Save the last-used WinTOR peer callsign so the entry pre-fills
            # on next launch.
            try:
                settings['wintor_peer'] = (self.wintor_peer_var.get() or "").strip().upper()
            except Exception:
                pass

            # Save waterfall dock mode
            settings['waterfall_docked'] = self.waterfall_docked
            
            with open(self.settings_file, 'w', encoding='utf-8') as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"Could not save settings: {e}")
    
    def on_closing(self):
        """Handle window closing"""
        try:
            # Save all settings first
            self.save_all_settings()
        except Exception:
            pass  # Don't block exit if saving fails
        
        # Stop both modems (with timeout to prevent hanging)
        try:
            if self.running:
                self.stop_modem()
        except Exception:
            pass
        
        try:
            if self.SoftARQ_running:
                self.stop_SoftARQ()
        except Exception:
            pass

        try:
            if self.Olivia_running:
                self.stop_Olivia()
        except Exception:
            pass

        try:
            if self.CSS_running:
                self.stop_css()
        except Exception:
            pass

        try:
            if getattr(self, 'FHSS_running', False):
                self.stop_fhss()
        except Exception:
            pass

        try:
            if self.IFKP_running:
                self.stop_ifkp()
        except Exception:
            pass

        try:
            if self.BS_running:
                self.stop_bs()
        except Exception:
            pass

        try:
            if self.RATTLEGRAM_running:
                self.stop_rattlegram()
            if self.RGHF_running:
                self.stop_rghf()
        except Exception:
            pass

        try:
            if self.VGR4FSK_running:
                self.stop_vgr4fsk()
        except Exception:
            pass
        try:
            self._close_idle_inputs()   # v126: paused capture processes
        except Exception:
            pass
        try:
            close_parked_cat()          # v158: the parked CAT serial handle
        except Exception:
            pass

        try:
            if self.RTTY_running:
                self.stop_rtty()
        except Exception:
            pass
        
        # Close waterfall window
        if self.waterfall_window:
            try:
                self.stop_waterfall()
                self.waterfall_window.destroy()
            except Exception:
                pass
        
        # Stop waterfall_monitor.py process if running (with timeout)
        if self.waterfall_process and self.waterfall_process.poll() is None:
            try:
                self.waterfall_process.terminate()
                self.waterfall_process.wait(timeout=1)  # Reduced timeout
            except Exception:
                try:
                    self.waterfall_process.kill()
                except Exception:
                    pass
        
        # Force destroy the window and quit
        try:
            self.root.quit()  # Stop mainloop
            self.root.destroy()  # Destroy window
        except Exception:
            pass
        
        # Force exit if still running
        self._dbg_flush()
        sys.exit(0)


# _set_mode_centres moved to rt_config_defaults.py (imported above), now takes config as a param.


def _auto_test_setup(root: "tk.Tk", app: "RadioTerminalGui", args) -> None:
    """Schedule automated GUI-to-GUI test actions triggered by --auto-test flag."""
    import json
    import time as _time

    app._autotest_active = True           # no operator here: dialogs must not block
    role        = args.auto_test          # "tx" or "rx"
    msg         = args.auto_test_msg
    result_file = args.auto_test_result
    delay_ms    = int(args.auto_test_delay * 1000)
    timeout_s   = args.auto_test_timeout
    t0          = _time.perf_counter()
    state       = {"done": False}

    def _write(data: dict):
        if state["done"]:
            return
        state["done"] = True
        data.setdefault("role", role)
        print(f"[AUTOTEST {role.upper()}] {data}", flush=True)
        if result_file:
            try:
                with open(result_file, "w") as fh:
                    json.dump(data, fh, indent=2)
            except Exception as exc:
                print(f"[AUTOTEST] result write failed: {exc}", flush=True)

    # --auto-test-record: capture what this station HEARS, through the project's
    # own WAV recorder, and save it without a dialog when the run ends.  A fault
    # that only shows on the air is otherwise a 20-minute experiment with an
    # unrepeatable result; the capture turns it into a file that fails the same
    # way every time.
    _record_path = getattr(args, "auto_test_record", None)
    _record_state = {"started": False, "saved": False}

    def _start_recording():
        if not _record_path or _record_state["started"]:
            return
        try:
            # RX only: the modem never hears its own transmission on the air,
            # so a capture that includes it would decode signals that were
            # never received.
            app._wav._record_tx_enabled = False
            app.wav_start_recording()
            _record_state["started"] = True
            print(f"[AUTOTEST {role.upper()}] recording RX to {_record_path}", flush=True)
        except Exception as exc:
            print(f"[AUTOTEST] recording start failed: {exc}", flush=True)

    def _stop_recording():
        if not _record_path or not _record_state["started"] or _record_state["saved"]:
            return
        _record_state["saved"] = True
        try:
            app._wav.stop(_record_path)
            print(f"[AUTOTEST {role.upper()}] recording saved to {_record_path}", flush=True)
        except Exception as exc:
            print(f"[AUTOTEST] recording save failed: {exc}", flush=True)

    def _close():
        _stop_recording()
        try:
            app.on_closing()
        except Exception:
            try:
                root.destroy()
            except Exception:
                pass

    def _rx_checked_text() -> str:
        """Whole receive window WITHOUT the blue live preview (rt_rxview tag
        'preview', HFCSS / IFKP+ since v160) - that text is not CRC-checked.
        Every role that reads the window goes through here: on the air the
        qso role's trigger fired on a previewed 'JEG MOTTAR'
        at 32 of 64 symbols and A keyed up while B was still sending; the
        harness must act on, and report, checked text only, as an operator
        would.  '\\r' is dropped; callers strip as they did before."""
        try:
            w = app.rx_text
            txt = w.get("1.0", tk.END)
            ranges = w.tag_ranges("preview")
            if ranges:
                keep, pos = [], 0
                for i in range(0, len(ranges), 2):
                    a = w.count("1.0", ranges[i], "chars")[0]
                    b = w.count("1.0", ranges[i + 1], "chars")[0]
                    keep.append(txt[pos:a])
                    pos = b
                keep.append(txt[pos:])
                txt = "".join(keep)
            return txt.replace("\r", "")
        except Exception:
            return ""

    # ── TX role ──────────────────────────────────────────────────────────────
    if role == "tx":
        root.title(root.title() + "  [AUTOTEST TX]")

        def _ensure_softarq_running(attempt: int = 0):
            if not app.SoftARQ_running:
                app._select_system_from_menu("SOFTARQ")
                if attempt < 40:
                    root.after(1000, lambda: _ensure_softarq_running(attempt + 1))
                else:
                    _write({"ok": False, "reason": "SoftARQ did not start within 40s — check audio devices"})
                    root.after(1000, _close)
                return

            # Patch completion callback *before* calling send_text
            _orig_complete = app._on_arq_send_complete

            def _patched_complete():
                elapsed = round(_time.perf_counter() - t0, 1)
                _write({"ok": True, "elapsed_ack": elapsed, "msg": msg})
                app._on_arq_send_complete = _orig_complete
                _orig_complete()
                root.after(4000, _close)

            app._on_arq_send_complete = _patched_complete

            # Insert message and trigger send
            app.tx_text.delete("1.0", tk.END)
            app.tx_text.insert("1.0", msg)
            app.tx_sent_end = 0
            print(f"[AUTOTEST TX] Sending: {repr(msg)}", flush=True)
            app.send_text()

        def _tx_timeout():
            if not state["done"]:
                _write({"ok": False, "reason": f"no ACK within {timeout_s:.0f}s"})
                root.after(1000, _close)

        root.after(delay_ms, _ensure_softarq_running)
        root.after(int(timeout_s * 1000), _tx_timeout)

    # ── RX role ──────────────────────────────────────────────────────────────
    elif role == "rx":
        root.title(root.title() + "  [AUTOTEST RX]")
        rx_state = {"baseline": None}

        def _ensure_softarq_running(attempt: int = 0):
            if not app.SoftARQ_running:
                app._select_system_from_menu("SOFTARQ")
                if attempt < 40:
                    root.after(1000, lambda: _ensure_softarq_running(attempt + 1))
                else:
                    _write({"ok": False, "reason": "SoftARQ did not start within 40s — check audio devices"})
                    root.after(1000, _close)
                return
            rx_state["baseline"] = _rx_checked_text().strip()
            print("[AUTOTEST RX] SoftARQ running, monitoring for incoming message...", flush=True)
            root.after(500, _poll)

        STABILITY_WINDOW_S = 15.0  # PACTOR1 chunk cycle ~8s; wait 15s of silence = done
        def _poll():
            if state["done"]:
                return
            current = _rx_checked_text().strip()
            baseline = rx_state["baseline"] or ""
            new_part = current[len(baseline):]
            new_lines = [ln for ln in new_part.splitlines()
                         if ln.strip() and set(ln.strip()) - {'.'}]
            new_text = "\n".join(new_lines).strip()
            now = _time.perf_counter()
            if new_text:
                if new_text != rx_state.get("last_text"):
                    rx_state["last_text"] = new_text
                    rx_state["last_change_time"] = now
                    print(f"[AUTOTEST RX] Received so far ({len(new_text)} chars): {repr(new_text[:80])}", flush=True)
                stable_for = now - rx_state.get("last_change_time", now)
                if stable_for >= STABILITY_WINDOW_S:
                    elapsed = round(now - t0, 1)
                    print(f"[AUTOTEST RX] Message complete after {elapsed}s (stable {stable_for:.1f}s): {repr(new_text[:120])}", flush=True)
                    _write({"ok": True, "text": new_text, "elapsed": elapsed})
                    root.after(4000, _close)
                    return
                root.after(500, _poll)
            elif now - t0 > timeout_s:
                _write({"ok": False, "reason": f"no message within {timeout_s:.0f}s"})
                root.after(1000, _close)
            else:
                root.after(500, _poll)

        # Give GUI 6 s to fully initialise and auto-start the system before taking baseline
        root.after(6000, _ensure_softarq_running)

        def _rx_timeout():
            if not state["done"]:
                _write({"ok": False, "reason": f"no message within {timeout_s:.0f}s"})
                root.after(1000, _close)

        root.after(int(timeout_s * 1000), _rx_timeout)

    # ── IFKP-TX role (TX-side): isolated lab TX->RX IFKP test. Lock IFKP (no
    #    RSID/CAT dependency), send one frame, wait for the TX audio to drain,
    #    then close. Used to pinpoint the IFKP decode pipeline on RX-side. ──
    elif role == "ifkp-tx":
        root.title(root.title() + "  [AUTOTEST IFKP-TX]")

        def _send_when_ready(attempt: int = 0):
            if not getattr(app, "IFKP_running", False):
                app._select_system_from_menu("IFKP")
                if attempt < 40:
                    root.after(1000, lambda: _send_when_ready(attempt + 1))
                else:
                    _write({"ok": False, "reason": "IFKP did not start within 40s — check audio devices"})
                    root.after(1000, _close)
                return
            app.tx_text.delete("1.0", tk.END)
            app.tx_text.insert("1.0", msg)
            app.tx_sent_end = 0
            print(f"[AUTOTEST IFKP-TX] Sending: {repr(msg)}", flush=True)
            app.send_text()

            def _wait_done(n: int = 0):
                if state["done"]:
                    return
                # do_send_ifkp() raises IFKP_transmitting True at once and
                # clears it when the frame audio has been played out.
                if n > 4 and not getattr(app, "IFKP_transmitting", False):
                    elapsed = round(_time.perf_counter() - t0, 1)
                    _write({"ok": True, "elapsed_tx": elapsed, "msg": msg})
                    root.after(6000, _close)
                    return
                root.after(500, lambda: _wait_done(n + 1))

            root.after(1500, _wait_done)

        root.after(delay_ms, _send_when_ready)

        def _ifkp_tx_timeout():
            if not state["done"]:
                _write({"ok": False, "reason": f"TX did not finish within {timeout_s:.0f}s"})
                root.after(1000, _close)
        root.after(int(timeout_s * 1000), _ifkp_tx_timeout)

    # ── IFKP-RX role (RX-side): keep IFKP running and listening for the whole
    #    test window, then close cleanly. All decode diagnostics land in
    #    _debug.log + stdout via the modem's debug logger. ──
    elif role == "ifkp-rx":
        root.title(root.title() + "  [AUTOTEST IFKP-RX]")

        def _ensure_ifkp_listening(attempt: int = 0):
            if not getattr(app, "IFKP_running", False):
                app._select_system_from_menu("IFKP")
                if attempt < 40:
                    root.after(1000, lambda: _ensure_ifkp_listening(attempt + 1))
                else:
                    print("[AUTOTEST IFKP-RX] IFKP did not start within 40s — check audio in-device", flush=True)
                    root.after(1000, _close)
                return
            print(f"[AUTOTEST IFKP-RX] IFKP running, listening (timeout {timeout_s:.0f}s)...", flush=True)
            # Honour --auto-test-record here too (the qso roles already
            # do). Until now the flag was silently ignored for ifkp-rx, so a
            # failing live run kept logs but no WAV to replay offline (the
            # earlier hunt had to reconstruct its capture with scripted runs).
            # _close() already saves via _stop_recording() on every exit path.
            _start_recording()

        root.after(4000, _ensure_ifkp_listening)

        def _ifkp_rx_timeout():
            print("[AUTOTEST IFKP-RX] DONE — listening window elapsed", flush=True)
            root.after(500, _close)
        root.after(int(timeout_s * 1000), _ifkp_rx_timeout)

    # ── RSID-LISTEN role (RX-side): log every RSID detection, never mode-switch ──
    elif role == "rsid-listen":
        import rsid as _rsid_mod
        listen_system = (args.rsid_listen_system or "OLIVIA").upper().strip()
        root.title(root.title() + "  [AUTOTEST RSID-LISTEN]")
        app.rsid_enabled = True
        seen = {"n": 0}
        sm = {"val": None}   # latest B S-meter reading (0..255), updated by poller

        # Replace the GUI's RSID handler with a pure logger so the receiver never
        # tears down the listening modem mid-sweep. rsid.py already prints
        # [RSID:MATCH]; this adds a clean, timestamped DETECT line per hit.
        def _log_detect(name, code, freq):
            seen["n"] += 1
            ts = round(_time.perf_counter() - t0, 2)
            info = _rsid_mod.RSID_NAME_TO_MODE.get(str(name).upper())
            mode = info[0] if info else "?"
            print(f"[RSID-LISTEN] #{seen['n']:03d} t={ts:.2f}s DETECT name={name} "
                  f"code={code} mode={mode} freq={freq:.1f}Hz smeter={sm['val']}", flush=True)
        app._on_rsid_detected = _log_detect

        # Periodic S-meter poll (signal-strength proxy for the low-SNR test).
        smeter_period = float(getattr(args, "rsid_smeter", 0.0))
        def _poll_smeter():
            try:
                if not (app.cat and getattr(app.cat, "enabled", False)):
                    app.refresh_com_ports()   # open CAT on B for read-only S-meter
                if app.cat and getattr(app.cat, "enabled", False):
                    v = app.cat.read_smeter()
                    if v is not None:
                        sm["val"] = v
            except Exception:
                pass
            root.after(int(max(0.5, smeter_period) * 1000), _poll_smeter)
        if smeter_period > 0:
            root.after(7000, _poll_smeter)

        def _ensure_listening(attempt: int = 0):
            running = getattr(app, f"{listen_system}_running", False) \
                or any(getattr(app, a, False) for a in
                       ("Olivia_running", "OLIVIA_running", "SoftARQ_running"))
            if not running:
                app._select_system_from_menu(listen_system)
                if attempt < 40:
                    root.after(1000, lambda: _ensure_listening(attempt + 1))
                else:
                    print("[RSID-LISTEN] listening modem did not start in 40s — check audio in-device", flush=True)
                return
            # Force the RSID receiver to (re)start so it captures the patched callback.
            try:
                app._start_rsid_receiver()
            except Exception as exc:
                print(f"[RSID-LISTEN] receiver start failed: {exc}", flush=True)
            print(f"[RSID-LISTEN] ready — {listen_system} running, RSID enabled, "
                  f"monitoring (timeout {timeout_s:.0f}s)", flush=True)

        root.after(6000, _ensure_listening)

        def _listen_timeout():
            print(f"[RSID-LISTEN] DONE — {seen['n']} detections in {timeout_s:.0f}s", flush=True)
            root.after(1000, _close)
        root.after(int(timeout_s * 1000), _listen_timeout)

    # ── RSID-SWEEP role (TX-side): TX one RSID burst per mode via the app's own
    #    _get_rsid_tx_audio + CAT PTT. No modem is started; only system_var and
    #    the FEC vars are set, so the on-air RSID is bit-identical to operation. ──
    elif role == "rsid-sweep":
        import sounddevice as _sd
        from rsid import get_rsid_for_system as _grfs
        root.title(root.title() + "  [AUTOTEST RSID-SWEEP]")
        # TX-only instance: suppress startup modem auto-start so nothing holds an
        # OutputStream on our TX device while sd.play() drives the RSID bursts.
        app._startup_auto_start_done = True
        # Drop the system_var 'write' trace so setting it per mode only updates the
        # value (read by _get_rsid_tx_audio) without restarting a whole modem each
        # time — that would reopen streams on the TX device and slow the sweep.
        try:
            for _info in list(app.system_var.trace_info()):
                app.system_var.trace_remove(_info[0], _info[1])
        except Exception:
            pass
        sr = float(config.SAMPLE_RATE)
        center = float(getattr(config, "CENTER_FREQ", 1500.0))
        gap_s = float(args.rsid_gap)
        app.rsid_enabled = True

        OLIVIA_SPEEDS = ["8/250", "16/1000"]
        OLIVIA_FECS = ["WALSH", "RS", "GOLAY", "VITERBI", "TURBO", "LDPC",
                       "POLAR", "BCH", "DEEP_FAST"]
        SWEEP = [
            ("SCAMP", {}, "SCAMP/GOLAY"),
            ("FHSS", {"fhss_rs": True}, "FHSS/RS"),
            ("FHSS", {"fhss_rs": False}, "FHSS/NONE"),
            ("FHSS8", {"fhss_rs": True}, "FHSS8/RS"),
            ("FHSS8", {"fhss_rs": False}, "FHSS8/NONE"),
            ("CSS", {"css_sf": 6}, "CSS/SF6_RS"),
            ("CSS", {"css_sf": 7}, "CSS/SF7_RS"),
            ("IFKP", {"ifkp_fec": "VITERBI"}, "IFKP/VITERBI"),
            ("BITSCHREIBER", {"bs_fec": "OOK"}, "BS/OOK"),
            ("BITSCHREIBER", {"bs_fec": "VITERBI"}, "BS/VITERBI"),
            ("BITSCHREIBER", {"bs_fec": "RS"}, "BS/RS"),
            ("RATTLEGRAM", {}, "RATTLEGRAM/POLAR"),
            ("RGHF", {}, "RGHF/POLAR"),
            ("VGR4FSK", {}, "VGR4FSK/VGR"),
            ("RTTY", {"rtty_fec": "RS"}, "RTTY/RS"),
            ("RTTY", {"rtty_fec": "VITERBI"}, "RTTY/VITERBI"),
            ("RTTY", {"rtty_fec": "DUAL"}, "RTTY/DUAL"),
            ("LIGHTFHSS", {}, "LIGHTFHSS/RS"),
        ]
        SWEEP += [("OLIVIA", {"olivia_speed": s, "shared_fec": ""}, f"OLIVIA {s}")
                  for s in OLIVIA_SPEEDS]
        SWEEP += [("OLIVIA", {"olivia_speed": "8/250", "shared_fec": f}, f"OLIVIA FEC {f}")
                  for f in OLIVIA_FECS]
        if int(getattr(args, "rsid_limit", 0)) > 0:
            SWEEP = SWEEP[:int(args.rsid_limit)]

        # Low-SNR amplitude sweep: repeat the whole mode sweep at each amplitude.
        amp_arg = (args.rsid_amp_sweep or "").strip()
        amp_levels = [float(x) for x in amp_arg.split(",") if x.strip()] if amp_arg else [None]
        PLAN = []
        for _a in amp_levels:
            PLAN.append(("AMP", _a))
            for _entry in SWEEP:
                PLAN.append(("TX",) + _entry)

        def _apply(system, st):
            app.system_var.set(system)
            if "fhss_rs" in st:
                app.fhss_rs_enabled = st["fhss_rs"]
            if "css_sf" in st:
                config.CSS_SPREADING_FACTOR = st["css_sf"]
            if "ifkp_fec" in st and hasattr(app, "ifkp_fec_var"):
                app.ifkp_fec_var.set(st["ifkp_fec"])
            if "bs_fec" in st and hasattr(app, "bs_fec_var"):
                app.bs_fec_var.set(st["bs_fec"])
            if "rtty_fec" in st:
                config.RTTY_FEC_MODE = st["rtty_fec"]
            if "olivia_speed" in st:
                config.OLIVIA_SPEED_MODE = st["olivia_speed"]
            if "shared_fec" in st and hasattr(app, "shared_fec_var"):
                app.shared_fec_var.set(st["shared_fec"])

        def _ensure_cat():
            # refresh_com_ports() is what actually (re)opens CatControl when the
            # CAT tab is active; on_cat_port_changed only refreshes the port list.
            if not (app.cat and getattr(app.cat, "enabled", False)):
                try:
                    app.refresh_com_ports()
                except Exception:
                    pass
            return bool(app.cat and getattr(app.cat, "enabled", False))

        idx = {"i": 0, "ok": 0, "noaudio": 0, "retry": 0}

        def _step():
            if idx["i"] >= len(PLAN):
                print(f"[RSID-SWEEP] DONE — {idx['ok']} bursts TX'd, "
                      f"{idx['noaudio']} had no RSID code", flush=True)
                root.after(3000, _close)
                return
            action = PLAN[idx["i"]]
            if action[0] == "AMP":
                amp = action[1]
                if amp is not None:
                    config.RSID_AMPLITUDE = amp
                    print(f"[RSID-SWEEP] ===== AMPLITUDE LEVEL {amp:g} "
                          f"(RSID_AMPLITUDE) =====", flush=True)
                idx["i"] += 1
                root.after(1500, _step)   # brief settle so B can tag the level
                return
            _, system, st, label = action
            _apply(system, st)
            # expected code (best-effort, for log correlation)
            try:
                fec = app._get_active_fec_for_rsid(system.upper())
                spd = config.OLIVIA_SPEED_MODE if system.upper() == "OLIVIA" else "8/250"
                exp = _grfs(system, olivia_speed=spd, fec_type=fec)
            except Exception:
                exp = None
            audio = app._get_rsid_tx_audio(sr, center)
            if audio is None:
                idx["noaudio"] += 1
                print(f"[RSID-SWEEP] {idx['i']:02d} SKIP {label}: no RSID code", flush=True)
                idx["i"] += 1
                root.after(300, _step)
                return
            # Never transmit unkeyed: if CAT is not ready, hold this mode and retry.
            if not _ensure_cat():
                idx["retry"] += 1
                if idx["retry"] <= 8:
                    print(f"[RSID-SWEEP] {idx['i']:02d} CAT not ready "
                          f"(retry {idx['retry']}/8) — holding {label}", flush=True)
                    root.after(1000, _step)
                    return
                print(f"[RSID-SWEEP] {idx['i']:02d} WARN {label}: CAT never enabled — TX SKIPPED", flush=True)
                idx["retry"] = 0
                idx["i"] += 1
                root.after(500, _step)
                return
            idx["retry"] = 0
            dur = len(audio) / sr
            print(f"[RSID-SWEEP] {idx['i']:02d} TX  {label}  expect={exp}  "
                  f"dur={dur:.2f}s  cat=True", flush=True)
            app._set_ptt(True)
            _time.sleep(0.75)            # PTT lead — let radio fully settle into TX
                                          # before the first (ESCAPE) RSID symbols
            try:
                _sd.play(audio, samplerate=sr, device=app.get_selected_out_device(),
                         blocking=True)
            except Exception as exc:
                print(f"[RSID-SWEEP] play error on {label}: {exc}", flush=True)
            _time.sleep(0.20)            # PTT tail
            _sd.stop()
            app._set_ptt(False)
            idx["ok"] += 1
            print(f"[RSID-SWEEP] {idx['i']:02d} END {label} (PTT off)", flush=True)
            idx["i"] += 1
            root.after(int(gap_s * 1000), _step)

        # Safety: guarantee PTT is dropped if anything throws mid-sweep.
        def _safety_unkey():
            try:
                app._set_ptt(False)
            except Exception:
                pass
        import atexit as _atexit
        _atexit.register(_safety_unkey)

        # Warm CAT up *before* the first burst so no mode is lost to a late open.
        def _cat_warmup(attempt: int = 0):
            if _ensure_cat() or attempt >= 12:
                ready = bool(app.cat and getattr(app.cat, "enabled", False))
                # Optionally pin a known TX power level for the whole sweep.
                pwr = float(getattr(args, "rsid_power", -1.0))
                if pwr >= 0 and app.cat and getattr(app.cat, "enabled", False):
                    try:
                        app.cat.set_power(pwr)
                        rb = app.cat.read_power()
                        print(f"[RSID-SWEEP] TX power set to {pwr:g}% "
                              f"(readback level {rb})", flush=True)
                    except Exception as exc:
                        print(f"[RSID-SWEEP] set_power failed: {exc}", flush=True)
                print(f"[RSID-SWEEP] CAT ready={ready} — starting sweep "
                      f"({len(SWEEP)} modes x {len(amp_levels)} amp level(s), "
                      f"gap={gap_s:.0f}s)", flush=True)
                _step()
            else:
                root.after(800, lambda: _cat_warmup(attempt + 1))

        root.after(delay_ms, _cat_warmup)

    # ── RSID-MSG-LISTEN (RX-side): real RSID mode-switching + decode the message ──
    elif role == "rsid-msg-listen":
        root.title(root.title() + "  [AUTOTEST RSID-MSG-LISTEN]")
        cf = float(getattr(args, "rsid_center", 1530.0))
        # Same operating-centre setup as the TX side so A and B agree on every
        # mode's frequency. B's RSID receiver still scans the WHOLE band and
        # retunes its modem to wherever the RSID is detected (mechanism intact).
        _set_mode_centres(cf, config)
        app.rsid_enabled = True
        listen_system = (args.rsid_listen_system or "OLIVIA").upper().strip()

        # IMPORTANT: keep the real app._on_rsid_detected — B must actually switch
        # mode + FEC on each RSID and let its modem decode the payload.
        def _ensure(att=0):
            # Force B onto the requested listen_system. (Was: only selected it when NO mode
            # was running — but B's saved mode auto-starts at launch, so the requested mode
            # was skipped and the test fell back to a live RSID switch, which intermittently
            # drops the first frame after the switch -> flaky test failures. Now we select
            # until the menu's current system IS listen_system AND a mode is running, so B is
            # genuinely pre-settled on the mode under test. Test-harness only.)
            cur = (app.system_var.get() if hasattr(app, "system_var") else "").upper().strip()
            anyrun = any(getattr(app, a, False) for a in
                         ("running", "Olivia_running", "CSS_running", "FHSS_running",
                          "IFKP_running", "BS_running", "RATTLEGRAM_running", "RGHF_running",
                          "VGR4FSK_running", "RTTY_running", "LIGHTFHSS_running",
                          "SoftARQ_running"))
            if (cur != listen_system or not anyrun) and att < 40:
                app._select_system_from_menu(listen_system)
                root.after(1000, lambda: _ensure(att + 1))
                return
            try:
                if getattr(app, "_rsid_receiver", None):
                    app._rsid_receiver.set_center_freq(cf)
            except Exception:
                pass
            _start_recording()      # v158: --auto-test-record was ignored by this role
            print(f"[RSID-MSG-LISTEN] ready — {listen_system} running (current={cur}), "
                  f"center={cf:.0f}Hz, real RSID mode-switching enabled "
                  f"(timeout {timeout_s:.0f}s)", flush=True)
        root.after(6000, _ensure)

        # Stream out newly decoded RX text, tagged with the current system.
        # Reporting only what was APPENDED is not enough: RTTY shows a live preview
        # while the characters arrive and then REPLACES it in place with the
        # FEC-decoded text, which does not make the widget longer. That replacement -
        # the actual result - was invisible here, and every delta printed after it was
        # measured against a buffer that no longer existed, so a perfect RTTY decode
        # was logged as a handful of fragments. Print the whole buffer whenever it is
        # not a clean append, and once more at the end.
        last = {"txt": ""}
        def _dump():
            cur = _rx_checked_text()     # v160: the blue preview is left out
            if cur != last["txt"]:
                if len(cur) > len(last["txt"]) and cur.startswith(last["txt"]):
                    new, tag = cur[len(last["txt"]):], "+"
                else:
                    new, tag = cur, "="      # replaced in place: show the whole buffer
                last["txt"] = cur
                clean = new.replace("\r", "").strip()
                if clean:
                    ts = round(_time.perf_counter() - t0, 1)
                    cur_sys = app.system_var.get() if hasattr(app, "system_var") else "?"
                    print(f"[RSID-MSG-RX] t={ts}s sys={cur_sys} {tag}{clean!r}", flush=True)
            root.after(1500, _dump)
        root.after(8000, _dump)

        def _lt():
            final = _rx_checked_text().strip()
            print(f"[RSID-MSG-RX] FINAL BUFFER {final!r}", flush=True)
            print("[RSID-MSG-LISTEN] DONE", flush=True)
            root.after(1000, _close)
        root.after(int(timeout_s * 1000), _lt)

    # ── RSID-MSG-SWEEP (TX-side): per mode, start modem + send RSID@cf + the message ──
    elif role == "rsid-msg-sweep":
        from rsid import get_rsid_for_system as _grfs
        root.title(root.title() + "  [AUTOTEST RSID-MSG-SWEEP]")
        MESSAGE = args.auto_test_msg
        cf = float(getattr(args, "rsid_center", 1530.0))
        # Set each mode's OPERATING centre to cf so RSID *and* data are co-located
        # there. This preserves the operational scan->detect->retune chain (B finds
        # the RSID by scanning, then its modem decodes at the same frequency).
        _set_mode_centres(cf, config)
        app.rsid_enabled = True
        try:
            if hasattr(app, "SoftARQ_arq_var"):
                app.SoftARQ_arq_var.set(False)   # one-way broadcast: no ACK needed to decode
        except Exception:
            pass
        # Fix late-switch char loss: add silence after the RSID so B has finished
        # switching mode before the data payload starts.  --rsid-post-gap-extra
        # sets the amount (default 2.5 s as before); 0 = the operational
        # post_gap, which is what an operator's station sends (v158 switch test).
        _orig_gap = app._get_rsid_post_gap
        _gap_extra = float(getattr(args, "rsid_post_gap_extra", 2.5))
        app._get_rsid_post_gap = lambda s: _orig_gap(s) + _gap_extra
        pwr = float(getattr(args, "rsid_power", -1.0))
        msg_wait = float(args.rsid_msg_wait)
        # --rsid-only takes a comma list of systems (v158): "SCAMP,IFKP,RTTY"
        only = [s.strip() for s in (args.rsid_only or "").upper().split(",") if s.strip()]

        OLIVIA_SPEEDS = ["8/250", "16/1000"]
        OLIVIA_FECS = ["WALSH", "RS", "GOLAY", "VITERBI", "TURBO", "LDPC",
                       "POLAR", "BCH", "DEEP_FAST"]
        SWEEP = [
            ("SCAMP", {}, "SCAMP/GOLAY"),
            ("FHSS", {"fhss_rs": True}, "FHSS/RS"),
            ("FHSS", {"fhss_rs": False}, "FHSS/NONE"),
            ("FHSS8", {"fhss_rs": True}, "FHSS8/RS"),
            ("FHSS8", {"fhss_rs": False}, "FHSS8/NONE"),
            ("CSS", {"css_sf": 6}, "CSS/SF6_RS"),
            ("CSS", {"css_sf": 7}, "CSS/SF7_RS"),
            ("CSS", {"css_sf": "7V"}, "CSS/SF7_VITERBI"),
            ("IFKP", {"ifkp_fec": "VITERBI"}, "IFKP/VITERBI"),
            ("BITSCHREIBER", {"bs_fec": "OOK"}, "BS/OOK"),
            ("BITSCHREIBER", {"bs_fec": "VITERBI"}, "BS/VITERBI"),
            ("BITSCHREIBER", {"bs_fec": "RS"}, "BS/RS"),
            ("RATTLEGRAM", {}, "RATTLEGRAM/POLAR"),
            ("RGHF", {}, "RGHF/POLAR"),
            ("VGR4FSK", {"vgr_fec": "VGR"}, "VGR4FSK/VGR"),
            ("VGR4FSK", {"vgr_fec": "DI"}, "VGR4FSK/DI"),
            ("RTTY", {"rtty_fec": "RS"}, "RTTY/RS"),
            ("RTTY", {"rtty_fec": "VITERBI"}, "RTTY/VITERBI"),
            ("RTTY", {"rtty_fec": "DUAL"}, "RTTY/DUAL"),
            ("LIGHTFHSS", {}, "LIGHTFHSS/RS"),
        ]
        SWEEP += [("OLIVIA", {"olivia_speed": s, "shared_fec": ""}, f"OLIVIA {s}")
                  for s in OLIVIA_SPEEDS]
        SWEEP += [("OLIVIA", {"olivia_speed": "8/250", "shared_fec": f}, f"OLIVIA FEC {f}")
                  for f in OLIVIA_FECS]
        # The other combined codes (16/1000, 748-755).
        SWEEP += [("OLIVIA", {"olivia_speed": s, "shared_fec": f}, f"OLIVIA {s} FEC {f}")
                  for s in ("16/1000",) for f in OLIVIA_FECS if f != "WALSH"]
        if only:
            SWEEP = [e for e in SWEEP if e[0].upper() in only]
        # --rsid-pick: these labels, in this order (a label may repeat).
        pick = [p.strip() for p in (getattr(args, "rsid_pick", "") or "").split(",") if p.strip()]
        if pick:
            by_label = {e[2]: e for e in SWEEP}
            SWEEP = [by_label[p] for p in pick if p in by_label]
        SWEEP = SWEEP[int(getattr(args, "rsid_skip", 0)):]
        if int(getattr(args, "rsid_limit", 0)) > 0:
            SWEEP = SWEEP[:int(args.rsid_limit)]

        run_attr = {"SCAMP": "running", "OLIVIA": "Olivia_running", "CSS": "CSS_running",
                    "FHSS": "FHSS_running", "FHSS8": "FHSS_running", "IFKP": "IFKP_running",
                    "BITSCHREIBER": "BS_running", "RATTLEGRAM": "RATTLEGRAM_running",
                    "RGHF": "RGHF_running",
                    "VGR4FSK": "VGR4FSK_running", "RTTY": "RTTY_running",
                    "LIGHTFHSS": "LIGHTFHSS_running"}
        def _is_running(s):
            a = run_attr.get(s.upper())
            return bool(getattr(app, a, False)) if a else False

        def _apply(system, st):
            # Apply FEC / speed / SF FIRST, then select the system, so the freshly
            # (re)started modem encodes the payload with the correct FEC and the
            # RSID carries the matching code. (Previously system_var was set first,
            # which restarted the modem with the *old* FEC -> all IFKP variants
            # transmitted code 725 and all Olivia speeds code 730.)
            if "fhss_rs" in st:
                app.fhss_rs_enabled = st["fhss_rs"]
            if "vgr_fec" in st:
                config.VGR4FSK_FEC_VARIANT = st["vgr_fec"]
            if "css_sf" in st:
                # "7V" = SF7 + Viterbi; start_css() derives both from css_sf_var.
                config.CSS_SPREADING_FACTOR = 7 if st["css_sf"] == "7V" else st["css_sf"]
                if hasattr(app, "css_sf_var"):
                    app.css_sf_var.set(str(st["css_sf"]))
            if "ifkp_fec" in st and hasattr(app, "ifkp_fec_var"):
                app.ifkp_fec_var.set(st["ifkp_fec"])
            if "bs_fec" in st and hasattr(app, "bs_fec_var"):
                app.bs_fec_var.set(st["bs_fec"])
            if "rtty_fec" in st:
                config.RTTY_FEC_MODE = st["rtty_fec"]
            if "olivia_speed" in st:
                config.OLIVIA_SPEED_MODE = st["olivia_speed"]
                if hasattr(app, "olivia_speed_var"):
                    app.olivia_speed_var.set(st["olivia_speed"])
            if "shared_fec" in st and hasattr(app, "shared_fec_var"):
                app.shared_fec_var.set(st["shared_fec"])
            app.system_var.set(system)

        # Probe CAT at most ONCE per run. _ensure_cat() is called from the polling
        # loop that waits for a modem to start, and refresh_com_ports() resets
        # CAT/PTT -- which restarts the running modem. On a radio-less test link
        # (virtual cable, no CAT/PTT) the probe never succeeds, so it used to fire
        # on every poll and tear the modem down every ~1.8 s; the poll then never
        # saw a running modem and the run reported "modem did not start" for every
        # mode. One probe is enough: if the port can be opened, the first refresh
        # opens it. With a real radio attached the behaviour is unchanged.
        cat_probe = {"tried": False}

        def _ensure_cat():
            if app.cat and getattr(app.cat, "enabled", False):
                return True
            if cat_probe["tried"]:
                return False
            cat_probe["tried"] = True
            try:
                app.refresh_com_ports()
            except Exception:
                pass
            return bool(app.cat and getattr(app.cat, "enabled", False))

        idx = {"i": 0}

        def _step():
            if idx["i"] >= len(SWEEP):
                print(f"[RSID-MSG] DONE — {len(SWEEP)} modes attempted", flush=True)
                root.after(3000, _close)
                return
            system, st, label = SWEEP[idx["i"]]
            # Full stop first, then apply settings, then start: guarantees the
            # modem (re)initialises with this variant's FEC/speed even when the
            # previous mode used the same system.
            try:
                app._stop_all_systems()
            except Exception:
                pass
            _apply(system, st)
            app._select_system_from_menu(system)   # clean start of the modem on A

            def _wait(att=0):
                _ensure_cat()
                if _is_running(system) or att > 40:
                    if not _is_running(system):
                        print(f"[RSID-MSG] {idx['i']:02d} SKIP {label}: modem did not start", flush=True)
                        idx["i"] += 1
                        root.after(500, _step)
                        return
                    try:
                        fec = app._get_active_fec_for_rsid(system.upper())
                        spd = config.OLIVIA_SPEED_MODE if system.upper() == "OLIVIA" else "8/250"
                        exp = _grfs(system, olivia_speed=spd, fec_type=fec)
                    except Exception:
                        exp = None
                    app.tx_text.delete("1.0", tk.END)
                    app.tx_text.insert("1.0", MESSAGE)
                    app.tx_sent_end = 0
                    print(f"[RSID-MSG] {idx['i']:02d} TX {label} rsid={exp} center={cf:.0f}Hz "
                          f"-> send msg, await TX then {msg_wait:.0f}s decode margin", flush=True)
                    try:
                        app.send_text()
                    except Exception as e:
                        print(f"[RSID-MSG] {idx['i']:02d} send error {label}: {e}", flush=True)
                    idx["i"] += 1
                    # Wait for THIS transmission to actually finish before starting the next
                    # mode. The old fixed delay could be shorter than a long (e.g. Olivia) TX,
                    # so the next mode's modem restart collided with the still-running TX thread
                    # and broke the audio output (cascading failure). _is_self_transmitting()
                    # ORs every mode's transmitting flag + post-TX mute window. 3 s grace lets
                    # the do_send thread set the flag; then poll until done (180 s safety cap);
                    # then msg_wait is the margin for B to finish decoding.
                    def _await_tx(waited):
                        if app._is_self_transmitting() and waited < 180.0:
                            root.after(500, lambda: _await_tx(waited + 0.5))
                            return
                        root.after(int(msg_wait * 1000), _step)
                    root.after(3000, lambda: _await_tx(0.0))
                else:
                    root.after(800, lambda: _wait(att + 1))
            root.after(1500, _wait)

        import atexit as _atexit
        _atexit.register(lambda: app._set_ptt(False) if hasattr(app, "_set_ptt") else None)

        def _warm(att=0):
            if _ensure_cat() or att >= 12:
                ready = bool(app.cat and getattr(app.cat, "enabled", False))
                if pwr >= 0 and ready:
                    try:
                        app.cat.set_power(pwr)
                        print(f"[RSID-MSG] TX power set to {pwr:g}%", flush=True)
                    except Exception as e:
                        print(f"[RSID-MSG] set_power failed: {e}", flush=True)
                print(f"[RSID-MSG] CAT ready={ready}, {len(SWEEP)} modes, center={cf:.0f}Hz, "
                      f"msg={MESSAGE!r}", flush=True)
                _step()
            else:
                root.after(800, lambda: _warm(att + 1))
        root.after(delay_ms, _warm)

    elif role == "wintor-tx":
        # TX-side = master. Start WinTOR, connect to peer (RX-side), send the message
        # via ARQ, then QRT. WinTOR uses its own call-sync handshake — NO RSID.
        root.title(root.title() + "  [AUTOTEST WINTOR-TX]")
        MESSAGE = args.auto_test_msg
        mycall = (getattr(args, "wintor_mycall", "") or "LA1XXX").upper().strip()
        peer = (getattr(args, "wintor_peer", "") or "LA1YYY").upper().strip()
        pwr = float(getattr(args, "rsid_power", -1.0))
        send_wait = float(getattr(args, "wintor_send_wait", 45.0))
        link_to = float(getattr(args, "wintor_link_timeout", 90.0))
        qrt_wait = float(getattr(args, "wintor_qrt_wait", 25.0))
        # Which member of the WinTOR family to drive. The two are not
        # wire-compatible, so both stations must be given the same value.
        variant = (getattr(args, "wintor_variant", "") or "WINTOR").upper().strip()
        try:
            if hasattr(app, "callsign_var"):
                app.callsign_var.set(mycall)
        except Exception:
            pass

        # Probe CAT at most ONCE per run. _ensure_cat() is called from the polling
        # loop that waits for a modem to start, and refresh_com_ports() resets
        # CAT/PTT -- which restarts the running modem. On a radio-less test link
        # (virtual cable, no CAT/PTT) the probe never succeeds, so it used to fire
        # on every poll and tear the modem down every ~1.8 s; the poll then never
        # saw a running modem and the run reported "modem did not start" for every
        # mode. One probe is enough: if the port can be opened, the first refresh
        # opens it. With a real radio attached the behaviour is unchanged.
        cat_probe = {"tried": False}

        def _ensure_cat():
            if app.cat and getattr(app.cat, "enabled", False):
                return True
            if cat_probe["tried"]:
                return False
            cat_probe["tried"] = True
            try:
                app.refresh_com_ports()
            except Exception:
                pass
            return bool(app.cat and getattr(app.cat, "enabled", False))

        import atexit as _atexit
        _atexit.register(lambda: app._set_ptt(False) if hasattr(app, "_set_ptt") else None)

        def _link_cb(phase, rrole, peer_call, linked):
            print(f"[WINTOR-TX] LINK phase={phase} role={rrole} peer={peer_call} linked={linked}", flush=True)

        def _go(att=0):
            if not _ensure_cat() and att < 12:
                root.after(800, lambda: _go(att + 1))
                return
            ready = bool(app.cat and getattr(app.cat, "enabled", False))
            if pwr >= 0 and ready:
                try:
                    app.cat.set_power(pwr)
                    print(f"[WINTOR-TX] TX power set to {pwr:g}%", flush=True)
                except Exception as e:
                    print(f"[WINTOR-TX] set_power failed: {e}", flush=True)
            print(f"[WINTOR-TX] CAT ready={ready} mycall={mycall} peer={peer} "
                  f"variant={variant} msg={MESSAGE!r}", flush=True)
            try:
                app._select_system_from_menu(variant)
            except Exception as e:
                print(f"[WINTOR-TX] start {variant} raised {e}", flush=True)
            root.after(2000, lambda: _wait_running(0))

        def _wait_running(att=0):
            if getattr(app, "WINTOR_running", False):
                m = getattr(app, "WINTOR_modem", None)
                if m is None:
                    print("[WINTOR-TX] WINTOR_modem is None", flush=True)
                    root.after(2000, _close)
                    return
                try:
                    m.set_link_callback(_link_cb)
                except Exception:
                    pass
                print(f"[WINTOR-TX] WinTOR running -> connect({peer})", flush=True)
                try:
                    ok = m.connect(peer)
                    print(f"[WINTOR-TX] connect -> {ok}", flush=True)
                except Exception as e:
                    print(f"[WINTOR-TX] connect raised {e}", flush=True)
                root.after(1000, lambda: _wait_linked(0))
            elif att > 40:
                print("[WINTOR-TX] WinTOR did not start", flush=True)
                root.after(2000, _close)
            else:
                root.after(800, lambda: _wait_running(att + 1))

        def _wait_linked(att=0):
            m = getattr(app, "WINTOR_modem", None)
            phase = getattr(getattr(m, "runner", None), "phase", "?")
            if phase == "linked":
                print(f"[WINTOR-TX] LINKED (after ~{att}s) -> queue_text + arm QRT-after-text", flush=True)
                try:
                    m.queue_text(MESSAGE)
                    # Step 1 fix: arm QRT immediately. WinTOR sends the QRT as soon
                    # as the last text frame is transmitted (disconnect() just sets a
                    # flag), so there is NO silent gap after delivery — the slave stays
                    # linked through the farewell instead of dropping on its 90 s
                    # silence watchdog. Then we just wait for A to reach IDLE.
                    m.disconnect()
                    print(f"[WINTOR-TX] queued {len(MESSAGE)} chars; QRT armed (fires right after text)", flush=True)
                except Exception as e:
                    print(f"[WINTOR-TX] queue_text/disconnect raised {e}", flush=True)
                root.after(1000, lambda: _wait_idle(0))
            elif att > int(link_to):
                print(f"[WINTOR-TX] LINK timeout (phase={phase}) — abort", flush=True)
                try:
                    m.abort()
                except Exception:
                    pass
                root.after(2000, _finish)
            else:
                if att % 5 == 0:
                    print(f"[WINTOR-TX] waiting for LINK... phase={phase} ({att}s)", flush=True)
                root.after(1000, lambda: _wait_linked(att + 1))

        def _wait_idle(att=0):
            # Poll until the runner completes the text + QRT handshake and returns
            # to IDLE (clean farewell). Budget = send_wait (text delivery) + qrt_wait.
            m = getattr(app, "WINTOR_modem", None)
            phase = getattr(getattr(m, "runner", None), "phase", "?")
            if phase == "idle":
                print(f"[WINTOR-TX] clean QRT complete -> IDLE (after ~{att}s)", flush=True)
                root.after(1500, _finish)
            elif att > int(send_wait + qrt_wait):
                print(f"[WINTOR-TX] timeout waiting for IDLE (final phase={phase})", flush=True)
                root.after(1500, _finish)
            else:
                if att % 10 == 0:
                    print(f"[WINTOR-TX] sending/farewell... phase={phase} ({att}s)", flush=True)
                root.after(1000, lambda: _wait_idle(att + 1))

        def _finish():
            m = getattr(app, "WINTOR_modem", None)
            phase = getattr(getattr(m, "runner", None), "phase", "?")
            print(f"[WINTOR-TX] DONE (final phase={phase})", flush=True)
            try:
                app._set_ptt(False)
            except Exception:
                pass
            root.after(1500, _close)

        root.after(delay_ms, _go)

    elif role == "wintor-rx":
        # RX-side = slave. Start WinTOR and listen; it auto-becomes slave when it
        # detects its own callsign in A's call-sync (NO RSID). Capture decoded text.
        root.title(root.title() + "  [AUTOTEST WINTOR-RX]")
        mycall = (getattr(args, "wintor_mycall", "") or "LA1YYY").upper().strip()
        # Which member of the WinTOR family to drive; must match the TX side.
        variant = (getattr(args, "wintor_variant", "") or "WINTOR").upper().strip()
        try:
            if hasattr(app, "callsign_var"):
                app.callsign_var.set(mycall)
        except Exception:
            pass

        # Probe CAT at most ONCE per run. _ensure_cat() is called from the polling
        # loop that waits for a modem to start, and refresh_com_ports() resets
        # CAT/PTT -- which restarts the running modem. On a radio-less test link
        # (virtual cable, no CAT/PTT) the probe never succeeds, so it used to fire
        # on every poll and tear the modem down every ~1.8 s; the poll then never
        # saw a running modem and the run reported "modem did not start" for every
        # mode. One probe is enough: if the port can be opened, the first refresh
        # opens it. With a real radio attached the behaviour is unchanged.
        cat_probe = {"tried": False}

        def _ensure_cat():
            if app.cat and getattr(app.cat, "enabled", False):
                return True
            if cat_probe["tried"]:
                return False
            cat_probe["tried"] = True
            try:
                app.refresh_com_ports()
            except Exception:
                pass
            return bool(app.cat and getattr(app.cat, "enabled", False))

        import atexit as _atexit
        _atexit.register(lambda: app._set_ptt(False) if hasattr(app, "_set_ptt") else None)

        rxacc = {"txt": ""}

        def _rx_cb(text, crc_ok, fec_mode):
            if text:
                rxacc["txt"] += text
                ts = round(_time.perf_counter() - t0, 1)
                print(f"[WINTOR-RX] t={ts}s crc_ok={crc_ok} +{text!r}", flush=True)

        def _link_cb(phase, rrole, peer_call, linked):
            print(f"[WINTOR-RX] LINK phase={phase} role={rrole} peer={peer_call} linked={linked}", flush=True)

        def _go(att=0):
            if not _ensure_cat() and att < 12:
                root.after(800, lambda: _go(att + 1))
                return
            ready = bool(app.cat and getattr(app.cat, "enabled", False))
            print(f"[WINTOR-RX] CAT ready={ready} mycall={mycall} — start WinTOR, listening", flush=True)
            try:
                app._select_system_from_menu(variant)
            except Exception as e:
                print(f"[WINTOR-RX] start WINTOR raised {e}", flush=True)
            root.after(2000, lambda: _wait_running(0))

        def _wait_running(att=0):
            if getattr(app, "WINTOR_running", False):
                m = getattr(app, "WINTOR_modem", None)
                if m is None:
                    print("[WINTOR-RX] WINTOR_modem is None", flush=True)
                    root.after(2000, _close)
                    return
                try:
                    # Chain, do not replace. start_wintor() already installed
                    # the callback that renders into the Received Text pane;
                    # overwriting it leaves the operator watching an empty GUI
                    # and means the test never covers the display path.
                    _gui_rx = getattr(m, "_cb_rx_text", None)

                    def _rx_chain(text, crc_ok, fec_mode, _gui=_gui_rx):
                        if _gui is not None:
                            try:
                                _gui(text, crc_ok, fec_mode)
                            except Exception:
                                pass
                        _rx_cb(text, crc_ok, fec_mode)

                    m.set_rx_callback(_rx_chain)
                except Exception:
                    pass
                try:
                    m.set_link_callback(_link_cb)
                except Exception:
                    pass
                print(f"[WINTOR-RX] WinTOR running — waiting for A to call (timeout {timeout_s:.0f}s)", flush=True)
                root.after(int(timeout_s * 1000), _finish)
            elif att > 40:
                print("[WINTOR-RX] WinTOR did not start", flush=True)
                root.after(2000, _close)
            else:
                root.after(800, lambda: _wait_running(att + 1))

        def _finish():
            print(f"[WINTOR-RX] DONE — total received text: {rxacc['txt']!r}", flush=True)
            try:
                app._set_ptt(False)
            except Exception:
                pass
            root.after(1500, _close)

        root.after(delay_ms, _go)

    elif role in ("arq-qso-a", "arq-qso-b"):
        # Scripted two-way QSO over any ARQ-family mode. This is the
        # acceptance test for an ARQ mode: a one-way message proves the modem
        # works, but only a conversation proves the LINK works - turn-taking,
        # both directions carrying text, a long reply that spans many frames,
        # and an orderly teardown, all driven by what the peer actually said.
        #
        # Station A calls, station B answers. Each side waits for the expected
        # text from the peer before sending its next line, so the transcript
        # cannot pass by accident: if a reply is lost the exchange stalls where
        # it broke instead of running to the end regardless.
        is_caller = (role == "arq-qso-a")
        root.title(root.title() + f"  [AUTOTEST {role.upper()}]")
        mycall = (getattr(args, "wintor_mycall", "") or
                  ("LA1XXX" if is_caller else "LA1YYY")).upper().strip()
        peer = (getattr(args, "wintor_peer", "") or "LA1YYY").upper().strip()
        variant = (getattr(args, "wintor_variant", "") or "WINTOR").upper().strip()
        # How long to keep running after the farewell is queued, so the QRT
        # handshake can finish before the station is torn down.
        qrt_wait_s = float(getattr(args, "wintor_qrt_wait", 45.0))

        # The hundred words station B is asked for. Deliberately Norwegian: the
        # letters æ, ø and å are multi-byte in UTF-8 and exercise reassembly across
        # frame boundaries.
        HUNDRED_WORDS = (
            "Her kommer hundre ord. Vinden str\u00f8k inn over fjorden tidlig p\u00e5 "
            "morgenen og bar med seg lukten av salt og tang. Fiskeb\u00e5tene l\u00e5 "
            "stille ved kaia mens m\u00e5kene sirklet over vannet. En gammel mann "
            "gikk langsomt langs brygga med hendene p\u00e5 ryggen og stanset "
            "innimellom for \u00e5 se utover. Solen brot gjennom skydekket og la "
            "et blankt skj\u00e6r over overflaten. Lenger inne i bygda \u00e5pnet "
            "butikkene d\u00f8rene sine, og barna sprang mot skolen med sekkene "
            "dinglende p\u00e5 ryggen. Det luktet nybakt br\u00f8d fra bakeriet "
            "p\u00e5 hj\u00f8rnet. Alt var som det pleide \u00e5 v\u00e6re en "
            "helt vanlig torsdag morgen ute ved kysten, rolig og forutsigbart "
            "og godt."
        )

        # (trigger seen in the peer's text, line to send when it appears).
        # A trigger of None fires as soon as the link comes up.
        if is_caller:
            SCRIPT = [
                (None, "Hei mottar du dette?"),
                ("jeg mottar", "Dette er en test. Kan du sende meg hundre ord tilbake"),
                # Only the LAST words of the hundred, so this cannot fire until
                # every frame of the long reply has arrived.
                ("rolig og forutsigbart og godt.", "Alt er mottatt, jeg g\u00e5r QRT"),
            ]
        else:
            SCRIPT = [
                ("Hei mottar du dette?", "jeg mottar"),
                ("hundre ord tilbake", HUNDRED_WORDS),
            ]

        try:
            if hasattr(app, "callsign_var"):
                app.callsign_var.set(mycall)
        except Exception:
            pass

        cat_probe = {"tried": False}

        def _ensure_cat():
            if app.cat and getattr(app.cat, "enabled", False):
                return True
            if cat_probe["tried"]:
                return False
            cat_probe["tried"] = True
            try:
                app.refresh_com_ports()
            except Exception:
                pass
            return bool(app.cat and getattr(app.cat, "enabled", False))

        import atexit as _atexit
        _atexit.register(lambda: app._set_ptt(False) if hasattr(app, "_set_ptt") else None)

        tag = "QSO-A" if is_caller else "QSO-B"
        st = {"rx": "", "step": 0, "linked": False, "done": False, "sent": []}

        def _stamp():
            return round(_time.perf_counter() - t0, 1)

        def _rx_cb(text, crc_ok, fec_mode):
            if text:
                st["rx"] += text
                print(f"[{tag}] t={_stamp()}s RX +{text!r}", flush=True)

        def _link_cb(phase, rrole, peer_call, linked):
            if linked and not st["linked"]:
                st["linked"] = True
                print(f"[{tag}] t={_stamp()}s LINKED with {peer_call}", flush=True)
            if not linked and st["linked"] and phase == "idle":
                print(f"[{tag}] t={_stamp()}s link down", flush=True)

        def _send(line):
            m = getattr(app, "WINTOR_modem", None)
            if m is None:
                return
            st["sent"].append(line)
            words = len(line.split())
            print(f"[{tag}] t={_stamp()}s TX ({words} words) {line[:60]!r}"
                  + ("..." if len(line) > 60 else ""), flush=True)
            try:
                m.queue_text(line)
            except Exception as e:
                print(f"[{tag}] queue_text raised {e}", flush=True)

        def _pump():
            """Advance the script whenever the peer has said what we wait for."""
            if st["done"]:
                return
            m = getattr(app, "WINTOR_modem", None)
            if m is None:
                root.after(500, _pump)
                return

            if st["step"] < len(SCRIPT):
                trigger, line = SCRIPT[st["step"]]
                fire = st["linked"] if trigger is None else (trigger in st["rx"])
                if fire:
                    st["step"] += 1
                    _send(line)
                    if is_caller and st["step"] >= len(SCRIPT):
                        # Last line for the caller. disconnect() only queues the
                        # QRT; the runner sends it after the pending text has
                        # been acknowledged, so the farewell cannot overtake
                        # the message it belongs to.
                        try:
                            ok = m.disconnect()
                            print(f"[{tag}] t={_stamp()}s QRT queued -> {ok}", flush=True)
                        except Exception as e:
                            print(f"[{tag}] disconnect raised {e}", flush=True)
                        root.after(int(qrt_wait_s * 1000), _finish)
            root.after(500, _pump)

        def _go(att=0):
            if not _ensure_cat() and att < 12:
                root.after(800, lambda: _go(att + 1))
                return
            ch = getattr(app, "_autotest_tx_channel", None)
            print(f"[{tag}] t={_stamp()}s start {variant} as {mycall}"
                  + (f", TX channel: {ch.describe()}" if ch else ", clean TX path"),
                  flush=True)
            # Re-assert the role's callsign JUST before Start: the deferred
            # settings load overwrites callsign_var with the folder's saved
            # callsign, which on a two-instance test setup may be the same call in BOTH.
            # The modem is constructed from callsign_var, and WinTORLink
            # rejects a CONN addressed to someone else ("not us"), so a
            # station built under the wrong call never links. RGHFARQ merely
            # reported the wrong call in its preamble, which is why the same
            # skew went unnoticed there.
            try:
                if hasattr(app, "callsign_var"):
                    app.callsign_var.set(mycall)
            except Exception:
                pass
            # The same settings load may also have AUTO-STARTED the saved
            # system already, under that wrong call; selecting it again is a
            # no-op while it runs. Stop it so the start below rebuilds the
            # modem as the station the script says it is.
            try:
                m = getattr(app, "WINTOR_modem", None)
                if (getattr(app, "WINTOR_running", False) and m is not None
                        and getattr(m, "mycall", "").upper().strip() != mycall):
                    print(f"[{tag}] modem was auto-started as "
                          f"{getattr(m, 'mycall', '?')}; restarting as {mycall}",
                          flush=True)
                    app.stop_wintor()
            except Exception as e:
                print(f"[{tag}] modem restart raised {e}", flush=True)
            try:
                app._select_system_from_menu(variant)
            except Exception as e:
                print(f"[{tag}] start {variant} raised {e}", flush=True)
            root.after(2000, lambda: _wait_running(0))

        def _wait_running(att=0):
            if getattr(app, "WINTOR_running", False):
                m = getattr(app, "WINTOR_modem", None)
                if m is None:
                    print(f"[{tag}] modem is None", flush=True)
                    root.after(2000, _close)
                    return
                # Chain, do not replace: start_wintor() installed the callback
                # that renders into the Received Text pane, and replacing it
                # would leave the operator watching an empty GUI and stop the
                # test from covering the display path.
                try:
                    _gui_rx = getattr(m, "_cb_rx_text", None)

                    def _rx_chain(text, crc_ok, fec_mode, _gui=_gui_rx):
                        if _gui is not None:
                            try:
                                _gui(text, crc_ok, fec_mode)
                            except Exception:
                                pass
                        _rx_cb(text, crc_ok, fec_mode)

                    m.set_rx_callback(_rx_chain)
                except Exception:
                    pass
                try:
                    _gui_link = getattr(m, "_cb_link", None)

                    def _link_chain(phase, rrole, peer_call, linked, _gui=_gui_link):
                        if _gui is not None:
                            try:
                                _gui(phase, rrole, peer_call, linked)
                            except Exception:
                                pass
                        _link_cb(phase, rrole, peer_call, linked)

                    m.set_link_callback(_link_chain)
                except Exception:
                    pass

                # --auto-test-record: start the RX-only capture now that the
                # modem runs - the same call ifkp-rx and qso-a/b make; _close()
                # saves the WAV on every exit path.  Until now the flag was read
                # but never acted on for the arq-qso roles, so a lost frame
                # in a test run left logs and no audio to replay offline.
                _start_recording()

                if is_caller:
                    try:
                        ok = m.connect(peer)
                        print(f"[{tag}] t={_stamp()}s calling {peer} -> "
                              f"{'call started' if ok else 'REJECTED'}", flush=True)
                    except Exception as e:
                        print(f"[{tag}] connect raised {e}", flush=True)
                else:
                    print(f"[{tag}] t={_stamp()}s listening for a call", flush=True)

                root.after(int(timeout_s * 1000), _finish)
                root.after(1000, _pump)
            elif att > 40:
                print(f"[{tag}] {variant} did not start", flush=True)
                root.after(2000, _close)
            else:
                root.after(800, lambda: _wait_running(att + 1))

        def _finish():
            if st["done"]:
                return
            st["done"] = True
            m = getattr(app, "WINTOR_modem", None)
            phase = getattr(getattr(m, "runner", None), "phase", "?") if m else "?"
            complete = st["step"] >= len(SCRIPT)
            print(f"[{tag}] t={_stamp()}s DONE steps={st['step']}/{len(SCRIPT)} "
                  f"complete={complete} phase={phase}", flush=True)
            print(f"[{tag}] TRANSCRIPT-RX {st['rx']!r}", flush=True)
            for line in st["sent"]:
                print(f"[{tag}] TRANSCRIPT-TX {line!r}", flush=True)
            try:
                app._set_ptt(False)
            except Exception:
                pass
            root.after(1500, _close)

        root.after(delay_ms, _go)

    # ── QSO (A/B): the scripted conversation, for any mode with no ARQ layer ──
    elif role in ("qso-a", "qso-b"):
        # Same acceptance idea as arq-qso-a/b - each line is triggered by what the
        # peer actually said, so a lost reply stalls the exchange where it broke
        # instead of letting it run to the end regardless - but for a mode that has
        # no connected session. There is nothing to call and nothing to disconnect:
        # RTTY is simply on, and the stations take turns because the script makes
        # them wait for each other.
        #
        # The script is deliberately plain ASCII UPPERCASE. RTTY's Baudot is a 5-bit
        # alphabet with no lower case and no room for the Norwegian letters, which it
        # drops silently ("strøk på" loses two characters), so an accented script
        # would fail for a reason that has nothing to do with the link. Triggers are
        # matched case-insensitively against what comes back. For the same reason the
        # ARQ script's "multi-byte character split across a frame boundary" case is
        # not covered here - some of these modes have neither multi-byte characters
        # nor frames. What remains is what matters: turn-taking, text in both
        # directions, and one long unbroken reply.
        is_caller = (role == "qso-a")
        system = (getattr(args, "qso_system", "") or "RTTY").upper().strip()
        run_attr = {"SCAMP": "running", "OLIVIA": "Olivia_running", "CSS": "CSS_running",
                    "FHSS": "FHSS_running", "FHSS8": "FHSS_running", "IFKP": "IFKP_running",
                    "BITSCHREIBER": "BS_running", "RATTLEGRAM": "RATTLEGRAM_running",
                    "RGHF": "RGHF_running", "VGR4FSK": "VGR4FSK_running",
                    "RTTY": "RTTY_running", "LIGHTFHSS": "LIGHTFHSS_running"}.get(system, "")
        root.title(root.title() + f"  [AUTOTEST {role.upper()} {system}]")
        tag = f"{system}-QSO-A" if is_caller else f"{system}-QSO-B"
        # Seconds of quiet from the peer before we accept that its turn is over.
        settle_s = float(getattr(args, "rtty_qso_settle", 6.0))

        # Norwegian on purpose - the same kind of text as the ARQ script - but
        # spelled without æ, ø and å (see above).
        HUNDRED_WORDS = (
            "HER KOMMER HUNDRE ORD. VINDEN STROK INN OVER FJORDEN TIDLIG PA "
            "MORGENEN OG BAR MED SEG LUKTEN AV SALT OG TANG. FISKEBATENE LA "
            "STILLE VED KAIA MENS MAKENE SIRKLET OVER VANNET. EN GAMMEL MANN "
            "GIKK LANGSOMT LANGS BRYGGA MED HENDENE PA RYGGEN OG STANSET "
            "INNIMELLOM FOR A SE UTOVER. SOLEN BROT GJENNOM SKYDEKKET OG LA "
            "ET BLANKT SKJAER OVER OVERFLATEN. LENGER INNE I BYGDA APNET "
            "BUTIKKENE DORENE SINE, OG BARNA SPRANG MOT SKOLEN MED SEKKENE "
            "DINGLENDE PA RYGGEN. DET LUKTET NYBAKT BROD FRA BAKERIET "
            "PA HJORNET. ALT VAR SOM DET PLEIDE A VAERE EN "
            "HELT VANLIG TORSDAG MORGEN UTE VED KYSTEN, ROLIG OG FORUTSIGBART "
            "OG GODT."
        )

        # --qso-words 20 swaps the long reply for a twenty-word version so
        # a slow mode (IFKP is about 1 char/s on the air) can finish the whole
        # exchange in minutes instead of tens of minutes. Same ending as
        # HUNDRED_WORDS, so the caller's last-words trigger is unchanged.
        TWENTY_WORDS = (
            "HER KOMMER TJUE ORD. VINDEN STROK INN OVER FJORDEN TIDLIG PA "
            "MORGENEN. ALT VAR HELT ROLIG OG FORUTSIGBART OG GODT."
        )
        # --qso-words 15 - one step shorter again (two 48-char CSS
        # frames). Same ending as HUNDRED_WORDS, so the caller's last-words
        # trigger is unchanged.
        FIFTEEN_WORDS = (
            "HER KOMMER FEMTEN ORD. VINDEN STROK OVER FJORDEN. ALT ER ROLIG "
            "OG FORUTSIGBART OG GODT."
        )
        # --qso-words 10 - the shortest variant, a minimal smoke QSO. Same
        # ending as HUNDRED_WORDS, so the caller's last-words trigger is
        # unchanged.
        TEN_WORDS = (
            "HER KOMMER TI ORD. ALT ROLIG OG FORUTSIGBART OG GODT."
        )
        qso_words = int(getattr(args, "qso_words", 100))
        REPLY = {10: TEN_WORDS, 15: FIFTEEN_WORDS, 20: TWENTY_WORDS}.get(qso_words, HUNDRED_WORDS)
        NUM_WORD = {10: "TI", 15: "FEMTEN", 20: "TJUE"}.get(qso_words, "HUNDRE")
        ASK = f"DETTE ER EN TEST. KAN DU SENDE MEG {NUM_WORD} ORD TILBAKE"

        if is_caller:
            SCRIPT = [
                (None, "HEI MOTTAR DU DETTE?"),
                ("JEG MOTTAR", ASK),
                # The LAST words of the long reply, so this cannot fire until the
                # whole long reply has arrived.
                ("ROLIG OG FORUTSIGBART OG GODT.", "ALT ER MOTTATT, JEG GAR QRT"),
            ]
        else:
            SCRIPT = [
                ("MOTTAR DU DETTE?", "JEG MOTTAR"),
                (f"{NUM_WORD} ORD TILBAKE", REPLY),
            ]

        st = {"rx": "", "step": 0, "done": False, "sent": [], "heard_at": None}

        def _stamp():
            return round(_time.perf_counter() - t0, 1)

        def _read_rx():
            """Whole receive window. RTTY REPLACES its live preview in place with the
            FEC-decoded text, so only the full buffer is trustworthy - reading deltas
            is what made a good decode look like fragments.
            v160: the blue live preview is LEFT OUT (_rx_checked_text, shared by
            every reading role since an early trigger on the air)."""
            return _rx_checked_text()

        def _flat(s):
            """Strip ALL whitespace, for trigger matching and the accuracy score.

            A burst mode emits one block per frame, so the peer's text arrives with
            line breaks wherever the frame boundaries happened to fall - and they fall
            mid-WORD: RGHF delivered 'ROLIG OG FORUT\\n\\nSIGBART OG GODT.'. The text
            was perfect, but the literal trigger did not match and the QSO stalled on
            its last step. Collapsing whitespace to a single space is not enough
            either, because 'FORUT SIGBART' is still not 'FORUTSIGBART'; the wrapping
            has to be removed entirely. What is under test is whether the characters
            arrived, not where the modem chose to break the line.
            """
            return "".join((s or "").split()).upper()

        def _send(line):
            st["sent"].append(line)
            print(f"[{tag}] t={_stamp()}s TX ({len(line.split())} words, "
                  f"{len(line)} chars) {line[:60]!r}"
                  + ("..." if len(line) > 60 else ""), flush=True)
            try:
                app.tx_text.delete("1.0", tk.END)
                app.tx_text.insert("1.0", line)
                app.tx_sent_end = 0
                app.send_text()
            except Exception as e:
                print(f"[{tag}] send_text raised {e}", flush=True)

        def _pump():
            if st["done"]:
                return
            if not (run_attr and getattr(app, run_attr, False)):
                root.after(500, _pump)
                return

            cur = _read_rx()
            if cur != st["rx"]:
                if len(cur) > len(st["rx"]):
                    print(f"[{tag}] t={_stamp()}s RX buffer now {cur.strip()[-70:]!r}",
                          flush=True)
                st["rx"] = cur

            if st["step"] < len(SCRIPT):
                trigger, line = SCRIPT[st["step"]]
                if trigger is None:
                    fire = True
                else:
                    # The trigger is the END of the peer's line, so seeing it IS the
                    # end-of-turn signal. Do NOT wait for the receive window to go
                    # quiet: with no signal on the channel the RTTY demodulator
                    # free-runs on noise and writes garbage continuously, so "quiet"
                    # never happens and the exchange deadlocks - which is exactly how
                    # the first run of this test stalled. settle_s is now just a short
                    # pause after hearing it, so the peer's last characters are out.
                    if _flat(trigger) in _flat(st["rx"]):
                        if st["heard_at"] is None:
                            st["heard_at"] = _time.perf_counter()
                            print(f"[{tag}] t={_stamp()}s heard {trigger!r}", flush=True)
                    # RGHF alone keeps transmitting after its text is fully
                    # decoded: the tail is repair repetitions of frames already
                    # received, so the trigger (the LAST words of the reply)
                    # fires while they are still on the air, and settle_s is
                    # shorter than that tail - measured as 2.75-3.13 s of
                    # overlap in all three moderate runs of a sweep. Every
                    # repetition re-arms the sync indicator, which then holds
                    # for RGHF_RX_SYNC_HOLD_S past the last one, so waiting for
                    # it to drop waits out exactly the tail. Only for RGHF:
                    # RTTY free-runs on noise (see above) and no other mode
                    # measurably overlaps, so a general gate would only add
                    # clock. Capped so a stuck indicator cannot stall the run.
                    waited = ((_time.perf_counter() - st["heard_at"])
                              if st["heard_at"] is not None else 0.0)
                    synced = False
                    if system == "RGHF" and waited < 30.0:
                        try:
                            synced = bool(app.sync_indicator_frame.winfo_ismapped())
                        except Exception:
                            synced = False
                    if (synced and waited >= settle_s
                            and not st.get("hold_logged")):
                        st["hold_logged"] = True
                        print(f"[{tag}] t={_stamp()}s trigger heard but peer "
                              f"still in sync - holding TX", flush=True)
                    fire = (st["heard_at"] is not None
                            and waited >= settle_s
                            and not app._is_self_transmitting()
                            and not synced)
                if fire:
                    st["heard_at"] = None
                    st["hold_logged"] = False
                    st["step"] += 1
                    _send(line)
                    if is_caller and st["step"] >= len(SCRIPT):
                        # No link to tear down, but the farewell still has to finish
                        # going out - at RTTY speeds that is tens of seconds, so poll
                        # rather than guess a fixed wait.
                        def _await_qrt(waited=0.0):
                            if (waited < 3.0 or app._is_self_transmitting()) \
                                    and waited < 180.0:
                                root.after(500, lambda: _await_qrt(waited + 0.5))
                                return
                            print(f"[{tag}] t={_stamp()}s QRT sent, going idle",
                                  flush=True)
                            _finish()
                        root.after(500, _await_qrt)
            elif not is_caller and _flat("JEG GAR QRT") in _flat(st["rx"]):
                # The answering station's script is finished and the caller has signed
                # off, so the QSO is over. Without this B has no end condition and sits
                # out its whole timeout, which doubles the wall time of a sweep across
                # modes and leaves its transcript unprinted until then.
                print(f"[{tag}] t={_stamp()}s peer signed off", flush=True)
                _finish()
                return
            root.after(500, _pump)

        def _go(att=0):
            cur = (app.system_var.get() if hasattr(app, "system_var") else "").upper().strip()
            running = bool(run_attr and getattr(app, run_attr, False))
            if (cur != system or not running) and att < 40:
                try:
                    app._select_system_from_menu(system)
                except Exception as e:
                    print(f"[{tag}] start {system} raised {e}", flush=True)
                root.after(1000, lambda: _go(att + 1))
                return
            if not (run_attr and getattr(app, run_attr, False)):
                print(f"[{tag}] {system} did not start", flush=True)
                root.after(2000, _close)
                return
            try:
                fec = app._get_active_fec_for_rsid(system) or "?"
            except Exception:
                fec = "?"
            print(f"[{tag}] t={_stamp()}s ready - {system} running, FEC={fec}, "
                  f"{'caller' if is_caller else 'answering station'}", flush=True)
            if getattr(args, "auto_test_waterfall", False) \
                    and not getattr(app, "waterfall_active", False):
                try:
                    app.toggle_waterfall()
                    print(f"[{tag}] waterfall opened", flush=True)
                except Exception as e:
                    print(f"[{tag}] waterfall start raised {e}", flush=True)
            _start_recording()
            root.after(int(timeout_s * 1000), _finish)
            root.after(1000, _pump)

        def _finish():
            if st["done"]:
                return
            st["done"] = True
            complete = st["step"] >= len(SCRIPT)
            print(f"[{tag}] t={_stamp()}s DONE steps={st['step']}/{len(SCRIPT)} "
                  f"complete={complete}", flush=True)
            # RTTY has no retransmission, so a single lost character stops the strict
            # trigger from ever firing. Report how much of the peer's longest line
            # actually arrived, or a stall is just "failed" with nothing to act on.
            # Measure against the LONGEST line the peer was scripted to send. A short
            # expectation scores badly for the wrong reason: the receive window fills
            # with the demodulator's free-running noise once the channel goes idle, and
            # a 16-character target matches that noise almost as well as the real text.
            expect = REPLY if is_caller else ASK
            # Same whitespace normalisation as the triggers: a burst mode's frame
            # boundaries land as line breaks in the middle of sentences and would
            # otherwise be counted as errors.
            expect = _flat(expect)
            got = _flat(_read_rx())
            import difflib as _difflib
            best = 0.0
            # Step by ONE. Sliding in jumps is cheaper but lands off the true start of
            # the line, which understates a clean reception badly - a letter-perfect
            # BitSchreiber transcript scored 76 % on a step of 8.
            for start in range(0, max(1, len(got) - len(expect) + 1)):
                window = got[start:start + len(expect)]
                if not window:
                    break
                # autojunk=False. On sequences of 200 elements or more difflib treats
                # any element filling more than 1 % of the second sequence as junk -
                # which, for 506 characters of Norwegian, means E, R, N, space and the
                # rest of the common letters are simply not matched. A transcript
                # missing four periods out of 506 scored 61.3 % in a
                # sweep; its true accuracy was 99.2 %.
                r = _difflib.SequenceMatcher(None, expect, window,
                                             autojunk=False).ratio()
                best = max(best, r)
                if best >= 0.999:
                    break
            print(f"[{tag}] longest peer line recovered {best * 100:.1f}% "
                  f"({len(expect)} chars expected)", flush=True)
            print(f"[{tag}] TRANSCRIPT-RX {_read_rx().strip()!r}", flush=True)
            for line in st["sent"]:
                print(f"[{tag}] TRANSCRIPT-TX {line!r}", flush=True)
            _stop_recording()
            try:
                app._set_ptt(False)
            except Exception:
                pass
            root.after(1500, _close)

        root.after(delay_ms, _go)


def _manual_record_setup(root: "tk.Tk", app: "RadioTerminalGui", path_arg: str) -> None:
    """--make-audiofile: unattended RX capture for MANUAL A/B test sessions.

    Same recorder and same RX-only rule as --auto-test-record (on the air the
    modem never hears its own transmission, so TX audio in the capture would
    decode signals that were never received), but armed OUTSIDE the autotest
    roles: recording starts as soon as a modem is running - the recorder takes
    the active mode's sample rate at start - and the WAV is saved WITHOUT a
    dialog when the main window is closed, so a live-only fault from a manual
    session can be replayed offline next to the debug log.  One capture per
    program run; if the operator drives the Record menu themselves the flag
    stands down rather than fight over the recorder.  A killed process
    (Ctrl+C, taskkill /F) saves nothing - close the window instead.
    """
    import time as _time

    path = (_time.strftime("rx_capture_%Y%m%d_%H%M%S.wav")
            if path_arg == "auto" else path_arg)
    state = {"armed": True, "saved": False}

    def _poll():
        if not state["armed"]:
            return
        if app._wav.recording:
            # The operator beat us to it via the Record menu; their recording,
            # their save dialog.
            state["armed"] = False
            print("[MAKE-AUDIOFILE] manual recording already active - "
                  "flag stands down", flush=True)
            return
        if app._wav.ctx.any_modem_running():
            state["armed"] = False
            try:
                app._wav._record_tx_enabled = False
                app.wav_start_recording()
                print(f"[MAKE-AUDIOFILE] recording RX to {path}", flush=True)
            except Exception as exc:
                print(f"[MAKE-AUDIOFILE] recording start failed: {exc}",
                      flush=True)
            return
        root.after(1000, _poll)

    def _close_and_save():
        if not state["saved"]:
            state["saved"] = True
            try:
                if app._wav.recording:
                    if app._wav.sample_count > 0:
                        app._wav.stop(path)
                        print(f"[MAKE-AUDIOFILE] RX capture saved to {path}",
                              flush=True)
                    else:
                        # Nothing captured: skip stop() so its modal "No audio
                        # captured" box cannot block the shutdown.
                        print("[MAKE-AUDIOFILE] no audio captured - "
                              "nothing saved", flush=True)
            except Exception as exc:
                print(f"[MAKE-AUDIOFILE] save failed: {exc}", flush=True)
        app.on_closing()

    root.protocol("WM_DELETE_WINDOW", _close_and_save)
    root.after(1000, _poll)


_SCIPY_PRELOAD = None     # v158: the scipy.signal preload thread, started by main()


def main():
    import argparse
    # --capture (the exe's audio capture child) is dispatched at the top of
    # this file, before the imports (v154); see CaptureStream.command().
    # -h/--help (added automatically by argparse) prints this and exits before
    # the GUI is created, so it also works for the PyInstaller .exe (built with
    # console=True). Unknown flags are still ignored (parse_known_args).
    _ap = argparse.ArgumentParser(
        prog="radioterminal",
        description="RadioTerminal - multi-mode digital HF terminal. "
                    "Run without flags for normal interactive use; the flags "
                    "below drive scripted A/B test roles and diagnostics.")
    _ap.add_argument("--auto-test",
                     choices=["tx", "rx", "ifkp-tx", "ifkp-rx",
                              "rsid-sweep", "rsid-listen",
                              "rsid-msg-sweep", "rsid-msg-listen",
                              "wintor-tx", "wintor-rx",
                              "arq-qso-a", "arq-qso-b",
                              "qso-a", "qso-b"],
                     default=None, dest="auto_test",
                     help="run a scripted test role instead of an operator "
                          "(start the matching role on the other station): "
                          "tx/rx = SoftARQ one-way, ifkp-tx/ifkp-rx = IFKP "
                          "one-way, rsid-sweep/rsid-listen = RSID burst sweep, "
                          "rsid-msg-sweep/rsid-msg-listen = RSID + message per "
                          "mode, wintor-tx/wintor-rx = ARQ one-way (see "
                          "--wintor-variant), arq-qso-a/arq-qso-b = scripted "
                          "ARQ conversation, qso-a/qso-b = scripted non-ARQ "
                          "conversation (see --qso-system)")
    _ap.add_argument("--auto-test-record", default=None, dest="auto_test_record",
                     help="record what this station HEARS to a WAV file and save it when "
                          "the run ends - the capture can then be replayed through the "
                          "modem offline, which is the only way a live-only fault becomes "
                          "repeatable")
    _ap.add_argument("--make-audiofile", nargs="?", const="auto", default=None,
                     dest="make_audiofile", metavar="PATH",
                     help="MANUAL sessions: record everything this station HEARS "
                          "(RX only) and save it without any dialog when the window "
                          "is closed, so a fault seen in hand-driven A/B testing can "
                          "be analysed afterwards from the WAV plus the debug log. "
                          "Recording starts once a modem is running; omit PATH for "
                          "rx_capture_<timestamp>.wav in the working folder. Ignored "
                          "under --auto-test (--auto-test-record covers those runs)")
    _ap.add_argument("--auto-test-waterfall", action="store_true", dest="auto_test_waterfall",
                     help="qso-a/qso-b: open the waterfall window once the mode is "
                          "running, so a live test also exercises the waterfall pipeline")
    _ap.add_argument("--qso-system", default="RTTY", dest="qso_system",
                     help="qso-a/qso-b: which non-ARQ mode to hold the conversation on "
                          "(RTTY, BITSCHREIBER, ...)")
    _ap.add_argument("--qso-words", type=int, choices=(10, 15, 20, 100), default=100,
                     dest="qso_words",
                     help="qso-a/qso-b: length of the answering station's long reply "
                          "in words (default 100; 15 or 20 give a short exchange for "
                          "slow modes)")
    _ap.add_argument("--rtty-qso-settle", type=float, default=6.0, dest="rtty_qso_settle",
                     help="qso-a/qso-b: pause after hearing the peer's trigger before "
                          "answering, so its last characters are out")
    _ap.add_argument("--auto-test-msg", default="SoftARQ autotest 73 de LA1XXX", dest="auto_test_msg",
                     help="text the transmitting autotest roles send "
                          "(default: 'SoftARQ autotest 73 de LA1XXX')")
    _ap.add_argument("--auto-test-result", default=None, dest="auto_test_result",
                     help="write the run's outcome (ok/reason/role, ...) as a "
                          "JSON file to this path when the run ends")
    _ap.add_argument("--auto-test-delay", type=float, default=12.0, dest="auto_test_delay",
                     help="seconds to wait after the GUI is up before the "
                          "autotest role starts acting (default 12)")
    _ap.add_argument("--auto-test-timeout", type=float, default=150.0, dest="auto_test_timeout",
                     help="seconds before the run is declared failed and the "
                          "window closes (default 150)")
    # RSID-sweep / rsid-listen extras
    _ap.add_argument("--rsid-gap", type=float, default=6.0, dest="rsid_gap",
                     help="seconds of silence between RSID bursts in rsid-sweep")
    _ap.add_argument("--rsid-listen-system", default="OLIVIA", dest="rsid_listen_system",
                     help="modem the rsid-listen receiver keeps running to capture audio")
    _ap.add_argument("--rsid-limit", type=int, default=0, dest="rsid_limit",
                     help="rsid-sweep: only TX the first N modes (0 = all)")
    _ap.add_argument("--rsid-skip", type=int, default=0, dest="rsid_skip",
                     help="rsid-msg-sweep: skip the first N entries (before --rsid-limit)")
    _ap.add_argument("--rsid-pick", default="", dest="rsid_pick",
                     help="rsid-msg-sweep: comma list of entry labels to send, in that "
                          "order (e.g. 'OLIVIA FEC POLAR,OLIVIA FEC BCH')")
    _ap.add_argument("--rsid-amp-sweep", default="", dest="rsid_amp_sweep",
                     help="rsid-sweep: comma list of RSID amplitudes; full mode sweep "
                          "is repeated at each (low-SNR test). Empty = single run at config default.")
    _ap.add_argument("--rsid-power", type=float, default=-1.0, dest="rsid_power",
                     help="rsid-sweep: set TX-side transmit power %% (0-100) once at start; <0 = leave as-is")
    _ap.add_argument("--rsid-smeter", type=float, default=0.0, dest="rsid_smeter",
                     help="rsid-listen: log B S-meter every N seconds (0 = off)")
    _ap.add_argument("--rsid-center", type=float, default=1530.0, dest="rsid_center",
                     help="rsid-msg-*: audio centre frequency (Hz) for RSID + modems")
    _ap.add_argument("--rsid-msg-wait", type=float, default=30.0, dest="rsid_msg_wait",
                     help="rsid-msg-sweep: seconds to wait after each send for B to decode")
    _ap.add_argument("--rsid-only", default="", dest="rsid_only",
                     help="rsid-msg-sweep: only test modes whose system is in this comma "
                          "list (e.g. OLIVIA or SCAMP,IFKP,RTTY)")
    _ap.add_argument("--rsid-post-gap-extra", type=float, default=2.5, dest="rsid_post_gap_extra",
                     help="rsid-msg-sweep: extra silence (s) added after each RSID on top of "
                          "the mode's post_gap (default 2.5, the harness's historical margin; "
                          "0 = exactly what an operator's station sends)")
    # WinTOR A<->B real-RF test (no RSID): wintor-tx (A/master) + wintor-rx (B/slave)
    _ap.add_argument("--wintor-mycall", default="", dest="wintor_mycall",
                     help="wintor-tx/rx: this station's callsign (A's call for tx, B's for rx)")
    _ap.add_argument("--wintor-peer", default="", dest="wintor_peer",
                     help="wintor-tx: peer (RX-side) callsign to /connect")
    _ap.add_argument("--wintor-send-wait", type=float, default=45.0, dest="wintor_send_wait",
                     help="wintor-tx: seconds to let the ARQ deliver the text before QRT")
    _ap.add_argument("--wintor-link-timeout", type=float, default=90.0, dest="wintor_link_timeout",
                     help="wintor-tx: seconds to wait for LINKED before aborting")
    _ap.add_argument("--wintor-qrt-wait", type=float, default=25.0, dest="wintor_qrt_wait",
                     help="wintor-tx: seconds to wait after disconnect for clean QRT")
    _ap.add_argument("--wintor-variant", default="WINTOR", dest="wintor_variant",
                     choices=["WINTOR", "WINTORFEC", "RGHFARQ"],
                     help="wintor-tx/rx: which member of the ARQ family to "
                          "drive. WINTORFEC selects the forward-error-corrected "
                          "WinTOR, RGHFARQ the Rattlegram-HF COFDM one; both "
                          "stations must use the same value, since no two of "
                          "the wire formats are compatible")
    # AUTOTEST ONLY. A wired test link is a perfect channel; these put a real
    # ionosphere between two live stations by fading the transmit audio.
    _ap.add_argument("--auto-test-channel", default=None, dest="auto_test_channel",
                     choices=["clean", "moderate", "poor", "harsh", "severe", "extreme"],
                     help="autotest only: fade the TRANSMIT audio through a "
                          "Watterson HF channel before it is played, so a live "
                          "A/B run carries an impaired signal. Never use this "
                          "with a radio connected")
    _ap.add_argument("--auto-test-snr", type=float, default=None, dest="auto_test_snr",
                     help="autotest only: SNR in dB (3 kHz reference) for "
                          "--auto-test-channel. Omit for fading without noise")
    _ap.add_argument("--config-set", action="append", default=[], dest="config_set",
                     metavar="KEY=VALUE",
                     help="autotest only: override a config.py attribute before "
                          "the GUI is built (repeatable), e.g. --config-set "
                          "BS_PIXEL_MS=10. Numeric-looking values parse as "
                          "int/float, everything else stays a string")
    _ap.add_argument("--selftest", default=None, dest="selftest", metavar="REPORT",
                     help="build check, no window and no radio: import every module, "
                          "run every mode through RSID + text in memory, the link and FEC "
                          "self-checks and CW-ID; write a report to REPORT; exit 0 only if "
                          "all passed. Sound card, serial port and new processes are blocked")
    _ap.add_argument("--smoke-close", type=float, default=None, dest="smoke_close",
                     metavar="SECONDS",
                     help="build check: open the window, start the audio capture child "
                          "without a sound card, close after SECONDS; exit 0 if clean. "
                          "Refuses to run next to a settings file (throw-away copy only)")
    _at_args, _ = _ap.parse_known_args()

    for _ov in getattr(_at_args, "config_set", []) or []:
        _k, _sep, _v = _ov.partition("=")
        if not _sep or not _k.strip():
            print(f"[CONFIG-SET] ignored malformed {_ov!r}", flush=True)
            continue
        _k, _v = _k.strip(), _v.strip()
        try:
            _val = int(_v)
        except ValueError:
            try:
                _val = float(_v)
            except ValueError:
                _val = _v
        setattr(config, _k, _val)
        print(f"[CONFIG-SET] config.{_k} = {_val!r}", flush=True)

    if _at_args.selftest:
        import rt_selftest
        sys.exit(rt_selftest.run_selftest(_at_args.selftest, globals()))
    if _at_args.smoke_close is not None:
        import rt_selftest
        _refusal = rt_selftest.smoke_refusal(globals())
        if _refusal:
            print(_refusal, flush=True)
            sys.exit(2)
        rt_selftest.install_guard(allow_capture=True)

    # v158: scipy.signal (2.8 s) is no longer imported by the CSS / RTTY /
    # BitSchreiber modems at load time.  Pull it in on a background thread
    # while the window is being built, so the first mode start - the saved
    # mode's auto-start, an RSID switch - does not pay the import on the Tk
    # thread (_auto_start_selected_system_once waits for this thread).
    global _SCIPY_PRELOAD
    _SCIPY_PRELOAD = threading.Thread(target=lambda: __import__("scipy.signal"),
                                      name="scipy preload", daemon=True)
    _SCIPY_PRELOAD.start()
    root = tk.Tk()
    app = RadioTerminalGui(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    if _at_args.smoke_close is not None:
        rt_selftest.arm_smoke_close(root, app, _at_args.smoke_close, globals())

    if _at_args.auto_test:
        if getattr(_at_args, "make_audiofile", None):
            print("[MAKE-AUDIOFILE] ignored under --auto-test - "
                  "use --auto-test-record", flush=True)
        # Arm the transmit-side channel simulator, if asked for. Only reachable
        # from an autotest run: without --auto-test the attribute is never set,
        # and the TX pump treats "not set" as a clean path.
        _at_chan = getattr(_at_args, "auto_test_channel", None)
        if _at_chan:
            try:
                from hf_channel import ChannelSimulator
                app._autotest_tx_channel = ChannelSimulator(
                    profile=_at_chan,
                    snr_db=getattr(_at_args, "auto_test_snr", None),
                    sample_rate=int(getattr(config, "RGHFARQ_SAMPLE_RATE", 48000)),
                )
                print(f"[AUTOTEST] TX channel armed: "
                      f"{app._autotest_tx_channel.describe()}", flush=True)
            except Exception as e:
                print(f"[AUTOTEST] could not arm TX channel: {e}", flush=True)
        _auto_test_setup(root, app, _at_args)
    elif getattr(_at_args, "make_audiofile", None):
        _manual_record_setup(root, app, _at_args.make_audiofile)

    root.mainloop()


if __name__ == "__main__":
    main()



