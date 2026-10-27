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

# Active runtime configuration. Version history lives in
# Read_me_Changelog.txt, not in this file.
#
# Designed and developed by Steinar Aanesland (LA5VNA) in collaboration with
# Claude (Anthropic). Ported from open-source DSP principles.

# Core modem
SAMPLE_RATE = 48000
BAUD_RATE = 30.0
TONE_SPACING = 30
NUM_TONES = 8
CENTER_FREQ = 1500.0
TX_VOLUME = 0.2
SCAMP_TX_VOLUME = 0.8

# Derived audio sizes
SAMPLES_PER_SYMBOL = int(round(SAMPLE_RATE / BAUD_RATE))
AUDIO_BLOCK_SYMBOLS = 2
BLOCK_SIZE = SAMPLES_PER_SYMBOL * AUDIO_BLOCK_SYMBOLS

# Default sync system on startup
SYNC_SYSTEM = "OLIVIA"
TIMING_COARSE_ENABLE = True
TIMING_COARSE_STEP = 6
TIMING_COARSE_MIN_RMS = 0.00005
TIMING_COARSE_COOLDOWN_SYMBOLS = 6
TIMING_COARSE_TRIGGER_PEAK_RATIO = 2.5
TIMING_COARSE_TRIGGER_CONF = 0.20
TX_PILOT_2TONE_ENABLE = True
TX_PILOT_2TONE_SYMBOLS = 3
TX_PILOT_2TONE_GAP_S = 0.01
TX_PILOT_2TONE_RAMP_S = 0.005

# Olivia (fldigi-compatible profile): mode + signal geometry
OLIVIA_MODE_ENABLED = True
OLIVIA_SPEED_MODE = "8/250"          # "8/250" (standard) or "16/1000" (fast)
OLIVIA_NUM_TONES = 8
OLIVIA_BANDWIDTH_HZ = 250.0
OLIVIA_INTERNAL_SR = 8000.0
OLIVIA_TONE_SPACING = 31.25
OLIVIA_BAUD_RATE = 31.25
OLIVIA_SAMPLE_RATE = SAMPLE_RATE
OLIVIA_CENTER_FREQ = 1500.0
OLIVIA_REVERSE = False
OLIVIA_PHASE_SHIFT_ENABLED = True
OLIVIA_RESAMPLER = "polyphase"
OLIVIA_RESAMPLER_TAPS_PER_PHASE = 24

# Olivia TX
OLIVIA_TX_VOLUME = 2.4
OLIVIA_TX_PILOT_ENABLE = True
OLIVIA_TX_PILOT_TONE_S = 0.25
OLIVIA_TX_PILOT_GAP_S = 0.02
OLIVIA_TX_PILOT_RAMP_S = 0.01
OLIVIA_TX_FADE_S = 0.01
OLIVIA_TX_STREAM_BLOCK_SAMPLES_8K = 4096
OLIVIA_TX_POST_SILENCE_S = 0.18
OLIVIA_TX_PAD_BLOCKS = 4

# Olivia RX
OLIVIA_RX_REPLACE_CONTROL_WITH_SPACE = True
OLIVIA_RX_MIN_REENCODE_MATCH = 0.55
OLIVIA_RX_ALLOW_HIGH_BYTES = True
OLIVIA_RX_PRELOCK_BYTES_MAX = 128
OLIVIA_RX_TAIL_QUIET_S = 0.25
OLIVIA_RX_TAIL_MIN_REENCODE_MATCH = 0.35
OLIVIA_RX_TAIL_MIN_PRINTABLE_RATIO = 0.80
OLIVIA_RX_TAIL_MAX_BLOCKS = 2
OLIVIA_RX_CFO_ENABLE = True
OLIVIA_RX_CFO_MAX_HZ = 20.0
OLIVIA_RX_CFO_STEP_HZ = 0.25
OLIVIA_RX_CFO_MIN_RATIO = 1.05
OLIVIA_RX_CFO_HISTORY = 10
OLIVIA_RX_CFO_UPDATE_EVERY = 2
OLIVIA_RX_TIMING_ENABLE = True
OLIVIA_RX_TIMING_SEARCH_SAMPLES = 12
OLIVIA_RX_MIN_BLOCK_AVG_CONF = 0.22
OLIVIA_RX_MIN_BLOCK_PRINTABLE_RATIO = 0.67
OLIVIA_RX_MIN_SYMBOL_PEAK_RATIO = 1.08
OLIVIA_RX_MIN_WALSH_METRIC = 8.0
OLIVIA_RX_FFT_SIZE = 2048
OLIVIA_RX_SYNC_HOLD_S = 5.0
OLIVIA_RX_SYNC_CB_MIN_INTERVAL_S = 0.5
OLIVIA_RX_SYNC_CB_MODE = "edge"
OLIVIA_RX_SYNC_LOCK_BLOCKS = 2
OLIVIA_RX_QUEUE_KEEP = 256
OLIVIA_RX_TREAT_NUL_AS_SPACE = True
# Step 6 (30.09.2026): Olivia gets the v164 receive queue - 600 blocks of 32 ms
# (19.2 s) instead of the shared AUDIO_QUEUE_MAX_BLOCKS (50 = 1.6 s) with a
# silent drop. TURBO 16/1000's block search costs more than real time while it
# acquires; the 50-block queue overflowed and tore holes in the FEC blocks
# (air test 29-30.09, tests/_test_olivia_turbo16_realtime.py). The callback now
# counts and logs every dropped block.
OLIVIA_AUDIO_QUEUE_MAX_BLOCKS = 600

# Olivia framing / codec switches
OLIVIA_8BIT_ENABLE = False
OLIVIA_8BIT_USE_ESCAPE = False
OLIVIA_NON_WALSH_FRAME_ENABLE = False
OLIVIA_RS_FRAME_ENABLE = False
OLIVIA_GOLAY_FRAME_ENABLE = False

# Olivia per-FEC thresholds / lock behavior
# lock_blocks=1 for all modes: HF fading makes consecutive good blocks unreliable
OLIVIA_WALSH_SYNC_LOCK_BLOCKS = 1

OLIVIA_GOLAY_PRELOCK_ASCII_MIN = 0.60
OLIVIA_GOLAY_LOCKED_ASCII_MIN = 0.45
OLIVIA_GOLAY_TAIL_ASCII_MIN = 0.60
OLIVIA_GOLAY_SYNC_LOCK_BLOCKS = 1

OLIVIA_VITERBI_SYNC_LOCK_BLOCKS = 1
OLIVIA_VITERBI_PRELOCK_ASCII_MIN = 0.60
OLIVIA_VITERBI_LOCKED_ASCII_MIN = 0.40
OLIVIA_VITERBI_PRELOCK_PRINTABLE_MIN = 0.50
OLIVIA_VITERBI_LOCKED_PRINTABLE_MIN = 0.35

OLIVIA_RS_PRELOCK_ASCII_MIN = 0.70
OLIVIA_RS_LOCKED_ASCII_MIN = 0.50
OLIVIA_RS_SYNC_LOCK_BLOCKS = 1
OLIVIA_RS_TAIL_MAX_BLOCKS = 6
OLIVIA_RS_TAIL_MIN_REENCODE_MATCH = 0.25
OLIVIA_RS_TAIL_MIN_PRINTABLE_RATIO = 0.60

OLIVIA_BCH_SYNC_LOCK_BLOCKS = 1
OLIVIA_BCH_PRELOCK_ASCII_MIN = 0.60
OLIVIA_BCH_LOCKED_ASCII_MIN = 0.40

OLIVIA_DEEP_SYNC_LOCK_BLOCKS = 1
OLIVIA_DEEP_PRELOCK_ASCII_MIN = 0.55
OLIVIA_DEEP_LOCKED_ASCII_MIN = 0.35

OLIVIA_POLAR_SYNC_LOCK_BLOCKS = 1
OLIVIA_POLAR_PRELOCK_ASCII_MIN = 0.60
OLIVIA_POLAR_LOCKED_ASCII_MIN = 0.45

OLIVIA_LDPC_SYNC_LOCK_BLOCKS = 1
OLIVIA_LDPC_PRELOCK_ASCII_MIN = 0.60
OLIVIA_LDPC_LOCKED_ASCII_MIN = 0.40

# Olivia FEC plugin
OLIVIA_FEC_NAME = "WALSH"
OLIVIA_FEC_MODULE = "fec_walsh"
OLIVIA_FEC_CLASS = "WalshFecHandler"
OLIVIA_FEC_KWARGS = {}
OLIVIA_DEBUG = False
OLIVIA_TIMESTAMP_ENABLE = False
# Two-part Olivia-FEC RSID FALLBACK only (the fldigi-standard speed code followed by a
# RadioTerminal-only ESCAPE+FEC secondary code). This path is used for WALSH and for a
# non-WALSH FEC at an UNSUPPORTED speed. The secondary was sent ONCE, so a single marginal
# miss (over-air dist 4-5 — measured SNR/marginal, NOT a frequency offset) lost the FEC and
# the receiver fell back to WALSH; the repeats below give it several chances, and the defer
# widens the receiver's wait window.
# NOTE: the supported speeds 8/250 and 16/1000 NO LONGER use this two-part path for a
# non-WALSH FEC — they announce with the single combined speed+FEC code (combined_fec_variants
# below) sent ONCE, so these two constants do not apply there anymore. They still drive the
# fallback (WALSH, and non-WALSH at an unsupported speed). The speed code stays fldigi-interop.
# UNUSED since Olivia WALSH sends only the plain fldigi speed code (read as WALSH on RX) and
# the fallback sends ESCAPE+FEC once with no speed code. Removal is a separate, pending step.
OLIVIA_RSID_FEC_REPEATS = 2          # no longer read by the transmitter
OLIVIA_RSID_FEC_DEFER_MS = 12000     # RX defer; no Olivia RSID arrives without a FEC now
# Per-FEC TUNING for Olivia (kwargs only). The (module, class) for each FEC come from the
# shared FEC_DESCRIPTORS table; OLIVIA_FEC_PRESETS is BUILT from these two further down in
# this file (right after FEC_DESCRIPTORS is defined). A new FEC added to FEC_DESCRIPTORS +
# given kwargs here auto-joins Olivia's family — no (module, class) is duplicated.
OLIVIA_FEC_PRESET_KWARGS = {
    "WALSH": {},
    "RS": {"interleave_depth": 8},
    "GOLAY": {"interleave_depth": 8, "repeat_blocks": 2},
    "VITERBI": {"interleave_depth": 8, "repeat_blocks": 2},
    "TURBO": {"interleave_depth": 8, "repeat_blocks": 2},
    "LDPC": {"repeat_blocks": 4},
    "POLAR": {"repeat_blocks": 3},
    "BCH": {},
    "DEEP_FAST": {"interleave_depth": 4},
}
OLIVIA_EXPERIMENTAL_FEC = True
OLIVIA_SPEED_PRESETS = {
    "8/250":   {"tones": 8,  "bandwidth_hz": 250.0,  "tone_spacing": 31.25, "baud_rate": 31.25},
    "16/1000": {"tones": 16, "bandwidth_hz": 1000.0, "tone_spacing": 62.5,  "baud_rate": 62.5},
}

