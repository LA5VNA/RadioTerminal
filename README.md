# RadioTerminal

A multi-mode terminal for **digital HF amateur-radio** communication.
Send and receive text over the air with a range of digital modes, a live
waterfall display, automatic mode identification (RSID), CAT/PTT keying,
and audio recording/playback.

**License:** GNU General Public License v3.0-or-later — see [LICENSE](LICENSE).
**Author:** Steinar Aanesland (LA5VNA), in collaboration with Claude (Anthropic).
**Repository:** https://github.com/LA5VNA/RadioTerminal
**Version:** v178 (30.11.2026)

---

## Provenance and license notice

RadioTerminal is **ported from open-source projects on the internet** — most
notably **[fldigi](https://sourceforge.net/projects/fldigi/)** by Dave Freese
(W1HKJ) and the fldigi development team. Because it incorporates source code
that is itself licensed under the GNU GPL (the SCAMP modem is a port of fldigi's
SCAMP code, and `fec_walsh.py` is a direct port of fldigi's `pj_mfsk.h`),
RadioTerminal as a whole is distributed under the **GNU GPL v3.0-or-later**.

All upstream authors and original creators are credited below and in the source
files. Where code is ported, the upstream copyright and license notices are
preserved.

> This program is distributed in the hope that it will be useful, but
> **WITHOUT ANY WARRANTY**; without even the implied warranty of
> MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General
> Public License for more details.

---

## Supported modes

| Mode | Description | Origin / credit |
|------|-------------|-----------------|
| **SCAMP** | Keyboard mode with two-tone FSK or on-off keying (OOK) | Designed by Dr. Daniel Marks (KW4TI); RadioTerminal uses a port of the **fldigi** SCAMP code, unchanged |
| **Olivia** | Robust MFSK (8/250, 16/1000) | Designed by Pawel Jalocha (SP9VRC); fldigi-compatible profile; Walsh/FHT FEC ported from fldigi `pj_mfsk.h` |
| **HFCSS** | Chirp spread-spectrum | RadioTerminal implementation (LA5VNA) |
| **IFKP+** | Incremental FSK with DBPSK signature overlay | IFKP designed by Leigh L. Klotz, Jr. (WA5ZNU), fldigi-inspired; the DBPSK overlay is LA5VNA |
| **FHSS** | Frequency-hopping spread-spectrum | RadioTerminal implementation (LA5VNA) |
| **FHSS8 (turbo)** | 8-tone variant of FHSS (13 channels) | RadioTerminal implementation (LA5VNA) |
| **BitSchreiber** | Soft-decision keyboard mode | RadioTerminal implementation (LA5VNA) |
| **Rattlegram** | COFDM (OFDM/QPSK, Polar+BCH) | Originally developed by Ahmet Inan (aicodix) |
| **Rattlegram-HF** | The same COFDM burst retuned for fading HF paths | Derived from Rattlegram by Ahmet Inan (aicodix); HF changes by LA5VNA |
| **Rattlegram-HF-ARQ** | Rattlegram-HF with an acknowledged link layer — every frame is confirmed by the peer or sent again | Derived from Rattlegram by Ahmet Inan (aicodix); ARQ layer by LA5VNA |
| **VGR4FSK** | 4-FSK with Viterbi/Golay/RS FEC; opt-in deep-interleave variant "DI" (v123, own RSID code 811) for fading paths | LA5VNA |
| **RTTY** | 45.45-baud RTTY, plain or with a frame FEC. The FEC is chosen in the Protocol menu: `none` (plain RTTY with no error correction, default) or `conv K=7, R=1/2 punctured` (the characters go out as plain RTTY, and the frame's check bits ride in the phase of the two tones); follows a standard fldigi RTTY RSID on receive. In the System → Legacy menu as *RTTY Experimental* | Ported from open-source RTTY-AM-FEC code (LA5VNA) |
| **LightFHSS** | Adaptive MFSK, 3-band hopping | LA5VNA |
| **WinTOR** | PACTOR-1-derived ARQ mode | Wire format from the open PACTOR-1 spec (Hans-Peter Helfert DL6MAA, Ulrich Strate DF4KV); preamble + matched-filter V2 PHY by LA5VNA |
| **WinTOR-FEC** | Forward-error-corrected WinTOR (tail-biting K=9 convolutional code, CRC-24, soft-decision list-Viterbi) | Same PACTOR-1-derived wire timing; FEC layer by LA5VNA |

**RSID** automatic mode/ID detection was created by Patrick Lindecker (F6CTE)
and is fldigi-compatible. Interoperability is asymmetric and worth knowing
before you rely on it: RadioTerminal **receives** the fldigi-standard primary
codes, so a plain fldigi station announcing 45.45-baud RTTY (code 39) switches
this receiver to RTTY and retunes it. RadioTerminal's own modes **transmit**
project-specific extended codes (for example 823 for RTTY with its frame FEC),
and fldigi does not recognise those. RTTY with the FEC set to `none` is
different: it is plain RTTY and announces itself with the standard code 39.
The older RTTY codes 820-822 belonged to FEC choices that are removed; they are
still recognised on receive and switch to RTTY with the FEC set to `none`.

---

## Features

- **Waterfall** spectrum display (PyQt5 + pyqtgraph, run as a subprocess)
- **RSID** automatic mode identification (transmit and receive; since v141 the detector has no half-bin blind spots - every radio offset is read; since v170 a code is accepted up to 750 Hz from the centre frequency, was 500 Hz; for an extended code (ESCAPE + code) the 750 Hz applies to the ESCAPE, and the code after it must lie within 100 Hz of that ESCAPE)
- **PTT keying** — through ICOM CI-V CAT, or the RTS line, the DTR line or both lines of a
  COM port (in normal operation CAT is used for PTT only; no frequency or mode control)
- **CW-ID and waterfall ID** — *Send CW-ID* (Text menu) sends `DE <call sign>` in Morse; *Send Waterfall ID*
  (Setup → Audio Setup, or the *WF-ID* button) paints the call sign and the mode name as text in the waterfall.
  The call sign is set with System → *Set Callsign...*
- **WAV recording and playback** of transmissions (since v170 a recording keeps its sample rate when RSID switches to a mode with another rate)
- **TX output-level control** — per-mode plus a master TX-level slider and a live
  *Peak out* meter (since v161 fed for the whole transmission, since v162 in SCAMP too)
- **RX level meter** — a *Peak in* bar (since v162) shows the sound-card input level the
  decoders see, so the radio's AF out can be set below clipping
- **Sync indicator** that activates while a signal is being received
  (HFCSS since v159 also reports *message complete* on the last frame of a message)
- **Live preview** (v160): HFCSS and IFKP+ show the text already decoded in blue while
  the frame is still arriving; the CRC-checked text replaces it at frame end
- **RTTY line breaks and FEC safeguards** (v172): received lines and empty lines are shown
  as sent, the FEC text replaces the plain text only when the FEC proved itself, and the
  sender repeats FIGS after a space so fldigi shows "599 599"; the line-break and FIGS fixes each have a `config.py` switch
- **RTTY sends where you click in the waterfall** (v174), as Olivia does: an RSID only
  moves the receiver, and with Lock TX on RTTY sends at 1500 Hz
- **RTTY FEC choice in the Protocol menu** (v178): `none`
  (default; plain RTTY with no error correction, RSID code 39) or `conv K=7, R=1/2 punctured`
  (RSID code 823). With the FEC on, the characters still go out as plain RTTY, and
  the frame's check bits ride in the phase of the two tones. A text under 60 Baudot codes is sent
  as plain RTTY; a frame of n codes carries 16 CRC bits and n - 83 parity bits, so a frame of 83
  codes carries none. A text of 60-82 codes is filled with LTRS to 83 codes, so it gets the CRC only and
  no parity bits. The shift codes (LTRS/FIGS) count as codes. The earlier FEC choices (RS, DUAL and the stop-bit edition of v177) are
  removed; their RSID codes 820-822 are still read on receive and give `none`
- **One FEC text** (v178): the Protocol menu, the
  status lines, the RSID status lines, the sync indicator, the BitSchreiber FEC button and the F1
  help name each FEC with the same lower-case text, for example `conv K=7, R=1/2`. Not covered:
  the RSID name the sync indicator shows when a code is heard (for example `RT_RTTY_VITERBI`, or
  `RT_RTTY_STOPP` for an older station's code 821) and the debug log keep the internal names; the
  status line after an RSID switch to FHSS / FHSS8 says `FEC: rs` or `FEC: none` for the RS outer
  code only (the convolutional code is always on); the LightFHSS labels PILOT, CAL and RX; the
  fallback text `2-FSK / FEC` for WinTOR-FEC; and the word `FEC` in the RTTY label while a frame
  with FEC is received
- **Protocol menu alike in every mode** (v178): the FEC
  choices come first, each written `FEC: <text>`, with the one in use checked. A mode with one
  fixed FEC (Rattlegram-HF-ARQ, LightFHSS, WinTOR, WinTOR-FEC, FHSS, FHSS8) shows it as one checked
  choice. In HFCSS, FEC and spreading factor are one choice: `FEC: conv K=7, R=1/2, SF=6`,
  `FEC: hamming, SF=7` (default) or `FEC: conv K=7, R=1/2, SF=7`
- **Debug logging** in the terminal window (maximal detail, including failures)
- Default **1500 Hz centre frequency** for all modes (except the SS modes)
- **ARQ connected sessions** (WinTOR, WinTOR-FEC, Rattlegram-HF-ARQ) — call sign
  addressed links where every frame is acknowledged or retransmitted
- **Memory ARQ (chase combining)** for the whole ARQ family, on by default —
  failed receptions are stored and combined with the retransmission, so two
  damaged copies can yield one clean frame
- **HF channel simulator** (`hf_channel.py`) and scripted-QSO acceptance tests,
  so modes are measured through fading channels before they touch a radio

---

## Requirements

- **Python 3** (developed and tested on Windows 11; also tested with a radio, receive and transmit, under Linux in WSL; native Linux and macOS are untested)
- `numpy`, `scipy`, `sounddevice`, `pyserial`, `PyQt5`, `pyqtgraph`
- `soundfile` — optional; lets *Play WAV file into RX* also read float WAV and
  other formats such as FLAC (without it, 8/16/24/32-bit PCM WAV files are read)

Install the runtime dependencies with:

```sh
pip install numpy scipy sounddevice pyserial PyQt5 pyqtgraph
```

---

## Running from source

```sh
py radioterminal.py
```

On Linux, use `python3 radioterminal.py`.
On Windows you can also use `Start_GUI.bat`.

---

## Building a standalone executable

RadioTerminal is packaged with **PyInstaller** by `lag_exe.bat`, which builds
`radioterminal.py` and `waterfall_monitor.py` (the waterfall subprocess).
Several optional modules are imported via `try`/`except`, so the script passes
the required **hidden imports** on the command line to keep PyInstaller from
dropping sub-dependencies.

`lag_exe.bat` builds **one folder** (PyInstaller `--onedir`, the only
build): `radioterminal.exe`, `waterfall_monitor.exe`, `config.py` and a shared
`_internal` folder with the libraries. Nothing is unpacked to `%TEMP%` at start-up, so
the program starts quickly. The folder is packed as `RadioTerminal_onedir_<date>.zip`,
and, when Inno Setup 6 or 7 is installed, `RadioTerminal_setup.iss` turns it into
`RadioTerminal_setup_v<N>.exe`: a per-user installer (no administrator rights) to
`%LOCALAPPDATA%\Programs\RadioTerminal` with a Start-menu shortcut and an uninstaller.
Settings and logs are written next to `radioterminal.exe`, never inside `_internal`.

Since v176 `lag_exe.bat` runs a **self-test** of the finished program before it packs it
(`rt_selftest.py`): `radioterminal.exe --selftest <report>` checks modules, every non-ARQ
mode's RSID and text loopback, the FEC codecs and the CW-ID without a window and without
opening a sound card, a serial port or a radio, and `--smoke-close <seconds>` opens the
window and closes it again. A failed check stops the build.

---

## Documentation

All three files are included in the release zip and installed next to `radioterminal.exe`.

| File | Contents |
|------|----------|
| `RadioTerminal_User_Manual.pdf` | Installation and day-to-day operation |
| `RadioTerminal_Technical_Description.pdf` | Modes, signal processing and data flow |
| `Read_me_Changelog.txt` | Concise change log |

---

## License

RadioTerminal is free software: you can redistribute it and/or modify it under
the terms of the **GNU General Public License** as published by the Free
Software Foundation, either **version 3 of the License, or (at your option) any
later version**.

The full license text is in [LICENSE](LICENSE). Portions of RadioTerminal are
ported from fldigi and other GPL-licensed projects; their original copyright
and license notices are preserved in the corresponding source files.

---

## Credits and acknowledgements

- **fldigi** — Dave Freese (W1HKJ) and the fldigi development team (SCAMP, Olivia
  Walsh/FHT FEC, IFKP, RSID, and general DSP reference).
- **Olivia** — Pawel Jalocha (SP9VRC)
- **SCAMP** — Dr. Daniel Marks (KW4TI)
- **IFKP** — Leigh L. Klotz, Jr. (WA5ZNU)
- **RSID** — Patrick Lindecker (F6CTE)
- **Rattlegram** — Ahmet Inan (aicodix). Rattlegram-HF (RGHF) and
  Rattlegram-HF-ARQ (RGHFARQ) are derived from the same open-source work; the
  modem, the polar code and the framing are his design, the HF-specific
  changes and the ARQ layer are new.
- **PACTOR-1** (WinTOR / WinTOR-FEC wire format) — Hans-Peter Helfert (DL6MAA)
  and Ulrich Strate (DF4KV)
- **RadioTerminal** — designed and developed by Steinar Aanesland (LA5VNA) in
  collaboration with Claude (Anthropic).

---

*Copyright (C) 2026 Steinar Aanesland (LA5VNA) and contributors.*
*Portions Copyright (C) the fldigi development team and other upstream authors.*
