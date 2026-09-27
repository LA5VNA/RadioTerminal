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
WinTOR-FEC packet layer: forward-error-corrected variant of the WinTOR frame.

Version 1.0 -- 2026-07-24.

The original WinTOR packet layer (``wintor.py``, ported from hfkernel/fsk/
wintor.c) is left completely untouched. This module defines a SEPARATE frame
format that keeps every byte-count and timing invariant of the original wire
format, and spends the freed-up payload space on error correction instead.

Wire format, unchanged from WinTOR so that the PHY's burst timing, the
sliding-window search and the whole ARQ state machine keep working:

    100 baud:  12 wire bytes =  96 bits = 0.96 s of audio
    200 baud:  24 wire bytes = 192 bits = 0.96 s of audio

What changed is what those bits carry. WinTOR sends them uncoded:

    [header 0x55][data ...][status][CRC-16 lo][CRC-16 hi]

WinTOR-FEC drops the header byte -- the V2 PHY's preamble and 16-bit sync
word already do frame acquisition, so a third sync marker earns nothing --
and runs the whole remaining block through a rate-1/2 tail-biting
convolutional code:

    information block  ->  [data ...][status][CRC-24 (3 bytes)]
    wire frame         ->  tail-biting K=9 rate-1/2 encoding of that block

    200 baud:  8 data + 1 status + 3 CRC =  12 bytes ->  24 wire bytes
    100 baud:  2 data + 1 status + 3 CRC =   6 bytes ->  12 wire bytes

The cost is payload: 8 data bytes per 200-baud frame against WinTOR's 20.
The return, measured against an uncoded channel, is about
6.8 dB -- the mode holds a link at noise levels where plain WinTOR delivers
no frames at all. See ``wintorfec_conv.py`` for the code itself and the
measurement.

The 100-baud format is defined for completeness and as a defensive path.
It is not a working traffic mode: 2 data bytes cannot hold the 8-byte
call-sync payload. The mode is configured to start and stay at 200 baud
(the ARQ layer never emits CS4, the only control code that requests a
speed-down), so the 100-baud path should never be entered in practice.

Status byte layout is byte-identical to WinTOR, because ``WinTORARQSession``
in ``wintor.py`` is reused as-is and reads these bits:

    bits 0-1  packet counter (alternating-bit ARQ)
    bit  2    set = Huffman-compressed payload, clear = raw ASCII
    bit  6    break-in request
    bit  7    QRT (disconnect)

Dependencies: ``wintor.py`` (Huffman tables, QRT callsign packing, the
DecodedFrame dataclass) and ``wintorfec_conv.py``. It does NOT import any
PHY or modem module, so the packet layer stays independently testable.

