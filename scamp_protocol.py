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
SCAMP protocol ported from scamp_protocol.cxx/.h

Goal: match wire format used by the original SCAMP implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

# ---- Constants from scamp_protocol.h ----

SCAMP_VERSION_NO = "0.91"

PROTOCOL_SCAMP_FSK = 6
PROTOCOL_SCAMP_OOK = 7
PROTOCOL_SCAMP_FSK_FAST = 8
PROTOCOL_SCAMP_FSK_SLOW = 9
PROTOCOL_SCAMP_OOK_SLOW = 10
PROTOCOL_SCAMP_FSK_VSLW = 11

SCAMP_RES_CODE_END_TRANSMISSION = 0b000000111100
SCAMP_RES_CODE_END_TRANSMISSION_FRAME = 0x1B75426C

SCAMP_SOLID_CODEWORD = 0b111111111111111111111111111111
SCAMP_DOTTED_CODEWORD = 0b101010101010101010101010101010
SCAMP_INIT_CODEWORD = 0b111111111111111111111111010101
SCAMP_SYNC_CODEWORD = 0b111110110100011001110100011110  # 0x3ED19D1E

SCAMP_THRESHOLD_COUNTER_MAX = 2000
SCAMP_BLANK_CODEWORD = 0xAAAAAAAA

SCAMP_PWR_THR_DEF_FSK = 0
SCAMP_PWR_THR_DEF_OOK = 3

SCAMP_AVG_CT_PWR2_FSK = 9
SCAMP_AVG_CT_PWR2_OOK = 12

SCAMP_TRANS_STATE_IDLE = 0
SCAMP_TRANS_STATE_WAIT_CHAR = 1
SCAMP_TRANS_STATE_TRANS = 2

# ---- Tables from scamp_protocol.cxx ----

_GOLAY_MATRIX_12 = [
    0b110111000101,
    0b101110001011,
    0b011100010111,
    0b111000101101,
    0b110001011011,
    0b100010110111,
    0b000101101111,
    0b001011011101,
    0b010110111001,
    0b101101110001,
    0b011011100011,
    0b111111111110,
]

# 6-bit symbol table (index 0 unused)
_SCAMP_6BIT_SYMBOLS = [
    0x00, 0x08, 0x0D, 0x20, 0x21, 0x22, 0x27, 0x28,
    0x29, 0x2A, 0x2B, 0x2C, 0x2D, 0x2E, 0x2F, 0x30,
    0x31, 0x32, 0x33, 0x34, 0x35, 0x36, 0x37, 0x38,
    0x39, 0x3A, 0x3B, 0x3D, 0x3F, 0x40, 0x41, 0x42,
    0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4A,
    0x4B, 0x4C, 0x4D, 0x4E, 0x4F, 0x50, 0x51, 0x52,
    0x53, 0x54, 0x55, 0x56, 0x57, 0x58, 0x59, 0x5A,
    0x5C, 0x5E, 0x60, 0x7E,
]

def _hamming_weight_16(n: int) -> int:
    n &= 0xFFFF
    # Kernighan
    s = 0
    while n:
        n &= n - 1
        s += 1
    return s

def _hamming_weight_30(n: int) -> int:
    n &= 0x3FFFFFFF
    s = 0
    while n:
        n &= n - 1
        s += 1
    return s

def _golay_mult(wd_enc: int) -> int:
    wd_enc &= 0x0FFF
    enc = 0
    # C++: for (i=12;i>0;) { i--; if (wd_enc & 1) enc ^= matrix[i]; wd_enc >>= 1; }
    for i in range(12, 0, -1):
        idx = i - 1
        if wd_enc & 1:
            enc ^= _GOLAY_MATRIX_12[idx]
        wd_enc >>= 1
    return enc & 0x0FFF

def golay_encode_24(wd_enc: int) -> int:
    wd_enc &= 0x0FFF
    parity = _golay_mult(wd_enc)
    return ((parity & 0x0FFF) << 12) | wd_enc

