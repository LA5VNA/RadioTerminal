================================================================================
 RadioTerminal - Read me / Change Log
================================================================================

 RadioTerminal - Multi-mode digital HF terminal
 (SCAMP, Olivia, HFCSS, IFKP+, FHSS, FHSS8, BitSchreiber, Rattlegram,
  Rattlegram-HF, Rattlegram-HF-ARQ, VGR4FSK, RTTY, LightFHSS, WinTOR and
  WinTOR-FEC)

 Version : v171
 Date    : 12.10.2026
 Platform: Windows 11 (Linux supported, macOS experimental)
 License : GNU GPL v3.0-or-later (see LICENSE). Free software, NO WARRANTY.
           Because RadioTerminal incorporates code ported from fldigi (GPL),
           the project as a whole is distributed under the GPL.

 Designed and developed by Steinar Aanesland (LA5VNA) in collaboration with
 Claude (Anthropic). Ported from open-source DSP principles and from open
 amateur-radio sources on the internet.

 Upstream credits (the modems are ports/adaptations of open-source work):
   - SCAMP      - designed by Dr. Daniel Marks (KW4TI); the RadioTerminal
                  implementation is a port of the SCAMP code found in fldigi.
   - Olivia     - designed by Pawel Jalocha (SP9VRC).
   - IFKP       - designed by Leigh L. Klotz, Jr. (WA5ZNU).
   - Rattlegram - originally developed by Ahmet Inan (inan@aicodix.de).
                  Rattlegram-HF (RGHF) is derived from that same open source
                  work; the HF-specific changes are new but the modem, the
                  polar code and the framing are Ahmet Inan's design.
   - RSID       - created by Patrick Lindecker (F6CTE).
   - PACTOR-1   - WinTOR / WinTOR-FEC wire format from the open PACTOR-1
                  specification by Hans-Peter Helfert (DL6MAA) and Ulrich
                  Strate (DF4KV).
   - Olivia/MFSK/RTTY building blocks follow the fldigi conventions.

================================================================================
 v171 (12.10.2026)   - Olivia: the receiver no longer drops a block when the
                       PC stalls for a few seconds in the middle of a
                       message. The receive timers now count received audio
                       instead of reading the PC clock. Transmit unchanged.
                     - Air test 11.-12.10.2026 (two radios, 560-character
                       text): 12 of 12 Olivia rows PASS on the first try
                       (8/250 and 16/1000, sender at 1500, 1510, 1540 and
                       800 Hz, speed switch by RSID). Full test suite: 86
                       tests, 0 failed.

 v170 (10.10.2026)   - RSID: a station up to 750 Hz from the centre frequency
                       now switches the receiver (was 500 Hz). A code that
                       follows an ESCAPE must still lie within 100 Hz of it.
                     - RTTY with FEC: one lost or extra character no longer
                       turns the rest of the message into garbage; the
                       receiver re-aligns its FEC blocks after the slip.
                     - Rattlegram-HF-ARQ: the debug log no longer reports a
                       repeated frame after a QRT, when nothing is sent.
                     - IFKP+: the live preview's time guard reads a precise
                       clock, so the preview is no longer stopped by mistake
                       on Windows.
                     - Recording: a WAV recording keeps its sample rate when
                       RSID switches to a mode with another rate; before, it
                       played back too short and too high.
                     - Air test 10.-11.10.2026 (two radios, 560-character
                       text): every row PASS except RTTY, which received the
                       whole message (549/549) but showed noise text after
                       the end. Full test suite: 85 tests, 0 failed.

 v169 (06.10.2026)   - Olivia receive fixes: the receiver follows the other
                       station's frequency exactly after an RSID (no longer
                       snapped to the nearest tone bin); the symbol clock is
                       taken from the sender's start tones, so the first block
                       of a message is no longer lost; periods no longer
                       vanish from the decoded text; an Olivia speed without
                       settings runs as 8/250 and says so; only the 8/250 and
                       16/1000 RSID speed codes remain (69 and 73); the 8/250
                       POLAR RSID code is 756 (was 745); the receive queue
                       holds 600 blocks. Transmit audio is unchanged.
                     - VGR4FSK: a letter cut in half by the progressive
                       partial decode is held back until its partner arrives
                       instead of being shown as a replacement character.
                     - Air test 06.10.2026 (two radios, 560-character text):
                       16 of 16 rows PASS. Full test suite: 81 tests, 0 failed.

 v168 (26.09.2026)   - First public release of the source code.
                     - RTTY: plain RTTY from other stations is no longer
                       replaced by wrong "corrected" text when the receiver
                       is set to VITERBI or DUAL. A received block now counts
                       as AM-FEC only when its parity reproduces the received
                       characters.

 Modes, features, requirements and build instructions: see README.md and the
 two PDF manuals in this folder.
================================================================================