# CSS / HFCSS (chirp spread spectrum, LoRa-like)
CSS_MODE_ENABLED = True
CSS_SAMPLE_RATE = 48000
CSS_CENTER_FREQ = 1500.0
CSS_BANDWIDTH_HZ = 500.0   # Must stay <= 500 Hz for HF profile
CSS_SPREADING_FACTOR = 7
# Payload-FEC variant at SF7: "RS" = the standard per-SF chain (SF7 Hamming;
# "_RS" is the legacy RSID label), "VITERBI" = SF7 + the SF6 Viterbi K=7
# R=1/2 chain (own RSID 718, OTA format change). SF6 always runs Viterbi
# regardless of this key. Measured offline, Watterson poor/8: SF7H 0/5,
# SF6V 10/15, SF7V 14/15 (+81 % airtime vs SF6V).
CSS_FEC_VARIANT = "RS"
CSS_TX_VOLUME = 0.8
CSS_DEBUG = False
CSS_TIMESTAMP_ENABLE = False
CSS_RX_WHILE_TX = True
CSS_RELEASE_RX_STREAM_DURING_TX = True
CSS_RX_STREAM_RELEASE_SETTLE_S = 0.12
# Discard the CSS RX feed this many seconds after our own PTT release (in
# BOTH CSS_RX_WHILE_TX modes). Measured live (28.5 MHz, CAT-PTT): 4.7 s
# after A's own TX ended, the receiver's post-PTT noise burst passed the
# whole preamble+syncword+coherence test ("Sync acquired @ 1492.0 Hz
# CFO=+0.00 Hz") and a garbage armored header put the demod into a payload
# collect that swallowed the peer's entire real reply. The earliest genuine
# peer preamble observed is >=13 s after PTT off (8.2 s RSID lead plus
# turnaround), so 6 s discards only the burst. The RSID feed is tapped
# BEFORE this gate in CSS_audio_callback and is unaffected. 0 disables.
CSS_POST_TX_ACQ_MUTE_S = 6.0
CSS_TX_REPEAT = 1
CSS_TX_REPEAT_GAP_S = 0.35
# Longest text per CSS frame; longer texts are sent as several standard frames
# back to back (gap = CSS_TX_REPEAT_GAP_S) in one PTT session. One monolithic
# frame spanning minutes cannot survive the sample-clock/VFO drift between two
# real stations: measured live, a 611-char (370 s) frame slid the RX
# symbol window half a chip off after ~60 s and the tail decoded as garbage,
# while 48-char (~33 s) frames decoded 99.8 % under the same measured drift.
# The receiver re-acquires each frame's preamble; no over-the-air format
# change. 0 disables chunking.
CSS_TX_MAX_FRAME_CHARS = 48
# v159: end-of-message mark.  The frame header carries the length of THAT
# frame only, so a receiver could not tell whether another frame followed
# ("cannot tell that a message is complete").  TX appends
# this one character to the text of the LAST frame (the frame may then hold
# CSS_TX_MAX_FRAME_CHARS + 1 chars - measured: 49 chars encode to
# the same symbol count as 48 in every variant, so no extra air time and no
# frame above CSS_MAX_PAYLOAD_SYMBOLS); RX strips it, reports "message
# complete" on the indicator and in the debug log, and ends the line in the
# receive window.  ASCII EOT (0x04): the operator cannot type it, so a
# frame ending with it is unambiguous.  A receiver without this version shows
# the character as one stray control glyph; a sender without it is received
# as before (no mark, no cue).  "" disables both sides.
CSS_END_OF_MESSAGE_MARK = "\x04"
# v160: live preview.  Nothing of a frame used to be readable until its last
# symbol was in and the CRC had passed (~33 s at 48 chars) - an aborted
# transmission lost the whole frame.  The decoder is blockwise (outer
# interleave over 4 x 8 symbols at SF7, 4 x 6 at SF6), so after every
# complete group the prefix collected so far is decoded WITHOUT the CRC and
# the new payload bytes go to the receive window in blue (SF7: 14 chars per
# 32 symbols, SF6: 3 chars per 10 symbols); the CRC-checked text replaces
# them at frame end.  A frame that fails its CRC keeps its blue text.  Wire
# format unchanged; receive side only.  False = the pre-v160 dots-only view.
CSS_PREVIEW_ENABLE = True
CSS_RX_DEDUP_WINDOW_S = 4.0
CSS_RX_SYNC_HOLD_S = 10.0
CSS_RX_AGC_ENABLE = True
CSS_RX_AGC_TARGET_RMS = 0.12
CSS_RX_AGC_MAX_GAIN = 40.0
CSS_RX_ACQ_KEEP_SYMBOLS = 48
CSS_MAX_SYMBOLS_PER_CALL = 16
CSS_RX_ACQ_MIN_RMS = 0.001
# The acquisition activity gate opens at OPEN_FACTOR x the tracked pre-AGC
# noise floor (never below CSS_RX_ACQ_MIN_RMS). The gate used to be judged on
# post-AGC audio, where the AGC lifts band noise toward its target, so on a
# radio (noise floor ~0.002 pre-AGC) it could never close: the preamble search
# then ran on every block, cost 0.9-1.6 s per 0.256 s block (see
# CSS_ACQ_REFINE_SPAN_DIV note), lagged real time, and the keep-window trim
# dropped frame preambles before the lagging search reached them - measured
# live as "Sync acquired" seconds AFTER the transmission ended, on
# a wrong frequency-grid point, decoding garbage. 2.0 opens for any in-band
# signal 6 dB above the floor; raise it on a noisy site, lower toward 1.0 to
# restore the old always-open behaviour.
CSS_RX_ACQ_OPEN_FACTOR = 2.0
# Minimum NEW audio (seconds) between two preamble searches. A search costs
# 0.9-1.6 s per call (measured, see CSS_ACQ_REFINE_SPAN_DIV), so an unlimited
# cadence starves the RX worker during a real signal: the audio queue
# (AUDIO_QUEUE_MAX_BLOCKS = 12.8 s) overflows and drops blocks mid-signal,
# destroying the frame being acquired. Reproduced offline from a
# live recording (12-51 dropped blocks, 4-character garbage); at 2.0 s the
# search keeps up with real time and every frame still gets >=2 attempts
# inside the keep window. 0 restores the old search-every-block behaviour.
CSS_ACQ_MIN_INTERVAL_S = 2.0
# v158: OFF (0).  An early exit from the acquisition search once an anchor
# scores below this distance was tried at 0.25: the successful
# acquisition fell from 13 s to 0.5 s on the air recordings, but
# the clock-drift test FAILED at +400 ppm - under heavy clock
# drift the true anchor sits at a different frequency offset than the first
# one that passes, and the full search is what finds it.  Left as a knob for
# a wired test link with known-good clocks; never enable it for the air.
CSS_ACQ_EARLY_EXIT_DIST = 0.0
# v158: the preamble search runs on the complex baseband around the RX
# frequency, decimated by this factor (48 kHz -> 4 kHz, 8 samples per chip).
# A 500-Hz signal searched at 48 kHz cost 8-19 s of CPU per acquisition
# (SF6 / SF7, after the one-hilbert change) - every FFT, refine,
# CFO, coherence, sync-word and fine-search step ran on 12x more samples than
# the band needs, and the text of a short last frame appeared that many
# seconds after the frame ended.  The decimated anchor is exact to +-6
# samples; the frame start is then settled by the matched filter at the full
# rate and the clock mismatch is measured there as before.  Must divide the
# samples per chip (96 at 48 kHz) or the search silently runs undecimated
# (44.1 kHz: 89 per chip, prime).  1 = the full-rate search.
CSS_ACQ_DECIMATION = 12
# Activity-gate hang grace in SECONDS of received audio (replaces the
# call-counted CSS_RX_ACQ_HANG_BLOCKS = 20). Counting calls broke
# under CPU load: the RX worker queue-merges blocks, one call then spans tens
# of seconds, and 20 calls burned up to ~300 s of post-QRT audio on preamble
# searches in silence (measured at load x2.5). 15 s covers the
# measured ~12.3 s a frame needs from the previous decode to re-acquisition
# regardless of block size; raise it if back-to-back frames ever get wider
# gaps, 0 closes the gate as soon as the level drops below the threshold.
CSS_RX_ACQ_HANG_S = 15.0
# The candidate search scores every position on the acquisition grid and keeps
# only the top CSS_ACQ_MAX_CANDIDATES. The payload is chirps too and scores
# nearly as high as the preamble, so with 6 the genuine preamble peak was
# crowded out for roughly a third of all block alignments - and which alignment
# you get is decided by when the sound card happened to open. 24 leaves room
# for the real peak. Measured: 16/16 alignments on each of three recordings
# that failed at 6, and acquisition is FASTER because it locks at once instead
# of retrying. The grid is 48 samples rather than 1536, so it scores
# about 11000 positions rather than about 340; the shortlist stayed at 24
# because non-maximum suppression now makes every slot a DISTINCT peak.
CSS_ACQ_MAX_CANDIDATES = 24
CSS_ACQ_FREQ_OFFSETS_HZ = (0.0, -4.0, 4.0, -8.0, 8.0, -13.0, 13.0)
# Refinement searches +-N/CSS_ACQ_REFINE_SPAN_DIV around each shortlist entry.
# This also sets the non-maximum suppression radius of the candidate
# search: two grid points closer together than one refinement span refine to
# the same start, so keeping both wastes a refinement, a CFO estimate, a
# coherence test and a sync-word search. Raising this number narrows the
# refinement AND packs the shortlist more tightly - measured on noise, losing
# the suppression cost 894 -> 1579 ms per 256 ms audio block.
CSS_ACQ_REFINE_SPAN_DIV = 8
CSS_ACQ_MULTI_CHIRP_K = 6
CSS_ACQ_SYNC_SEARCH_RANGE = 3
CSS_PREAMBLE_LEN = 12
CSS_ACQ_MIN_PEAK_RATIO = 2.0
# v158: 0.4 -> 0.7.  The genuine anchor never read below 0.92 where the modem
# still decodes (AWGN to -16 dB, Watterson moderate to -8 dB, SF6 and SF7) and
# 0.85 on poor/severe (undecodable anyway); on-air noise candidates read
# median 0.37 / p90 0.63.  0.7 prunes ~90 % of the noise
# candidates before the expensive sync-word demod, which made every failed
# acquisition attempt cost ~5 s of CPU.
CSS_ACQ_MIN_PREAMBLE_COHERENCE = 0.7
CSS_SYNC_WORD = (32, 96)
CSS_SYNC_SYMBOL_TOL = 1
CSS_CFO_MAX_HZ = 25.0
CSS_CFO_TRACK_ENABLE = True
CSS_CFO_TRACK_INTERVAL = 2
CSS_CFO_TRACK_ALPHA = 0.20
# v133: clock-mismatch (sample-rate offset) compensation. Two sound cards
# never run at exactly the same rate; read at the wrong clock every symbol is
# ppm*1e-6*N samples shorter or longer than the receiver's window (230 ppm =
# 2.8 samples at SF7), the window slides off the symbols and the dechirped
# peak drifts by ppm*1e-6*M bins per symbol - the CFO tracker above kept up
# only to ~50-100 ppm (digital sweep: 48 chars failed from -50/+100
# ppm, 20 chars from -100/+150; a pair of USB sound cards can differ by
# ~230 ppm, and a wired test failed on exactly that). The receiver now measures
# the mismatch on the 12 preamble chirps (straight-line fit of their peak
# positions, Jacobsen's estimator) and advances its read cursor by that
# drift less or more per symbol, so the window stays on the symbols. MAX_PPM
# clamps the measurement; 0 = correction off (the pre-v133 path). The fit
# must be a straight line: under multipath the preamble peak jumps between
# the paths (Watterson poor, seed 1: rms 0.5 bin, a fictitious +110..+265 ppm
# on a 0 ppm signal), so a fit with rms above FIT_MAX_RMS_BINS is rejected
# and the correction stays off for that frame (ideal signal: 0.04 bin at
# 230 ppm, ~0.1 at 500).
# v134: the fit is made twice. Jacobsen's reading is not linear in the peak's
# fractional position on the chip-decimated window (true 0.30 / 0.40 / 0.50
# bin read 0.310 / 0.450 / 0.523), so a preamble acquired 0.3-0.5 bin off a
# bin centre read +47 / -40 ppm for a true +25 on the noise-free signal, and
# on the air (CODEC pair at +-25 ppm) 4 of 42 frames read -8..-59,
# misread their tail symbols and needed the CRC-fail retry. The first pass
# measures the mean position, the window is moved by that many chips' worth
# of samples so the peak sits at bin 0, and the slope comes from the second
# pass (+22..+29 ppm at every offset). RECENTRE = False keeps the single
# v133 pass.
CSS_SFO_MAX_PPM = 600.0
CSS_SFO_FIT_MAX_RMS_BINS = 0.15
CSS_SFO_RECENTRE = True
CSS_RX_LPF_TAPS = 97
CSS_RX_BPF_ENABLE = True  # force RX BPF for all SF (was None=auto, off for SF>=7; SF7 measured deaf in continuous noise without it)
CSS_RX_BPF_MARGIN_HZ = 80.0
CSS_RX_BPF_ORDER = 4
CSS_RX_RETRY_TIMING_ENABLE = True
CSS_RX_RETRY_TIMING_STEPS = 8
CSS_RX_RETRY_FREQ_STEPS = 5
# Backward-compatible legacy key (not used by new sync pipeline):
CSS_PREAMBLE_SYMBOLS = [0, 127, 0, 127]
# Reject any decoded length header above this. TX chunks every text to
# CSS_TX_MAX_FRAME_CHARS (48) per frame = 192 payload symbols at SF6, 128 at
# SF7 with Hamming, 168 at SF7 with Viterbi (measured by encoding;
# an older note said 160 at SF6), so no legitimate frame exceeds it.
# The old 4096 left 1/16 of the 16-bit header range looking valid, and a
# false sync with a garbage header then sat collecting "payload" for up to
# 4096 symbols - live, the peer's whole reply was lost behind one.
# 192 = exactly the SF6 maximum, no margin; raise it together with
# CSS_TX_MAX_FRAME_CHARS.
CSS_MAX_PAYLOAD_SYMBOLS = 192

# BitSchreiber (Hellschreiber-inspired OOK modem)
BS_MODE_ENABLED = True
BS_SAMPLE_RATE = 48000
BS_CENTER_FREQ = 1500.0
BS_PIXEL_MS = 5.0
BS_BANDWIDTH_HZ = 200.0
BS_TX_VOLUME = 0.8
BS_THRESHOLD = 0.08
BS_PREAMBLE_MAX_ERRORS = 22
BS_END_MAX_ERRORS = 10
BS_TIMING_OVERSAMPLE = 8
# Soft-decision confidence floor for the 2-byte length field (0.0 = disabled).
# Mechanism: when a false preamble (RSID burst / inter-frame noise) raises a
# detection, it reads a bogus length and consumes the genuine frame; gating the
# length on its decode confidence rejects that and re-scans.  The first trial measured
# clean offline frames at ~0.36 — too close to noise (~0.33) — and left the gate off.
# Re-measured with the current AGC/filter chain: clean frames read 0.88
# offline and 0.47–0.82 over real radios (the AGC still converging through the LEN
# field drags the low end down), false preambles ~0.33.  A borderline LEN is therefore
# not rejected outright: bs_modem probes the pair confidence of the first data pixels
# (genuine ~0.8, noise ~0.4) before discarding the frame.
# Enabled after a live radio QSO where a false preamble read LEN=2048 from
# noise (len_conf 0.326) and swallowed the entire genuine 73 s frame.  The old cure —
# a sane master TX level — does not help there: over the air the
# inter-frame noise floor is not under the operator's control.  Set to 0.0 to disable.
BS_RX_MIN_LEN_CONF = 0.50
BS_RX_WHILE_TX = False
BS_RELEASE_RX_STREAM_DURING_TX = False
BS_TX_REPEAT = 1
BS_TX_REPEAT_GAP_S = 0.5
BS_RX_DEDUP_WINDOW_S = 2.0
# Dedicated RX audio queue depth.  BS sat on the shared
# AUDIO_QUEUE_MAX_BLOCKS (50 blocks, ~3.2 s at 64 ms blocks) and the callback
# dropped the OLDEST block silently when the RX worker lagged — the failure
# class IFKP and VGR4FSK already measured and cured with 600-block queues.
# Evidence: a live frame failed (len_conf 0.448, min bit
# confidence 0.008) while the same capture replayed clean offline through the
# same receiver (avg 0.808, inner CRC OK), so the samples were lost between
# the WAV tap and the decoder; the queue drop is the only unlogged loss path
# on that stretch.  One dropped block shifts the Manchester grid and no FEC
# can undo it.  The drop counter added with this fix logs direct proof if it
# ever recurs.
BS_AUDIO_QUEUE_MAX_BLOCKS = 600
BS_RX_SYNC_HOLD_S = 5.0
# How often the receiver reports "still receiving" while a frame is arriving.
# A BitSchreiber frame yields text only when it is COMPLETE, so between the preamble
# and the decode the modem used to say nothing: the operator saw a single dot, and the
# sync indicator - which is held for BS_RX_SYNC_HOLD_S after the last sync event -
# went dark while the transmission was still coming in. Each tick prints one dot and
# re-arms that hold, so this must stay comfortably BELOW BS_RX_SYNC_HOLD_S. Lower it
# for a livelier dot trail, raise it for a quieter one; receive side only, nothing
# about the transmitted signal changes.
BS_RX_PROGRESS_INTERVAL_S = 1.0
BS_FEC_TYPE = "VITERBI"  # "OOK" = no FEC, "RS" = RS(8,4), "VITERBI" = K=7 R=1/2
BS_DEBUG = False
BS_TIMESTAMP_ENABLE = False
BS_AGC_ENABLE = True
BS_AGC_TARGET_RMS = 0.15
BS_AGC_MAX_GAIN = 60.0
BS_FILTER_BW_FACTOR = 1.0
BS_INTERLEAVE_DEPTH = 8

# Rattlegram (COFDM burst modem, ported from aicodix/rattlegram)
RATTLEGRAM_MODE_ENABLED = True
RATTLEGRAM_SAMPLE_RATE = 48000
RATTLEGRAM_CENTER_FREQ = 1500.0
RATTLEGRAM_BANDWIDTH_HZ = 1600.0
RATTLEGRAM_CARRIER_OFFSET = 0
RATTLEGRAM_TX_VOLUME = 0.8
RATTLEGRAM_RX_WHILE_TX = False
RATTLEGRAM_RELEASE_RX_STREAM_DURING_TX = True
RATTLEGRAM_RX_STREAM_RELEASE_SETTLE_S = 0.12
RATTLEGRAM_TX_REPEAT = 1
RATTLEGRAM_TX_REPEAT_GAP_S = 0.5
RATTLEGRAM_RX_DEDUP_WINDOW_S = 4.0
RATTLEGRAM_RX_SYNC_HOLD_S = 8.0
RATTLEGRAM_RX_AGC_ENABLE = True
RATTLEGRAM_RX_AGC_TARGET_RMS = 0.15
RATTLEGRAM_RX_AGC_MAX_GAIN = 100.0
RATTLEGRAM_SC_THRESHOLD = 0.18
RATTLEGRAM_ERASURE_CLIP = True
RATTLEGRAM_CALL_SIGN = ""
RATTLEGRAM_DEBUG = True
RATTLEGRAM_TIMESTAMP_ENABLE = False
RATTLEGRAM_SOFT_COMBINE = False
RATTLEGRAM_SOFT_COMBINE_TIMEOUT_S = 6.0

# Rattlegram-HF / RGHF (COFDM burst modem, HF-optimised variant of Rattlegram).
# Separate mode with its own rghf_*.py modules; rattlegram_*.py is untouched and
# the two are NOT wire-compatible.  Original Rattlegram author: Ahmet Inan
# (aicodix), ported from an open source project on the internet.
RGHF_MODE_ENABLED = True
RGHF_SAMPLE_RATE = 48000
RGHF_CENTER_FREQ = 1500.0
RGHF_BANDWIDTH_HZ = 1600.0
RGHF_CARRIER_OFFSET = 0
RGHF_TX_VOLUME = 0.8
RGHF_RX_WHILE_TX = False
RGHF_TX_REPEAT = 1
RGHF_TX_REPEAT_GAP_S = 0.5
# Longer than Rattlegram's 4.0 s on purpose. RGHF has soft-combining on by
# default, so every message is transmitted twice; for a multi-frame message the
# second pass starts only after the whole first pass has finished, which for a
# 3-frame message is about 13 s later. With a 4 s window each frame decoded a
# second time and the receiver printed the whole message twice (measured live
# A->B). 30 s covers a full 170-byte multi-frame repeat.
RGHF_RX_DEDUP_WINDOW_S = 30.0
RGHF_RX_SYNC_HOLD_S = 8.0
RGHF_RX_AGC_ENABLE = True
RGHF_RX_AGC_TARGET_RMS = 0.15
RGHF_RX_AGC_MAX_GAIN = 100.0
# Schmidl-Cox detection gate. Same value as Rattlegram: raising it costs
# sensitivity outright (the burst is simply never detected), lowering it
# invites false syncs on noise.
RGHF_SC_THRESHOLD = 0.18
RGHF_ERASURE_CLIP = True
RGHF_CALL_SIGN = ""
RGHF_DEBUG = True
RGHF_TIMESTAMP_ENABLE = False
# HF change 5: repeated bursts are combined before decoding, so two marginal
# copies can add up to one good decode. On by default for RGHF.
RGHF_SOFT_COMBINE = True
RGHF_SOFT_COMBINE_TIMEOUT_S = 6.0
# HF change 4: robust profile caps a burst at 85 bytes, which selects the
# rate-1/3 polar mode. False gives Rattlegram's 170-byte rate-2/3 frame.
RGHF_ROBUST_PAYLOAD = True
# HF change 3: per-subcarrier soft-bit weighting.  WEIGHT_K sets how sharply a
# subcarrier is de-weighted once its error exceeds the symbol median (larger =
# gentler); the AMP limits erase a subcarrier whose amplitude is implausible
# relative to the symbol median, which is what an interfering carrier looks
# like.  Set WEIGHT_K very large and the amplitude limits wide to disable.
RGHF_CARRIER_WEIGHT_K = 3.0
RGHF_ERASURE_AMP_HI = 3.0
RGHF_ERASURE_AMP_LO = 0.25