Credit: the Huffman table, status-byte semantics, control-signal codes and
QRT packet layout reused here are from the WinTOR implementation in
hfkernel (fsk/wintor.c), ported to Python in ``wintor.py``. The
error-correction layer added on top is new work.
"""

from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from wintor import (
    DecodedFrame,
    WinTORCodec,
    WINTOR_IDLE,
    WINTOR_QRT_HEADER,
)
from wintorfec_conv import (
    CRC24_BYTES,
    bits_to_bytes_lsb,
    bytes_to_bits_lsb,
    crc24,
    encode_bits,
    list_decode,
)

__all__ = [
    "FEC_DATA_BYTES_100",
    "FEC_DATA_BYTES_200",
    "FEC_WIRE_BYTES_100",
    "FEC_WIRE_BYTES_200",
    "FEC_OVERHEAD_BYTES",
    "data_bytes_for_baud",
    "WinTORFecCodec",
]


# Status byte (1) + CRC-24 (3) ride along with the data in every block.
FEC_OVERHEAD_BYTES = 1 + CRC24_BYTES

FEC_WIRE_BYTES_100 = 12
FEC_WIRE_BYTES_200 = 24

# Wire bytes hold twice as many bits as the information block (rate 1/2).
FEC_DATA_BYTES_100 = FEC_WIRE_BYTES_100 // 2 - FEC_OVERHEAD_BYTES   # 2
FEC_DATA_BYTES_200 = FEC_WIRE_BYTES_200 // 2 - FEC_OVERHEAD_BYTES   # 8


def data_bytes_for_baud(baud: int) -> int:
    """Payload bytes that fit in one WinTOR-FEC frame at ``baud``."""
    if baud == 100:
        return FEC_DATA_BYTES_100
    if baud == 200:
        return FEC_DATA_BYTES_200
    raise ValueError("baud must be 100 or 200")


def wire_bytes_for_baud(baud: int) -> int:
    """Encoded frame length on the wire at ``baud``."""
    if baud == 100:
        return FEC_WIRE_BYTES_100
    if baud == 200:
        return FEC_WIRE_BYTES_200
    raise ValueError("baud must be 100 or 200")


class WinTORFecCodec(WinTORCodec):
    """Frame encode/decode for WinTOR-FEC.

    Subclasses :class:`wintor.WinTORCodec` purely to reuse its Huffman
    encoder/decoder, its QRT callsign packing and its ``mycall`` handling.
    Both frame-level methods (``encode_frame`` / ``decode_frame``) are
    replaced outright -- no part of the original CRC-16 framing survives.

    The constructor's CRC preset arguments are inherited but unused: the
    CRC-24 here is a plain unkeyed check, not WinTOR's per-length preset
    scheme. They are accepted so the class stays drop-in constructible
    wherever a WinTORCodec is built.
    """

    #: Candidate list depth for the Viterbi list decoder. 8..32 is useful;
    #: see ``wintorfec_conv.list_decode``. Overridden from config by the
    #: modem layer.
    list_size: int = 16

    #: Wrap-around laps used to seed the tail-biting start-state metrics.
    wava_iters: int = 2

    # ------------------------------------------------------------------ TX

    def encode_frame(
        self,
        payload: bytes,
        baud: int = 200,
        counter: int = 0,
        compression: str = "huffman",
        breakin: bool = False,
        qrt: bool = False,
        header: int = 0,
        ack: bool = False,
        control: bool = False,
    ) -> bytes:
        """Build one FEC-coded wire frame.

        ``header`` is accepted for signature compatibility with
        :meth:`wintor.WinTORCodec.encode_frame` (``WinTORARQSession`` passes
        it) and deliberately ignored -- WinTOR-FEC has no header byte.
        """
        if baud not in (100, 200):
            raise ValueError("baud must be 100 or 200")
        if compression not in ("ascii", "huffman"):
            raise ValueError("compression must be 'ascii' or 'huffman'")
        data_len = data_bytes_for_baud(baud)

        block = bytearray(data_len + FEC_OVERHEAD_BYTES)
        stat = counter & 0x03
        # Piggyback ARQ (v66) - same bit assignment as WinTORCodec, so both
        # PHYs carry an acknowledgement on an ordinary data frame.
        if ack:
            stat |= 0x10
        if control:
            stat |= 0x20
        if breakin:
            stat |= 0x40
        if qrt:
            stat |= 0x80
            self._encode_qrt_block(block, data_len)
        elif compression == "huffman" and self._huffman_fits(data_len, payload):
            stat |= 0x04
            block[0:data_len] = self._encode_huffman(data_len, payload)
        else:
            block[0:data_len] = self._encode_ascii(data_len, payload)

        block[data_len] = stat
        crc = crc24(bytes(block[: data_len + 1]))
        block[data_len + 1] = (crc >> 16) & 0xFF
        block[data_len + 2] = (crc >> 8) & 0xFF
        block[data_len + 3] = crc & 0xFF

        coded = encode_bits(bytes_to_bits_lsb(bytes(block)))
        return bits_to_bytes_lsb(coded)

    def _huffman_fits(self, data_len: int, payload: bytes) -> bool:
        """True when Huffman coding ``payload`` round-trips without loss.

        ``WinTORCodec._encode_huffman`` writes into a fixed-size buffer and
        simply stops when it runs out of bits -- it has no way to report
        that the payload did not fit. In plain WinTOR that is nearly
        harmless: 20 characters go into 20 bytes, and Huffman codes for
        ordinary text average well under the 8 bits per character available,
        so the budget is rarely exceeded.

        The FEC frame has the same ratio (8 characters into 8 bytes) but a
        quarter of the length, so there is far less averaging and an
        unlucky run of long codes really does overflow. Observed
        in a loopback session: "HELLO WORLD FROM FEC" arrived as
        "HELLO WRLD FROM FEC". The encoder silently dropped the eighth
        character while the ARQ runner still advanced its transmit pointer
        by the full eight bytes, so the byte was lost for good rather than
        retransmitted.

        Since ``_payload_cap`` is the data-area size, Huffman cannot buy
        extra capacity here anyway -- at most it leaves IDLE padding. So
        verifying and falling back to raw ASCII costs nothing in throughput
        and removes the failure mode entirely. The status byte records
        which coding was actually used, so the receiver needs no matching
        change and the frame stays self-describing.
        """
        if not payload:
            return True
        try:
            encoded = self._encode_huffman(data_len, payload)
            return self._decode_huffman(encoded).startswith(payload[:data_len])
        except Exception:
            return False

    def _encode_qrt_block(self, block: bytearray, data_len: int) -> None:
        """Write the QRT callsign into the data area, if it fits.

        WinTOR's 100-baud QRT layout needs 8 bytes (7 callsign characters
        plus the 0x55 QRT marker). That fits the 200-baud FEC frame exactly
        and does not fit the 100-baud one, where the QRT status bit alone
        carries the disconnect -- which is all the ARQ state machine
        actually reads.

        The callsign is stored REVERSED, matching
        ``wintor.WinTORCodec._encode_qrt_data`` (``frame[p + i] =
        mycall[6 - i]``); ``_decode_qrt_block`` reverses it back.
        """
        if data_len < 8:
            return
        for i in range(7):
            block[i] = self.mycall[6 - i]
        block[7] = WINTOR_QRT_HEADER

    # ------------------------------------------------------------------ RX

    def decode_frame(self, raw: bytes) -> DecodedFrame:
        """Hard-decision decode of a wire frame.

        Kept working so the frame codec can be exercised without a
        demodulator (unit tests, loopback runs) and so any inherited code
        path that still calls it behaves sanely. The real receive path is
        :meth:`decode_frame_llr`, which keeps the demodulator's soft
        information -- hard-decision decoding throws away roughly 2 dB.
        """
        n = len(raw)
        if n not in (FEC_WIRE_BYTES_100, FEC_WIRE_BYTES_200):
            raise ValueError(
                f"frame must be {FEC_WIRE_BYTES_100} or {FEC_WIRE_BYTES_200} "
                f"bytes, got {n}"
            )
        baud = 100 if n == FEC_WIRE_BYTES_100 else 200
        llr = np.array(
            [4.0 if b else -4.0 for b in bytes_to_bits_lsb(raw)], dtype=np.float32
        )
        return self.decode_frame_llr(llr, baud)

    def decode_frame_llr(self, llr: "np.ndarray", baud: int) -> DecodedFrame:
        """Soft-decision list decode of one frame.

        Args:
            llr: one log-likelihood ratio per coded bit, in transmission
                order, positive meaning coded bit 1. Length must be at
                least ``2 * information bits``.
            baud: 100 or 200, selecting the block size.

        Returns a :class:`wintor.DecodedFrame`. ``crc_ok`` is True only if
        some candidate on the decoder's list satisfied the CRC-24; when no
        candidate does, the best-metric candidate is returned anyway so the
        caller has something to log, exactly as WinTOR returns its
        best-effort CRC-failed decode.
        """
        data_len = data_bytes_for_baud(baud)
        block_len = data_len + FEC_OVERHEAD_BYTES
        n_info = block_len * 8

        best: Optional[bytes] = None
        for bits, _metric in list_decode(
            llr, n_info, list_size=self.list_size, wava_iters=self.wava_iters
        ):
            cand = bits_to_bytes_lsb(bits)
            body = cand[: data_len + 1]
            tail = cand[data_len + 1 : data_len + 1 + CRC24_BYTES]
            if crc24(body) == int.from_bytes(tail, "big"):
                return self._frame_from_block(cand, baud, data_len, crc_ok=True)
            if best is None:
                best = cand
        if best is None:
            # Decoder returned nothing at all (too few LLRs, or no path
            # closed the tail-biting trellis). Report an all-zero block.
            best = bytes(block_len)
        return self._frame_from_block(best, baud, data_len, crc_ok=False)

    def _frame_from_block(
        self, block: bytes, baud: int, data_len: int, crc_ok: bool
    ) -> DecodedFrame:
        """Turn a decoded information block into a DecodedFrame."""
        stat = block[data_len]
        data_area = block[:data_len]
        qrt = bool(stat & 0x80)
        compression = "huffman" if (stat & 0x0C) == 0x04 else "ascii"

        payload_bytes = b""
        text = ""
        qrt_call: Optional[str] = None
        if qrt:
            qrt_call = self._decode_qrt_block(data_area)
        elif compression == "huffman":
            payload_bytes = self._decode_huffman(data_area)
            text = "".join(chr(b) for b in payload_bytes if 0x20 <= b < 0x7F)
        else:
            payload_bytes = bytes(b for b in data_area if b != WINTOR_IDLE)
            text = "".join(chr(b) for b in payload_bytes if 0x20 <= b < 0x7F)

        return DecodedFrame(
            baud=baud,
            has_header=False,
            header=None,
            payload_bytes=payload_bytes,
            status=stat,
            counter=stat & 0x03,
            breakin=bool(stat & 0x40),
            qrt=qrt,
            ack=bool(stat & 0x10),
            control=bool(stat & 0x20),
            compression=compression,
            crc_ok=crc_ok,
            crc_inverted_ok=False,
            data_text=text,
            qrt_call=qrt_call,
        )

    def _decode_qrt_block(self, data_area: bytes) -> Optional[str]:
        """Recover the QRT callsign, or None when the frame is too small."""
        if len(data_area) < 8:
            return None
        chars = [data_area[6 - i] for i in range(7)]
        cooked = bytes(c if c >= 0x20 else 0 for c in chars).split(b"\x00", 1)[0]
        return cooked.decode("ascii", errors="ignore")


# ---------------------------------------------------------------------------
# Self-check
# ---------------------------------------------------------------------------


def _demo() -> None:
    """Runnable check: `python wintorfec.py`."""
    codec = WinTORFecCodec(mycall="LA1XXX")

    # Wire geometry must match WinTOR exactly, or the PHY burst timing and
    # the ARQ runner's buffer arithmetic silently go wrong.
    assert FEC_WIRE_BYTES_100 == 12 and FEC_WIRE_BYTES_200 == 24
    assert FEC_DATA_BYTES_100 == 2 and FEC_DATA_BYTES_200 == 8

    # 1. Round trip at both bauds, both compression modes.
    for baud, payload in ((200, b"WINTORFEC"), (100, b"HI")):
        for comp in ("ascii", "huffman"):
            frame = codec.encode_frame(
                payload=payload, baud=baud, counter=2, compression=comp
            )
            assert len(frame) == wire_bytes_for_baud(baud), len(frame)
            dec = codec.decode_frame(frame)
            assert dec.crc_ok, f"CRC failed for baud={baud} comp={comp}"
            assert dec.baud == baud
            assert dec.counter == 2
            n = data_bytes_for_baud(baud)
            expected = payload[:n]
            assert dec.payload_bytes.startswith(expected[: len(dec.payload_bytes)]), (
                baud, comp, payload, dec.payload_bytes
            )

    # 2. Status bits survive: counter, break-in and QRT drive the ARQ state
    #    machine, so a bit-flip here would strand a link rather than corrupt
    #    a character.
    for counter in range(4):
        f = codec.encode_frame(b"AB", baud=200, counter=counter, breakin=True)
        d = codec.decode_frame(f)
        assert d.crc_ok and d.counter == counter and d.breakin and not d.qrt

    qrt = codec.encode_frame(b"", baud=200, counter=1, qrt=True)
    dq = codec.decode_frame(qrt)
    assert dq.crc_ok and dq.qrt and dq.qrt_call == "LA1XXX", dq.qrt_call

    qrt100 = codec.decode_frame(codec.encode_frame(b"", baud=100, qrt=True))
    assert qrt100.crc_ok and qrt100.qrt and qrt100.qrt_call is None

    # 3. The 8-byte call-sync payload must survive a 200-baud ASCII frame
    #    intact -- the runner matches on the exact padded callsign, so any
    #    byte lost here means connections never establish.
    padded = b"LA1XXX" + bytes([0x0F] * 2)
    cs = codec.encode_frame(padded, baud=200, counter=0, compression="ascii")
    dcs = codec.decode_frame(cs)
    assert dcs.crc_ok and padded in dcs.payload_bytes, dcs.payload_bytes

    # 4. Corruption is detected, not silently passed on. Flip bits until the
    #    code gives up; it must report crc_ok=False rather than invent a
    #    payload.
    frame = bytearray(codec.encode_frame(b"TESTDATA", baud=200, compression="ascii"))
    for i in range(0, len(frame)):
        frame[i] ^= 0xFF
    bad = codec.decode_frame(bytes(frame))
    assert not bad.crc_ok, "fully inverted frame was accepted as valid"

    # 5. Soft decoding must beat hard decoding on the same noisy frame --
    #    that gap is the whole reason decode_frame_llr exists.
    rng = np.random.default_rng(20260724)
    sigma = 0.90
    soft_ok = hard_ok = 0
    trials = 40
    for _ in range(trials):
        text = bytes(rng.integers(0x41, 0x5B, FEC_DATA_BYTES_200).tolist())
        f = codec.encode_frame(text, baud=200, counter=1, compression="ascii")
        tx = np.array(
            [1.0 if b else -1.0 for b in bytes_to_bits_lsb(f)], dtype=np.float32
        )
        rx = tx + rng.normal(0.0, sigma, tx.size).astype(np.float32)
        soft = codec.decode_frame_llr((2.0 / sigma**2) * rx, 200)
        if soft.crc_ok and soft.payload_bytes == text:
            soft_ok += 1
        hard_bytes = bits_to_bytes_lsb([1 if v > 0 else 0 for v in rx])
        hard = codec.decode_frame(hard_bytes)
        if hard.crc_ok and hard.payload_bytes == text:
            hard_ok += 1
    print(f"WinTOR-FEC 200 baud, channel sigma={sigma}: "
          f"soft-decision {soft_ok}/{trials}, hard-decision {hard_ok}/{trials}")
    assert soft_ok > hard_ok, (
        "soft-decision decoding is not beating hard-decision -- the LLR path "
        "is broken or the sign convention is inverted"
    )

    print(f"payload per frame: {FEC_DATA_BYTES_200} B @200 baud, "
          f"{FEC_DATA_BYTES_100} B @100 baud")
    print("wintorfec self-check OK")


if __name__ == "__main__":
    _demo()