def golay_decode_12(codeword_24: int) -> Tuple[int, int]:
    """
    Returns: (decoded_12bit, biterrs). If uncorrectable: (0xFFFF, biterrs=-1)
    """
    codeword_24 &= 0xFFFFFF
    enc = codeword_24 & 0x0FFF
    parity = (codeword_24 >> 12) & 0x0FFF

    syndrome = _golay_mult(enc) ^ parity
    biterr = _hamming_weight_16(syndrome)
    if biterr <= 3:
        return enc, biterr

    parity_syndrome = _golay_mult(parity) ^ enc
    biterr = _hamming_weight_16(parity_syndrome)
    if biterr <= 3:
        return (enc ^ parity_syndrome) & 0x0FFF, biterr

    # Flip each data bit
    for i in range(12, 0, -1):
        idx = i - 1
        biterr = _hamming_weight_16(syndrome ^ _GOLAY_MATRIX_12[idx])
        if biterr <= 2:
            flip_mask = (0x800 >> idx)  # matches C++: (((uint16_t)0x800) >> i)
            return (enc ^ flip_mask) & 0x0FFF, biterr + 1

    # Flip each parity bit
    for i in range(12, 0, -1):
        idx = i - 1
        par_bit_synd = parity_syndrome ^ _GOLAY_MATRIX_12[idx]
        biterr = _hamming_weight_16(par_bit_synd)
        if biterr <= 2:
            return (enc ^ par_bit_synd) & 0x0FFF, biterr + 1

    return 0xFFFF, -1

def scamp_add_reversal_bits(codeword_24: int) -> int:
    """
    Input: 24-bit Golay codeword. Output: 30-bit SCAMP word with reversal bits inserted.
    Ported from scamp_add_reversal_bits().
    """
    codeword_24 &= 0xFFFFFF
    outword = 0
    cw = codeword_24
    for i in range(6):
        if i > 0:
            outword = (outword << 5) & 0xFFFFFFFF
        cw = (cw << 4) & 0xFFFFFFFF
        temp = (cw >> 24) & 0x0F
        outword |= (temp | (((temp & 0x08) ^ 0x08) << 1))
    return outword & 0x3FFFFFFF

def scamp_remove_reversal_bits(outword_30: int) -> int:
    """
    Input: 30-bit SCAMP word. Output: 24-bit Golay codeword.
    Ported from scamp_remove_reversal_bits().
    """
    outword = outword_30 & 0x3FFFFFFF
    codeword = 0
    ow = outword
    for i in range(6):
        if i > 0:
            ow = (ow << 5) & 0xFFFFFFFF
            codeword = (codeword << 4) & 0xFFFFFFFF
        temp = (ow >> 25) & 0x0F
        codeword |= temp
    return codeword & 0xFFFFFF

def _is_data_code(x: int) -> bool:
    return (x & 0x0F00) == 0x0F00

def _res_code_bits_set(x: int) -> bool:
    return (x & 0x03C) == 0x03C

def _is_res_code(x: int) -> bool:
    return _res_code_bits_set(x) and (not _is_data_code(x))

def _code_word_to_bytes(code: int) -> List[int]:
    """
    Decode 12-bit code to 1-2 bytes (0-255).
    Mirrors scamp_code_word_to_bytes().
    """
    code &= 0x0FFF
    if _is_data_code(code):
        return [code & 0xFF]

    c1 = code & 0x3F
    if c1 == 0 or c1 >= len(_SCAMP_6BIT_SYMBOLS):
        return []
    out = [int(_SCAMP_6BIT_SYMBOLS[c1])]

    c2 = (code >> 6) & 0x3F
    if c2 == 0 or c2 >= len(_SCAMP_6BIT_SYMBOLS):
        return out
    out.append(int(_SCAMP_6BIT_SYMBOLS[c2]))
    return out

def _find_code_in_table(c: int) -> int:
    """
    Returns 6-bit code (1..59) or 0xFF if not found.
    Mirrors scamp_find_code_in_table().
    """
    c &= 0xFF
    if 97 <= c <= 122:
        c -= 32
    if c == 0x0A:
        c = 0x0D
    if c == 127:
        c = 0x08
    for i in range(1, len(_SCAMP_6BIT_SYMBOLS)):
        if _SCAMP_6BIT_SYMBOLS[i] == c:
            return i
    return 0xFF