# Rattlegram-HF-ARQ / RGHFARQ.  The RGHF COFDM burst with an acknowledged
# link layer: every frame is confirmed by the peer or sent again.  Same frame
# geometry as RGHF, own rghfarq_*.py modules, own wire profile (its own
# Schmidl-Cox and preamble whitening polynomials and its own scrambler seed),
# so RGHF and RGHFARQ never sync on each other's bursts.  Timing is WinTOR's
# event-driven scheme, not a fixed time slot.  Original Rattlegram author:
# Ahmet Inan (aicodix), ported from an open source project on the internet.
RGHFARQ_MODE_ENABLED = True
RGHFARQ_SAMPLE_RATE = 48000
RGHFARQ_CENTER_FREQ = 1500.0
RGHFARQ_BANDWIDTH_HZ = 1600.0
RGHFARQ_TX_VOLUME = 0.8
RGHFARQ_RX_SYNC_HOLD_S = 8.0
# v153: OFF.  The AGC boosted the idle input of a wired
# USB sound-card link (rms 0.0003, USB spurs) ~100x before the Schmidl-Cox search, which
# defeated the decoder's min_R silence guard: a false sync every ~180 ms ate about
# 1 real burst in 5.
# The decoder's soft bits are carrier ratios, so the HF model decodes identically
# with the AGC off (100/80/90/40 % at 14/8/4/0 dB, levels 0.2 / 0.05 / 0.01).
RGHFARQ_RX_AGC_ENABLE = False
RGHFARQ_RX_AGC_TARGET_RMS = 0.15
RGHFARQ_RX_AGC_MAX_GAIN = 100.0
# Schmidl-Cox detection gate.  The decoder's own built-in default of 0.35 is
# far too strict and the symptom of getting it wrong is "no sync at all", not
# "bad decode".  RGHF settled on 0.18; RGHFARQ goes lower, measured on the
# ITU-R moderate profile at signal level 0.05 (hf_channel.py simulator):
#
#   gate    14 dB    8 dB    4 dB    0 dB
#   0.18     100 %    80 %    80 %    10 %
#   0.12     100 %    80 %    90 %    20 %
#   0.08     100 %    80 %    90 %    40 %
#   0.05     100 %    80 %    90 %    50 %
#
# The cost of lowering it is nil on a wired test link: 20 s of pure noise produced
# ZERO frames at every value down to 0.05, because CRC-32 rejects them, and
# the CPU cost stayed flat at 14-15 % of real time.
#
# 0.08 rather than 0.05 on purpose.  Almost all of the gain is already there
# (identical at 4 dB, and 0 dB is below the useful threshold anyway - ARQ
# would spend the link retransmitting), and the Watterson model contains no
# impulsive noise.  On a real receiver a very low gate risks syncing on a
# static crash and holding the decoder busy while the real burst arrives,
# which is a failure this model cannot show.  Revisit after real HF time.
RGHFARQ_SC_THRESHOLD = 0.08
RGHFARQ_CARRIER_WEIGHT_K = 3.0
RGHFARQ_ERASURE_AMP_HI = 3.0
RGHFARQ_ERASURE_AMP_LO = 0.25
# Peer-carrier watcher.  The thresholds ride on the noise floor the modem
# measures for itself, inside the occupied band, NOT on a fixed absolute level.
#
# A fixed level cannot work for a COFDM burst.  Measured across the whole
# 0-24 kHz span, a burst at 8 dB SNR lifts the block RMS by only 34 %, so any
# threshold that catches it also catches plain noise; measured in the occupied
# 1600 Hz band the same burst lifts the level 3.6x.  Referencing that to the
# tracked noise floor makes detection independent of how much audio the sound
# card happens to deliver - a weak signal and a hot one behave the same.
#
# CARRIER_SNR_HIGH: carrier present above this multiple of the noise floor.
# CARRIER_SNR_LOW:  channel clear below this multiple (hysteresis).
# Raise HIGH if noise ever registers as a carrier, lower it if weak but
# decodable bursts go unnoticed.  Verified on the hf_channel.py simulator.
RGHFARQ_CARRIER_SNR_HIGH = 1.8
RGHFARQ_CARRIER_SNR_LOW = 1.3
# FLOOR_HOLD_S: for this long after a peer-carrier DOWN the tracked noise floor may
# rise but not fall (v157).  Measured on the air with 22 RX recordings:
# right after a received burst the radio's USB audio dips to 18-43 % of its quiet level
# and climbs back within 1.0-1.5 s (the receiver's AGC releasing).  The fast
# downward tracker followed the dip, the recovering noise then read as 1.8x the
# floor, and the gate held our own reply 7.6 s on a peer carrier that did not exist
# (3-7 times per QSO, RGHFARQ air runs).  2.0 s covers the slowest recovery seen
# (one run: 95 % at +1.5 s).  0 restores the old tracker.  Verified by the modem's
# self-check (python rghfarq_modem.py) and on the hf_channel.py simulator.
RGHFARQ_FLOOR_HOLD_S = 2.0
# Absolute floor only, so a dead or muted input cannot divide its way into a
# carrier.  This is NOT the working threshold.
#
# It must never be used as the starting noise floor either.  Previously the
# watcher could be called by step() before the first audio block had arrived,
# seed its floor from an rms of 0.0 and end up pinned at this value; a genuine
# band noise floor then sits above 1.8x it, so the gate latched "busy" and,
# because the tracker only runs while the carrier reads clear, never released.
# The gate inhibits every transmission, so the station went silent while still
# decoding perfectly.  The floor is now seeded in feed_audio_block from a block
# that really arrived, and a carrier still reading active after six burst
# lengths re-baselines it rather than staying deaf.
RGHFARQ_SQUELCH_RMS = 0.0008
# An idle link still has to cycle to stay alive, but a burst is 1.26 s and the
# cycle floor is about 2.3 s, so cycling flat out would key the radio roughly
# half the time with no traffic to show for it.  When neither station has
# anything to send, the reply waits this long first.  Lower it for a link that
# reacts faster after a silence, raise it for quieter idling.
RGHFARQ_IDLE_CYCLE_GAP_S = 3.0
# Chase combining (memory ARQ).  A CRC-failed burst's soft bits are kept
# and summed with the retransmission before re-decoding.  Valid because a
# retransmitted RGHFARQ frame is byte-identical (repeat_last_frame); measured
# offline: 14/15
# combinable pairs rescued with two receptions, 15/15 with three, including
# every pair at poor/4 dB where 0 of 120 single decodes succeeded.  Rescues
# only help bursts that COMPLETED (sync held); sync loss remains the limit at
# low SNR.  GUI toggle: Setup -> "RGHFARQ soft combine (chase)".
RGHFARQ_SOFT_COMBINE = True
# A frame rebuilt via next_tx_frame can carry a flipped ACK bit and therefore
# a different codeword, so combining is capped rather than open-ended.  Three
# merges cover the measured rescue window (2-3 receptions).
RGHFARQ_SOFT_COMBINE_MAX = 3
# Drop a buffered attempt older than this.  T_retransmit is capped at 30 s,
# so two attempts at the SAME frame can never be further apart; anything
# older belongs to an earlier exchange.
RGHFARQ_SOFT_COMBINE_MAX_AGE_S = 35.0
RGHFARQ_DEBUG = True

# IFKP+ (incremental FSK, fldigi-inspired but narrower profile)
IFKP_MODE_ENABLED = True
IFKP_SAMPLE_RATE = 48000
IFKP_CENTER_FREQ = 1500.0
IFKP_BANDWIDTH_HZ = 250.0
IFKP_NUM_TONES = 17
IFKP_PREAMBLE_LEN = 16
IFKP_ACQ_STEP_DIV = 8
IFKP_ACQ_MIN_MATCH = 0.75
# Acquisition searches one symbol period (offsets 0..N) on a grid of
# N/IFKP_ACQ_STEP_DIV samples.  The RX buffer is trimmed to a whole number of
# samples and grows by exactly one symbol per audio block, so a given frame
# start passes through that window ONCE, at a fixed offset decided by when the
# input stream happened to open relative to the transmission.  Measured with
# the same frame placed at 48 evenly spaced positions in the block grid: 44 of
# 48 lock at 1.00 with 16/16 preamble tones, and 4 lock at 0.88, 0.81, 0.75 and
# 0.75 with 12-14 tones - ALL FOUR at the window edge, off = N.  Those are
# starts that fall just PAST the edge: the partial view at the edge can still
# reach the 0.75 acceptance threshold, so the receiver commits to a marginal
# alignment instead of waiting one block for the aligned view of the same
# preamble, and IFKP never re-acquires inside a frame - one bad lock spoils all
# 590 s.  An observed live failure is exactly that: offset=3072, 0.75,
# 12/16, then 43 of 611 characters.  This searches N extra grid steps past the
# period so the true start is seen.  Widening the COARSE grid does not help -
# measured, it only moves the band (2368-2560 -> 2752-2944), because any hard
# edge produces the same partial view.  What does help is letting the FINE
# refinement, which already runs +-one grid step around the coarse winner, look
# PAST the edge as far as the buffer allows.  Set False for the edge-limited search.
IFKP_ACQ_REFINE_PAST_EDGE = True
IFKP_MAX_SYMBOLS_PER_CALL = 64
# Longest frame IFKP will send or accept, in FEC symbols.  At 0.064 s per symbol
# 16384 symbols is about 1080 characters and 17 minutes of air time, which is
# well past anything sent by hand.  It was 8192 (about 540 characters), and a
# longer message was silently cut off mid-block by the transmitter.
IFKP_MAX_FEC_SYMBOLS = 16384
IFKP_TX_VOLUME = 0.8
IFKP_RX_WHILE_TX = False
IFKP_RX_DEDUP_WINDOW_S = 4.0
IFKP_RX_SYNC_HOLD_S = 4.0
IFKP_DEBUG = False
IFKP_TIMESTAMP_ENABLE = False
IFKP_FEC_NAME = "VITERBI"
IFKP_FEC_MODULE = "fec_viterbi"
IFKP_FEC_CLASS = "ViterbiFecHandler"
IFKP_FEC_KWARGS = {
    "interleave_depth": 8,
    "repeat_blocks": 3,
}
IFKP_FEC_PRESETS = {
    "VITERBI": ("fec_viterbi", "ViterbiFecHandler", {"interleave_depth": 8, "repeat_blocks": 3}),
}
# IFKP+ stream markers - the VGR4FSK recipe carried over.  IFKP+
# sends the whole message as ONE frame and finds symbol boundaries by
# counting from frame start, so one lost audio instant (0.2 s = 3 symbols,
# measured live) displaced every later symbol and failed the CRC while tone
# confidence stayed at 0.80 - and with Viterbi+CRC there is no RS-block map
# to localise the slip afterwards.  The transmitter now inserts a known
# 16-symbol marker after every 500th data symbol (only where more data
# follows, ~3.1 % overhead); the receiver re-finds each marker within a
# +/-16-symbol window RELATIVE to the previous found marker, so corrections
# accumulate; lost symbols are refilled as floor-confidence PSEUDORANDOM
# erasures (measured offline:
# the conv. FEC survives random-fill seams to 30+ symbols at every tested
# position but zero-fill only to 13 at copy-aligned ones - the conf floor
# 0.05 keeps a little weight on erased bits, and an all-zero run biases the
# decoder systematically).  NOT receive-side only: the on-air format changes
# (both stations updated together).  The receiver auto-detects markerless
# streams on the first marker position, so old recordings and old peers
# decode unchanged; False here restores the old TX format entirely.
IFKP_STREAM_MARKERS_ENABLED = True
IFKP_MARKER_INTERVAL_SYMBOLS = 500
IFKP_MARKER_SEARCH_WINDOW = 16
IFKP_MARKER_MIN_MATCH = 13

