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

"""WinTOR packet-layer TX/RX port from hfkernel/fsk/wintor.c.

This module ports packet encode/decode logic (CRC, status byte, Huffman,
QRT packet layout) so Python code can build and parse WinTOR frames.

Scope:
- Packet-layer TX/RX only (frames/bytes).
- Does not include DSP modem or on-air timing/state machine.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


WINTOR_HEADER1 = 0x55
WINTOR_HEADER2 = 0xAA
WINTOR_IDLE = 0x1E
WINTOR_QRT_HEADER = 0x55
WINTOR_CS1 = 0x4D5
WINTOR_CS2 = 0xAB2
WINTOR_CS3 = 0x34B
WINTOR_CS4 = 0xD2C
WINTOR_INV_CS1 = 0xFFF ^ WINTOR_CS1
WINTOR_INV_CS2 = 0xFFF ^ WINTOR_CS2
WINTOR_INV_CS3 = 0xFFF ^ WINTOR_CS3
WINTOR_INV_CS4 = 0xFFF ^ WINTOR_CS4
WINTOR_CORRECT_FCS = 0x0F47
WINTOR_INVERTED_FCS_10 = 0x14A5
WINTOR_INVERTED_FCS_11 = 0xC438
WINTOR_INVERTED_FCS_21 = 0x1D9C
WINTOR_INVERTED_FCS_23 = 0x77FF


CRC_CCITT_TABLE: Tuple[int, ...] = (
    0x0000, 0x1189, 0x2312, 0x329B, 0x4624, 0x57AD, 0x6536, 0x74BF,
    0x8C48, 0x9DC1, 0xAF5A, 0xBED3, 0xCA6C, 0xDBE5, 0xE97E, 0xF8F7,
    0x1081, 0x0108, 0x3393, 0x221A, 0x56A5, 0x472C, 0x75B7, 0x643E,
    0x9CC9, 0x8D40, 0xBFDB, 0xAE52, 0xDAED, 0xCB64, 0xF9FF, 0xE876,
    0x2102, 0x308B, 0x0210, 0x1399, 0x6726, 0x76AF, 0x4434, 0x55BD,
    0xAD4A, 0xBCC3, 0x8E58, 0x9FD1, 0xEB6E, 0xFAE7, 0xC87C, 0xD9F5,
    0x3183, 0x200A, 0x1291, 0x0318, 0x77A7, 0x662E, 0x54B5, 0x453C,
    0xBDCB, 0xAC42, 0x9ED9, 0x8F50, 0xFBEF, 0xEA66, 0xD8FD, 0xC974,
    0x4204, 0x538D, 0x6116, 0x709F, 0x0420, 0x15A9, 0x2732, 0x36BB,
    0xCE4C, 0xDFC5, 0xED5E, 0xFCD7, 0x8868, 0x99E1, 0xAB7A, 0xBAF3,
    0x5285, 0x430C, 0x7197, 0x601E, 0x14A1, 0x0528, 0x37B3, 0x263A,
    0xDECD, 0xCF44, 0xFDDF, 0xEC56, 0x98E9, 0x8960, 0xBBFB, 0xAA72,
    0x6306, 0x728F, 0x4014, 0x519D, 0x2522, 0x34AB, 0x0630, 0x17B9,
    0xEF4E, 0xFEC7, 0xCC5C, 0xDDD5, 0xA96A, 0xB8E3, 0x8A78, 0x9BF1,
    0x7387, 0x620E, 0x5095, 0x411C, 0x35A3, 0x242A, 0x16B1, 0x0738,
    0xFFCF, 0xEE46, 0xDCDD, 0xCD54, 0xB9EB, 0xA862, 0x9AF9, 0x8B70,
    0x8408, 0x9581, 0xA71A, 0xB693, 0xC22C, 0xD3A5, 0xE13E, 0xF0B7,
    0x0840, 0x19C9, 0x2B52, 0x3ADB, 0x4E64, 0x5FED, 0x6D76, 0x7CFF,
    0x9489, 0x8500, 0xB79B, 0xA612, 0xD2AD, 0xC324, 0xF1BF, 0xE036,
    0x18C1, 0x0948, 0x3BD3, 0x2A5A, 0x5EE5, 0x4F6C, 0x7DF7, 0x6C7E,
    0xA50A, 0xB483, 0x8618, 0x9791, 0xE32E, 0xF2A7, 0xC03C, 0xD1B5,
    0x2942, 0x38CB, 0x0A50, 0x1BD9, 0x6F66, 0x7EEF, 0x4C74, 0x5DFD,
    0xB58B, 0xA402, 0x9699, 0x8710, 0xF3AF, 0xE226, 0xD0BD, 0xC134,
    0x39C3, 0x284A, 0x1AD1, 0x0B58, 0x7FE7, 0x6E6E, 0x5CF5, 0x4D7C,
    0xC60C, 0xD785, 0xE51E, 0xF497, 0x8028, 0x91A1, 0xA33A, 0xB2B3,
    0x4A44, 0x5BCD, 0x6956, 0x78DF, 0x0C60, 0x1DE9, 0x2F72, 0x3EFB,
    0xD68D, 0xC704, 0xF59F, 0xE416, 0x90A9, 0x8120, 0xB3BB, 0xA232,
    0x5AC5, 0x4B4C, 0x79D7, 0x685E, 0x1CE1, 0x0D68, 0x3FF3, 0x2E7A,
    0xE70E, 0xF687, 0xC41C, 0xD595, 0xA12A, 0xB0A3, 0x8238, 0x93B1,
    0x6B46, 0x7ACF, 0x4854, 0x59DD, 0x2D62, 0x3CEB, 0x0E70, 0x1FF9,
    0xF78F, 0xE606, 0xD49D, 0xC514, 0xB1AB, 0xA022, 0x92B9, 0x8330,
    0x7BC7, 0x6A4E, 0x58D5, 0x495C, 0x3DE3, 0x2C6A, 0x1EF1, 0x0F78,
)

# (len, code), copied from wintor.c (LSB-first coding)
HUFFMAN: Tuple[Tuple[int, int], ...] = (
    (15, 0x31CF), (15, 0x51CF), (15, 0x11CF), (15, 0x61CF),
    (15, 0x21CF), (15, 0x41CF), (15, 0x01CF), (15, 0x7F0F),
    (15, 0x3F0F), (15, 0x5F0F), (6, 0x002C), (15, 0x1F0F),
    (15, 0x6F0F), (6, 0x000C), (15, 0x2F0F), (15, 0x4F0F),
    (15, 0x770F), (15, 0x370F), (15, 0x570F), (15, 0x170F),
    (15, 0x670F), (15, 0x270F), (15, 0x470F), (15, 0x070F),
    (15, 0x7B0F), (15, 0x3B0F), (15, 0x71CF), (15, 0x5B0F),
    (10, 0x0263), (15, 0x1B0F), (15, 0x0F0F), (15, 0x7F63),
    (2, 0x0001), (11, 0x05CF), (12, 0x0363), (13, 0x1B14),
    (13, 0x13A8), (12, 0x0B63), (12, 0x09CF), (12, 0x0763),
    (9, 0x01B3), (9, 0x0073), (12, 0x0314), (12, 0x07CF),
    (7, 0x0053), (11, 0x07A8), (7, 0x0013), (11, 0x03CF),
    (8, 0x00E3), (9, 0x0014), (10, 0x0168), (10, 0x0368),
    (10, 0x00E8), (10, 0x02A8), (10, 0x02E8), (10, 0x01E8),
    (10, 0x03E8), (10, 0x0128), (11, 0x0714), (14, 0x0B0F),
    (13, 0x0BA8), (10, 0x010F), (12, 0x0FCF), (10, 0x02B3),
    (13, 0x03A8), (8, 0x0094), (8, 0x00F3), (8, 0x008F),
    (7, 0x0058), (8, 0x0003), (8, 0x0033), (11, 0x0728),
    (10, 0x0114), (8, 0x004F), (10, 0x0183), (10, 0x00B3),
    (9, 0x0173), (9, 0x00AF), (9, 0x000F), (9, 0x0028),
    (9, 0x0068), (10, 0x03AF), (9, 0x0083), (7, 0x006F),
    (8, 0x002F), (10, 0x0383), (10, 0x0063), (10, 0x00A8),
    (13, 0x1BA8), (14, 0x2B14), (9, 0x00CF), (15, 0x0B14),
    (14, 0x2B0F), (15, 0x4B14), (15, 0x3F63), (12, 0x030F),
    (15, 0x5F63), (5, 0x0002), (7, 0x0030), (6, 0x0032),
    (5, 0x001C), (3, 0x0006), (7, 0x0070), (6, 0x0038),
    (6, 0x0008), (4, 0x000B), (11, 0x0328), (7, 0x0054),
    (6, 0x0010), (6, 0x0034), (4, 0x000A), (6, 0x0012),
    (8, 0x0043), (10, 0x01AF), (4, 0x0007), (5, 0x0004),
    (5, 0x0000), (5, 0x001F), (8, 0x00C3), (7, 0x0018),
    (10, 0x0163), (10, 0x01A8), (7, 0x0023), (15, 0x1F63),
    (15, 0x6F63), (15, 0x2F63), (15, 0x4F63), (15, 0x0F63),
)

BITMASKS = tuple((1 << i) - 1 for i in range(17))

SPECIAL_TX_MAP = {
    0x84: 12,   # octal 0204
    0x94: 13,   # octal 0224
    0x81: 14,   # octal 0201
    0x8E: 20,   # octal 0216
    0x99: 21,   # octal 0231
    0x9A: 22,   # octal 0232
    0xE1: 23,   # octal 0341
}

SPECIAL_RX_MAP = {
    14: 0x84,
    15: 0x94,
    16: 0x81,
    20: 0x8E,
    21: 0x99,
    22: 0x9A,
    23: 0xE1,
}

DBL_TAB = (
    0x00, 0x03, 0x0C, 0x0F, 0x30, 0x33, 0x3C, 0x3F,
    0xC0, 0xC3, 0xCC, 0xCF, 0xF0, 0xF3, 0xFC, 0xFF,
)


def calc_crc_ccitt(data: Sequence[int], preset: int) -> int:
    crc = preset & 0xFFFF
    for b in data:
        crc = ((crc >> 8) & 0xFF) ^ CRC_CCITT_TABLE[(crc ^ (b & 0xFF)) & 0xFF]
    return (~crc) & 0xFFFF


def hamming_weight_16(v: int) -> int:
    v &= 0xFFFF
    res = (v & 0x5555) + ((v >> 1) & 0x5555)
    res = (res & 0x3333) + ((res >> 2) & 0x3333)
    res = (res & 0x0F0F) + ((res >> 4) & 0x0F0F)
    return (res & 0x00FF) + ((res >> 8) & 0x00FF)


def encode_cs(cs: int) -> int:
    if cs == 1:
        return WINTOR_CS1
    if cs == 2:
        return WINTOR_CS2
    if cs == 3:
        return WINTOR_CS3
    if cs == 4:
        return WINTOR_CS4
    raise ValueError("cs must be 1..4")


def decode_cs(bits12: int) -> int:
    """Port of receive_cs() classifier from wintor.c.

    Returns:
    - 1..4 exact CS
    - 5..8 near-CS (hamming diff < 2)
    - 9..12 inverted CS
    - 0 unknown
    """
    csbits = bits12 & 0xFFF
    diff1 = hamming_weight_16(csbits ^ WINTOR_CS1)
    if diff1 == 0:
        return 1
    if diff1 < 2:
        return 5
    if diff1 == 12:
        return 9
    diff2 = hamming_weight_16(csbits ^ WINTOR_CS2)
    if diff2 == 0:
        return 2
    if diff2 < 2:
        return 6
    if diff2 == 12:
        return 10
    diff3 = hamming_weight_16(csbits ^ WINTOR_CS3)
    if diff3 == 0:
        return 3
    if diff3 < 2:
        return 7
    if diff3 == 12:
        return 11
    diff4 = hamming_weight_16(csbits ^ WINTOR_CS4)
    if diff4 == 0:
        return 4
    if diff4 < 2:
        return 8
    if diff4 == 12:
        return 12
    return 0


def _conv200to100(b1: int, b2: int) -> int:
    val = ((b2 & 0xFF) << 8) | (b1 & 0xFF)
    maskv = 1
    maskr = 1
    out = 0
    for _ in range(8):
        if val & maskv:
            out |= maskr
        maskv <<= 2
        maskr <<= 1
    return out


def _callsign_to_8(call: str) -> bytes:
    cs = call.upper().encode("ascii", errors="ignore")[:8]
    return cs + bytes([0x0F] * (8 - len(cs)))


@dataclass
class DecodedFrame:
    baud: int
    has_header: bool
    header: Optional[int]
    payload_bytes: bytes
    status: int
    counter: int
    breakin: bool
    qrt: bool
    # Piggyback ARQ (v66). ack carries the sequence parity of the last frame
    # this sender accepted from its peer, so an acknowledgement rides on an
    # ordinary data frame and no separate control burst is needed. control
    # marks a link-management frame whose first payload byte is the command.
    # Bits 0x10 and 0x20; 0x08 is NOT free, it belongs to the 0x0C
    # compression field.
    ack: bool
    control: bool
    compression: str
    crc_ok: bool
    crc_inverted_ok: bool
    data_text: str
    qrt_call: Optional[str]


class WinTORCodec:
    def __init__(
        self,
        mycall: str = "",
        crc100chg: int = 0xFFFF,
        crc100: int = 0xFFFF,
        crc200chg: int = 0xFFFF,
        crc200: int = 0xFFFF,
    ) -> None:
        self.mycall = _callsign_to_8(mycall) if mycall else bytes([0x0F] * 8)
        self.crc_preset = {
            10: crc100chg & 0xFFFF,
            11: crc100 & 0xFFFF,
            21: crc200chg & 0xFFFF,
            23: crc200 & 0xFFFF,
        }
        self._decode_index: Optional[Dict[Tuple[int, int], int]] = None

    def _preset(self, payload_len_with_status_crc: int) -> int:
        return self.crc_preset[payload_len_with_status_crc]

    def _decode_map(self) -> Dict[Tuple[int, int], int]:
        if self._decode_index is None:
            self._decode_index = {(ln, code): i for i, (ln, code) in enumerate(HUFFMAN)}
        return self._decode_index

    def _encode_ascii(self, data_len: int, payload: bytes) -> bytes:
        payload = payload[:data_len]
        if len(payload) < data_len:
            payload = payload + bytes([WINTOR_IDLE] * (data_len - len(payload)))
        return payload

    def _encode_huffman(self, data_len: int, payload: bytes) -> bytes:
        max_bits = data_len * 8
        out = bytearray(data_len)
        bitptr = 0
        for ch in payload:
            mapped = SPECIAL_TX_MAP.get(ch, ch)
            if mapped & 0x80:
                break
            ln, code = HUFFMAN[mapped]
            if bitptr + ln > max_bits:
                break
            bitbuf = code << (bitptr & 7)
            pos = bitptr >> 3
            if pos < data_len:
                out[pos] |= bitbuf & 0xFF
            if pos + 1 < data_len:
                out[pos + 1] |= (bitbuf >> 8) & 0xFF
            if pos + 2 < data_len:
                out[pos + 2] |= (bitbuf >> 16) & 0xFF
            bitptr += ln
        ln_idle, code_idle = HUFFMAN[WINTOR_IDLE]
        while bitptr < max_bits:
            bitbuf = code_idle << (bitptr & 7)
            pos = bitptr >> 3
            if pos < data_len:
                out[pos] |= bitbuf & 0xFF
            if pos + 1 < data_len:
                out[pos + 1] |= (bitbuf >> 8) & 0xFF
            if pos + 2 < data_len:
                out[pos + 2] |= (bitbuf >> 16) & 0xFF
            bitptr += ln_idle
        return bytes(out)

    def encode_frame(
        self,
        payload: bytes,
        baud: int = 100,
        counter: int = 0,
        compression: str = "huffman",
        breakin: bool = False,
        qrt: bool = False,
        header: int = WINTOR_HEADER1,
        ack: bool = False,
        control: bool = False,
    ) -> bytes:
        if baud not in (100, 200):
            raise ValueError("baud must be 100 or 200")
        if compression not in ("ascii", "huffman"):
            raise ValueError("compression must be 'ascii' or 'huffman'")
        internal_len = 11 if baud == 100 else 23
        data_len = internal_len - 3
        frame = bytearray(internal_len)
        stat = counter & 0x03
        if ack:
            stat |= 0x10
        if control:
            stat |= 0x20
        if breakin:
            stat |= 0x40
        if qrt:
            stat |= 0x80
            self._encode_qrt_data(frame)
        elif compression == "huffman":
            stat |= 0x04
            frame[0:data_len] = self._encode_huffman(data_len, payload)
        else:
            frame[0:data_len] = self._encode_ascii(data_len, payload)
        frame[internal_len - 3] = stat
        crc = calc_crc_ccitt(frame[:-2], self._preset(internal_len))
        frame[internal_len - 2] = crc & 0xFF
        frame[internal_len - 1] = (crc >> 8) & 0xFF
        return bytes([header & 0xFF]) + bytes(frame)

    def _encode_qrt_data(self, frame: bytearray) -> None:
        pktlen = len(frame)
        if pktlen >= 22:
            p = pktlen - 22
            for i in range(7):
                c = self.mycall[6 - i]
                frame[p] = DBL_TAB[c & 0x0F]
                frame[p + 1] = DBL_TAB[(c >> 4) & 0x0F]
                p += 2
            frame[p] = DBL_TAB[WINTOR_QRT_HEADER & 0x0F]
            frame[p + 1] = DBL_TAB[(WINTOR_QRT_HEADER >> 4) & 0x0F]
        else:
            p = pktlen - 11
            for i in range(7):
                frame[p + i] = self.mycall[6 - i]
            frame[p + 7] = WINTOR_QRT_HEADER

    def decode_frame(self, raw: bytes) -> DecodedFrame:
        if len(raw) not in (10, 11, 12, 21, 23, 24):
            raise ValueError("frame length must be one of 10, 11, 12, 21, 23, 24")
        if len(raw) in (12, 24):
            has_header = True
            header = raw[0]
            data = bytes(raw[1:])
            plen = len(data)
        else:
            has_header = False
            header = None
            data = bytes(raw)
            plen = len(data)
        preset = self._preset(plen)
        crc = calc_crc_ccitt(data, preset)
        inv_ok = False
        if crc != WINTOR_CORRECT_FCS:
            inv_target = {
                10: WINTOR_INVERTED_FCS_10,
                11: WINTOR_INVERTED_FCS_11,
                21: WINTOR_INVERTED_FCS_21,
                23: WINTOR_INVERTED_FCS_23,
            }[plen]
            inv_ok = (crc == inv_target)
        payload_bytes, text, qrt_call = self._decode_payload(data)
        stat = data[-3]
        compression = "huffman" if (stat & 0x0C) == 0x04 else "ascii"
        return DecodedFrame(
            baud=100 if plen in (10, 11) else 200,
            has_header=has_header,
            header=header,
            payload_bytes=payload_bytes,
            status=stat,
            counter=stat & 0x03,
            breakin=bool(stat & 0x40),
            qrt=bool(stat & 0x80),
            ack=bool(stat & 0x10),
            control=bool(stat & 0x20),
            compression=compression,
            crc_ok=(crc == WINTOR_CORRECT_FCS),
            crc_inverted_ok=inv_ok,
            data_text=text,
            qrt_call=qrt_call,
        )

    def _decode_payload(self, frame: bytes) -> Tuple[bytes, str, Optional[str]]:
        pktlen = len(frame)
        stat = frame[pktlen - 3]
        payload = frame[: pktlen - 3]
        if stat & 0x80:
            qrt_call = self._decode_qrt(payload)
            return b"", "", qrt_call
        mode = stat & 0x0C
        if mode == 0x00:
            out = bytes(b for b in payload if b != WINTOR_IDLE)
        elif mode == 0x04:
            out = self._decode_huffman(payload)
        else:
            out = b""
        text = "".join(chr(b) if b >= 0x20 else "." for b in out)
        return out, text, None

    def _decode_huffman(self, payload: bytes) -> bytes:
        out = bytearray()
        bitptr = 0
        pktbitlen = len(payload) * 8
        dmap = self._decode_map()
        while bitptr < pktbitlen:
            bytepos = bitptr >> 3
            b0 = payload[bytepos]
            b1 = payload[bytepos + 1] if bytepos + 1 < len(payload) else 0
            b2 = payload[bytepos + 2] if bytepos + 2 < len(payload) else 0
            bitbuf = ((b2 << 16) | (b1 << 8) | b0) >> (bitptr & 7)
            idx: Optional[int] = None
            used = 0
            for ln in range(2, 16):
                code = bitbuf & BITMASKS[ln]
                cand = dmap.get((ln, code))
                if cand is not None and bitptr + ln <= pktbitlen:
                    idx = cand
                    used = ln
                    break
            if idx is None:
                break
            if idx != WINTOR_IDLE:
                out.append(SPECIAL_RX_MAP.get(idx, idx) & 0xFF)
            bitptr += used
        return bytes(out)

    def _decode_qrt(self, payload: bytes) -> str:
        if len(payload) >= 20:
            chars: List[int] = []
            p = 13
            for _ in range(7):
                chars.append(_conv200to100(payload[p], payload[p + 1]))
                p -= 2
        else:
            chars = [payload[6 - i] for i in range(7)]
        cooked = bytes(c if c >= 0x20 else 0 for c in chars).split(b"\x00", 1)[0]
        return cooked.decode("ascii", errors="ignore")


@dataclass
class ArqEvent:
    kind: str
    detail: str


class WinTORARQSession:
    """Packet/control ARQ state helper derived from wintor.c state machine.

    This is a protocol-layer session helper, not a modem/DSP implementation.
    """

    def __init__(self, codec: WinTORCodec, is_master: bool, ok200: bool = False) -> None:
        self.codec = codec
        self.is_master = is_master
        self.role = "tx" if is_master else "rx"
        self.state = "tx_200_cs1" if (is_master and ok200) else (
            "tx_200_100" if is_master else ("rx_200_cs1" if ok200 else "rx_200_100")
        )
        self.pkt_counter = 1 if is_master else 0
        self.cur_hdr = WINTOR_HEADER1
        self.last_rx_counter: Optional[int] = None
        self.want_speedup = False
        self.want_iss = False
        self.want_irs = False
        self.disconnected = False
        self._last_tx_was_qrt = False

    def request_speedup(self) -> None:
        self.want_speedup = True

    def request_iss(self) -> None:
        self.want_iss = True

    def request_irs(self) -> None:
        self.want_irs = True

    def _ack_transmit(self) -> None:
        self.pkt_counter = (self.pkt_counter + 1) & 0x03
        self.cur_hdr ^= 0xFF

    def next_tx_control(self) -> Optional[int]:
        if self.disconnected or self.role != "rx":
            return None
        if self.state in ("rx_200_100", "rx_100_200_cs1", "rx_100_200_cs2"):
            return 4
        if self.state in ("rx_100_cs1", "rx_200_cs1"):
            return 1
        if self.state in ("rx_100_cs2", "rx_200_cs2"):
            return 2
        return None

    def next_tx_frame(self, payload: bytes, qrt: bool = False, compression: str = "huffman",
                       breakin: bool = False) -> Optional[bytes]:
        if self.disconnected or self.role != "tx":
            return None
        self._last_tx_was_qrt = qrt
        if self.state in ("tx_200_cs1", "tx_200_cs2", "tx_100_200_cs1", "tx_100_200_cs2"):
            baud = 200
        else:
            baud = 100
        return self.codec.encode_frame(
            payload=payload,
            baud=baud,
            counter=self.pkt_counter,
            compression=compression,
            breakin=breakin,
            qrt=qrt,
            header=self.cur_hdr,
        )

    def on_rx_cs(self, cs_code: int) -> List[ArqEvent]:
        events: List[ArqEvent] = []
        if self.disconnected:
            return events
        if self.role != "tx":
            return events

        if self.state == "tx_200_100":
            if cs_code == 1:
                self._ack_transmit()
                if self._last_tx_was_qrt:
                    self.disconnected = True
                    events.append(ArqEvent("disconnect", "QRT acknowledged"))
                else:
                    self.state = "tx_100_cs1"
                    events.append(ArqEvent("speed", "100"))
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_100_cs1"
                events.append(ArqEvent("role", "IRS"))
            return events

        if self.state == "tx_100_cs1":
            if cs_code in (2, 6):
                self._ack_transmit()
                if self._last_tx_was_qrt:
                    self.disconnected = True
                    events.append(ArqEvent("disconnect", "QRT acknowledged"))
                else:
                    self.state = "tx_100_cs2"
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_100_cs1"
                events.append(ArqEvent("role", "IRS"))
            elif cs_code == 4:
                self._ack_transmit()
                self.state = "tx_100_200_cs2"
            return events

        if self.state == "tx_100_cs2":
            if cs_code in (1, 5):
                self._ack_transmit()
                if self._last_tx_was_qrt:
                    self.disconnected = True
                    events.append(ArqEvent("disconnect", "QRT acknowledged"))
                else:
                    self.state = "tx_100_cs1"
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_100_cs1"
                events.append(ArqEvent("role", "IRS"))
            elif cs_code == 4:
                self._ack_transmit()
                self.state = "tx_100_200_cs1"
            return events

        if self.state == "tx_100_200_cs1":
            if cs_code == 2:
                self._ack_transmit()
                self.state = "tx_200_cs2"
                events.append(ArqEvent("speed", "200"))
            elif cs_code == 1:
                self.state = "tx_100_cs1"
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_200_cs1"
                events.append(ArqEvent("role", "IRS"))
                events.append(ArqEvent("speed", "200"))
            return events

        if self.state == "tx_100_200_cs2":
            if cs_code == 1:
                self._ack_transmit()
                self.state = "tx_200_cs1"
                events.append(ArqEvent("speed", "200"))
            elif cs_code == 2:
                self.state = "tx_100_cs2"
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_200_cs1"
                events.append(ArqEvent("role", "IRS"))
                events.append(ArqEvent("speed", "200"))
            return events

        if self.state == "tx_200_cs1":
            if cs_code in (2, 6):
                self._ack_transmit()
                if self._last_tx_was_qrt:
                    self.disconnected = True
                    events.append(ArqEvent("disconnect", "QRT acknowledged"))
                else:
                    self.state = "tx_200_cs2"
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_200_cs1"
                events.append(ArqEvent("role", "IRS"))
            elif cs_code == 4:
                self.state = "tx_200_100"
                events.append(ArqEvent("speed", "100"))
            return events

        if self.state == "tx_200_cs2":
            if cs_code in (1, 5):
                self._ack_transmit()
                if self._last_tx_was_qrt:
                    self.disconnected = True
                    events.append(ArqEvent("disconnect", "QRT acknowledged"))
                else:
                    self.state = "tx_200_cs1"
            elif cs_code == 3:
                self._ack_transmit()
                self.role = "rx"
                self.state = "rx_200_cs1"
                events.append(ArqEvent("role", "IRS"))
            elif cs_code == 4:
                self.state = "tx_200_100"
                events.append(ArqEvent("speed", "100"))
            return events

        return events

    def on_rx_frame(self, raw: bytes) -> Tuple[Optional[DecodedFrame], Optional[int], List[ArqEvent]]:
        events: List[ArqEvent] = []
        if self.disconnected:
            return None, None, events
        dec = self.codec.decode_frame(raw)
        if not dec.crc_ok:
            return dec, None, events

        if self.role != "rx":
            return dec, None, events

        if dec.qrt:
            cs = 1 if self.state in ("rx_200_100", "rx_100_cs2", "rx_200_cs2", "rx_100_200_cs2") else 2
            self.disconnected = True
            events.append(ArqEvent("disconnect", "QRT received"))
            return dec, cs, events

        if dec.breakin or self.want_iss:
            self.role = "tx"
            if dec.baud == 200:
                self.state = "tx_200_cs1"
            else:
                self.state = "tx_100_cs1"
            self.want_iss = False
            events.append(ArqEvent("role", "ISS"))
            return dec, None, events

        pkt_new = self.last_rx_counter is None or dec.counter != self.last_rx_counter
        self.last_rx_counter = dec.counter

        if self.state == "rx_200_100":
            if pkt_new:
                self.state = "rx_100_cs1"
                events.append(ArqEvent("speed", "100"))
            return dec, None, events

        if self.state == "rx_100_cs1":
            if pkt_new:
                if self.want_speedup:
                    self.want_speedup = False
                    self.state = "rx_100_200_cs2"
                else:
                    self.state = "rx_100_cs2"
            return dec, None, events

        if self.state == "rx_100_cs2":
            if pkt_new:
                if self.want_speedup:
                    self.want_speedup = False
                    self.state = "rx_100_200_cs1"
                else:
                    self.state = "rx_100_cs1"
            return dec, None, events

        if self.state == "rx_100_200_cs1":
            if pkt_new:
                self.state = "rx_200_cs2"
                events.append(ArqEvent("speed", "200"))
            else:
                self.state = "rx_100_cs1"
            return dec, None, events

        if self.state == "rx_100_200_cs2":
            if pkt_new:
                self.state = "rx_200_cs1"
                events.append(ArqEvent("speed", "200"))
            else:
                self.state = "rx_100_cs2"
            return dec, None, events

        if self.state == "rx_200_cs1":
            if pkt_new:
                self.state = "rx_200_cs2"
            return dec, None, events

        if self.state == "rx_200_cs2":
            if pkt_new:
                self.state = "rx_200_cs1"
            return dec, None, events

        return dec, None, events


def _demo() -> None:
    codec = WinTORCodec(mycall="LA1ABC")
    tx100 = codec.encode_frame(b"HEI VERDEN", baud=100, counter=1, compression="huffman")
    tx200 = codec.encode_frame(b"WINTOR PYTHON TXRX", baud=200, counter=2, compression="huffman")
    qrt = codec.encode_frame(b"", baud=200, counter=3, qrt=True)
    for name, fr in [("100", tx100), ("200", tx200), ("QRT", qrt)]:
        dec = codec.decode_frame(fr)
        print(
            f"{name}: crc_ok={dec.crc_ok} baud={dec.baud} counter={dec.counter} "
            f"qrt={dec.qrt} text={dec.data_text!r} qrt_call={dec.qrt_call!r}"
        )
    bits = encode_cs(1)
    print(f"CS1 bits={bits:03x} decode={decode_cs(bits)}")


if __name__ == "__main__":
    _demo()