@dataclass
class ScampState:
    protocol: int = PROTOCOL_SCAMP_FSK

    # RX
    current_bit_no: int = 0
    current_word: int = SCAMP_BLANK_CODEWORD

    ct_average: int = 0
    ct_sum: int = 0

    fsk: int = 1
    reset_protocol: int = 0

    demod_samples_per_bit: int = 15
    demod_edge_window: int = 4
    power_thr_min: int = 0

    demod_sample_no: int = 0
    edge_ctr: int = 0
    next_edge_ctr: int = 0
    polarity: int = 0
    resync: int = 0
    cur_demod_edge_window: int = 0

    bitflips_in_phase: int = 0
    bitflips_lag: int = 0
    bitflips_lead: int = 0
    bitflips_ctr: int = 0

    edge_thr: int = 0
    power_thr: int = 0
    squelch_thr: int = 0

    bit_edge_val: int = 0
    max_bit_edge_val: int = 0
    cur_bit: int = 0

    demod_buffer: List[int] = None  # initialized in init()

    last_code: int = 0
    duplicate_code: int = 0xFFFF
    threshold_counter: int = 0

    recv_chars: List[int] = None  # [c1, c2]

    # TX
    trans_state: int = SCAMP_TRANS_STATE_IDLE
    frames: List[int] = None
    frames_num_max: int = 0
    resync_frames_count: int = 0
    code_word: int = 0
    resync_frames: int = 0
    repeat_frames: int = 1