# IFKP+ DBPSK signature overlay.
#
# Carries the operator's callsign/handle (1-6 ASCII chars, CRC-8
# protected) in the per-symbol phase channel.  The signature is FEC-
# encoded (punctured Viterbi K=7 rate 3/4) and repeated to fill the
# available PSK bit budget for robust decoding.  The MFSK payload
# (tone frequencies) is completely unaffected — legacy receivers that
# ignore phase decode the message identically.
#
# When IFKP_PSK_OVERLAY_TX is False, the modulator emits a bit-
# identical waveform to the pre-overlay build (no phase modulation).
# The signature is sourced from the system callsign (System → Set
# Callsign); when empty, PSK injection is skipped.
#
# PSK FEC options:
#   - VIT_P34 (default) : Punctured K=7 R=1/2 Viterbi at rate 3/4.
#             Shares the ViterbiK7R12 codec in fec_viterbi.py
#             (same codec FHSS uses).  Soft-decoded from the signed
#             phase residual cos(Δ) per symbol.
#   - RAW   : Carries signature frame as raw bits with deep bit
#             interleaving; relies on the frame's CRC-8 for
#             validation.
#   - GOLAY / RS : Existing project FEC plugins at rate 1/2.  Never
#             fit the PSK bit budget (~10 bits per framed byte) for
#             realistic message sizes — the CRC ends up outside the
#             encoded output.  Kept available for experimentation.
#   - VIT_P56 / VIT_P78 : Higher-rate punctured Viterbi variants.
#             Less coding power than VIT_P34; the tradeoff is more
#             headroom for very long messages.
IFKP_PSK_OVERLAY_TX = True
IFKP_PSK_OVERLAY_RX = True
IFKP_PSK_FEC_MODULE = "fec_viterbi_punctured"
IFKP_PSK_FEC_CLASS = None
IFKP_PSK_FEC_KWARGS = {"rate_num": 3, "rate_den": 4}
IFKP_PSK_INTERLEAVE_DEPTH = 16
IFKP_PSK_PHASE_TAPER_MS = 2.0
IFKP_PSK_MIN_TONE_CONF = 0.40
# Secondary acquisition branch — accept a marginal preamble score when
# in-band energy concentration is good enough.  Now actually WIRED into
# ifkp_modem._try_acquire (previously these two knobs existed but the code
# used hard-coded 0.40 / 1.5).  Effective floor = IFKP_ACQ_MIN_MATCH * frac
# = 0.75 * 0.67 ≈ 0.50.  Over real RF the relaxed branch only ever locked
# onto NOISE (score 0.30-0.44) and emitted garbage frames, while genuine
# IFKP signals always satisfy the PRIMARY gate (0.75) at 0.83-0.92 — so
# they never need this branch.  Raising the floor to ~0.50 sits cleanly
# between the noise band and real signals, killing the garbage at the
# source.  PSK overlay is unaffected (it lives downstream of acquisition).
IFKP_ACQ_SECONDARY_MIN_SCORE_FRAC = 0.67
IFKP_ACQ_SECONDARY_MIN_E_RATIO = 2.0
# Carrier-frequency-offset (CFO) recovery at acquisition.  IFKP's tone
# spacing is tiny (sample_rate / 3072 ≈ 15.6 Hz), so a small A/B sample-clock
# difference shifts every tone a large fraction of a bin off-grid and the
# fixed-grid preamble correlation never reaches IFKP_ACQ_MIN_MATCH (the RSID,
# searched far more widely, still detects — so the mode arms but never decodes).
# When enabled, ifkp_modem._try_acquire runs a cheap fixed-grid (df=0) pre-screen
# on EVERY attempt and, ONLY when that clears the marginal floor (a preamble is
# plausibly present — so the costly search never runs on noise and cannot starve
# the RX worker), a joint (timing x CFO) search over the whole symbol period.  The
# chosen offset is folded into the RX matched filters for the entire frame
# (preamble + header + data); transmit is never shifted.  RANGE is the half-width
# of the CFO sweep in tone-spacings (1.5 tones ≈ ±23 Hz at 48 kHz).  Set ENABLE
# False to fall back to the exact fixed-grid behaviour (no CFO search).
IFKP_ACQ_CFO_ENABLE = True
IFKP_ACQ_CFO_RANGE_TONES = 1.5
# Score the cheap df=0 pre-screen must reach before the joint timing x CFO search
# runs.  The search was previously gated by the secondary-accept floor
# (IFKP_ACQ_MIN_MATCH * IFKP_ACQ_SECONDARY_MIN_SCORE_FRAC = 0.75 * 0.67 ≈ 0.50), but
# a genuine preamble carrying a ~0.5-tone carrier offset scores only ~0.46-0.48 at
# df=0 — BELOW 0.50 — so the carrier offset depressed the very score that had to clear
# the gate, and the CFO search that would have corrected it never ran (the RSID, swept
# far more widely, still detected, so the mode armed but never decoded).  This absolute
# floor sits between the pure-noise ceiling (~0.33) and a CFO-depressed real preamble
# (~0.46): the search fires on real signals yet still never runs on noise (so it cannot
# starve the RX worker / drop audio blocks).
IFKP_ACQ_CFO_TRIGGER_MIN_SCORE = 0.40
# Early-abort policy: at each of these symbol counts, the running
# average confidence is checked against the matching threshold.  If a
# frame is still below threshold deep into collection, the acquisition
# was almost certainly false and we abort to free the receiver for a
# better acquisition rather than waste many seconds on garbage symbols.
# The first checkpoint (32, 0.13) catches pure-noise locks fast (the
# noise-floor confidence is around 0.05-0.10, so 0.13 is conservative
# enough to let weak-but-real signals slip through).  Later checkpoints
# (96, 0.18 and 256, 0.22) catch frames that started OK but drifted
# into noise (e.g., a passing carrier that left mid-frame).  Strong
# header (soft==hard) bypasses ALL checkpoints — that agreement on a
# 16-bit count is conclusive evidence the acquisition is real.
IFKP_RX_EARLY_ABORT_CHECKPOINTS = (
    (32, 0.13),
    (96, 0.18),
    (256, 0.22),
)
# Backward-compat single-checkpoint keys (used when CHECKPOINTS list
# isn't present, or as the first checkpoint).
IFKP_RX_EARLY_ABORT_SYMBOLS = 32
IFKP_RX_EARLY_ABORT_MIN_CONF = 0.13
# Header-validation strictness:
#   - When soft and hard target counts agree exactly: accept.
#   - When they agree within IFKP_RX_HEADER_AGREE_TOL fraction: accept
#     the smaller one (more conservative on frame length).
#   - Otherwise (including "hard validation failed = -1"): reject the
#     header and return to acquisition.  This stops the modem from
#     latching onto huge soft-target values (e.g., 6960 symbols = 7-
#     minute frames) when the underlying signal is in fact noise.
#   - As an additional safety net, even agreeing soft+hard estimates
#     are rejected if larger than IFKP_RX_HEADER_TRUSTED_MAX *unless*
#     the acquisition score was strong (primary criterion).
IFKP_RX_HEADER_AGREE_TOL = 0.10
IFKP_RX_HEADER_TRUSTED_MAX = 2000
# Per-frame symbol-timing tracking.  Every N symbols the demodulator
# searches a small ± sample window around the expected symbol boundary
# and shifts the buffer pointer to maximise the dominant tone energy.
# This compensates for TX/RX sample-rate drift which would otherwise
# accumulate over long frames (>500 symbols), causing late symbols to
# decode with growing bit-error rates.  Typical drift is 100-500 ppm.
# Set IFKP_RX_TIMING_TRACK_INTERVAL=0 to disable.
IFKP_RX_TIMING_TRACK_INTERVAL = 8   # legacy forward-only tracker (now unused)
IFKP_RX_TIMING_TRACK_MAX_SHIFT = 4  # legacy forward-only tracker (now unused)
# Bidirectional early/late symbol-timing gate (replaces the forward-only
# tracker above).  Continuously re-centres the symbol boundary against
# TX/RX clock drift of EITHER polarity, ±1 sample per symbol, so long
# frames no longer accumulate slip and fail CRC.  Also stabilises the
# per-symbol phase the DBPSK signature overlay rides on.  Set ENABLE=False
# to fall back to pure fixed-cadence sampling.  HYST is the fractional
# energy improvement a ±1 shift must beat before it is applied (anti-jitter).
IFKP_RX_TIMING_GATE_ENABLE = True
# HYST was 0.02, and at that value the gate never fired once: the early/late
# probes sit +/-1 sample apart in a 3072-sample symbol, so the energy
# difference a slow drift produces is far below 2 % of the peak and the gate
# rejected every correction.  A long frame then slid until it was unreadable -
# 611 characters take 590 s on IFKP, and half a symbol of slip over that is
# only 50 ppm of clock difference between two sound cards.  At 0.0 the tracker
# does its job: measured over the full 611-character frame it is CRC-clean at
# 0, +/-20, +/-50 and +/-100 ppm, and still fails at 200 ppm.  Raise it again
# only if a real receiver is seen dithering on a clean, centred signal.
IFKP_RX_TIMING_GATE_HYST = 0.0
# v128: the +/-1-sample gate above never measured anything - on a 3072-sample
# symbol under the Kaiser window one sample changes the dominant tone's energy
# by 0.00 (probe validation), so its estimate was noise with a
# constant +1 bias (+0.2 sample/symbol whatever the drift) and long frames
# failed from about 150 ppm when the recording gained samples (a USB
# sound-card pair, +230 ppm A->B).  The gate now probes +/-PROBE samples (N/8 =
# 4 ms, where the energy difference is ~1 % per 150 samples of offset),
# smooths the normalised difference, and moves the boundary by STEP samples
# whenever the estimate passes THRESH; HYST is no longer read.  Ceiling
# STEP/N = 1300 ppm.  Measured digitally CRC-clean at 0 and +/-150/230/300 ppm
# on 87 and 53 characters.  Raise THRESH if
# a clean, centred signal is ever seen dithering; lower it if a real card pair
# beyond 300 ppm turns up.
IFKP_RX_TIMING_GATE_PROBE = 384
IFKP_RX_TIMING_GATE_STEP = 4
IFKP_RX_TIMING_GATE_THRESH = 0.006
# v129: one-shot symbol-boundary alignment right after acquisition.  The
# acquisition search lands on a coarse grid and handed the gate a window
# 1150-1210 samples (37 %) EARLY; the v128 gate pulled that in over ~120
# symbols, but the DBPSK callsign-signature overlay fits ONE timing offset
# from the header symbols - received while the window was still moving - so
# the signature decoded 0 of 60 attempts.  With the boundary
# placed once (summed dominant-tone energy over the next SYMBOLS windows,
# about 120 matched-filter passes) the gate only tracks drift and the
# signature's offset is constant.  False = hand over as before (gate pulls in).
IFKP_RX_ACQ_FINE_ALIGN = True
IFKP_RX_ACQ_FINE_ALIGN_SYMBOLS = 12
# RX robustness: the streaming "live preview" re-runs a FULL Viterbi decode
# of the whole captured-so-far symbol run every few symbols.  On long frames
# that O(N^2) cost made the RX worker fall behind real time, overflowing the
# audio queue and DROPPING blocks — and a single dropped block is one lost
# symbol, which shifts every later symbol and fails CRC.  Two guards:
#  * a dedicated, deeper IFKP audio queue (isolated from the shared one), and
#  * a wall-clock throttle so the preview decode runs at most this often.
# v99 removed that preview entirely (dots only until frame end); v160 brings
# it back INCREMENTAL: every 45-symbol FEC block is decoded once, when it is
# complete (~2.9 s, 3 chars), never again - constant cost per block, no growth
# with the frame, so the O(N^2) audio-loss mechanism above is gone at the
# source.  The text is tentative (no CRC yet) and shown in blue; the
# CRC-checked frame replaces it at frame end, a frame that fails keeps its
# blue text.  The audio-queue depth is still active.  IFKP_PREVIEW_ENABLE =
# False restores the v99-v159 dots-only reception.
IFKP_AUDIO_QUEUE_MAX_BLOCKS = 600       # ~38 s of 64 ms blocks (was 300; real-radio
                                        # CPU-contention bursts dropped ~490 blocks
                                        # past a 300-deep queue -> corrupted frames)
IFKP_PREVIEW_ENABLE = True
# (IFKP_PREVIEW_MIN_INTERVAL_S, the v73-v159 wall-clock cap on the preview
# rate, is retired in v160: a block is decoded once, nothing to rate-limit.)
# Acquisition search-window width (in samples).  The original modem only
# scanned the first symbol-period (N) of the buffer per attempt, which
# meant a continuous transmission whose preamble landed mid-stream could
# never be acquired at the correct offset (the modem would commit to the
# first marginal score it saw at offset ≤ N, missing the real preamble
# elsewhere in the buffer).  Widening this lets a single acquisition
# attempt evaluate ~1 second of audio and pick the GLOBAL best preamble
# match — typically the real one for off-grid transmissions.  Keep it at
# (or above) IFKP_PREAMBLE_LEN * N so the entire preamble fits.
IFKP_ACQ_SEARCH_WINDOW_SAMPLES = 48000  # 1 second at 48 kHz
# Secondary, more permissive tone-confidence threshold.  When the PSK
# fallback fails at the primary threshold, it retries automatically with
# this looser one — fewer symbols become erasures, so more raw soft
# evidence is fed to the Viterbi decoder.  Set to 0.0 to disable the
# retry, or to a value ≥ IFKP_PSK_MIN_TONE_CONF to skip it as a no-op.
IFKP_PSK_MIN_TONE_CONF_FALLBACK = 0.15
IFKP_PSK_BADGE_HOLD_S = 10.0
# Hold time (seconds) for the GUI badge that flags frames decoded only
# via the MFSK relaxed (printable-extraction) path — i.e., text shown
# without a CRC validation.  Lets the operator know when the last
# message should be viewed with caution.
IFKP_RELAXED_BADGE_HOLD_S = 10.0
IFKP_PSK_PRESETS = {
    "VIT_P34":  ("fec_viterbi_punctured",     None,              {"rate_num": 3, "rate_den": 4}),
    "VIT_P56":  ("fec_viterbi_punctured",     None,              {"rate_num": 5, "rate_den": 6}),
    "VIT_P78":  ("fec_viterbi_punctured",     None,              {"rate_num": 7, "rate_den": 8}),
    "RAW":      (None,                        None,              {}),
    "GOLAY":    ("fec_golay",                 "GolayFecHandler", {"repeat_blocks": 1}),
    "RS":       ("fec_rs",                    "RSFecHandler",    {}),
}

# Audio / buffering
AUDIO_QUEUE_MAX_BLOCKS = 50
AUDIO_INPUT_LATENCY = "high"
# Longest receive-callback gap _audio_cb_health() still calls a stall. Above
# this the stream was closed and reopened (a mode stopped and restarted in the
# same session), not starved, and reporting it drowns the real stalls: a
# VGR4FSK sweep logged 32 s, 37 s, 44 s, 69 s and 566 s gaps that
# every one matched a transmission to the second. Real starvation on the test PC
# is 60-100 ms, so the limit is two orders of magnitude clear of it.
AUDIO_CB_GAP_MAX_S = 5.0
# How often _audio_cb_health() publishes the exact input-overflow total per
# tag. The per-overflow lines are throttled (#1-#5, then every 20th), so a log
# ending at "#100" says only "between 100 and 119" - and a station killed on
# timeout writes no closing line at all. One line per interval, only when the
# count changed; a killed log's total is at most one interval stale.
AUDIO_CB_SUMMARY_S = 30.0
# Modes whose receive input is captured in rt_capture's own process instead of
# an sd.InputStream in the station process (v125 VGR4FSK, v126 shared opener
# RadioTerminalGui._open_input).  Measured: the in-process PortAudio callback
# waits 100-600 ms for the interpreter lock whenever two or three station
# threads are CPU-bound (RSID worker + Tk loop + the RX worker's decode steps),
# PortAudio holds ~100 ms, and the rest is "input overflow - AUDIO WAS LOST".
# The capture process has no competing threads and buffers 30 s.
# Comma-separated mode names in a string, so --config-set can change it:
# --config-set AUDIO_CAPTURE_PROCESS_MODES= gives every mode the old
# in-process stream (the reference path).
#
# Per mode (start/stop and, where named, the TX pause/resume go through the
# opener; each <MODE>_audio_callback takes now=):
#   VGR4FSK   v125.
#   IFKP      v127; keeps its input open while it transmits (the callback
#             discards), no pause/resume.
#   CSS       v132; start/stop + pause/resume.
#   BS        v135 (BitSchreiber); start/stop + pause/resume, 13440-sample
#             blocks.
#   FHSS      v136; also covers FHSS8 (same FHSS_audio_stream and modem
#             instance); start/stop + pause/resume, 3072-sample blocks.
#   RTTY      v137; start/stop + pause/resume; the child runs at
#             RTTY_SAMPLE_RATE 44100 with 882-sample blocks (the only mode
#             not at 48000 - rt_capture takes the rate it is given).
#   OLIVIA    v139; start/stop + pause/resume; 48000 with 3072-sample blocks
#             (OLIVIA_SAMPLE_RATE / OLIVIA_BAUD_RATE * AUDIO_BLOCK_SYMBOLS).
#   RGHF      v142 (Rattlegram-HF); like IFKP it keeps its input open while
#             it transmits, no pause/resume; RGHF_SAMPLE_RATE 48000 with
#             8640-sample blocks (RGHFModem.samples_per_symbol).
#   LIGHTFHSS v143; start/stop + pause/resume; LIGHTFHSS_SAMPLE_RATE 48000
#             with 960-sample blocks (int(sr * 0.02), 20 ms - the modem's
#             4096-sample ring breaks on larger blocks).
#   SCAMP     v144; the one full-duplex mode.  Its AudioDuplexEngine
#             (scamp_modem.py, untouched) decodes INSIDE the audio callback
#             and feeds TX from the same callback.  With SCAMP named here,
#             start_modem builds the engine's own split-stream shape by hand:
#             the output stays an in-process sd.OutputStream on
#             engine._out_callback, the input comes from rt_capture's process
#             through the opener with SCAMP_audio_callback (health clock, then
#             engine._in_callback - wav tap, RSID feed, decode gated on
#             tx_running); stop_modem releases the input through the opener
#             before engine.stop().  No pause/resume (full duplex).  An empty
#             list keeps engine.start(cfg) - the duplex sd.Stream, or the
#             -9993 split fallback - exactly as before.  48000 with
#             1536-sample blocks (AudioConfig.blocksize).
#   WINTOR    v145; the ARQ family - WinTOR, WinTOR-FEC and Rattlegram-HF-ARQ -
#             under this one tag: one set of workers (start_wintor /
#             stop_wintor / WINTOR_audio_callback) serves all three, so one
#             name moves them together.  Start/stop only - the family keeps
#             its input open while it transmits (the callback drops the blocks
#             on WINTOR_transmitting / WINTOR_rx_mute_until), no pause/resume;
#             the persistent TX output stream stays in-process.  48000 with
#             960-sample (20 ms) blocks.
#
# Clock tolerance, measured digitally with the audio resampled by +-ppm between
# the stations: every receiver above reads 20 and 48 chars at +-500 ppm, most
# also at +-1000 / +-2000 ppm, and they fail at +-20000 ppm (so the sweep can
# see a broken receiver).  In the scripted ARQ QSO, Rattlegram-HF-ARQ and
# WinTOR-FEC are byte-exact at every offset tried; plain WinTOR completes the
# QSO but its 16-bit frame check let a corrupted frame through at +230, +400
# and +500 ppm - a receiver property of the plain WinTOR format, not of the
# input path.  A pair of USB sound cards can differ by ~200-250 ppm; the IFKP
# timing gate (v128, IFKP_RX_TIMING_GATE_PROBE/STEP/THRESH) and the CSS
# preamble-measured cursor correction (v133, CSS_SFO_MAX_PPM) were added so
# those receivers follow such a mismatch.  Every other mode keeps the
# in-process stream until it is moved deliberately.
AUDIO_CAPTURE_PROCESS_MODES = "VGR4FSK,IFKP,CSS,BS,FHSS,RTTY,OLIVIA,RGHF,LIGHTFHSS,SCAMP,WINTOR"
OLIVIA_RESAMPLE_CHUNK_8K = 4096
QUEUE_GET_TIMEOUT_S = 0.1

# RX sync / AFC / squelch
MIN_SYNC_SCORE = 0.04
BLIND_CFO_ENABLE = True
BLIND_CFO_SAMPLES_NEEDED = 48000
AFC_ENABLE = True
AFC_MAX_HZ = 20.0
AFC_MIN_SYNC_SCORE = MIN_SYNC_SCORE
AFC_MIN_QUALITY = 0.10
AFC_SMOOTHING = 0.7
SCAN_STEP = 6
SQUELCH_THRESHOLD = 0.0001
SQUELCH_MODE = "HYBRID"
SQUELCH_CORR_THRESHOLD = 0.12
SQUELCH_CORR_MIN_CONF = 0.35
SQUELCH_PEAK_RATIO = 1.07
SQUELCH_PEAK_RATIO_RX = 1.02
DEBUG_RX_EVENTS = False
MAX_SILENCE_WAIT = 200
MAX_SILENCE_RECEIVE = 300
RX_GRACE_SYMBOLS = 12
RX_EVENT_LOG_PERSIST = False
INTERLEAVE_DEPTH = 32

# Timing / framing constraints
TIMING_ENABLE = True
TIMING_SEARCH_SAMPLES = 24
TIMING_MIN_CORR = 0.03
TIMING_MIN_CONF = 0.15
MODEM_MAX_LEN_FIELD = 100
RX_HEADER_QUEUE_KEEP_SYMBOLS = 60

