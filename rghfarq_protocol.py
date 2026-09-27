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

"""rghfarq_protocol.py - Link-layer framing for Rattlegram-HF-ARQ (RGHFARQ).

Mirrors wintor_protocol.py in spirit: text in, wire frames out, and frames
back to text.  One-way dependency -- this module imports nothing from the
modem, so it stays unit-testable without a soundcard.

Wire frame, exactly 85 bytes, which is what the rate-1/3 polar mode carries
in one RGHF burst.  The COFDM burst already provides CRC-32 and the call
sign (in the preamble metadata), so neither is repeated here:

    byte 0      frame type (see FRAME_* below)
    byte 1      flags: bit0 = SEQ, bit1 = ACK, bit2 = MORE
    byte 2      payload length, 0..82
    bytes 3-84  payload

SEQ is this frame's own alternating sequence bit.  ACK is the sequence bit
of the last payload accepted from the peer -- so a station acknowledges and
sends in the same burst, and no separate turnaround is needed for data
flowing the other way.  MORE tells the peer that more text is queued behind
this frame, which lets the link stay in one direction instead of handing the
channel back after every frame.

Text is carried as a UTF-8 byte stream and reassembled with an incremental
decoder, so a multi-byte character split across two frames survives.
"""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from typing import List, Optional

# Frame is exactly one rate-1/3 polar burst.
FRAME_BYTES = 85
HEADER_BYTES = 3
PAYLOAD_BYTES = FRAME_BYTES - HEADER_BYTES   # 82

# Frame types.
FRAME_CONN = 0x01       # link request, master -> slave
FRAME_CONN_ACK = 0x02   # link accepted, slave -> master
FRAME_DATA = 0x03       # payload, either direction once linked
FRAME_ACK = 0x04        # acknowledgement, may carry payload of its own
FRAME_QRT = 0x05        # disconnect request
FRAME_QRT_ACK = 0x06    # disconnect confirmed

_FRAME_TYPES = (FRAME_CONN, FRAME_CONN_ACK, FRAME_DATA,
                FRAME_ACK, FRAME_QRT, FRAME_QRT_ACK)

FLAG_SEQ = 0x01
FLAG_ACK = 0x02
FLAG_MORE = 0x04

_TYPE_NAMES = {
    FRAME_CONN: "CONN",
    FRAME_CONN_ACK: "CONN-ACK",
    FRAME_DATA: "DATA",
    FRAME_ACK: "ACK",
    FRAME_QRT: "QRT",
    FRAME_QRT_ACK: "QRT-ACK",
}


def type_name(ftype: int) -> str:
    """Human-readable frame type, for the debug log."""
    return _TYPE_NAMES.get(int(ftype), f"0x{int(ftype):02X}")


@dataclass
class RGHFARQFrame:
    ftype: int
    seq: int
    ack: int
    more: bool
    payload: bytes

    @property
    def carries_payload(self) -> bool:
        return len(self.payload) > 0


def encode_frame(ftype: int, seq: int = 0, ack: int = 0,
                 more: bool = False, payload: bytes = b"") -> bytes:
    """Build one 85-byte wire frame.  Payload longer than 82 bytes is rejected.

    Rejecting rather than truncating is deliberate: a silent truncation here
    would lose text that the ARQ layer has already reported as sent, which is
    exactly the failure ARQ exists to prevent.
    """
    if ftype not in _FRAME_TYPES:
        raise ValueError(f"unknown frame type 0x{ftype:02X}")
    payload = bytes(payload)
    if len(payload) > PAYLOAD_BYTES:
        raise ValueError(f"payload {len(payload)} B exceeds {PAYLOAD_BYTES} B")
    flags = (FLAG_SEQ if seq & 1 else 0) | (FLAG_ACK if ack & 1 else 0)
    if more:
        flags |= FLAG_MORE
    frame = bytearray(FRAME_BYTES)
    frame[0] = int(ftype) & 0xFF
    frame[1] = flags
    frame[2] = len(payload)
    frame[3:3 + len(payload)] = payload
    return bytes(frame)


def decode_frame(raw: bytes) -> Optional[RGHFARQFrame]:
    """Parse a received frame, or None if it is not a valid RGHFARQ frame.

    The burst's own CRC-32 has already passed by the time this is called, so
    the only checks left are the ones a valid CRC cannot rule out: a frame
    from some other sender that happens to share the wire profile, or a
    length byte pointing past the end of the frame.
    """
    if raw is None or len(raw) < FRAME_BYTES:
        return None
    ftype = raw[0]
    if ftype not in _FRAME_TYPES:
        return None
    plen = raw[2]
    if plen > PAYLOAD_BYTES:
        return None
    flags = raw[1]
    return RGHFARQFrame(
        ftype=ftype,
        seq=1 if flags & FLAG_SEQ else 0,
        ack=1 if flags & FLAG_ACK else 0,
        more=bool(flags & FLAG_MORE),
        payload=bytes(raw[3:3 + plen]),
    )


