================================================================================
 RadioTerminal - Read me / Change Log
================================================================================

 RadioTerminal - Multi-mode digital HF terminal
 (SCAMP, Olivia, HFCSS, IFKP+, FHSS, FHSS8, BitSchreiber, Rattlegram,
  Rattlegram-HF, Rattlegram-HF-ARQ, VGR4FSK, RTTY, LightFHSS, WinTOR and
  WinTOR-FEC)

 Version : v178
 Date    : 30.11.2026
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
 14.12.2026          - Documentation only, no new version: Technical
                       Description - CAT is used for PTT only in normal
                       operation; RF power and S-meter only in test runs;
                       COM-port PTT can use RTS, DTR or both.
================================================================================
 v178 (30.11.2026)   - RTTY: two FEC choices, a new receiver, and one FEC
                       text everywhere on the screen.
                       * With RTTY selected, the Protocol menu lists two FEC
                         choices: "none" (the default, plain RTTY, RSID code
                         39) and "conv K=7, R=1/2 punctured" (RSID code 823).
                       * "conv K=7, R=1/2 punctured" sends the characters as
                         plain start-stop RTTY with 1.5 stop bits. The frame
                         (16 CRC bits of CRC-32 and the parity bits of a K=7
                         convolutional code) rides in the phase of the two
                         tones, one bit per start edge of a character.
                         fldigi 4.2.11 reads the signal as plain RTTY. A
                         frame whose CRC fails is never shown as corrected
                         text.
                       * A text under 60 Baudot codes is sent as plain RTTY
                         with NO error correction. A longer text goes out in
                         frames of 83 to 255 characters.
                       * Removed: the FEC choices RS and DUAL, and the
                         VITERBI of v177 (stop bit lengths). Their RSID
                         codes 820, 821 and 822 are no longer sent; on
                         receive they switch to RTTY with FEC none. v177 and
                         v178 cannot read each other's VITERBI error
                         correction. A saved setting with a removed name is
                         ignored.
                       * A received RSID code 39 (plain RTTY, also from
                         fldigi) now sets the receiver to FEC none.
                       * Plain RTTY and the live text are read by a new
                         receiver (rtty_rx18.py). RTTY_RX18 = False in
                         config.py gives the v177 receiver back.
                       * Every FEC text on the screen (Protocol menu, status
                         lines, sync indicator, BitSchreiber FEC button, F1
                         help) is the Protocol menu's text. The Protocol
                         menu is built the same way in every mode; a mode
                         with one fixed FEC shows it as one checked choice.
                         HFCSS lists "FEC: conv K=7, R=1/2, SF=6", "FEC:
                         hamming, SF=7" (the default) and "FEC: conv K=7,
                         R=1/2, SF=7"; the choices and signals are unchanged.
                       * The smallest window width is 660 pixels (was 620).
                       * User manual, technical description and README
                         corrected against the code.
                       * Known limitations: a short RTTY line has no error
                         correction, and in fading it can be read with an
                         error.
                       * Credits: the RTTY frame FEC and the new RTTY
                         receiver are RadioTerminal's own code (LA5VNA with
                         Claude, Anthropic); the K=7 code with the
                         generators 171/133 octal is the standard
                         convolutional code.
================================================================================
 v177 (22.11.2026)   - RTTY VITERBI is now plain RTTY on the air: the error
                       correction rides in the length of the stop bits.
                       * VITERBI is sent as ordinary RTTY characters with flat
                         level, at the speed of plain RTTY. The stop bit
                         before each character lasts 1.5 bits plus or minus
                         at most 0.067 bit; those small changes carry the
                         error correction.
                       * An ordinary RTTY receiver reads the text. Checked
                         with fldigi 4.2.11 over a sound card loop, with a
                         text of one frame: 0 character errors in the message
                         on clean audio, and no sure loss against plain RTTY
                         in simulated noise on two channel types.
                       * A text under 83 Baudot codes goes out as plain RTTY
                         with NO error correction, and the operator gets no
                         notice of that. A longer text goes out in frames of
                         83 to 255 codes.
                       * The new VITERBI does NOT share error correction with
                         v176 and older: they carried it as AM parity, and
                         this version sends none. Whether a v176 station with
                         VITERBI selected shows the text right has not been
                         tested, so v176 and older should select plain RTTY
                         (no FEC) to read the new VITERBI.
                       * VITERBI now repeats FIGS after a space, as RS and
                         DUAL do.
                       * Plain RTTY with no FEC, RS and DUAL are unchanged.
                       * Known limitations: a few extra characters (2 to 14
                         in the test) can show after the end of a message.
                         Tested on the air with a strong signal only.
                       * Self-test: --selftest now accepts a program folder
                         with both PDFs but no Read_me_Changelog.txt; one PDF
                         alone still fails. lag_exe.bat stops when the two
                         PDFs ship but Read_me_Changelog.txt is missing.
                       * Code clean-up: unused functions, settings and
                         commented-out lines removed; no change in behaviour.
================================================================================
 v176 (13.11.2026)   - FHSS and VGR4FSK "Send CW-ID" now sends Morse like
                       IFKP (no RSID, no data burst).
                       * Built-in self-test (rt_selftest.py, new module):
                         radioterminal(.exe) --selftest REPORT runs 36 checks
                         without a window (modules, 12 modes RSID + text
                         loopback, 10 module self-checks, FEC round trips,
                         CW-ID, Tcl/Tk, exe folder) and blocks every sound
                         card, serial port and new process; --smoke-close
                         SECONDS opens the window and closes it again.
                         lag_exe.bat runs both on a copy of the finished
                         program and stops the build when one fails, and
                         also stops when PyInstaller fails.
                       * Code clean-up: unused imports, unused local
                         variables and two unreachable blocks removed; no
                         change in behaviour.
================================================================================
 v175 (07.11.2026)   - RTTY sends where you click in the waterfall, as Olivia
                       does (v175 includes v174 of 05.11.2026, which was not
                       released on its own).
                       * A click, and the waterfall's reset to 1500 Hz, now
                         moves the transmitter too: the tones are the click
                         +/- half the shift. The 170 Hz shift is unchanged.
                       * An RSID only moves the receiver; the transmitter
                         stays on the last click.
                       * With Lock TX on, RTTY sends at 1500 Hz; the receiver
                         still follows the click.
                       * Known limits: starting RTTY again after an RSID,
                         before the next click, sends at the RSID frequency.
                         An RSID detected above 3000 Hz can move the
                         transmitter to 3000 Hz.
                       * Technical Description, RTTY section: shorter, and
                         corrected: TX repeats FIGS after a space, but not
                         for VITERBI.
================================================================================
 v173 (27.10.2026)   - RTTY fixes (v173 includes v172 of 25.10.2026, which
                       was not released on its own). Each fix has its own
                       config.py switch; all are on by default.
                       * A received line break is shown as a line break,
                         so the lines of a message no longer run together;
                         a CR whose LF was lost is shown as a space.
                         Characters read after the carrier fell below the
                         squelch at the end are dropped.
                       * With FEC, the FEC text replaces the plain text at
                         the end of a message only when it is long enough;
                         one false block in fading no longer replaces good
                         text with garbage.
                       * VITERBI keeps a figure (the "1" in a call sign)
                         that was wrongly turned into a letter shift.
                       * RS and VITERBI no longer lose the last character
                         of a message that ends in K, Q, V, X, 2 or ?.
                       * The sender repeats FIGS before a figure that
                         follows a space, so receivers that unshift on
                         space (fldigi) show "599 599", not "599 TOO". Not
                         for VITERBI.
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