# TX helper tones / CW
TX_VIS_TONE_DURATION_S = 0.5
TX_VIS_RAMP_S = 0.05
TX_VIS_SILENCE_AFTER_S = 0.2
PILOT_FREQ = 0.0
PILOT_DURATION = 0.0
PILOT_RAMP_MAX_S = 0.02
CW_DEFAULT_WPM = 20
CW_RAMP_S = 0.005
CW_PRE_SILENCE_S = 0.5
CW_POST_SILENCE_S = 0.2

POST_TX_RX_MUTE = 0.15

# FEC tuning
FEC_TYPE_RS = "RS"
FEC_DEEP_FAST_INTERLEAVE_DEPTH = 4
FEC_DEEP_INTERLEAVE_DEPTH = 8
FEC_BCH_INTERLEAVE_DEPTH = 3
FEC_BCH_REPEAT_BLOCKS = 2
FEC_ADAPTIVE_ENABLED = True
FEC_SNR_THRESHOLD_WEAK = 10.0
FEC_SNR_THRESHOLD_STRONG = 20.0
FEC_TURBO_ITERATIONS_WEAK = 10
FEC_TURBO_ITERATIONS_STRONG = None
FEC_LDPC_ITERATIONS_WEAK = 35
FEC_LDPC_ITERATIONS_STRONG = None
FEC_LDPC_LLR_SCALE_WEAK = 7.0
FEC_LDPC_LLR_SCALE_STRONG = None
FEC_VITERBI_LLR_SCALE_WEAK = 6.0
FEC_VITERBI_LLR_SCALE_STRONG = None
FEC_INTERLEAVE_DEPTH_WEAK = None
FEC_TURBO_ENHANCED_INTERLEAVE_DEPTH = 8

# Protocol bytes
MAX_TEXT_LEN = 400
PROTOCOL_PREAMBLE_REPEATS = 4
PROTOCOL_START_BYTE_RAW = 0xB4
PROTOCOL_START_BYTE_RS = 0xC5
PROTOCOL_CRC8_POLY = 0x07
PROTOCOL_CRC8_INIT = 0x00

# CAT/PTT defaults used by GUI
DEFAULT_CAT_BAUD = 19200
DEFAULT_CAT_ADDR_HEX = "7A"
DEFAULT_CAT_ADDR_INT = int(DEFAULT_CAT_ADDR_HEX, 16)
DEFAULT_PTT_BAUD = 19200
DEFAULT_PTT_LINE = "rts"

# FHSS classic (4-FSK, 21 channels, ~2 chars/sec)
FHSS_MODE_ENABLED = True
FHSS_SAMPLE_RATE = 48000
FHSS_NUM_CHANNELS = 21
FHSS_CHANNEL_SPACING = 100.0
FHSS_FIRST_CHANNEL_FREQ = 600.0
FHSS_NUM_TONES = 4
FHSS_SYMBOL_LEN = 3072
FHSS_HOP_SEED = 0x1234
FHSS_MAX_BUF_S = 90.0
# Longest stretch of audio one decode cycle may blind-scan (seconds). The
# blind-sync scan costs more wall time than the audio lasts, so an uncapped
# scan makes failed cycles slower than real time and the receiver falls
# behind; skipped audio is still covered by the per-cycle beacon scan.
FHSS_BLIND_SCAN_MAX_S = 20.0
FHSS_BEACON_LEN = 24
FHSS_BEACON_NUM_CHANNELS = 3
FHSS_BEACON_MIN_RUN = 5
FHSS_BEACON_ENERGY_THRESHOLD = 0.05
FHSS_SYNC_BEACON_THR = 0.10
FHSS_RX_SYNC_HOLD_S = 8.0
FHSS_RX_AGC_ENABLE = True
FHSS_RX_AGC_TARGET_RMS = 0.12
FHSS_RX_AGC_MAX_GAIN = 40.0
FHSS_RX_WHILE_TX = False
FHSS_RX_STREAM_RELEASE_SETTLE_S = 0.12
FHSS_DECODE_INTERVAL_BLOCKS = 6
FHSS_DECODE_COOLDOWN_S = 0.5
FHSS_TX_VOLUME = 0.8
FHSS_BLIND_SYNC_ENABLE = True
FHSS_TX_REPEAT = 1
FHSS_TX_REPEAT_GAP_S = 0.35
FHSS_RELEASE_RX_STREAM_DURING_TX = True
# v136: FHSS (and FHSS8, same stream and queue) gets the VGR4FSK/IFKP/BS deep
# RX queue with a logged drop counter.  It sat on the shared
# AUDIO_QUEUE_MAX_BLOCKS (50 blocks, ~3.2 s) with a silent drop-oldest - the
# measured frame-killer - so "0 queue drops" could not be read
# from an FHSS log.  600 blocks of 3072 samples = ~38 s at 48 kHz.
FHSS_AUDIO_QUEUE_MAX_BLOCKS = 600
FHSS_RS_OUTER_ENABLE = True
FHSS_RS_OUTER_NSYM = 4
FHSS_RS_OUTER_BLOCK_K = 16
FHSS_HEADER_REPEAT = 3
FHSS_SOFT_LLR_ENABLE = True
FHSS_MIN_DECODE_CONFIDENCE = 0.25
# Widest carrier frequency offset (Hz) the receiver searches: the raw beacon
# CFO estimate is trusted up to this value, and the beacon CFO sweep and the
# blind-sync trial list cover the same window in 5 Hz steps. Real rigs sit
# farther apart than the old hardcoded +/-8 Hz assumption: an fhss8
# run measured a true -10.4 Hz dial offset A->B, the +/-8 Hz
# clamp discarded the correct estimate, and the receiver never locked on a
# clean, strong frame (the same capture decoded offline at the measured CFO
# with avg confidence 0.79). Shared by FHSS and FHSS8. Since v118 an RSID
# frequency measurement, when one arrives, re-centres the trial list and the
# beacon plausibility window on the measured offset (set_cfo_hint in
# fhss_modem.py); the half-width below is unchanged and applies around that
# centre.
FHSS_RX_MAX_CFO_HZ = 16.0
# How long the data carrier may be gone before a frame the receiver is still
# waiting for is written off as a bogus header. A flat 90 s
# wait was replaced by one bounded by the length the header announced — right for
# an honest header and useless against a dishonest one: measured live, a
# 53-character transmission (326 symbols) was read at a swept CFO as 9471 and
# then 11063 symbols, bought itself a 727 s wait, and stalled the QSO for
# eleven minutes while the peer had long since stopped transmitting. The
# announced length cannot police itself, so the carrier does. 45 s is far
# longer than any gap inside a real FHSS transmission - the transmitter hops
# continuously - and a 45 s dropout on the air has lost the frame anyway.
FHSS_PENDING_CARRIER_GONE_SEC = 45.0

# FHSS interference robustness
FHSS_ERASURE_CONF_THRESHOLD = 0.08
FHSS_LLR_RELIABILITY_SCALE = True
FHSS_LLR_NOMINAL_CONF = 0.50
FHSS_INTERFERENCE_DETECT_ENABLE = True
FHSS_INTERFERENCE_RATIO_THRESHOLD = 3.0

# FHSS8 turbo (8-FSK, 13 channels, ~3 chars/sec — 33% faster)
FHSS8_NUM_CHANNELS = 13
FHSS8_CHANNEL_SPACING = 160.0
FHSS8_FIRST_CHANNEL_FREQ = 640.0
FHSS8_NUM_TONES = 8
FHSS8_SYMBOL_LEN = 3072
FHSS8_BEACON_MIN_RUN = 3
FHSS8_HEADER_REPEAT = 3
FHSS8_MIN_DECODE_CONFIDENCE = 0.25

# VGR4FSK — 4-FSK with triple FEC (Viterbi + Golay + Reed-Solomon), 50 baud
VGR4FSK_MODE_ENABLED = True
VGR4FSK_SAMPLE_RATE = 48000
VGR4FSK_BAUD_RATE = 50
VGR4FSK_CENTER_FREQ = 1500.0
VGR4FSK_TONE_SPACING = 150.0
VGR4FSK_ILV_BLOCK = 64
VGR4FSK_TX_VOLUME = 0.8
VGR4FSK_AMP_0 = 0.7
VGR4FSK_AMP_1 = 1.0
VGR4FSK_PHASE_0 = 0.0
VGR4FSK_PHASE_1 = 3.141592653589793
VGR4FSK_SYNC_PREAMBLE = [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0]
VGR4FSK_SYNC_WORD = [1, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 1, 0, 1, 1, 1]
VGR4FSK_THRESHOLD = 0.02
# End-of-signal (EOS) after a weak signal, v130.  While locked the receiver
# counts a symbol as silent when its 4-tone energy sum is below a fraction
# of the running mean energy since lock; the reception ends after
# VGR4FSK_SILENCE_TIMEOUT silent symbols in a row (50 symbols = 1 s).  On
# the air (A=DI, B plain at 1/255 W, 4 dB weaker than an earlier
# run) that failed: with the mean taking every symbol, the band noise
# after B stopped pulled the threshold from 3.6 down to 0.95 over 120 s,
# silence never counted, and the 120 s no-text guard ended the frame on 6000
# dibits of noise.  Measured offline (32 receptions from 14 recordings and
# 60 Watterson poor/harsh trials at -6/-3/0 dB with the channel noise
# CONTINUING 40 s after the sender stops - the repository tests padded with
# digital zeros, which is why this never showed): the old rule (15 %, mean
# over all symbols, 25 symbols) ended 4 of 60 fading trials correctly, 53
# never saw an EOS within 40 s and 3 ended early; at -6..0 dB the noise
# energy is 40-63 % of the signal's, so no energy fraction alone can work
# there.  The rule now: fraction 0.30 of a mean FROZEN to signal-like
# symbols (energy >= 50 % of the mean so far); 100 silent symbols (2 s) for
# the timeout and for the stall rules (which needed 10 - with the higher
# fraction that ended 24-30 of 60 long-message trials early); and a demod-
# confidence fallback: an EMA over 50 symbols below max(0.45, 0.38 + 0.4 x
# (mean confidence of the signal-like symbols - 0.38)) counts as silence
# (0.38 = the measured confidence of 4-tone noise, SNR-independent).  Result:
# 59 of 60 fading trials (the one miss fails under every rule = sensitivity),
# 0 early, 0 missing; 18/18 at +3/+6/+10 dB; plain-variant 18/18; recordings
# 32/32 including the failed one (EOS 2.0 s after B stopped, 'JEG MOTTAR'
# CRC OK).  Cost: the EOS comes 2.0-3.2 s after the sender stops instead of
# 0.2-0.5 s.
VGR4FSK_SILENCE_TIMEOUT = 100
VGR4FSK_EOS_SIGNAL_FRAC = 0.30
VGR4FSK_EOS_FREEZE_AVG = True
VGR4FSK_EOS_MIN_SILENCE_SYMBOLS = 100
VGR4FSK_EOS_CONF_EMA_N = 50
VGR4FSK_EOS_CONF_FLOOR = 0.45
VGR4FSK_EOS_CONF_FLOOR_ADAPT = True
VGR4FSK_MIN_DATA_SYMBOLS = 50
VGR4FSK_DEMOD_CONF_FLOOR = 0.05
VGR4FSK_DEMOD_CONF_CEIL = 1.0
VGR4FSK_VITERBI_REENC_MIN_RATIO = 0.55
VGR4FSK_AGC_ENABLED = True
VGR4FSK_AGC_NOISE_WINDOW = 200
VGR4FSK_AGC_MULTIPLIER = 4.0
VGR4FSK_AGC_MIN_SAMPLES = 30
VGR4FSK_BP_ENABLED = True
VGR4FSK_BP_ORDER = 4
VGR4FSK_BP_MARGIN_HZ = 100.0
VGR4FSK_FFT_SYNC_ENABLED = True
VGR4FSK_FFT_SYNC_MIN_MATCH = 16
VGR4FSK_FFT_SYNC_FALLBACK_MATCH = 15
# Minimum agreement between the bits preceding a sync-word match and the
# alternating preamble, before any lock type may fire.  The sync word
# alone is not enough evidence: with eight phase hypotheses at 50 symbols/s a
# 15-16/16 sync match walks out of plain noise every few minutes, and the
# RSID burst before every transmission is a real in-band signal the energy
# gate cannot reject.  Measured live: B locked match=15/16
# conf=0.392 energy=3.32 on the RSID sweep four seconds before the real
# preamble, which then passed unseen into the dead lock and the message was
# lost; A locked 16/16 on bare noise four times in the same run.  The
# preamble rides the same two outer tones as the sync word, so a signal that
# meets the 15/16 sync gate clears 13/16 preamble bits with room to spare,
# while junk has to beat both gates at once (~100x fewer false locks).
VGR4FSK_SYNC_PREAMBLE_MIN_MATCH = 13
# Combined-evidence floor over sync-word match PLUS preamble match.
# Passing each gate at its own minimum is not the same as being a real
# preamble: measured live, B locked on the rising front of A's call
# at exactly the per-gate minima - match=15/16 pre=13/16 (sum 28, conf 0.355,
# energy 3.23) - and the real preamble then passed unseen into the dead lock;
# the whole call was eaten and the QSO died.  Every one of the 62 healthy
# locks across the live sweeps read 16/16 + 16/16 (sum 32, energy
# 25-182).  Confidence and energy cannot arbitrate this: healthy locks go as
# low as conf 0.384, and an absolute energy floor would reject genuinely weak
# signals the FEC could still decode.  30 sits two bits above the observed
# junk and two below every observed real lock.  28 restores the previous
# behaviour (the individual gates alone).
VGR4FSK_SYNC_MIN_TOTAL_MATCH = 30
VGR4FSK_HIGH_CONF_SYNC_NOSYNC_COUNT = 8
# Parallel sub-symbol phases for the unlocked sync search.  The search
# correlates 16 hard bits, and at a skewed sampling phase the matched-filter
# energy splits between neighbouring symbols: measured on three captures
# from a live sweep, the best match then stops at 14 of 16 against a
# requirement of 15 and a healthy signal never locks - the same capture
# decoded perfectly from 3 of 16 replay phases and not at all from the rest.
# 8 hypotheses an eighth of a symbol apart cap the skew at a sixteenth of a
# symbol.  1 restores the single-phase search.
VGR4FSK_SYNC_PHASE_HYPOTHESES = 8
VGR4FSK_SQUELCH_ENABLED = True
VGR4FSK_SQUELCH_MIN_CONFIDENCE = 0.40
VGR4FSK_SQUELCH_VITERBI_MIN_RATIO = 0.62
VGR4FSK_SQUELCH_RS_MAX_FAIL_RATIO = 0.50
# RX queue depth for VGR4FSK, in sound-card blocks.  The shared
# AUDIO_QUEUE_MAX_BLOCKS is shallow enough to drop a block when the RX worker
# briefly lags, and for this mode one dropped block is one lost symbol, which
# displaces every symbol after it - the whole rest of the message stops
# decoding.  IFKP has its own deeper queue for exactly this reason.
VGR4FSK_AUDIO_QUEUE_MAX_BLOCKS = 600
# How many Viterbi blocks the decoder remembers. The FEC round decodes
# the WHOLE accumulated message every 500 dibits, so a 611-character reception
# decodes its first block 180 times: measured, the last round cost 0.99 s, of
# which 0.86 s was Viterbi over 812 blocks that had not changed since the round
# before. That does not merely waste CPU, it LOSES AUDIO - PortAudio holds
# 0.040 s of input here and cannot be configured past 0.100 s, so a round that
# long makes the driver discard input, and ten lost symbols displace every
# symbol after them. Memoising the block decode brings a repeat round to
# 0.046 s. 4096 blocks is about 3000 characters of message; the entries are
# keyed on block CONTENTS, so a stale one is a miss and never a wrong answer.
VGR4FSK_VITERBI_BLOCK_CACHE = 4096
# How many Golay chunks the decoder remembers. Same disease one stage
# down: once the Viterbi stage was memoised, the Golay stage became the
# round's cost. Profiled on a failed live capture:
# 127.7 s of a 209 s replay in Golay decode, 83.9 s of it in the pure-Python
# 4096-codeword fallback search (~8 ms a call, 10404 calls); worst single
# round 0.459 s against the 0.020 s of input the sound card holds. The modem
# calls decode_chunk without conf, so the result is a pure function of the
# chunk's 24 bits. Memoised, the same replay costs 6.9 s of FEC with a worst
# round of 0.089 s (95 % hit rate). 4096 chunks is about 3000 characters of
# message, the same reach as the Viterbi cache; keyed on the chunk's own bits,
# so a stale entry is a miss and never a wrong answer.
VGR4FSK_GOLAY_CHUNK_CACHE = 4096
VGR4FSK_SQUELCH_MIN_PRINTABLE_RATIO = 0.80
VGR4FSK_DOT_EVERY_SYMBOLS = 20
VGR4FSK_DECODE_TRY_EVERY_SYMBOLS = 50
VGR4FSK_LOCK_SILENCE_END_MIN_LOCK_SEC = 2.5
VGR4FSK_LOCK_NO_NEW_TEXT_SEC = 8.0
VGR4FSK_LOCK_MIN_AGE_FOR_TEXT_STALL_SEC = 10.0
VGR4FSK_LOCK_MIN_AGE_FOR_NO_TEXT_SEC = 15.0
# Hard ceiling for a lock that has NEVER produced a character. The
# silence-based guards cannot end such a lock when the AGC holds post-signal
# noise above the silence threshold (measured live: energy 2.29 against
# thr 0.71 for 1010 s), and the absolute text-stall guard only covers locks
# that produced text at least once. Progressive decode runs at least every
# 10 s, so 120 s is 12+ consecutive barren rounds - a hopeless lock, ended so
# the receiver can sync on the next transmission instead of grinding a
# growing garbage buffer across every frame offset until the FEC rounds
# starve the audio callback.
VGR4FSK_LOCK_NO_TEXT_ABS_SEC = 120.0
# Input-stream latency for VGR4FSK only (a numeric trial was REVERTED).
# The theory - a numeric latency of 1.0 buys 0.100 s of driver buffering
# and therefore 0.100 s of stall headroom - was disproved by a sweep
# (1/5 against the previous 4/5) and by a cadence test on the test PC:
# the driver delivers input in BURSTS equal to the buffer size at EVERY
# setting ('high' -> one burst per 0.040 s, 0.5 -> 0.080 s, 1.0 -> 0.100 s),
# so a bigger buffer buys longer delivery intervals, not headroom.  Under
# 1.0 the recorded audio provably lost samples at >100 ms callback gaps with
# NO PortAudio overflow flag (in one run the wav timing stepped at the exact gap moments,
# decode garbage from that byte on).  No latency setting removes the stalls;
# mid-reception slips are now repaired after the fact instead (see
# VGR4FSK_SLIP_REPAIR_ENABLED below).
VGR4FSK_AUDIO_INPUT_LATENCY = "high"
# Slip repair.  A mid-reception audio stall drops samples silently and
# shifts every later symbol against the frame grid: demod confidence stays
# high (the tones are still clean) but every RS block after the slip fails,
# and the tail of the message decodes as garbage - that is how a 611-char
# reception died at 83 % and 37 % (two runs) with zero overflow
# flags.  At end-of-signal, when the full decode still fails its CRC, the
# receiver now looks for the first run of failed RS blocks, and retries the
# decode with 1-3 dibits inserted or deleted near the matching stream
# position; the alignment that repairs the most RS blocks wins.  Verified on
# two captured failed receptions (both tails recover, including the QSO
# trigger phrase).  Runs ONLY at end-of-signal on a failed decode, so the
# clean path costs nothing.  The budget caps the search below the RX audio
# queue depth (12 s) so a worst-case repair cannot overflow it.
VGR4FSK_SLIP_REPAIR_ENABLED = True
VGR4FSK_SLIP_REPAIR_BUDGET_S = 10.0
VGR4FSK_SLIP_REPAIR_MAX_SLIPS = 3
# How long a reception that HAS produced text may go without new text while
# the carrier is still present, before end-of-signal is forced (the modem
# default is 120 s).  An early slip trips the RS squelch, progressive text
# freezes, and 120 s later the old cap ended the reception mid-transmission:
# that is how the second run kept only 37 % - the decode was cut at 420 s
# of a 530 s transmission, and the repairable tail was never captured.  With
# slip repair in place the tail is worth waiting for, so wait out the
# carrier: 600 s outlasts the longest scripted transmission (540 s) with
# margin, while a genuinely hopeless lock still ends well inside the QSO
# timeout.  Silence-based EOS is untouched - a real end of transmission
# still ends the reception within a second.
VGR4FSK_CARRIER_STALL_SEC = 600.0
# Stream markers.  Slip repair (above) finds a mid-reception sample
# slip by trial and error at end-of-signal; the markers LOCATE it instead,
# live.  The transmitter inserts a fixed 16-dibit resync pattern (the
# bitwise complement of the sync word, on the same two outer tones) after
# every VGR4FSK_MARKER_INTERVAL_DIBITS data dibits: 500 dibits = one
# marker per 10 s of air time, costing 16/516 = 3.1 % throughput.  The
# receiver re-finds each marker within +/-VGR4FSK_MARKER_SEARCH_WINDOW
# dibits of its expected position (16 dibits = 0.32 s of drift per
# segment, above the 0.2 s stalls measured live) and accepts
# it at VGR4FSK_MARKER_MIN_MATCH of 16 symbols (13 tolerates 3 noise
# hits; a random-data false match at 13+ is ~4e-6 per position).  A
# marker found off its expected position measures exactly how many
# symbols an audio stall dropped, and the counting is corrected there -
# progressive text keeps flowing after a slip, and the damage is bounded
# to one 10 s segment, which slip repair can then fix at EOS.  NOT
# backward compatible on TX (a receiver without marker support sees the markers as
# data); the RX side auto-detects markerless receptions and decodes them
# unchanged, so old recordings and peers still work.
VGR4FSK_STREAM_MARKERS_ENABLED = True
VGR4FSK_MARKER_INTERVAL_DIBITS = 500
VGR4FSK_MARKER_SEARCH_WINDOW = 16
VGR4FSK_MARKER_MIN_MATCH = 13
VGR4FSK_RX_SYNC_HOLD_S = 8.0
VGR4FSK_RELEASE_RX_STREAM_DURING_TX = True
# Deep-interleave variant "DI" (v123), OPT-IN, own RSID code 811; the
# default "VGR" is the unchanged air format.  Measured offline:
# on the Watterson "poor" ladder the plain mode decodes 15/15 down to -2 dB,
# 13/15 at -4, 8/15 at -6 and 0/15 at -8 dB (3 kHz ref).  Every failure is
# a CRC fail after a healthy lock: raw symbol errors are 13-19 % at -6 dB in
# EVERY trial, pass or fail, and they come in fade bursts of 4-10 symbols
# (up to 19 wrong of 32 in one plain interleaver block).  The plain 64-bit
# depth-8 interleaver spans exactly ONE 60-bit terminated Viterbi block
# (0.6 s of air), so one fade longer than ~0.3 s wipes a whole Viterbi
# block, its 3 zero bytes exceed RS(8,4)'s 2-byte limit and the frame dies -
# pass/fail at the knee is decided by where one fade lands, not by SNR.
# "DI" interleaves DI_ILV_BLOCK-bit blocks (2048 = 20 s of air) with
# DI_ILV_DEPTH rows, and the final partial block with a permutation of its
# own length, so one fade is spread over ~32 Viterbi blocks instead of one.
# Air-format change -> variant + RSID: A and B must agree (the RSID switches
# the peer, same route as RTTY/CSS: fec_config_attr).  Cost: progressive
# text appears per completed block (20 s) instead of every second; airtime
# and CPU unchanged.  The receiver does not know the message length when
# the last, partial block arrives (trailing noise symbols are counted after
# the sender stops: 26 live, ~180 in the offline harness), so at end-of-
# signal it tries every multiple of 64 bits within DI_EOS_TAIL_SEARCH_BITS
# below the received length and keeps the alignment that passes CRC, else
# the one with the most RS blocks OK.  Config-only hypothesis test
# (VGR4FSK_ILV_BLOCK=2048, depth 8, tail unprotected): 12/15 vs 8/15 at
# poor/-6 dB - a direction, not a proof; the step-7 proof is in the v123
# changelog entry.
VGR4FSK_FEC_VARIANT = "VGR"
VGR4FSK_DI_ILV_BLOCK = 2048
VGR4FSK_DI_ILV_DEPTH = 32
# 1024 since v130 (was 512): the EOS now comes 2-3 s after the sender stops
# (100-150 trailing noise symbols = 200-300 bits), and a 512-bit window fails
# once the delay passes ~6-8 s while 1024 still rescues 8-10 s (9/9
# vs 0/6).  Cost: up to 16 FEC attempts at EOS instead of 8,
# and only while the CRC keeps failing.
VGR4FSK_DI_EOS_TAIL_SEARCH_BITS = 1024

