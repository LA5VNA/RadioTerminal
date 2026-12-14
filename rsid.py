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
RSID (Reed-Solomon Identifier) — fldigi-compatible TX generator and RX decoder.

Implements the RSID standard as defined in fldigi rsid.cxx / rsid_defs.cxx.
Uses RS(15,3) over GF(16) with a 16×16 Squares multiplication table and
a 12-element indices array for encoding.  The signal consists of 15 symbols
(tones 0-15) at 11025/1024 ≈ 10.766 Hz spacing, each symbol lasting
1024/11025 ≈ 92.88 ms.  Total burst ≈ 1.39 s, bandwidth ≈ 172 Hz.
"""

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
import threading
import queue
from typing import Optional, Callable, List, Tuple, Dict

RSID_SAMPLE_RATE = 11025.0
RSID_ARRAY_SIZE = 1024
RSID_FFT_SIZE = RSID_ARRAY_SIZE // 2       # 512
RSID_FFT_SAMPLES = RSID_ARRAY_SIZE // 2    # 512 — hop size (50 % overlap)
RSID_NSYMBOLS = 15
RSID_NTIMES = RSID_NSYMBOLS * 2            # 30 time slices in detection buffer
RSID_SYMLEN = RSID_ARRAY_SIZE / RSID_SAMPLE_RATE   # ≈ 0.09288 s
RSID_TONE_SPACING = RSID_SAMPLE_RATE / RSID_ARRAY_SIZE  # ≈ 10.766 Hz
# v141: the receiver analyses every hop twice, on the plain spectrum and on the
# spectrum shifted by half a bin (x[n] * exp(-j*pi*n/N) before the FFT). A tone
# that sits exactly half a bin off the analysis grid splits its energy equally
# between two neighbouring bins, the per-slice argmax then flips between them
# and the code match fails: measured 0.6-Hz-wide holes every 10.77 Hz of radio
# offset (|off| 5.1-5.6 / 15.9-16.4 / 26.6-27.2 Hz at a 1500-Hz centre), noise-
# independent, in every mode (shared detector). In the shifted spectrum that
# same tone is bin-centred. The lower Hamming distance of the two analyses
# wins; a match in the shifted one reports its frequency + RSID_HALF_BIN.
RSID_HALF_BIN = RSID_TONE_SPACING / 2.0
RSID_SILENCE_SYMBOLS = 8                   # silence padding before/after
# (raised 5->8: extra leading silence after PTT key-up so the radio is fully in
#  TX before the first ESCAPE symbols — over-the-air tests showed the leading
#  RSID symbols arriving at dist 2-3 from TX switching transients.)
# When a code matches within threshold, keep searching this many more FFT hops
# and report the *lowest-distance* candidate seen. RSID uses a cyclic RS code,
# so a one-symbol time shift of any codeword is another valid codeword: as the
# detector slides, a shifted neighbour reaches dist=1 one hop *before* the true
# code reaches dist=0. Firing on the first match would lock the wrong (shifted)
# code; a short confirmation window lets the true dist=0 winner overtake it.
RSID_CONFIRM_HOPS = 3

# How far a secondary (extended) code may sit from the ESCAPE that announced it.
# Both halves are the same transmission at the same centre frequency, so they
# must agree: measured on a test link the two estimates differ by a few Hz (an
# ESCAPE for a 1500 Hz transmission was placed at 1496.6 Hz). 100 Hz is roughly
# nine detection bins of slack and still rejects the 452 Hz mismatch that once
# switched a station out of its mode in mid-QSO.
RSID_ESCAPE_FREQ_TOL = 100.0

# GF(16) multiplication table (Squares) — directly from fldigi rsid.cxx
SQUARES = [
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 1, 2, 3, 4, 5, 6, 7, 8, 9,10,11,12,13,14,15,
    0, 2, 4, 6, 8,10,12,14, 9,11,13,15, 1, 3, 5, 7,
    0, 3, 6, 5,12,15,10, 9, 1, 2, 7, 4,13,14,11, 8,
    0, 4, 8,12, 9,13, 1, 5,11,15, 3, 7, 2, 6,10,14,
    0, 5,10,15,13, 8, 7, 2, 3, 6, 9,12,14,11, 4, 1,
    0, 6,12,10, 1, 7,13,11, 2, 4,14, 8, 3, 5,15, 9,
    0, 7,14, 9, 5, 2,11,12,10,13, 4, 3,15, 8, 1, 6,
    0, 8, 9, 1,11, 3, 2,10,15, 7, 6,14, 4,12,13, 5,
    0, 9,11, 2,15, 6, 4,13, 7,14,12, 5, 8, 1, 3,10,
    0,10,13, 7, 3, 9,14, 4, 6,12,11, 1, 5,15, 8, 2,
    0,11,15, 4, 7,12, 8, 3,14, 5, 1,10, 9, 2, 6,13,
    0,12, 1,13, 2,14, 3,15, 4, 8, 5, 9, 6,10, 7,11,
    0,13, 3,14, 6,11, 5, 8,12, 1,15, 2,10, 7, 9, 4,
    0,14, 5,11,10, 4,15, 1,13, 3, 8, 6, 7, 9, 2,12,
    0,15, 7, 8,14, 1, 9, 6, 5,10, 2,13,11, 4,12, 3,
]

INDICES = [2, 4, 8, 9, 11, 15, 7, 14, 5, 10, 13, 3]

# ---------------------------------------------------------------------------
# Fldigi RSID mode table — primary (rsid_ids_1)
# ---------------------------------------------------------------------------
RSID_ESCAPE = 6
RSID_NONE = 0
RSID_EOT = 263

RSID_PRIMARY: Dict[int, str] = {
    263: "EOT",
    6:   "ESCAPE",
    1:   "BPSK31",
    110: "QPSK31",
    2:   "BPSK63",
    3:   "QPSK63",
    4:   "BPSK125",
    5:   "QPSK125",
    126: "BPSK250",
    127: "QPSK250",
    173: "BPSK500",
    183: "PSK125R",
    186: "PSK250R",
    187: "PSK500R",
    9:   "MT63_500_LG",
    10:  "MT63_500_ST",
    12:  "MT63_1000_LG",
    13:  "MT63_1000_ST",
    15:  "MT63_2000_LG",
    17:  "MT63_2000_ST",
    22:  "PSK63F",
    26:  "CW",
    37:  "RTTY_ASCII_7",
    38:  "RTTY_ASCII_8",
    39:  "RTTY_45",
    40:  "RTTY_50",
    41:  "RTTY_75",
    43:  "THROB_1",
    44:  "THROB_2",
    45:  "THROB_4",
    46:  "THROBX_1",
    47:  "THROBX_2",
    146: "THROBX_4",
    204: "CONTESTIA_4_125",
    55:  "CONTESTIA_4_250",
    54:  "CONTESTIA_4_500",
    255: "CONTESTIA_4_1000",
    254: "CONTESTIA_4_2000",
    169: "CONTESTIA_8_125",
    49:  "CONTESTIA_8_250",
    52:  "CONTESTIA_8_500",
    117: "CONTESTIA_8_1000",
    247: "CONTESTIA_8_2000",
    275: "CONTESTIA_16_250",
    50:  "CONTESTIA_16_500",
    53:  "CONTESTIA_16_1000",
    259: "CONTESTIA_16_2000",
    51:  "CONTESTIA_32_1000",
    201: "CONTESTIA_32_2000",
    194: "CONTESTIA_64_500",
    193: "CONTESTIA_64_1000",
    191: "CONTESTIA_64_2000",
    60:  "MFSK8",
    57:  "MFSK16",
    147: "MFSK32",
    148: "MFSK11",
    152: "MFSK22",
    # Olivia: only the speeds the program has settings for (config.OLIVIA_SPEED_PRESETS).
    # The other fldigi speed codes were removed in step 15 (04.10.2026): a code the
    # program cannot receive correctly is not listed.
    69:  "OLIVIA_8_250",
    73:  "OLIVIA_16_1000",
    84:  "DOMINOEX_4",
    85:  "DOMINOEX_5",
    86:  "DOMINOEX_8",
    87:  "DOMINOEX_11",
    88:  "DOMINOEX_16",
    90:  "DOMINOEX_22",
    92:  "DOMINOEX_4_FEC",
    93:  "DOMINOEX_5_FEC",
    97:  "DOMINOEX_8_FEC",
    98:  "DOMINOEX_11_FEC",
    99:  "DOMINOEX_16_FEC",
    101: "DOMINOEX_22_FEC",
    104: "FELD_HELL",
    106: "HELL_80",
    107: "FM_HELL_105",
    108: "FM_HELL_245",
    136: "THOR_4",
    137: "THOR_8",
    138: "THOR_16",
    139: "THOR_5",
    143: "THOR_11",
    145: "THOR_22",
}

# Secondary table (requires ESCAPE prefix)
# fldigi-standard entries are listed here; RadioTerminal-specific entries
# are added dynamically by _populate_from_registry().
RSID_SECONDARY: Dict[int, str] = {
    1171: "IFKP",
    620:  "MFSK64",
    625:  "MFSK128",
    687:  "MFSK31",
    639:  "THOR25x4",
    649:  "THOR50x1",
    653:  "THOR50x2",
    658:  "THOR100",
    662:  "DOMINOEX_44",
    681:  "DOMINOEX_88",
}

# These tables are populated by _populate_from_registry() at module load.
RADIOTERMINAL_MODE_MAP: Dict[str, Tuple[int, bool]] = {}
RSID_NAME_TO_MODE: Dict[str, Tuple[str, str, str]] = {}


def _populate_from_registry() -> None:
    """Build RSID_SECONDARY (RT entries), RADIOTERMINAL_MODE_MAP and
    RSID_NAME_TO_MODE from config.RSID_MODE_REGISTRY.

    Also indexes Olivia speed-mode names from RSID_PRIMARY so that
    fldigi-standard RSID codes keep working.
    """
    try:
        from config import RSID_MODE_REGISTRY
    except ImportError:
        return

    mode_map = RADIOTERMINAL_MODE_MAP
    name_map = RSID_NAME_TO_MODE
    mode_map.clear()
    name_map.clear()

    # fldigi-standard Olivia speed codes from RSID_PRIMARY. A plain speed code means
    # FEC = WALSH, as in fldigi: RadioTerminal sends it only for WALSH, and every other
    # Olivia FEC announces with its own secondary code (radioterminal._get_rsid_tx_audio).
    for _code, pname in RSID_PRIMARY.items():
        n = pname.upper()
        if n.startswith("OLIVIA_"):
            parts = n.split("_")
            if len(parts) == 3:
                speed = f"{parts[1]}/{parts[2]}"
                name_map[n] = ("Olivia", "WALSH", speed)

    for mode_name, cfg in RSID_MODE_REGISTRY.items():
        mode_up = mode_name.upper()

        # --- speed_modes (Olivia / SoftARQ fldigi-standard primary codes) ---
        for speed_str, info in cfg.get("speed_modes", {}).items():
            code = info["rsid_code"]
            is_sec = info["secondary"]
            olivia_key = f"OLIVIA_{speed_str.replace('/', '_')}"
            mode_map[olivia_key] = (code, is_sec)

        # --- fec_variants ---
        for fec_name, info in cfg.get("fec_variants", {}).items():
            code = info["rsid_code"]
            is_sec = info["secondary"]
            map_key = f"{mode_up}_{fec_name}"
            mode_map[map_key] = (code, is_sec)

            rsid_label = f"RT_{map_key}"
            if is_sec:
                RSID_SECONDARY[code] = rsid_label

            if fec_name == "NONE" and cfg.get("fec_type") != "toggle":
                # No FEC info to convey for ordinary modes.
                fec_out = ""
            else:
                # For toggle-FEC modes (FHSS/FHSS8) "NONE" is a real state:
                # the receiver must switch RS OFF, so pass it through —
                # blanking it left B decoding RS against a non-RS payload
                # (observed over the air, RSID code 701).
                fec_out = fec_name
            name_map[rsid_label] = (mode_name, fec_out, "")

            # Short alias without RT_ prefix (e.g. "BS_OOK" -> same entry)
            short_prefix = mode_up
            if mode_up == "BITSCHREIBER":
                short_prefix = "BS"
            short_label = f"RT_{short_prefix}_{fec_name}"
            if short_label != rsid_label:
                name_map[short_label] = (mode_name, fec_out, "")

        # --- combined_fec_variants (Olivia, v57): ONE secondary code carrying BOTH the
        # speed AND a non-WALSH FEC, so the receiver switches on a single detection — no
        # two-part speed->defer->FEC handshake. Unlike plain fec_variants, the SPEED is
        # carried in name_map here, so the code is self-sufficient. ---
        for speed_str, fec_map in cfg.get("combined_fec_variants", {}).items():
            speed_tag = speed_str.replace("/", "_")
            for fec_name, ccode in fec_map.items():
                ckey = f"{mode_up}_{speed_tag}_{fec_name}"        # TX key: "OLIVIA_8_250_RS"
                mode_map[ckey] = (int(ccode), True)
                clabel = f"RT_{ckey}"
                RSID_SECONDARY[int(ccode)] = clabel
                name_map[clabel] = (mode_name, fec_name, speed_str)

        # --- sf_variants (CSS spreading-factor codes) ---
        for sf_key, info in cfg.get("sf_variants", {}).items():
            code = info["rsid_code"]
            is_sec = info["secondary"]
            map_key = f"{mode_up}_{sf_key}"
            mode_map[map_key] = (code, is_sec)

            rsid_label = f"RT_{map_key}"
            if is_sec:
                RSID_SECONDARY[code] = rsid_label

            # Parse sf_key like "SF6_RS" -> fec="RS", speed="SF6"
            parts = sf_key.split("_", 1)
            sf_tag = parts[0] if parts else ""
            sf_fec = parts[1] if len(parts) > 1 else ""
            name_map[rsid_label] = (mode_name, sf_fec, sf_tag)

        # --- default_rsid (e.g. IFKP bare mode) ---
        default = cfg.get("default_rsid")
        if default:
            code = default["rsid_code"]
            is_sec = default["secondary"]
            mode_map[mode_up] = (code, is_sec)
            # IFKP fldigi-standard name already in RSID_SECONDARY & name_map
            if mode_up == "IFKP":
                name_map["IFKP"] = (mode_name, "VITERBI", "")

    # fldigi interop (primary code 39, "RTTY_45"): a standard fldigi station
    # announces 45.45-baud RTTY with primary RSID code 39 — the same fixed
    # baud this modem runs (config.RTTY_BAUD). The code was already in
    # RSID_PRIMARY, so the detector matched it, but the NAME had no
    # RSID_NAME_TO_MODE entry: _on_rsid_detected logged [RSID:UNKNOWN] and
    # neither switched mode nor retuned. Map the name so a real RTTY
    # station's RSID moves the receiver. Since 28.11.2026 the FEC field is
    # "NONE" (operator's order): code 39 is what plain RTTY sends, this
    # program's FEC NONE included, and a FEC edition never sends it (its RSID
    # is ESCAPE + 820..823), so a receiver left on a FEC goes to plain RTTY.
    # Until then the field was empty and RTTY_FEC_MODE was left untouched.
    # (RTTY_50/75/ASCII are NOT mapped: other baud rates than this modem's
    # fixed 45.45.)
    if "RTTY" in RSID_MODE_REGISTRY:
        name_map["RTTY_45"] = ("RTTY", "NONE", "")
        # Receive only (compatibility): 820 / 821 / 822 announced the FECs RS, STOPP (v177: VITERBI) and DUAL,
        # removed 28.11.2026. An older station may still send them: the receiver knows the codes and goes to
        # plain RTTY (FEC NONE). They are not in RADIOTERMINAL_MODE_MAP, so they are never sent. 821 keeps the
        # label STOPP: today's VITERBI (823, the card) is another signal, so 821 must not name it.
        for _code, _old in ((820, "RS"), (821, "STOPP"), (822, "DUAL")):
            RSID_SECONDARY[_code] = f"RT_RTTY_{_old}"
            name_map[f"RT_RTTY_{_old}"] = ("RTTY", "NONE", "")


def get_rsid_for_system(
    system_name: str,
    olivia_speed: str = "8/250",
    fec_type: str = "",
) -> Optional[Tuple[int, bool]]:
    """Return (rsid_code, is_secondary) for a RadioTerminal system, or None."""
    system_up = system_name.upper().strip()

    # FEC-specific lookup first
    fec_up = fec_type.upper().strip() if fec_type else ""
    if fec_up:
        result = RADIOTERMINAL_MODE_MAP.get(f"{system_up}_{fec_up}")
        if result:
            return result

    # Olivia speed-mode lookup
    if system_up == "OLIVIA":
        speed_key = f"OLIVIA_{olivia_speed.replace('/', '_')}"
        return RADIOTERMINAL_MODE_MAP.get(speed_key)

    return RADIOTERMINAL_MODE_MAP.get(system_up)


def get_combined_rsid(
    system_name: str, olivia_speed: str, fec_type: str,
) -> Optional[Tuple[int, bool]]:
    """Return (code, True) for the SINGLE combined speed+FEC RSID of a system, or None when
    there is no combined code for this (system, speed, FEC). TX uses this to announce a
    non-WALSH FEC with ONE self-sufficient code instead of the two-part speed+FEC handshake."""
    system_up = system_name.upper().strip()
    fec_up = (fec_type or "").upper().strip()
    speed_tag = (olivia_speed or "").replace("/", "_")
    if not fec_up or not speed_tag:
        return None
    return RADIOTERMINAL_MODE_MAP.get(f"{system_up}_{speed_tag}_{fec_up}")


_populate_from_registry()


# ===================================================================
#  TX — Encoder
# ===================================================================

def _snap_center(center_freq: float) -> float:
    """Snap an RSID centre frequency to the FFT-bin grid.

    The analysis FFT bin width equals RSID_TONE_SPACING (11025/1024 Hz). Unless
    the centre is an integer multiple of that spacing, every transmitted tone
    falls between two adjacent bins, energy splits across them, and the RX
    argmax becomes marginal. Snapping the centre keeps every tone bin-aligned
    at the 11025 Hz analysis rate. The few-Hz shift is well inside fldigi's
    wide RSID search, so on-air interoperability is unaffected.
    """
    return round(center_freq / RSID_TONE_SPACING) * RSID_TONE_SPACING


def encode(code: int) -> List[int]:
    """Encode an RSID code into 15 GF(16) symbols — identical to fldigi Encode().

    Input code can be 0..4095 (12 bits, 3 nibbles).
    Returns a list of 15 integers, each in 0..15.
    """
    rsid = [0] * RSID_NSYMBOLS
    rsid[0] = (code >> 8) & 0x0F
    rsid[1] = (code >> 4) & 0x0F
    rsid[2] = code & 0x0F

    for i in range(12):
        for j in range(RSID_NSYMBOLS - 1, 0, -1):
            rsid[j] = rsid[j - 1] ^ SQUARES[(rsid[j] << 4) + INDICES[i]]
        rsid[0] = SQUARES[(rsid[0] << 4) + INDICES[i]]

    return rsid


def generate_rsid_audio(
    code: int,
    center_freq: float = 1500.0,
    output_sr: float = 11025.0,
    amplitude: float = 0.8,
) -> np.ndarray:
    """Generate RSID tone sequence audio at the requested sample rate.

    Includes 5-symbol silence before and after, matching fldigi behaviour.
    """
    rsid_symbols = encode(code)
    sym_len = int(np.floor(RSID_SYMLEN * output_sr))
    center_freq = _snap_center(center_freq)

    silence = np.zeros(sym_len, dtype=np.float64)
    parts: List[np.ndarray] = []

    for _ in range(RSID_SILENCE_SYMBOLS):
        parts.append(silence)

    fr = center_freq - 7.0 * RSID_TONE_SPACING
    phase = 0.0

    for tone_idx in rsid_symbols:
        freq = fr + tone_idx * RSID_TONE_SPACING
        phase_inc = 2.0 * np.pi * freq / output_sr
        samples = np.empty(sym_len, dtype=np.float64)
        for j in range(sym_len):
            phase += phase_inc
            if phase > 2.0 * np.pi:
                phase -= 2.0 * np.pi
            samples[j] = np.sin(phase)
        parts.append(samples * amplitude)

    for _ in range(RSID_SILENCE_SYMBOLS):
        parts.append(silence)

    return np.concatenate(parts).astype(np.float32)


def generate_extended_rsid_audio(
    primary_code: int,
    secondary_code: int,
    center_freq: float = 1500.0,
    output_sr: float = 11025.0,
    amplitude: float = 0.8,
) -> np.ndarray:
    """Generate an extended (2-part) RSID: ESCAPE + gap + secondary code."""
    escape_symbols = encode(primary_code)
    secondary_symbols = encode(secondary_code)
    sym_len = int(np.floor(RSID_SYMLEN * output_sr))
    center_freq = _snap_center(center_freq)

    silence = np.zeros(sym_len, dtype=np.float64)
    parts: List[np.ndarray] = []

    for _ in range(RSID_SILENCE_SYMBOLS):
        parts.append(silence)

    fr = center_freq - 7.0 * RSID_TONE_SPACING
    phase = 0.0

    for tone_idx in escape_symbols:
        freq = fr + tone_idx * RSID_TONE_SPACING
        phase_inc = 2.0 * np.pi * freq / output_sr
        samples = np.empty(sym_len, dtype=np.float64)
        for j in range(sym_len):
            phase += phase_inc
            if phase > 2.0 * np.pi:
                phase -= 2.0 * np.pi
            samples[j] = np.sin(phase)
        parts.append(samples * amplitude)

    # 10 symbol periods of silence between ESCAPE and secondary code (fldigi standard)
    for _ in range(10):
        parts.append(silence)

    phase = 0.0
    for tone_idx in secondary_symbols:
        freq = fr + tone_idx * RSID_TONE_SPACING
        phase_inc = 2.0 * np.pi * freq / output_sr
        samples = np.empty(sym_len, dtype=np.float64)
        for j in range(sym_len):
            phase += phase_inc
            if phase > 2.0 * np.pi:
                phase -= 2.0 * np.pi
            samples[j] = np.sin(phase)
        parts.append(samples * amplitude)

    for _ in range(RSID_SILENCE_SYMBOLS):
        parts.append(silence)

    return np.concatenate(parts).astype(np.float32)


def make_rsid_audio(
    system_name: str,
    center_freq: float = 1500.0,
    output_sr: float = 11025.0,
    amplitude: float = 0.8,
    olivia_speed: str = "8/250",
    fec_type: str = "",
) -> Optional[np.ndarray]:
    """High-level helper: generate RSID audio for a RadioTerminal system.

    Returns None if the system has no assigned RSID code.
    """
    info = get_rsid_for_system(system_name, olivia_speed, fec_type=fec_type)
    if info is None:
        return None
    code, is_secondary = info
    if is_secondary:
        return generate_extended_rsid_audio(
            RSID_ESCAPE, code, center_freq, output_sr, amplitude,
        )
    return generate_rsid_audio(code, center_freq, output_sr, amplitude)


# ===================================================================
#  RX — Decoder
# ===================================================================

class RSIDDecoder:
    """Fldigi-compatible RSID detector.

    Feed audio at any sample rate; the decoder resamples internally to 11025 Hz,
    performs overlapped FFTs, and matches against all known RSID codes.
    """

    def __init__(
        self,
        input_sr: float = 48000.0,
        callback: Optional[Callable] = None,
        hamming_resolution: int = 4,
        wide_search: bool = True,
        center_freq: float = 1500.0,
    ):
        self.input_sr = input_sr
        self.callback = callback
        self.hamming_resolution = hamming_resolution
        self.wide_search = wide_search
        self.center_freq = center_freq

        self._resample_ratio = RSID_SAMPLE_RATE / input_sr
        self._resample_buf = np.zeros(0, dtype=np.float64)
        self._resample_pos = 0.0
        self._input_buf = np.zeros(RSID_ARRAY_SIZE * 2, dtype=np.float64)
        self._inptr = RSID_FFT_SIZE

        self._fft_window = np.hamming(RSID_ARRAY_SIZE).astype(np.float64)
        self._fft_buckets = np.zeros((RSID_NTIMES, RSID_FFT_SIZE), dtype=np.int32)
        # Amplitude spectra of the last RSID_NTIMES hops (~120 kB), kept in
        # step with _fft_buckets so _refined_freq can interpolate the true
        # tone positions at MATCH time. The buckets alone only store argmax
        # bins, which quantises the reported frequency to RSID_TONE_SPACING.
        self._amp_history = np.zeros((RSID_NTIMES, RSID_FFT_SIZE), dtype=np.float64)
        # v141: the same two histories for the half-bin-shifted spectrum (see
        # RSID_HALF_BIN), and the per-sample shift multiplier.
        self._fft_buckets2 = np.zeros_like(self._fft_buckets)
        self._amp_history2 = np.zeros_like(self._amp_history)
        self._half_bin_shift = np.exp(
            -1j * np.pi * np.arange(RSID_ARRAY_SIZE, dtype=np.float64) / RSID_ARRAY_SIZE)

        self._primary_codes = self._build_code_table(RSID_PRIMARY)
        self._secondary_codes = self._build_code_table(RSID_SECONDARY)
        self._primary_sym_mat = self._build_symbol_matrix(self._primary_codes)
        self._secondary_sym_mat = self._build_symbol_matrix(self._secondary_codes)

        self._secondary_timeout = 0.0
        self._found_escape = False
        # Where the ESCAPE was heard. A secondary code has to sit there too.
        self._escape_freq = 0.0
        # Confirmation window: best candidate seen but not yet reported.
        self._pending: Optional[dict] = None

    @staticmethod
    def _build_code_table(table: Dict[int, str]) -> List[Tuple[int, str, np.ndarray]]:
        result = []
        for code, name in table.items():
            if code == 0:
                continue
            symbols = np.array(encode(code), dtype=np.int32)
            result.append((code, name, symbols))
        return result

    @staticmethod
    def _build_symbol_matrix(codes: List[Tuple[int, str, np.ndarray]]) -> np.ndarray:
        """Pre-build (n_codes, RSID_NSYMBOLS) int32 matrix for vectorised matching."""
        if not codes:
            return np.zeros((0, RSID_NSYMBOLS), dtype=np.int32)
        return np.array([c[2] for c in codes], dtype=np.int32)

    def reset(self):
        self._input_buf[:] = 0
        self._inptr = RSID_FFT_SIZE
        self._fft_buckets[:] = 0
        self._amp_history[:] = 0
        self._fft_buckets2[:] = 0
        self._amp_history2[:] = 0
        self._secondary_timeout = 0.0
        self._found_escape = False
        self._escape_freq = 0.0
        self._pending = None
        self._resample_buf = np.zeros(0, dtype=np.float64)
        self._resample_pos = 0.0

    def set_center_freq(self, freq: float):
        self.center_freq = freq

    def _resample(self, audio: np.ndarray) -> np.ndarray:
        """Linear-interpolation resampler to 11025 Hz with overlap handling.

        The read position is a FRACTIONAL phase carried across calls
        (``_resample_pos``).  Restarting the index grid at 0 for every audio
        block re-anchored the decimation phase on each block boundary, which
        both stretched the timeline (measured 11074 instead of 11025 output
        samples per second at 48 kHz, 11061 at 44.1 kHz) and put a step
        discontinuity into the resampled stream 50 times a second.  The
        detector correlates over a 1.39 s burst, so that jitter cost real
        detections — worst at 44100 (RTTY, LightFHSS), where the exact 4:1
        ratio makes every boundary a whole-sample jump.
        """
        if abs(self._resample_ratio - 1.0) < 1e-6:
            return audio.astype(np.float64)

        combined = np.concatenate([self._resample_buf, audio.astype(np.float64)])
        step = 1.0 / self._resample_ratio          # input samples per output sample
        start = self._resample_pos                 # fractional read position in `combined`

        # Highest usable source index is len-2: interpolation reads idx and idx+1.
        out_len = int(np.floor((len(combined) - 2 - start) / step)) + 1
        if out_len < 1:
            self._resample_buf = combined
            return np.zeros(0, dtype=np.float64)

        indices_f = start + np.arange(out_len, dtype=np.float64) * step
        idx_i = indices_f.astype(np.int64)
        frac = indices_f - idx_i

        result = combined[idx_i] * (1.0 - frac) + combined[idx_i + 1] * frac

        # Keep the last sample actually read, so the carried phase stays valid
        # (and stays >= 0) no matter how large `step` is.
        last_i = int(idx_i[-1])
        self._resample_buf = combined[last_i:]
        self._resample_pos = (start + out_len * step) - last_i
        return result

    def feed(self, audio: np.ndarray):
        """Feed raw audio samples. Callback fires when RSID is detected."""
        resampled = self._resample(audio.flatten())
        if len(resampled) == 0:
            return

        pos = 0
        while pos < len(resampled):
            space = RSID_ARRAY_SIZE * 2 - self._inptr
            chunk = resampled[pos:pos + space]
            n = len(chunk)
            self._input_buf[self._inptr:self._inptr + n] = chunk
            self._inptr += n
            pos += n

            while self._inptr >= RSID_ARRAY_SIZE:
                self._search()
                self._input_buf[:RSID_ARRAY_SIZE * 2 - RSID_FFT_SAMPLES] = \
                    self._input_buf[RSID_FFT_SAMPLES:RSID_ARRAY_SIZE * 2]
                self._inptr -= RSID_FFT_SAMPLES

    _search_count = 0

    def _search(self):
        self._search_count += 1
        if self._search_count % 500 == 0:
            print(f"[RSID:HEARTBEAT] search #{self._search_count} "
                  f"secondary_timeout={self._secondary_timeout:.2f}")
        if self.wide_search:
            bin_low = 3
            bin_high = RSID_FFT_SIZE - 32
        else:
            bpf = RSID_ARRAY_SIZE / RSID_SAMPLE_RATE
            bin_low = max(3, int((self.center_freq - 200.0) * bpf))
            bin_high = min(RSID_FFT_SIZE - 32, int((self.center_freq + 200.0) * bpf))

        windowed = self._input_buf[:RSID_ARRAY_SIZE] * self._fft_window
        spectrum = np.fft.rfft(windowed)
        ampl = np.abs(spectrum[:RSID_FFT_SIZE]) ** 2
        # v141: the half-bin-shifted spectrum (bins 0..511 of the full FFT of the
        # complex product sit at (k + 0.5) * RSID_TONE_SPACING).
        ampl2 = np.abs(np.fft.fft(windowed * self._half_bin_shift)[:RSID_FFT_SIZE]) ** 2

        # Shift both bucket histories (and the amplitude histories that mirror them)
        for buckets, amps, a in ((self._fft_buckets, self._amp_history, ampl),
                                 (self._fft_buckets2, self._amp_history2, ampl2)):
            buckets[:-1] = buckets[1:]
            buckets[-1] = 0
            amps[:-1] = amps[1:]
            amps[-1] = a
            self._calculate_buckets(a, bin_low, bin_high, buckets[-1])

        if self._secondary_timeout > 0:
            self._secondary_timeout -= RSID_FFT_SAMPLES / RSID_SAMPLE_RATE
            if self._secondary_timeout <= 0:
                self._found_escape = False
                self.reset()
                return

            found2, code2, name2, bin2, dist2, shifted2 = self._search_both(self._secondary_codes)
            self._consider(found2, code2, name2, bin2, dist2, shifted2)
            return

        found1, code1, name1, bin1, dist1, shifted1 = self._search_both(self._primary_codes)
        # ESCAPE only opens the secondary listening window; fire it immediately.
        if found1 and code1 == RSID_ESCAPE and self._pending is None:
            self._secondary_timeout = 27 * RSID_SYMLEN
            self._found_escape = True
            self._escape_freq = self._bin_freq(bin1, shifted1)
            return
        self._consider(found1, code1, name1, bin1, dist1, shifted1)

    def _search_both(self, codes: List[Tuple[int, str, np.ndarray]]):
        """Code match on the plain and on the half-bin-shifted analysis (v141);
        the lower Hamming distance wins, the plain one on a tie. Returns
        (found, code, name, best_bin, dist, shifted)."""
        r1 = self._search_amp(codes)
        r2 = self._search_amp(codes, shifted=True)
        if r2[0] and (not r1[0] or r2[4] < r1[4]):
            return r2 + (True,)
        return r1 + (False,)

    @staticmethod
    def _bin_freq(best_bin: int, shifted: bool = False) -> float:
        """Centre frequency a match at `best_bin` corresponds to (+ half a bin
        when the match came from the shifted analysis)."""
        return ((best_bin + (RSID_NSYMBOLS - 1) / 2.0)
                * RSID_SAMPLE_RATE / (2 * RSID_FFT_SIZE)
                + (RSID_HALF_BIN if shifted else 0.0))

    def _refined_freq(self, best_bin: int, code: int, shifted: bool = False) -> float:
        """Sub-bin centre-frequency estimate at MATCH time.

        `_bin_freq` is quantised to RSID_TONE_SPACING (~10.77 Hz), so the
        reported centre can be ~5 Hz off — enough to matter for narrow modes
        (Olivia tones are 31.25 Hz apart) behind a mistuned radio. The
        amplitude spectra of the matched symbol slices are still in
        `_amp_history`: for each of the 15 symbols, take the local peak
        within ±1 bin of the expected tone, parabolic-interpolate its
        position on log power, and take the median over the slices (robust
        against the up-to-4 corrupted symbols a match may contain). Runs
        only on detection — zero cost in idle listening. Falls back to the
        coarse estimate when too few slices are usable.
        """
        try:
            symbols = encode(code)
            time_indices = 1 + 2 * np.arange(RSID_NSYMBOLS, dtype=np.intp)
            history = self._amp_history2 if shifted else self._amp_history
            offsets = []
            for k, tone in enumerate(symbols):
                row = history[time_indices[k]]
                b = best_bin + int(tone)
                if b < 2 or b > RSID_FFT_SIZE - 3:
                    continue
                m = b - 1 + int(np.argmax(row[b - 1:b + 2]))
                p0, p1, p2 = np.log(np.maximum(row[m - 1:m + 2], 1e-30))
                denom = p0 - 2.0 * p1 + p2
                if denom >= -1e-12:        # not a concave peak — corrupted slice
                    continue
                delta = 0.5 * (p0 - p2) / denom
                if abs(delta) > 1.0:
                    continue
                offsets.append((m + delta) - tone)
            if len(offsets) < 5:
                return self._bin_freq(best_bin, shifted)
            est_bin = float(np.median(offsets))
            return ((est_bin + (RSID_NSYMBOLS - 1) / 2.0)
                    * RSID_SAMPLE_RATE / (2 * RSID_FFT_SIZE)
                    + (RSID_HALF_BIN if shifted else 0.0))
        except Exception:
            return self._bin_freq(best_bin, shifted)

    def _consider(self, found, code, name, best_bin, dist, shifted=False):
        """Confirmation-window arbiter: collect candidates over a few hops and
        report the lowest-distance one, so a cyclic-shift neighbour (dist=1)
        cannot pre-empt the true code (dist=0). See RSID_CONFIRM_HOPS."""
        if found and code != RSID_ESCAPE:
            if self._pending is None or dist < self._pending["dist"]:
                freq = self._refined_freq(best_bin, code, shifted)
                self._pending = {"code": code, "name": name, "freq": freq,
                                 "dist": dist, "hops": RSID_CONFIRM_HOPS}
                if dist == 0:
                    # Perfect alignment can never be beaten — report at once.
                    self._fire_pending()
                    return

        if self._pending is not None:
            self._pending["hops"] -= 1
            if self._pending["hops"] <= 0:
                self._fire_pending()

    def _fire_pending(self):
        p = self._pending
        if p is not None and self.callback:
            self.callback(p["name"], p["code"], p["freq"])
        self.reset()

    def _calculate_buckets(self, ampl: np.ndarray, bin_low: int, bin_high: int,
                           row: Optional[np.ndarray] = None):
        """Per hop: for every start bin in [bin_low, limit) the argmax over the
        31-bin span above it (the tone index a code symbol would have there).
        Vectorised in v141 - bucket for bucket identical to the former Python
        loop at about half the cost,
        which pays for the second analysis."""
        if row is None:
            row = self._fft_buckets[-1]
        limit = min(bin_high - RSID_NTIMES, RSID_FFT_SIZE - RSID_NTIMES - 2)
        if limit > bin_low:
            row[bin_low:limit] = np.argmax(
                sliding_window_view(ampl, RSID_NTIMES + 1)[bin_low:limit], axis=1)

    def _search_amp(
        self, codes: List[Tuple[int, str, np.ndarray]], shifted: bool = False,
    ) -> Tuple[bool, int, str, int, int]:
        if not codes:
            return (False, 0, "", -1, 99)

        bin_low = 3
        bin_high = RSID_FFT_SIZE - 32

        if not self.wide_search:
            bpf = RSID_ARRAY_SIZE / RSID_SAMPLE_RATE
            bin_low = max(3, int((self.center_freq - 200.0) * bpf))
            bin_high = min(RSID_FFT_SIZE - 32, int((self.center_freq + 200.0) * bpf))

        # Secondary half: search ONLY where the ESCAPE was heard. The gate
        # below already rejects a winner outside ESCAPE +/- RSID_ESCAPE_FREQ_TOL,
        # but it was applied AFTER the argmin over the whole wide band, so any
        # steady tone anywhere in 0-5.5 kHz (code 713 = fifteen equal symbols)
        # won the argmin at dist 0-2, got rejected, and the real code on that
        # hop was never looked at (v123: B's mic spur at 4.0 kHz masked 811 on
        # every hop). Narrow the window BEFORE the argmin instead; one extra
        # bin each side so the gate, not the window edge, decides the border.
        if codes is self._secondary_codes and self._escape_freq > 0.0:
            bpf = RSID_ARRAY_SIZE / RSID_SAMPLE_RATE
            half = (RSID_NSYMBOLS - 1) / 2.0
            bin_low = max(bin_low, int((self._escape_freq - RSID_ESCAPE_FREQ_TOL) * bpf - half) - 1)
            bin_high = min(bin_high, int((self._escape_freq + RSID_ESCAPE_FREQ_TOL) * bpf - half) + RSID_NTIMES + 2)

        n_bins = bin_high - RSID_NTIMES - bin_low
        if n_bins <= 0:
            return (False, 0, "", -1, 99)

        sym_mat = (self._primary_sym_mat if codes is self._primary_codes
                   else self._secondary_sym_mat)

        time_indices = 1 + 2 * np.arange(RSID_NSYMBOLS, dtype=np.intp)
        buckets = self._fft_buckets2 if shifted else self._fft_buckets
        observed = buckets[time_indices][:, bin_low:bin_low + n_bins]
        tag = " half-bin" if shifted else ""

        mismatches = np.sum(sym_mat[:, :, None] != observed[None, :, :], axis=1)

        min_per_code = np.min(mismatches, axis=1)
        best_code_idx = int(np.argmin(min_per_code))
        best_dist = int(min_per_code[best_code_idx])

        if best_dist <= self.hamming_resolution:
            best_bin = bin_low + int(np.argmin(mismatches[best_code_idx]))
            code, name, _ = codes[best_code_idx]

            freq_hz = self._bin_freq(best_bin, shifted)
            # Frequency gate. An extended RSID is ONE transmission at ONE centre
            # frequency, so a secondary code must be found where its own ESCAPE
            # was heard - a match anywhere else is a coincidence in some other
            # signal. Tying it to the RX centre instead is not enough: a station
            # in a LightFHSS QSO heard its OWN code match perfectly (dist=0) at
            # 818 Hz, threw it out on the +/-500 Hz window, and then accepted a
            # VGR4FSK code one symbol wrong (dist=1) at 1044 Hz because that one
            # happened to fall inside the window - which switched it out of the
            # mode in mid-QSO and left it deaf (v77).
            ref_freq = self._escape_freq if self._escape_freq > 0.0 else self.center_freq
            ref_tol = RSID_ESCAPE_FREQ_TOL if self._escape_freq > 0.0 else 750.0
            if ref_freq > 0.0 and abs(freq_hz - ref_freq) > ref_tol:
                print(f"[RSID:REJECT] {name} code={code} freq={freq_hz:.1f}Hz too far "
                      f"from {'its ESCAPE at' if self._escape_freq > 0.0 else 'center'} "
                      f"{ref_freq:.1f}Hz "
                      f"(delta={abs(freq_hz - ref_freq):.0f}Hz > {ref_tol:.0f}Hz) "
                      f"dist={best_dist}")
                return (False, 0, "", -1, 99)

            second_best = np.partition(min_per_code, 1)[1] if len(min_per_code) > 1 else 15
            # A near-perfect match (0-1 wrong symbols) is essentially never a
            # coincidence, so accept it even if another code ties. Only treat a
            # tie as genuinely ambiguous when the winner is already marginal.
            if best_dist > 1 and best_dist == second_best:
                print(f"[RSID:REJECT] {name} code={code} ambiguous: "
                      f"best_dist={best_dist} == second_best={second_best}")
                return (False, 0, "", -1, 99)

            obs_at_bin = observed[:, best_bin - bin_low]
            valid_symbols = int(np.sum((obs_at_bin >= 0) & (obs_at_bin <= 15)))
            if valid_symbols < RSID_NSYMBOLS - 3:
                print(f"[RSID:REJECT] {name} code={code} only {valid_symbols}/{RSID_NSYMBOLS} "
                      f"valid symbols (0-15 range)")
                return (False, 0, "", -1, 99)

            print(f"[RSID:MATCH] {name} code={code} dist={best_dist} freq={freq_hz:.1f}Hz "
                  f"second_best_dist={int(second_best)} valid_syms={valid_symbols}{tag}")
            return (True, code, name, best_bin, best_dist)

        if best_dist <= 5:
            code, name, _ = codes[best_code_idx]
            best_bin = bin_low + int(np.argmin(mismatches[best_code_idx]))
            freq_hz = self._bin_freq(best_bin, shifted)
            print(f"[RSID:NEAR] {name} code={code} dist={best_dist} freq={freq_hz:.1f}Hz "
                  f"(threshold={self.hamming_resolution}){tag}")

        return (False, 0, "", -1, 99)


class RSIDReceiver:
    """Thread-safe RSID receiver that runs detection in a background thread."""

    def __init__(
        self,
        input_sr: float = 48000.0,
        callback: Optional[Callable] = None,
        wide_search: bool = True,
        center_freq: float = 1500.0,
        hamming_resolution: int = 4,
    ):
        # A large queue: the detector relies on *contiguous* audio (overlapped
        # FFTs + a 30-slice history). Dropping blocks under load tears the
        # symbol timeline apart and is a prime cause of intermittent misses,
        # so size the queue to absorb several seconds of backlog.
        self._queue: queue.Queue = queue.Queue(maxsize=1000)
        self._dropped = 0
        self._callback = callback
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._decoder = RSIDDecoder(
            input_sr=input_sr,
            callback=self._on_detected,
            wide_search=wide_search,
            center_freq=center_freq,
            hamming_resolution=hamming_resolution,
        )

    def _on_detected(self, name: str, code: int, freq: float):
        if self._callback:
            self._callback(name, code, freq)

    def start(self):
        if self._running:
            return
        self._running = True
        try:
            while not self._queue.empty():
                self._queue.get_nowait()
        except Exception:
            pass
        self._decoder.reset()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        try:
            self._queue.put(None, timeout=0.5)
        except queue.Full:
            pass
        t = self._thread
        if t is not None:
            try:
                t.join(timeout=1.0)
            except RuntimeError:
                pass
            self._thread = None

    def set_center_freq(self, freq: float):
        self._decoder.set_center_freq(freq)

    def feed(self, audio: np.ndarray):
        if not self._running:
            return
        try:
            self._queue.put_nowait(audio.copy())
        except queue.Full:
            # Queue overflow tears a hole in the contiguous audio stream the
            # detector depends on. Drop the oldest block (least-bad option on
            # the realtime audio thread) but surface it so the discontinuity
            # is diagnosable instead of silently corrupting detection.
            self._dropped += 1
            if self._dropped % 50 == 1:
                print(f"[RSID RX] queue full — dropped {self._dropped} audio "
                      f"block(s); detector starved (CPU backlog)")
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(audio.copy())
            except queue.Full:
                pass

    def _worker(self):
        while self._running:
            try:
                data = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if data is None:
                break
            try:
                self._decoder.feed(data)
            except Exception as e:
                print(f"[RSID RX] decoder error: {e}")