class ScampProtocol:
    """
    Combined TX/RX protocol state, matching original SCAMP_protocol.
    """
    def __init__(self) -> None:
        self.sc = ScampState()

    def init(self, protocol: int) -> None:
        sc = self.sc
        # reset all fields like memset
        self.sc = ScampState()
        sc = self.sc
        sc.protocol = int(protocol)

        if sc.protocol == PROTOCOL_SCAMP_OOK:
            sc.demod_samples_per_bit = 64 // 4
            sc.fsk = 0
            sc.demod_edge_window = 4
        elif sc.protocol == PROTOCOL_SCAMP_FSK:
            sc.demod_samples_per_bit = 60 // 4
            sc.fsk = 1
            sc.demod_edge_window = 4
        elif sc.protocol == PROTOCOL_SCAMP_FSK_FAST:
            sc.demod_samples_per_bit = 24 // 4
            sc.fsk = 1
            sc.demod_edge_window = 2
        elif sc.protocol == PROTOCOL_SCAMP_OOK_SLOW:
            sc.demod_samples_per_bit = 144 // 4
            sc.demod_edge_window = 4
            sc.fsk = 0
        elif sc.protocol in (PROTOCOL_SCAMP_FSK_SLOW, PROTOCOL_SCAMP_FSK_VSLW):
            sc.demod_samples_per_bit = 144 // 4
            sc.demod_edge_window = 4
            sc.fsk = 1
        else:
            # fall back
            sc.demod_samples_per_bit = 60 // 4
            sc.fsk = 1
            sc.demod_edge_window = 4

        sc.power_thr_min = (sc.demod_samples_per_bit * 4) * (SCAMP_PWR_THR_DEF_FSK if sc.fsk else SCAMP_PWR_THR_DEF_OOK)

        if sc.fsk:
            sc.edge_thr = sc.power_thr
        else:
            sc.edge_thr = (sc.power_thr << 1)

        sc.duplicate_code = 0xFFFF

        sc.demod_buffer = [0 for _ in range(max(16, int(sc.demod_samples_per_bit) + 4))]
        sc.recv_chars = [-1, -1]
        self._retrain()

    def set_resync_repeat_frames(self, resync_frames: int, repeat_frames: int) -> None:
        sc = self.sc
        if resync_frames < 0 or resync_frames > 9:
            resync_frames = 0
        if repeat_frames < 1 or repeat_frames > 9:
            repeat_frames = 1
        sc.resync_frames = int(resync_frames)
        sc.repeat_frames = int(repeat_frames)

    # ---------------- RX ----------------

    def decode_process(self, mag1: float, mag2: float) -> Tuple[int, int]:
        sc = self.sc
        sc.recv_chars[0] = -1
        sc.recv_chars[1] = -1
        imag1 = int(mag1 * 16384.0)
        imag2 = int(mag2 * 16384.0)
        self._new_sample(imag1 & 0xFFFF, imag2 & 0xFFFF)
        return sc.recv_chars[0], sc.recv_chars[1]

    def _reset_codeword(self) -> None:
        sc = self.sc
        sc.current_bit_no = 0
        sc.current_word = SCAMP_BLANK_CODEWORD
        sc.bitflips_in_phase = 0
        sc.bitflips_lag = 0
        sc.bitflips_lead = 0
        sc.bitflips_ctr = 0

    def _retrain(self) -> None:
        sc = self.sc
        sc.cur_demod_edge_window = sc.demod_samples_per_bit
        self._reset_codeword()
        sc.last_code = 0
        sc.resync = 0

    def _decode_frame(self, fr_30: int) -> None:
        sc = self.sc
        fr_24 = scamp_remove_reversal_bits(fr_30)
        gf, biterrs = golay_decode_12(fr_24)

        if gf == 0xFFFF:
            sc.recv_chars[0] = ord('#')
            return

        if not _is_data_code(gf):
            if _res_code_bits_set(gf):
                if gf == SCAMP_RES_CODE_END_TRANSMISSION:
                    sc.reset_protocol = 1
                    sc.recv_chars[0] = ord('\\')
                    sc.recv_chars[1] = ord('\r')
                return
            if gf == sc.last_code:
                return

        sc.last_code = gf
        bs = _code_word_to_bytes(gf)
        if len(bs) >= 1:
            sc.recv_chars[0] = bs[0]
        if len(bs) >= 2:
            sc.recv_chars[1] = bs[1]

    def _new_sample(self, channel_1: int, channel_2: int) -> None:
        sc = self.sc

        # demodulate
        if sc.protocol in (PROTOCOL_SCAMP_OOK, PROTOCOL_SCAMP_OOK_SLOW):
            demod_sample = int(channel_1) - int(sc.power_thr)
            max_val = int(channel_1)
        else:
            demod_sample = int(channel_1) - int(channel_2)
            max_val = int(channel_2) if channel_2 > channel_1 else int(channel_1)

        sc.ct_sum += max_val

        # AGC / thresholds
        if sc.fsk:
            sc.ct_average += 1
            if sc.ct_average >= (1 << SCAMP_AVG_CT_PWR2_FSK):
                temp = sc.ct_sum >> SCAMP_AVG_CT_PWR2_FSK
                sc.edge_thr = temp if temp > sc.power_thr_min else sc.power_thr_min
                sc.power_thr = sc.edge_thr >> 1
                if sc.protocol != PROTOCOL_SCAMP_FSK_FAST:
                    sc.edge_thr = (sc.edge_thr * 3) // 2
                sc.squelch_thr = sc.power_thr
                sc.ct_average = 0
                sc.ct_sum = 0
        else:
            sc.ct_average += 1
            if sc.ct_average >= (1 << SCAMP_AVG_CT_PWR2_OOK):
                temp = sc.ct_sum >> SCAMP_AVG_CT_PWR2_OOK
                sc.edge_thr = temp if temp > sc.power_thr_min else sc.power_thr_min
                sc.edge_thr >>= 1
                sc.power_thr = sc.edge_thr
                sc.squelch_thr = sc.power_thr >> 1
                sc.ct_average = 0
                sc.ct_sum = 0

        # edge detection using demod_buffer as ring (1 bit period)
        idx = sc.demod_sample_no
        prev = sc.demod_buffer[idx]
        sc.bit_edge_val = abs(int(demod_sample) - int(prev))
        sc.demod_buffer[idx] = int(demod_sample)
        sc.demod_sample_no += 1
        if sc.demod_sample_no >= sc.demod_samples_per_bit:
            sc.demod_sample_no = 0

        if sc.edge_ctr > 0:
            sc.edge_ctr -= 1

        received_bit = 0

        if sc.edge_ctr < sc.cur_demod_edge_window:
            if sc.bit_edge_val > sc.edge_thr:
                if sc.bit_edge_val > sc.max_bit_edge_val:
                    sc.max_bit_edge_val = sc.bit_edge_val
                    sc.next_edge_ctr = 1
                    sc.cur_bit = int(demod_sample)
                else:
                    sc.next_edge_ctr += 1
            else:
                if sc.max_bit_edge_val != 0:
                    sc.edge_ctr = sc.demod_samples_per_bit - sc.next_edge_ctr if sc.demod_samples_per_bit > sc.next_edge_ctr else 0
                    sc.max_bit_edge_val = 0
                    received_bit = 1
                    sc.cur_demod_edge_window = sc.demod_edge_window
                else:
                    if sc.edge_ctr == 0:
                        sc.cur_bit = int(demod_sample)
                        sc.edge_ctr = sc.demod_samples_per_bit
                        received_bit = 1

        if not received_bit:
            return

        # shift in received bit (polarity XOR)
        bit_val = 1 if sc.cur_bit > 0 else 0
        sc.current_word = ((sc.current_word << 1) | (sc.polarity ^ bit_val)) & 0xFFFFFFFF

        # complement-bit bookkeeping
        sc.bitflips_ctr += 1
        if sc.bitflips_ctr == 4:
            lowerbyte = sc.current_word & 0xFF
            maskbits = lowerbyte & 0x0C
            sc.bitflips_in_phase += 1 if (maskbits == 0x08 or maskbits == 0x04) else 0
            maskbits = lowerbyte & 0x18
            sc.bitflips_lag += 1 if (maskbits == 0x10 or maskbits == 0x08) else 0
            maskbits = lowerbyte & 0x06
            sc.bitflips_lead += 1 if (maskbits == 0x04 or maskbits == 0x02) else 0
        elif sc.bitflips_ctr >= 5:
            sc.bitflips_ctr = 0

        thr = 1 if max_val >= sc.squelch_thr else 0
        if thr:
            sc.threshold_counter = SCAMP_THRESHOLD_COUNTER_MAX
        else:
            if sc.threshold_counter > 0:
                sc.threshold_counter -= 1

        if sc.reset_protocol != 0:
            self._retrain()
            sc.reset_protocol = 0

        # sync logic
        if (not sc.fsk) or thr:
            hw = _hamming_weight_30((sc.current_word & 0x3FFFFFFF) ^ SCAMP_SYNC_CODEWORD)
            if hw < 4:
                self._reset_codeword()
                sc.resync = 1
                return

            hw16 = _hamming_weight_16(sc.current_word)
            if hw16 < 2 and sc.fsk:
                sc.polarity = 0 if sc.polarity else 1
                self._retrain()
                return

            if hw16 >= 15:
                self._retrain()
                return

        # frame complete?
        sc.current_bit_no += 1
        if sc.current_bit_no >= 30 and sc.resync:
            if (sc.bitflips_lead > sc.bitflips_in_phase) and (sc.bitflips_lead >= 5):
                sc.current_bit_no -= 1
                sc.bitflips_in_phase = sc.bitflips_lead
                sc.bitflips_lag = 0
                sc.bitflips_lead = 0
            else:
                if (sc.bitflips_lag > sc.bitflips_in_phase) and (sc.bitflips_lag >= 5):
                    if sc.threshold_counter > 0:
                        self._decode_frame((sc.current_word >> 1) & 0x3FFFFFFF)
                    sc.current_bit_no = 1
                    sc.bitflips_ctr = 1
                else:
                    if sc.bitflips_in_phase >= 4:
                        if sc.threshold_counter > 0:
                            self._decode_frame(sc.current_word & 0x3FFFFFFF)
                    sc.current_bit_no = 0
                    sc.bitflips_ctr = 0

                sc.bitflips_in_phase = 0
                sc.bitflips_lag = 0
                sc.bitflips_lead = 0

    # ---------------- TX ----------------

    def _add_frame_rep(self, frame_30: int, rep: int) -> None:
        sc = self.sc
        for _ in range(int(rep)):
            if len(sc.frames) >= sc.frames_num_max:
                return
            sc.frames.append(frame_30 & 0x3FFFFFFF)

    def _add_code_rep(self, code_12: int, rep: int) -> None:
        frame_24 = golay_encode_24(code_12 & 0x0FFF)
        frame_30 = scamp_add_reversal_bits(frame_24)
        self._add_frame_rep(frame_30, rep)

    def _send_start(self) -> None:
        sc = self.sc
        if sc.fsk:
            self._add_frame_rep(SCAMP_SOLID_CODEWORD, 1)
        else:
            for _ in range(4):
                self._add_frame_rep(SCAMP_DOTTED_CODEWORD, 1)
        self._add_frame_rep(SCAMP_INIT_CODEWORD, sc.repeat_frames)
        self._add_frame_rep(SCAMP_SYNC_CODEWORD, sc.repeat_frames)
        sc.trans_state = SCAMP_TRANS_STATE_TRANS

    def _send_code(self, code_12: int, rep: int) -> None:
        sc = self.sc
        code_12 &= 0x0FFF

        if (not _is_data_code(code_12)) and (not _res_code_bits_set(code_12)) and (code_12 != 0) and (code_12 == sc.duplicate_code):
            self._add_code_rep(0, sc.repeat_frames if rep else 1)

        self._add_code_rep(code_12, (sc.repeat_frames if (rep and (not _is_data_code(code_12))) else 1))
        sc.duplicate_code = code_12

        if sc.resync_frames > 0:
            sc.resync_frames_count += 1
            if sc.resync_frames_count >= sc.resync_frames:
                sc.resync_frames_count = 0
                self._add_frame_rep(SCAMP_INIT_CODEWORD, 1)
                self._add_frame_rep(SCAMP_SYNC_CODEWORD, 1)
                sc.trans_state = SCAMP_TRANS_STATE_TRANS
                sc.duplicate_code = 0xFFFF

    def send_byte_raw(self, b: int, max_frames: int = 100) -> List[int]:
        """
        Send a single raw byte (0..255) without text normalization.
        This forces the SCAMP 'data code' path (0xF00 | byte).
        """
        sc = self.sc
        sc.frames = []
        sc.frames_num_max = int(max_frames)

        bb = int(b) & 0xFF

        # Flush pending 6-bit half-code if any
        if sc.trans_state == SCAMP_TRANS_STATE_WAIT_CHAR:
            self._send_code(sc.code_word, 1)
            sc.trans_state = SCAMP_TRANS_STATE_TRANS

        # Start sequence if idle
        if sc.trans_state == SCAMP_TRANS_STATE_IDLE:
            self._send_start()

        sc.code_word = 0xF00 | bb
        self._send_code(sc.code_word, 1)
        sc.trans_state = SCAMP_TRANS_STATE_TRANS
        return sc.frames


    def send_char(self, c: int, max_frames: int = 100) -> List[int]:
        """
        Returns list of 30-bit frames for this "tick" (char / idle / EOT).
        Mirrors SCAMP_protocol::send_char().
        """
        sc = self.sc
        sc.frames = []
        sc.frames_num_max = int(max_frames)

        if c == -1:
            if sc.trans_state == SCAMP_TRANS_STATE_WAIT_CHAR:
                self._send_code(sc.code_word, 1)
            if sc.trans_state != SCAMP_TRANS_STATE_IDLE:
                self._add_frame_rep(SCAMP_RES_CODE_END_TRANSMISSION_FRAME, sc.repeat_frames)
            sc.trans_state = SCAMP_TRANS_STATE_IDLE
            sc.resync_frames_count = 0
            sc.duplicate_code = 0xFFFF
            sc.reset_protocol = 1
            return sc.frames

        if c == -2:
            if sc.trans_state == SCAMP_TRANS_STATE_WAIT_CHAR:
                self._send_code(sc.code_word, 1)
                sc.trans_state = SCAMP_TRANS_STATE_TRANS
            if sc.trans_state != SCAMP_TRANS_STATE_IDLE:
                self._send_code(0, 0)
            return sc.frames

        # normalize
        if 97 <= c <= 122:
            c -= 32

        if sc.trans_state == SCAMP_TRANS_STATE_WAIT_CHAR:
            if 0 < c <= 0xFF:
                code6 = _find_code_in_table(c)
                if code6 == 0xFF:
                    self._send_code(sc.code_word, 1)
                    sc.code_word = 0xF00 | (c & 0xFF)
                    self._send_code(sc.code_word, 1)
                else:
                    sc.code_word |= (code6 & 0x3F) << 6
                    self._send_code(sc.code_word, 1)
            sc.trans_state = SCAMP_TRANS_STATE_TRANS
            return sc.frames

        if sc.trans_state in (SCAMP_TRANS_STATE_IDLE, SCAMP_TRANS_STATE_TRANS):
            if sc.trans_state == SCAMP_TRANS_STATE_IDLE:
                self._send_start()

            if 0 < c <= 0xFF:
                code6 = _find_code_in_table(c)
                if code6 == 0xFF:
                    sc.code_word = 0xF00 | (c & 0xFF)
                    self._send_code(sc.code_word, 1)
                else:
                    sc.code_word = code6 & 0x3F
                    sc.trans_state = SCAMP_TRANS_STATE_WAIT_CHAR
            return sc.frames

        return sc.frames