# RTTY — Baudot FSK with AM-FEC (RS / Viterbi / DUAL), 45.45 baud
RTTY_MODE_ENABLED = True
RTTY_SAMPLE_RATE = 44100
RTTY_BAUD = 45.45
RTTY_MARK_FREQ = 1585.0
RTTY_SPACE_FREQ = 1415.0
RTTY_AM_DEPTH = 0.25
RTTY_AM_DEPTH_DUAL = 0.25
RTTY_TX_VOLUME = 0.8
RTTY_TX_PREAMBLE_S = 1.2
RTTY_TX_POSTAMBLE_S = 0.4
# TX only: FIGS again before a figure that follows a space in figures, so receivers with "unshift on space"
# (fldigi) show '599 599', not '599 TOO'. VITERBI keeps today's payload unless RTTY_TX_FIGS_AFTER_SPACE_VITERBI
# (more character errors with VITERBI on the channel bench, seeds 11-30, 25.10.2026)
RTTY_TX_FIGS_AFTER_SPACE = True
RTTY_TX_FIGS_AFTER_SPACE_VITERBI = False
# v164: RTTY gets the FHSS v136 receive queue - 600 blocks of 20 ms (12 s at
# 44.1 kHz) instead of the hard-coded queue.Queue(maxsize=200) (4 s) with a
# silent drop; the callback now counts and logs every dropped block.
RTTY_AUDIO_QUEUE_MAX_BLOCKS = 600
RTTY_FEC_MODE = "DUAL"
RTTY_DUAL_INTERLEAVE_DEPTH = 8
RTTY_AM_ADAPTIVE_REF_WINDOW = 5
RTTY_LOCK_VALID_NEEDED = 3
RTTY_UNLOCK_INVALID_NEEDED = 6
RTTY_NO_CHAR_TIMEOUT_STEPS = 80
RTTY_LOCKOUT_AFTER_DECODE_S = 1.0
RTTY_LOCKOUT_MIN_CHARS = 5
RTTY_STOP_BIT_BYPASS_FSK_THR = 0.85
RTTY_STOP_BIT_BYPASS_AMP_FRAC = 0.20
RTTY_RS_FSK_ERASURE_THR = 0.10
RTTY_RS_AM_ERASURE_THR = 0.30
RTTY_RS_MAX_ERASURES = 4
# How sure the FSK channel has to be about a character before the FEC is not allowed to
# overrule it. The two channels are not equals: FSK picks between two tones 170 Hz
# apart, while the FEC rides on a 25 % amplitude wiggle on those same tones, so the AM
# side fails first - and when it fails it can do so CONFIDENTLY, which neither the
# Viterbi metric nor the RS erasure list can detect. Below this confidence the FEC's
# correction stands, which is what the FEC is for. Raise it towards 1.0 if you see the
# FEC corrupting text that plain RTTY reads fine; lower it if the FEC is being blocked
# from making corrections it should be making. This is a receive-side tuning knob only
# and does not affect what is transmitted or interoperability.
RTTY_FEC_FSK_TRUST_CONF = 0.80
RTTY_NOISE_PROFILE_MIN_SAMPLES = 5
RTTY_NOISE_PROFILE_PERCENTILE = 25
RTTY_WIENER_FFT_SIZE = 1024
RTTY_WIENER_OVERLAP = 512
RTTY_WIENER_ALPHA = 3.0
RTTY_WIENER_BETA = 0.02
RTTY_DOT_EVERY_CHARS = 4
RTTY_RX_SYNC_HOLD_S = 8.0
RTTY_RELEASE_RX_STREAM_DURING_TX = True
# v138 RX acquisition gates (RX only; the transmitted signal and the FEC are unchanged):
#   RTTY_SQUELCH_DB            a candidate character's tone level (start bit + five data
#                              bits, energy per sample) must sit this far above the tracked
#                              idle tone level before it can count towards a lock
#   RTTY_SQUELCH_RISE_DB_S     how fast the tracked idle level may climb (a preamble or
#                              an RSID must not become the new floor); it falls fast
#   RTTY_LOCK_MIN_CONF         a scratchpad whose characters all read this confidently
#                              may lock without the one-frame spacing test
#   RTTY_LOCK_CONTIG_TOL_BITS  spacing tolerance of the lock chain, in bit times
RTTY_SQUELCH_DB = 9.0
RTTY_SQUELCH_RISE_DB_S = 3.0
RTTY_LOCK_MIN_CONF = 0.90
RTTY_LOCK_CONTIG_TOL_BITS = 0.35
# RX only: show a received LF as a line break, drop CR (FEC path unchanged)
RTTY_SHOW_LINE_BREAKS = True
# RX only, with line breaks on: a CR whose LF was lost is shown as a space, so two lines do not run together
RTTY_LONE_CR_AS_SPACE = True
# RX only, FEC: the FEC text replaces the FSK text at the message end only when the confirmed blocks x block length
# cover at least RTTY_FEC_PROVEN_COVER of the characters read, and the FEC text is at least RTTY_FEC_PROVEN_LEN x
# the FSK text; otherwise the FSK text stands (limits chosen on the channel bench, 21.10.2026)
RTTY_FEC_PROVEN_ONLY = True
RTTY_FEC_PROVEN_COVER = 0.0
RTTY_FEC_PROVEN_LEN = 0.2
# RX only, VITERBI: after the test above kept the FEC text, a character read with FSK confidence >=
# RTTY_FEC_FSK_TRUST_CONF that the ghost fix turned into LTRS keeps its code when the next FEC code is a real LTRS
# (the '1' in a call sign between LTRS pads; channel bench 22.10.2026)
RTTY_VITERBI_KEEP_FIGURE = True
# RX only, RS: where the ghost fix turned a character into a shift code, the RS decoder's code stands instead of the
# FSK code, so a last K/Q/V/X or 2/? before the LF and pad codes is not lost (with and without S2; bench s2rs,
# 27.10.2026)
RTTY_RS_GHOST_TO_FEC = True
# RX only, VITERBI: the same for the Viterbi decoder's code (bench gh, 27.10.2026). DUAL needs no switch: it does
# not put FSK codes back over its RS output
RTTY_VITERBI_GHOST_TO_FEC = True

# Waterfall
WATERFALL_CHUNK_SIZE = 2048
WATERFALL_FFT_SIZE = 16384
WATERFALL_HISTORY_LEN = 150
WATERFALL_F_MIN = 0
WATERFALL_F_MAX = 3000
WATERFALL_UPDATE_MS = 20

# RSID (Reed-Solomon IDentifier — fldigi-compatible)
RSID_ENABLED = False
RSID_AMPLITUDE = 0.8
RSID_WIDE_SEARCH = True
# RSID_HAMMING_RESOLUTION is the max Hamming distance (in tone-indices) that
# the RX matcher accepts when comparing an incoming 15-symbol burst against a
# known RSID code. 0 = perfect match required; higher = more lenient. With
# RS(15,3) the codes are designed for ≥7 error correction, so even 3-4 is
# safely below the noise floor at which false locks dominate. A tighter value
# (3) keeps the matcher out of the regime where many of the ~140 codes tie at
# the threshold — that tie zone is the main source of intermittent / wrong-mode
# detections. Raise toward 4 only if weak signals are being missed; lower if a
# specific RF environment produces spurious detections. This is a local RX-side
# preference, not a wire/protocol parameter — fully fldigi-interoperable.
# NOTE: if you raised this to work around missed detections in RTTY or
# LightFHSS, put it back to 3. Those two modes capture at 44100 Hz and the RSID
# decoder's resampler to 11025 Hz used to restart its read phase on every audio
# block, which broke up the symbol timeline and pushed good bursts to Hamming
# distance 3 or beyond. That is fixed in rsid.py, so a value above 3 now only
# buys false locks.
RSID_HAMMING_RESOLUTION = 3