class RGHFARQProtocol:
    """Text packing/unpacking around the wire frames.

    TX: queue_text() appends to a byte queue; next_chunk() hands out one
    frame's worth at a time and only drops it once the ARQ layer confirms the
    frame was acknowledged.

    RX: accept_payload() feeds an incremental UTF-8 decoder, so a character
    split across two frames is reassembled instead of mangled.
    """

    def __init__(self) -> None:
        self._tx_queue = bytearray()
        self._in_flight = 0
        self._rx_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    # ------------------------------------------------------------------ TX

    def queue_text(self, text: str) -> int:
        """Append text to the send queue.  Returns bytes queued."""
        if not text:
            return 0
        raw = text.encode("utf-8", errors="replace")
        self._tx_queue.extend(raw)
        return len(raw)

    @property
    def pending_bytes(self) -> int:
        return len(self._tx_queue)

    def has_pending(self) -> bool:
        return bool(self._tx_queue)

    def next_chunk(self) -> bytes:
        """Peek at the next frame's payload without consuming it.

        Peek-then-confirm, not pop: a chunk that is never acknowledged has to
        be sent again byte for byte, so it must stay in the queue until
        confirm_chunk() says the peer has it.
        """
        self._in_flight = min(PAYLOAD_BYTES, len(self._tx_queue))
        return bytes(self._tx_queue[:self._in_flight])

    def more_after_chunk(self) -> bool:
        """True when text remains behind the chunk next_chunk() just handed out."""
        return len(self._tx_queue) > self._in_flight

    def confirm_chunk(self) -> None:
        """Drop the in-flight chunk; the peer acknowledged it."""
        if self._in_flight:
            del self._tx_queue[:self._in_flight]
            self._in_flight = 0

    def drop_pending(self) -> None:
        """Throw away everything queued -- used on cancel/abort."""
        self._tx_queue.clear()
        self._in_flight = 0

    # ------------------------------------------------------------------ RX

    def accept_payload(self, payload: bytes) -> str:
        """Feed received payload bytes; returns whatever text is complete."""
        if not payload:
            return ""
        try:
            return self._rx_decoder.decode(bytes(payload))
        except Exception:
            return bytes(payload).decode("utf-8", errors="replace")

    def reset_rx(self) -> None:
        try:
            self._rx_decoder.reset()
        except Exception:
            pass

    def reset(self) -> None:
        self.drop_pending()
        self.reset_rx()


def _self_check() -> None:
    """Smallest check that fails if the framing or the queue logic breaks."""
    # Round trip, every field.
    raw = encode_frame(FRAME_DATA, seq=1, ack=0, more=True, payload=b"hello")
    assert len(raw) == FRAME_BYTES, len(raw)
    f = decode_frame(raw)
    assert f is not None and f.ftype == FRAME_DATA
    assert f.seq == 1 and f.ack == 0 and f.more is True and f.payload == b"hello"

    # Empty payload is legal (a bare ACK) and must not read as a length of 82.
    f = decode_frame(encode_frame(FRAME_ACK, seq=0, ack=1))
    assert f is not None and f.payload == b"" and f.ack == 1 and f.more is False

    # Oversize payload raises rather than truncating.
    try:
        encode_frame(FRAME_DATA, payload=b"x" * (PAYLOAD_BYTES + 1))
    except ValueError:
        pass
    else:
        raise AssertionError("oversize payload was accepted")

    # Junk is rejected, not guessed at.
    assert decode_frame(b"\x00" * FRAME_BYTES) is None
    assert decode_frame(b"\x03" * 10) is None
    bad_len = bytearray(encode_frame(FRAME_DATA, payload=b"x"))
    bad_len[2] = PAYLOAD_BYTES + 1
    assert decode_frame(bytes(bad_len)) is None

    # Queue: peek does not consume, confirm does.
    p = RGHFARQProtocol()
    p.queue_text("A" * (PAYLOAD_BYTES + 10))
    first = p.next_chunk()
    assert len(first) == PAYLOAD_BYTES and p.more_after_chunk() is True
    assert p.next_chunk() == first, "peek must be repeatable until confirmed"
    p.confirm_chunk()
    second = p.next_chunk()
    assert len(second) == 10 and p.more_after_chunk() is False
    p.confirm_chunk()
    assert not p.has_pending()

    # A multi-byte character split across two frames survives reassembly.
    text = "brød og lærdom"
    blob = text.encode("utf-8")
    cut = blob.index(b"\xc3\xb8") + 1          # split inside the "ø"
    rx = RGHFARQProtocol()
    got = rx.accept_payload(blob[:cut]) + rx.accept_payload(blob[cut:])
    assert got == text, repr(got)

    print("rghfarq_protocol self-check OK")


if __name__ == "__main__":
    _self_check()