# ---------------------------------------------------------------------------
# FEC descriptor registry — self-describing FEC IDENTITY
#
# One place that says, for each FEC family, its (module, class) and a human label.
# This is FEC IDENTITY only: the (module, class) is the same for every mode that uses
# the FEC (verified — no mode-dependent module/class), so it belongs here rather than
# being repeated in each `<MODE>_FEC_PRESETS`. Per-mode TUNING (kwargs) stays on the
# mode (it differs per mode), and the RSID code stays on the mode card's `fec_variants`
# (it is the A<->B interop contract and must be reviewed, not auto-assigned).
#
# Adding a FEC family: add one entry here (plus the module in fec_api `_FEC_MODULE_NAMES`
# + the .spec hiddenimports — kept manual on purpose so PyInstaller can trace it).
# CONSUMER: OLIVIA_FEC_PRESETS is BUILT from this table below (Olivia carries the
# full pluggable FEC family); a new FEC added here + given Olivia kwargs auto-joins Olivia.
# The built presets reproduce the old explicit
# `<MODE>_FEC_PRESETS` (module, class, kwargs) exactly.
#
# `label` is a display string (not yet consumed; refined when the menu reads it).
FEC_DESCRIPTORS = {
    "WALSH":     {"label": "Walsh-Hadamard", "module": "fec_walsh", "class": "WalshFecHandler"},
    "RS":        {"label": "Reed-Solomon",   "module": "fec_rs",    "class": "RSFecHandlerEnhanced"},
    "GOLAY":     {"label": "Golay (24,12)",  "module": "fec_golay", "class": "GolayFecHandler"},
    "VITERBI":   {"label": "Viterbi K=7",    "module": "fec_viterbi", "class": "ViterbiFecHandler"},
    "TURBO":     {"label": "Turbo",          "module": "fec_turbo", "class": "TurboFecHandler"},
    "LDPC":      {"label": "LDPC",           "module": "fec_ldpc",  "class": "LdpcFecHandler"},
    "POLAR":     {"label": "Polar",          "module": "fec_polar", "class": "PolarFecHandler"},
    "BCH":       {"label": "BCH",            "module": "fec_bch",   "class": "BCHFecHandler"},
    "DEEP_FAST": {"label": "Deep-Space (fast)", "module": "fec_deep", "class": "DeepSpaceFastFecHandler"},
}

# Olivia's pluggable-FEC preset map, BUILT from the shared descriptor (module, class) plus
# the per-FEC kwargs (OLIVIA_FEC_PRESET_KWARGS, defined in the Olivia section above). Same
# shape and content the old explicit table had — byte-identical, pinned by
# a golden test — but adding a FEC to Olivia now means a descriptor entry + a
# kwargs entry (the module/class are no longer repeated here).
OLIVIA_FEC_PRESETS = {
    _f: (FEC_DESCRIPTORS[_f]["module"], FEC_DESCRIPTORS[_f]["class"], _kw)
    for _f, _kw in OLIVIA_FEC_PRESET_KWARGS.items()
    if _f in FEC_DESCRIPTORS
}

# ---------------------------------------------------------------------------
# Per-mode RSID configuration — single registry
#
# Each mode declares its own RSID behaviour (post-gap, join timeout, retune)
# and its RSID code table (fec_variants, speed_modes, sf_variants).
# rsid.py and radioterminal.py read this registry dynamically so adding a
# new mode or FEC only requires a new entry here.
#
# Keys inside each mode entry:
#   post_gap          – silence (s) after RSID preamble before data
#   rx_join_timeout   – max wait (s) for old RX-thread to finish
#   retune            – whether to retune receiver freq on RSID detection
#   fec_var           – name of the tk.StringVar that holds current FEC
#   fec_type          – "dropdown" (default) or "toggle" (FHSS on/off)
#   valid_fec         – list of accepted FEC names (for dropdown modes)
#   fec_variants      – {FEC_NAME: {"rsid_code": int, "secondary": bool}}
#   speed_modes       – Olivia speed presets with own RSID codes
#   sf_variants       – CSS spreading-factor variants with own RSID codes
#   default_rsid      – fallback RSID when no FEC variant matches
#   has_spreading_factor – True if mode uses CSS SF parameter
#
# CODE-ASSIGNMENT CONSTRAINT: RSID uses a *cyclic* RS code, so a one-symbol
# time shift of any codeword is itself a valid codeword. Two codes in the SAME
# search table (both secondary, or both primary) whose encode() sequences are
# within a small shift-distance get confused by the sliding detector. When
# adding a new secondary code, keep it shift-distance >=5 from every other
# secondary code (RT and fldigi-standard). Code 841 (BitSchreiber/RS) was moved out
# of the 7xx block for exactly this reason (it shift-collided with 649/THOR50x1).
# Olivia 8/250 POLAR moved from 745 to 756 the same way: 745 is 715 (BitSchreiber/
# OOK) shifted one symbol, and on the air 745 was read as 715 (guard
# tests/_test_rsid_shift_pairs.py).
# (The earlier 840 move for IFKP/LDPC is retired — that variant was removed above.)
# Cross-table collisions (a secondary code vs a primary code) are harmless only
# while the ESCAPE burst is heard: the two tables are searched in separate
# decoder states. If the ESCAPE is missed, the secondary codeword is searched
# in the primary table, and a one-symbol shift there is read as that primary
# code (737 Olivia/BCH -> 73 Olivia 16/1000 in 24 of 24 trials without the
# ESCAPE, 28.09.2026; tests/_test_rsid_shift_pairs.py pins that the pair decodes
# as itself WITH the ESCAPE). 737 has no menu path (ESCAPE+FEC fallback only).
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Presentation / engine descriptor fields
# ---------------------------------------------------------------------------
# Beyond the RSID/FEC parameters, each mode entry may also carry a self-
# describing "card": display_name, menu_placement, engine (module / class /
# available-flag), frequency (type + value) and tx_volume_attr. The
# GUI System menu is built FROM these cards (rt_menu.build_system_menu_items);
# the waterfall and sync layers are planned to follow in a later step, replacing
# scattered hardcoded constants and if/elif chains.
#
# Storage rule: a value that already lives in a config constant is stored as a
# POINTER (the attribute name, e.g. "tx_volume_attr") to avoid a second source
# of truth that could drift; a fact with no existing home (display_name,
# menu_placement, engine, frequency.type) is stored literally because this card
# becomes its first home. Existing readers fetch fields with .get("<key>") and
# silently ignore these new keys, so behaviour is unchanged.
# ---------------------------------------------------------------------------
RSID_MODE_REGISTRY = {
    "SCAMP": {
        "post_gap": 1.5,
        "rx_join_timeout": 0.5,
        "retune": True,
        "fec_variants": {
            "GOLAY": {"rsid_code": 720, "secondary": True},
        },
        # --- presentation / engine descriptor ---
        "display_name": "SCAMP",
        # EXCEPTION: SCAMP does NOT use the shared _stream_play_audio TX player.
        # It runs full-duplex via AudioDuplexEngine (engine.set_tx_scale applies the
        # master TX level). A new mode should NOT copy this — use the shared player.
        "tx_playback": "engine",
        "menu_placement": "system",            # "system" | "legacy"
        "engine": {
            "module": "scamp_modem",
            "class": "ScampHfModem",
            "available_flag": "SCAMP_AVAILABLE",
        },
        "frequency": {
            "type": "center",                  # "center" | "mark_space" | "channel_plan"
            "center_hz": 1500.0,               # scamp_modem.AudioConfig.center_freq_hz default
        },
        "tx_volume_attr": "SCAMP_TX_VOLUME",   # -> config.SCAMP_TX_VOLUME (0.8)
    },
    "OLIVIA": {
        # --- presentation / engine descriptor ---
        "display_name": "Olivia",
        "rx_sync_hold_attr": "OLIVIA_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "olivia_modem",
            "class": "OliviaModem",
            "available_flag": "OLIVIA_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "OLIVIA_CENTER_FREQ",
        },
        "tx_volume_attr": "OLIVIA_TX_VOLUME",
        "post_gap": 1.5,
        "rx_join_timeout": 0.5,
        "retune": True,
        # Narrow mode (31.25 Hz tone spacing): follow small sender offsets the
        # interpolated RSID estimate (~1 Hz) can now resolve. Default is 25 Hz.
        # Step 13: 0 = always retune. The receiver now tunes between the bins
        # (olivia_modem.set_rx_freq), so even a 1-5 Hz offset is worth following.
        "retune_threshold_hz": 0.0,
        "fec_var": "shared_fec_var",
        "valid_fec": ["WALSH", "RS", "GOLAY", "VITERBI", "TURBO",
                      "LDPC", "POLAR", "BCH", "DEEP_FAST"],
        "speed_modes": {
            # Only the speeds in OLIVIA_SPEED_PRESETS (step 15, 04.10.2026).
            "8/250":    {"rsid_code": 69,  "secondary": False},
            "16/1000":  {"rsid_code": 73,  "secondary": False},
        },
        "fec_variants": {
            "WALSH":     {"rsid_code": 730, "secondary": True},
            "RS":        {"rsid_code": 731, "secondary": True},
            "GOLAY":     {"rsid_code": 732, "secondary": True},
            "VITERBI":   {"rsid_code": 733, "secondary": True},
            "TURBO":     {"rsid_code": 734, "secondary": True},
            "LDPC":      {"rsid_code": 735, "secondary": True},
            "POLAR":     {"rsid_code": 736, "secondary": True},
            "BCH":       {"rsid_code": 737, "secondary": True},
            "DEEP_FAST": {"rsid_code": 738, "secondary": True},
        },
        # Combined speed+FEC RSID codes: a SINGLE self-sufficient secondary code that
        # carries BOTH the Olivia speed AND the non-WALSH FEC, so the receiver switches on ONE
        # detection — no fragile two-part (speed -> defer -> wait-for-FEC) handshake. Only the
        # speeds actually used (8/250, 16/1000) x the experimental FECs. WALSH is deliberately
        # NOT here: it keeps the fldigi-standard speed code above, so fldigi interop is
        # unchanged. Codes 740-756 are reserved + collision-free;
        # 745 is left unused (one-symbol shift of 715, see the constraint above).
        # Additive — no consumer yet; the TX/RX rework reads this in a later step.
        "combined_fec_variants": {
            "8/250":   {"RS": 740, "GOLAY": 741, "VITERBI": 742, "TURBO": 743,
                        "LDPC": 744, "POLAR": 756, "BCH": 746, "DEEP_FAST": 747},
            "16/1000": {"RS": 748, "GOLAY": 749, "VITERBI": 750, "TURBO": 751,
                        "LDPC": 752, "POLAR": 753, "BCH": 754, "DEEP_FAST": 755},
        },
    },
    "CSS": {
        # --- presentation / engine descriptor ---
        "display_name": "HFCSS",
        "rx_sync_hold_attr": "CSS_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "fec_menu_values": ["Viterbi/Hamming"],   # Protocol-menu FEC list (step 3b)
        "menu_placement": "system",
        "engine": {
            "module": "css_modem",
            "class": "CSSModem",
            "available_flag": "CSS_AVAILABLE",
        },
        "frequency": {
            "type": "center",                  # chirp spread-spectrum around a centre
            "center_attr": "CSS_CENTER_FREQ",
        },
        "tx_volume_attr": "CSS_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        # Narrow-tolerance chirp acquisition: see OLIVIA note. Default is 25 Hz.
        "retune_threshold_hz": 5.0,
        "has_spreading_factor": True,
        # RSID reaches the SF7 payload-FEC variant through this config
        # attribute (same route as RTTY): _set_fec_for_mode writes it, the
        # restart rebuilds the modem, get_css_sync_system reads it.
        "fec_config_attr": "CSS_FEC_VARIANT",
        "fec_variants": {
            "RS":      {"rsid_code": 710, "secondary": True},
            "VITERBI": {"rsid_code": 711, "secondary": True},
        },
        "sf_variants": {
            "SF6_RS":      {"rsid_code": 712, "secondary": True},
            "SF6_VITERBI": {"rsid_code": 713, "secondary": True},
            "SF7_RS":      {"rsid_code": 714, "secondary": True},
            "SF7_VITERBI": {"rsid_code": 718, "secondary": True},
        },
    },
    "FHSS": {
        # --- presentation / engine descriptor ---
        "display_name": "FHSS",
        "rx_sync_hold_attr": "FHSS_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "fec_menu_values": ["Conv K=7 R=1/2"],   # Protocol-menu FEC list (step 3b)
        "menu_placement": "system",
        "engine": {
            "module": "fhss_modem",
            "class": "FHSSModem",
            "available_flag": "FHSS_AVAILABLE",
        },
        "frequency": {
            "type": "channel_plan",            # fixed hopping channels (retune off)
        },
        "tx_volume_attr": "FHSS_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": False,
        "fec_var": "fhss_rs_enabled",
        "fec_type": "toggle",
        "fec_variants": {
            "RS":   {"rsid_code": 700, "secondary": True},
            "NONE": {"rsid_code": 701, "secondary": True},
        },
    },
    "FHSS8": {
        # --- presentation / engine descriptor ---
        "display_name": "FHSS8 (turbo)",
        "rx_sync_hold_attr": "FHSS_RX_SYNC_HOLD_S",   # shares FHSS's hold
        "fec_menu_values": ["Conv K=7 R=1/2"],   # Protocol-menu FEC list (step 3b)
        "menu_placement": "system",
        "engine": {
            "module": "fhss_modem",
            "class": "FHSSModem",              # 8-channel variant of the same modem
            "available_flag": "FHSS_AVAILABLE",
        },
        "frequency": {
            "type": "channel_plan",            # fixed hopping channels (retune off)
        },
        "tx_volume_attr": "FHSS_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": False,
        "fec_var": "fhss_rs_enabled",
        "fec_type": "toggle",
        "fec_variants": {
            "RS":   {"rsid_code": 705, "secondary": True},
            "NONE": {"rsid_code": 706, "secondary": True},
        },
    },
    "IFKP": {
        # --- presentation / engine descriptor ---
        "display_name": "IFKP+",
        "rx_sync_hold_attr": "IFKP_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "ifkp_modem",
            "class": "IFKPModem",
            "available_flag": "IFKP_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "IFKP_CENTER_FREQ",
        },
        "tx_volume_attr": "IFKP_TX_VOLUME",
        "post_gap": 2.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        # Narrow mode (MFSK + PSK overlay): see OLIVIA note. Default is 25 Hz.
        "retune_threshold_hz": 5.0,
        "fec_var": "ifkp_fec_var",
        # IFKP only implements Viterbi FEC (config.IFKP_FEC_PRESETS = {"VITERBI"})
        # plus its PSK signature mechanism. The former RS/GOLAY/TURBO/LDPC entries
        # (rsid 726/727/728/840) advertised FECs the modem cannot produce — selecting
        # them silently fell back to Viterbi — so they are removed to keep the RSID
        # table honest. (Removing LDPC also retires code 840 and dissolves the old
        # 712<->729 shift-collision at the source.)
        "valid_fec": ["VITERBI"],
        "fec_variants": {
            "VITERBI": {"rsid_code": 725, "secondary": True},
        },
        "default_rsid": {"rsid_code": 1171, "secondary": True},
    },
    "BITSCHREIBER": {
        # --- presentation / engine descriptor ---
        "display_name": "BitSchreiber",
        "rx_sync_hold_attr": "BS_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "bs_modem",
            "class": "BSModem",
            "available_flag": "BS_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "BS_CENTER_FREQ",
        },
        "tx_volume_attr": "BS_TX_VOLUME",
        "post_gap": 2.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        "fec_var": "bs_fec_var",
        "valid_fec": ["OOK", "VITERBI", "RS"],
        "fec_variants": {
            "OOK":     {"rsid_code": 715, "secondary": True},
            "VITERBI": {"rsid_code": 716, "secondary": True},
            "RS":      {"rsid_code": 841, "secondary": True},
        },
    },
    "RATTLEGRAM": {
        # --- presentation / engine descriptor ---
        "display_name": "Rattlegram",
        "rx_sync_hold_attr": "RATTLEGRAM_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "rattlegram_modem",
            "class": "RattlegramModem",
            "available_flag": "RATTLEGRAM_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "RATTLEGRAM_CENTER_FREQ",
        },
        "tx_volume_attr": "RATTLEGRAM_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        "fec_variants": {
            "POLAR": {"rsid_code": 800, "secondary": True},
        },
    },
    "RGHF": {
        # Rattlegram-HF. Same COFDM frame geometry as RATTLEGRAM, but the
        # payload is differential across frequency instead of across time, the
        # codeword is interleaved, subcarriers are weighted individually and
        # the rate-1/3 polar mode is the default. NOT wire-compatible with
        # RATTLEGRAM; its own rghf_*.py modules, rattlegram_*.py untouched.
        # Ported from Rattlegram by Ahmet Inan (aicodix), an open source
        # project on the internet.
        "display_name": "Rattlegram-HF",
        "rx_sync_hold_attr": "RGHF_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "rghf_modem",
            "class": "RGHFModem",
            "available_flag": "RGHF_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "RGHF_CENTER_FREQ",
        },
        "tx_volume_attr": "RGHF_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        "fec_variants": {
            # 802, not the obvious 801: an RSID symbol sequence must also stay
            # unique when the receiver's window slips in time, and 801's
            # sequence is a two-symbol shift of 735 (RT_OLIVIA_LDPC), so it
            # decoded as Olivia. 802 keeps a distance of 13 of 15 symbols from
            # every registered code at every shift.
            "POLAR": {"rsid_code": 802, "secondary": True},
        },
    },
    "RGHFARQ": {
        # Rattlegram-HF with an acknowledged link layer. Same COFDM frame
        # geometry as RGHF -- 256 subcarriers, 160 ms symbol, rate-1/3 polar
        # with CRC-32 -- but every frame is confirmed by the peer or sent
        # again. Its own rghfarq_*.py modules; rghf_*.py keeps its behaviour
        # and gained only optional wire-profile arguments.
        #
        # NOT wire-compatible with RGHF: different Schmidl-Cox and preamble
        # whitening polynomials and a different scrambler seed, so neither
        # receiver syncs on the other's burst.
        #
        # Timing is WinTOR's event-driven scheme (carrier gate, own-TX
        # suppression, adaptive retransmission deadline), not a fixed time
        # slot. It therefore shares the WinTOR family's GUI machinery, which
        # is what "tx_playback": "wintor_stream" selects -- the persistent
        # OutputStream TX path, not the shared _stream_play_audio player.
        #
        # Carries no RSID registry fields, like WINTOR and WINTORFEC, so the
        # rsid.py populator skips it cleanly. An ARQ link identifies itself by
        # call sign in the burst preamble instead.
        #
        # Listed here, directly after RATTLEGRAM and RGHF, rather than with
        # the WinTOR family whose timing it borrows: the System menu renders
        # in registry order, and the operator picks a mode by its name, so
        # the three Rattlegram variants belong together in the list.
        #
        # Ported from Rattlegram by Ahmet Inan (aicodix), an open source
        # project on the internet.
        "display_name": "Rattlegram-HF-ARQ",
        "tx_playback": "wintor_stream",
        "rx_sync_hold_attr": "RGHFARQ_RX_SYNC_HOLD_S",
        "menu_placement": "system",
        "engine": {
            "module": "rghfarq_modem",
            "class": "RGHFARQModem",
            "available_flag": "RGHFARQ_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "RGHFARQ_CENTER_FREQ",
        },
        "tx_volume_attr": "RGHFARQ_TX_VOLUME",
    },
    "VGR4FSK": {
        # --- presentation / engine descriptor ---
        "display_name": "VGR4FSK",
        "rx_sync_hold_attr": "VGR4FSK_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "vgr4fsk_modem",
            "class": "VGR4FSKModem",
            "available_flag": "VGR4FSK_AVAILABLE",
        },
        "frequency": {
            "type": "center",
            "center_attr": "VGR4FSK_CENTER_FREQ",
        },
        "tx_volume_attr": "VGR4FSK_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        # Narrow 4-FSK tone grid: see OLIVIA note. Default is 25 Hz.
        "retune_threshold_hz": 5.0,
        "default_rsid": {"rsid_code": 810, "secondary": True},
        # v123: the deep-interleave variant rides the RTTY/CSS route -
        # _set_fec_for_mode writes the config attribute, the restart rebuilds
        # the modem, the FEC combo / Protocol menu show the two labels.
        "fec_config_attr": "VGR4FSK_FEC_VARIANT",
        "fec_menu_values": ["Viterbi+Golay+RS",
                            "Viterbi+Golay+RS + deep interleave"],
        "fec_variants": {
            "VGR": {"rsid_code": 810, "secondary": True},
            "DI":  {"rsid_code": 811, "secondary": True},
        },
    },
    "RTTY": {
        # --- presentation / engine descriptor ---
        "display_name": "RTTY Experimental",
        "rx_sync_hold_attr": "RTTY_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "legacy",
        "engine": {
            "module": "rtty_modem",
            "class": "RTTYModem",
            "available_flag": "RTTY_AVAILABLE",
        },
        "frequency": {
            "type": "mark_space",
            "mark_attr": "RTTY_MARK_FREQ",
            "space_attr": "RTTY_SPACE_FREQ",
        },
        "tx_volume_attr": "RTTY_TX_VOLUME",
        "post_gap": 2.0,
        "rx_join_timeout": 0.5,
        "retune": True,
        # Narrow FSK (45.45 Bd, 170 Hz shift): see the OLIVIA note. Default
        # is 25 Hz. Live over radio: the stable ~10 Hz A->B
        # mistuning fell inside that dead zone ("delta=9.9 < threshold 25.0,
        # skip retune") and both directions decoded garbage (28-34 %).
        "retune_threshold_hz": 5.0,
        "default_rsid": {"rsid_code": 820, "secondary": True},
        # RTTY has no GUI FEC selector — its FEC lives in RTTY_FEC_MODE below and the
        # modem reads it at construction. "fec_config_attr" is how RSID reaches
        # it; with only "fec_var" supported, a decoded RTTY RSID could not change the
        # FEC and the receiver stayed on its own setting while the sender used another.
        "fec_config_attr": "RTTY_FEC_MODE",
        "fec_variants": {
            "RS":      {"rsid_code": 820, "secondary": True},
            "VITERBI": {"rsid_code": 821, "secondary": True},
            "DUAL":    {"rsid_code": 822, "secondary": True},
        },
    },
    "LIGHTFHSS": {
        # --- presentation / engine descriptor ---
        "display_name": "LightFHSS",
        "rx_sync_hold_attr": "LIGHTFHSS_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "system_value": "LightFHSS",           # historical mixed-case menu value (key is LIGHTFHSS)
        "menu_placement": "system",
        "engine": {
            "module": "lightfhss_modem",
            "class": "LightFHSSModem",
            "available_flag": "LIGHTFHSS_AVAILABLE",
        },
        "frequency": {
            "type": "channel_plan",            # hops around a nominal centre (retune off)
            "center_attr": "LIGHTFHSS_CENTER_FREQ",
        },
        "tx_volume_attr": "LIGHTFHSS_TX_VOLUME",
        "post_gap": 3.0,
        "rx_join_timeout": 0.5,
        "retune": False,
        "default_rsid": {"rsid_code": 830, "secondary": True},
        "fec_variants": {
            "RS":    {"rsid_code": 830, "secondary": True},
            "TURBO": {"rsid_code": 831, "secondary": True},
        },
    },
    "WINTOR": {
        # WinTOR carries no RSID registry fields today (its RSID handling lives
        # outside RSID_MODE_REGISTRY); only the presentation / engine descriptor
        # is recorded here. With no fec_variants /
        # speed_modes / default_rsid keys, the rsid.py populator skips it cleanly,
        # so its current behaviour is unchanged.
        "display_name": "WinTOR",
        # EXCEPTION: WinTOR does NOT use the shared _stream_play_audio TX player.
        # It runs a real-time ARQ session over a persistent OutputStream that must
        # not be reopened mid-session (it applies the master TX level itself before
        # stream.write). A new mode should NOT copy this — use the shared player.
        "tx_playback": "wintor_stream",
        "rx_sync_hold_attr": "WINTOR_RX_SYNC_HOLD_S",   # sync-indicator hold source
        "menu_placement": "system",
        "engine": {
            "module": "wintor_modem",
            "class": "WinTORModem",
            "available_flag": "WINTOR_AVAILABLE",
        },
        "frequency": {
            "type": "mark_space",              # mark/space straddle a centre
            "center_attr": "WINTOR_CENTER_FREQ",
        },
        "tx_volume_attr": "WINTOR_TX_VOLUME",
    },
    "WINTORFEC": {
        # Forward-error-corrected WinTOR. Same 2-FSK wire timing and the
        # same ARQ state machine as WINTOR, but the frame payload is protected
        # by a tail-biting K=9 rate-1/2 convolutional code with CRC-24 and a
        # soft-decision list-Viterbi decoder. NOT wire-compatible with WINTOR:
        # the frame carries 8 payload bytes instead of 20 at 200 baud, and its
        # bits are coded. See wintorfec*.py.
        #
        # Like WINTOR it carries no RSID registry fields, so the rsid.py
        # populator skips it cleanly.
        "display_name": "WinTOR-FEC",
        # Shares WinTOR's persistent-OutputStream TX path (see the note on the
        # WINTOR entry above). A new mode should NOT copy this.
        "tx_playback": "wintor_stream",
        "rx_sync_hold_attr": "WINTORFEC_RX_SYNC_HOLD_S",
        "menu_placement": "system",
        "engine": {
            "module": "wintorfec_modem",
            "class": "WinTORFecModem",
            "available_flag": "WINTORFEC_AVAILABLE",
        },
        "frequency": {
            "type": "mark_space",
            "center_attr": "WINTORFEC_CENTER_FREQ",
        },
        "tx_volume_attr": "WINTORFEC_TX_VOLUME",
    },
}

# Waterfall ID
WF_ID_BANDWIDTH_HZ = 400.0
WF_ID_ROWS_PER_FONT_ROW = 10
WF_ID_ROW_GAP_CHUNKS = 0
WF_ID_AMPLITUDE = 0.20
WF_ID_CENTER_FREQ = None

# ── LightFHSS ─────────────────────────────────────────────────────────────────
# Adaptive MFSK with RS(12,4)/Turbo FEC, 3-band frequency hopping, pilot sync.
# All frequencies are relative to LIGHTFHSS_CENTER_FREQ.
# Signal layout at center=1500 Hz:
#   pilot=950 Hz  start=850 Hz  end=1000 Hz  eom=750 Hz  sep=1050 Hz
#   band1=1100 Hz  band2=1500 Hz  band3=1900 Hz  (BW=350 Hz each)
# Designed and developed by Steinar Aanesland (LA5VNA) in collaboration with
# Claude (Anthropic). Ported from open-source DSP principles.
# Since v119 an RSID CFO hint re-anchors the whole derived RX grid on the
# measured dial offset (LightFHSSModem.set_cfo_hint -> sync.set_freq_shift);
# since v120 the 0/15-CAL soft-fallback restores the drift snapshotted at
# PILOT_OK instead of a value the silent pilot-to-START gap may have corrupted.
LIGHTFHSS_CENTER_FREQ       = 1500.0   # Hz – default waterfall/radio center
LIGHTFHSS_SAMPLE_RATE       = 48000    # Hz - matches the native rate of common radio USB CODECs
                                         # (was 44100 - caused Windows MME shared-mode
                                         # resampling which shifted CAL tones ~9% and broke
                                         # over-air calibration: 1100 Hz tone arrived at
                                         # receiver as ~1010 Hz, outside FREQ_STEP*2 tolerance,
                                         # so CAL_FAIL with 0/15 points)
LIGHTFHSS_TX_VOLUME         = 0.8      # peak amplitude for TX audio
LIGHTFHSS_RX_SYNC_HOLD_S    = 5.0     # seconds to keep sync indicator visible after last event
LIGHTFHSS_AUDIO_QUEUE_MAX_BLOCKS = 600  # v164: RX queue depth in 20 ms blocks (12 s; was a
                                        # hard-coded 200 = 4 s with a silent drop)
LIGHTFHSS_RELEASE_RX_STREAM_DURING_TX = True   # pause audio stream during TX

# ── WinTOR ────────────────────────────────────────────────────────────────────
# 2-tone FSK with preamble + sync-word + matched-filter detection (V2 PHY).
# Wire-format borrowed from the PACTOR-1 spec but extended with sync header.
# Spec frequencies: mark=1600 Hz, space=1400 Hz → center 1500 Hz.
# See wintor*.py for the modem implementation.
WINTOR_CENTER_FREQ          = 1500.0   # Hz – mark/space straddle this
WINTOR_SAMPLE_RATE          = 48000    # Hz – audio sample rate (V2 was tuned at 48 kHz)
WINTOR_TX_VOLUME            = 1.0      # peak amplitude for TX audio
WINTOR_BAUD                 = 200      # 100 or 200 – frame baud
WINTOR_PHY_VERSION          = "v2"     # "v1" (no preamble) or "v2" (preamble + matched filter)
WINTOR_RX_SYNC_HOLD_S       = 5.0      # seconds to keep sync indicator visible after last event
WINTOR_CRC_BADGE_HOLD_S     = 3.0      # seconds to show "[CRC OK]" badge after each decoded frame
WINTOR_RX_WHILE_TX          = False    # mute RX during TX
WINTOR_AUDIO_QUEUE_MAX_BLOCKS = 600    # v164: RX queue depth in 20 ms blocks (12 s; was a
                                       # hard-coded 200 = 4 s). ONE queue serves the whole
                                       # ARQ family (WinTOR, WinTOR-FEC, RGHFARQ).
WINTOR_TX_TAIL_PAD_S        = 0.05     # s of silence appended to every ARQ TX burst inside the same
                                       # output write (v152): PortAudio's blocking MME write keeps the
                                       # last partial host buffer (0-12 ms) until the next write, and
                                       # the plain WinTOR frame ends on its last symbol - without the
                                       # pad ~10 % of frames lost their last bit (CRC fail -> retx)

# ── WinTOR-FEC ────────────────────────────────────────────────────────────────
# WinTOR with forward error correction. Identical modulation, burst timing and
# ARQ handshake; the difference is entirely in what the frame bits carry:
#
#   WinTOR      [data 20 B][status][CRC-16]          uncoded, 24 wire bytes
#   WinTOR-FEC  [data 8 B][status][CRC-24] -> rate-1/2 tail-biting K=9 code
#                                                     coded,   24 wire bytes
#
# Same 24 bytes on the wire and the same 0.96 s of audio, so every timing
# constant, the control-signal protocol and the ARQ state machine are shared
# with WinTOR unchanged. The payload drops from 20 to 8 bytes per frame; the
# return is about 6.8 dB of coding gain (measured against an
# uncoded channel), plus a soft-decision receiver that keeps the demodulator's
# reliability information instead of throwing it away on a hard decision.
#
# NOT wire-compatible with WinTOR. The two are separate modes on the air.
# Runs at 200 baud only: the 100-baud FEC frame holds 2 data bytes, too few
# for the 8-byte call-sync payload. Nothing is lost by this -- the coded
# 200-baud frame is more robust than WinTOR's uncoded 100-baud fallback.
#
# The convolutional code, list decoder and CRC-24 are new work; the underlying
# WinTOR FSK modem and packet layer are ported from hfkernel (fsk/wintor.c).
# See wintorfec.py, wintorfec_conv.py, wintorfec_phy.py, wintorfec_modem.py.
WINTORFEC_CENTER_FREQ       = 1500.0   # Hz – mark/space straddle this
WINTORFEC_SAMPLE_RATE       = 48000    # Hz – audio sample rate
WINTORFEC_TX_VOLUME         = 1.0      # peak amplitude for TX audio
WINTORFEC_BAUD              = 200      # 200 only – see note above
WINTORFEC_RX_SYNC_HOLD_S    = 5.0      # seconds to keep sync indicator visible
WINTORFEC_CRC_BADGE_HOLD_S  = 3.0      # seconds to show "[CRC OK]" badge
WINTORFEC_RX_WHILE_TX       = False    # mute RX during TX

# Decoder tuning. These are the knobs worth reaching for when a link
# underperforms; the defaults were measured on an AWGN channel, which a real
# ionospheric path is not.
#
# List size: survivors kept per trellis state, and the number of candidates
# the CRC-24 chooses between. Measured at 96 information bits, Eb/N0 = 0 dB:
#   size  1 -> 120/300 frames,  10 ms      size 16 -> 201/300 frames,  44 ms
#   size  8 -> 184/300 frames,  28 ms      size 32 -> 215/300 frames,  80 ms
# 16 is the knee of that curve.
#
# 16 is the knee of the error-rate curve, but the DEFAULT IS 8 because the
# binding constraint on the air is real time, not error rate. See below.
WINTORFEC_LIST_SIZE         = 8        # 8..32 useful offline; cost is ~linear
# How many of the 21 fractional-sps timing hypotheses get a full list decode.
# Candidates are ranked by a free timing-quality score first, so only the best
# few need decoding. Each extra one costs a complete decode.
#
# DEFAULT 1, FOR A REAL-TIME REASON. The ARQ step loop ticks every 50 ms and
# the whole receive path has to fit inside that. Measured station-to-station
# over the actual audio path at 48 kHz:
#
#   list 16, 3 candidates -> step 150-400 ms, link starves and stalls
#   list  8, 2 candidates -> step median 199 ms, 8 of 38 characters through
#   list  8, 1 candidate  -> 38 of 38 characters, clean disconnect
#
# Plain WinTOR's own steps run 107-188 ms on the same machine, so the budget
# is tight before FEC is added; the list decode is what pushes it over. This
# is invisible to the offline loopback, which has no real-time constraint.
#
# Raising these is safe offline (unit tests, file replay, a faster machine).
# On the air, raise only after checking the debug log for SLOW STEP lines.
WINTORFEC_SPS_CANDIDATES    = 1
# Fading model for the soft-bit metric: 0.0 = Rayleigh (no dominant ray, the
# usual multi-hop ionospheric case), 1.0 = strong Rice (one stable ray, closer
# to ground wave or a short single hop). Intermediate values are legitimate.
WINTORFEC_RICE_WEIGHT       = 0.0
# Symbols averaged when estimating the local fade level. At 200 baud, 8
# symbols is 40 ms, against HF fade correlation times of hundreds of ms.
WINTORFEC_FADE_WINDOW       = 8
