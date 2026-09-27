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

"""wintor_link.py - piggyback ARQ link layer for the WinTOR family (v66).

Replaces the turn-taking ARQ that WinTOR used to run. There is no turn to
hand over any more: **every frame carries both the acknowledgement of the
peer's last frame and this station's own text**, so both stations advance on
every exchange.

Why it was replaced. The old design had three separate ways to hand over the
right to transmit - the session's want_iss flag, the breakin bit on a frame,
and a forced role swap in the modem layer - and either station could use any
of them at any time. When both wanted to send at the same moment they each
read the other's request as "you go ahead", both stopped acknowledging, and
the link deadlocked until the watchdogs fired. Measured on a clean cable: 35
takeover frames from one station, 40 from the other, nothing delivered.
Removing the turn removes the entire class of failure.

This is the same link design Rattlegram-HF-ARQ uses, which ran a full
two-way conversation over a fading channel without a stall. It is written out
here rather than shared, because the modes are kept
independent of one another.

NOT wire-compatible with the old WinTOR. The acknowledgement needs a bit in
the status byte, and the handshake is now carried by control frames instead
of the CS bursts.

PHY-agnostic: it only needs ``render_frame(frame, baud)`` and
``find_frame(buf, baud, ...)``, so both the 2-FSK WinTOR PHY and the
forward-error-corrected one drive it unchanged.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

import numpy as np

from wintor_phy import HarqEntry, bits_to_bytes_lsb

# Control-frame commands. A control frame sets the status bit and puts the
# command in the first payload byte; it never carries operator text, so the
# byte costs nothing.
CMD_CONN = 0x01       # link request, carries the peer's callsign
CMD_CONN_ACK = 0x02   # link accepted
CMD_QRT = 0x03        # disconnect request
CMD_QRT_ACK = 0x04    # disconnect confirmed

_CMD_NAMES = {CMD_CONN: "CONN", CMD_CONN_ACK: "CONN-ACK",
              CMD_QRT: "QRT", CMD_QRT_ACK: "QRT-ACK"}

# Upper bound for the capacity probe below. The real figure differs per
# codec - plain WinTOR carries 20 payload bytes in a 200-baud frame, the
# forward-error-corrected one only 8 - so it is measured, never assumed.
_CAP_PROBE_MAX = 24


@dataclass
class LinkStepInfo:
    """What one step() did, for the modem layer and the debug log."""
    cycle: int = 0
    rx_frame: object = None
    rx_new_text: bytes = b""
    acked: bool = False
    call_synced: bool = False
    disconnected: bool = False
    tx_kind: Optional[str] = None
    rx_cs: Optional[int] = None          # kept so the modem's RTT code works
    role_before: str = "idle"
    state_before: str = "idle"


class WinTORLink:
    """Stop-and-wait ARQ with the acknowledgement piggybacked on the reply.

    Sequence handling is the classic alternating bit. ``tx_seq`` labels the
    frame being sent; the peer confirms it by echoing that bit in its ack
    field. ``rx_seq`` is the label of the last payload accepted, so a repeat
    of it is acknowledged again but never delivered twice.
    """

    IDLE = "idle"
    CALLING = "calling"
    LINKED = "linked"

    def __init__(self, phy, codec, my_call: str = "NOCALL",
                 baud: int = 200, debug: bool = False,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.phy = phy
        self.codec = codec
        self.my_call = (my_call or "NOCALL").upper().strip()
        self.baud = 200 if int(baud) == 200 else 100
        self.debug = bool(debug)
        self._ext_log = log

        self.phase = self.IDLE
        self.is_master = False
        self.peer_call = ""
        # The CONN frame carries only the CALLED station's sign, so an
        # answering station cannot learn who called from the wire. The
        # station may set the peer it expects here; a link that comes up as
        # answering station reports that name instead of nothing.
        self.peer_hint = ""
        self.tx_inhibit = False
        self.cycles = 0
        self.disconnected = False

        self.tx_seq = 0
        self.rx_seq = 1          # so the peer's first frame (seq 0) reads new
        self.our_turn = False    # kept only as a "may transmit now" gate
        self.rx_text = bytearray()

        self._tx_text = bytearray()
        self._tx_pos = 0
        self._cap: Optional[int] = None
        self._chunk_in_flight = 0
        self._inflight_seq: Optional[int] = None
        self._last_frame: Optional[bytes] = None
        self._last_was_qrt = False
        self._qrt_queued = False
        self._send_conn_ack = False
        self._send_qrt_ack = False
        self._go_idle_after_tx = False

        self._rx_buf = np.zeros(0, dtype=np.float32)
        self._tx_audio: List[np.ndarray] = []
        self._consumed_samples = 0
        self.events_log: List[str] = []

        # HARQ chase combining (v83). A CRC-failed frame's soft bits are
        # buffered and summed with the retransmission before re-deciding.
        # Valid because a retransmitted frame is byte-identical
        # (repeat_last_frame). Buffer is keyed by baud: the link is
        # stop-and-wait, so at most one frame per baud is ever in flight.
        # Gated by phy.config.harq_enabled + the phy actually exposing
        # find_frame_with_soft (V2/FEC PHYs; V1 has no soft path). Stats
        # keys match the old runner's so Setup/Help displays keep working.
        self._harq_buffer: dict = {}
        self._harq_stats = {
            "frames_seen": 0,
            "crc_ok_first": 0,
            "rescued": 0,
            "buffered": 0,
            "expired": 0,
            "max_combines_hit": 0,
            "hard_miss": 0,
        }

    # ------------------------------------------------------------ logging

    def _log(self, msg: str) -> None:
        if not self.debug:
            return
        line = f"[c{self.cycles}] {msg}"
        self.events_log.append(line)
        if self._ext_log is not None:
            try:
                self._ext_log(line)
                return
            except Exception:
                pass
        print(f"[WINTOR:LINK] {line}", flush=True)

    # ------------------------------------------------------------ state

    @property
    def linked(self) -> bool:
        return self.phase == self.LINKED

    @property
    def idle(self) -> bool:
        return self.phase == self.IDLE

    @property
    def role(self) -> str:
        if self.phase == self.IDLE:
            return "idle"
        return "tx" if self.our_turn else "rx"

    @property
    def cap(self) -> int:
        """Payload bytes that actually survive one frame, measured once.

        Hardcoding this is what broke WinTOR-FEC: the link sliced 20-byte
        chunks because that is plain WinTOR's capacity, the FEC codec fitted
        only the first 8 and silently dropped the rest, and the link then
        advanced its send pointer by the full 20 as though everything had
        gone. The trace showed the sender jumping from byte 0 to byte 16 of a
        16-byte message after a single frame, with the receiver holding 8.

        Asking the codec how much really survives costs one encode/decode at
        construction and cannot drift when a codec changes.
        """
        if self._cap is None:
            self._cap = self._probe_capacity()
            self._log(f"payload capacity measured: {self._cap} B per "
                      f"{self.baud}-baud frame")
        return self._cap

    def _probe_capacity(self) -> int:
        probe = bytes((65 + (i % 26)) for i in range(_CAP_PROBE_MAX))
        for n in range(_CAP_PROBE_MAX, 0, -1):
            try:
                raw = self.codec.encode_frame(
                    payload=probe[:n], baud=self.baud, counter=0,
                    compression="ascii")
                dec = self.codec.decode_frame(raw)
            except Exception:
                continue
            got = (dec.data_text or "").encode("ascii", "replace")
            if dec.crc_ok and got == probe[:n]:
                return n
        return 1

    @property
    def last_was_qrt(self) -> bool:
        return self._last_was_qrt

    # ------------------------------------------------------------ commands

    def connect(self, peer_call: str) -> bool:
        if self.phase != self.IDLE:
            return False
        peer = (peer_call or "").upper().strip()
        if not peer:
            return False
        self._reset_link()
        self.peer_call = peer
        self.is_master = True
        self.phase = self.CALLING
        self.our_turn = True
        self._log(f"connect({peer}) -> CALLING")
        return True

    def disconnect(self) -> bool:
        if self.phase != self.LINKED or self.disconnected:
            return False
        self._qrt_queued = True
        self._log("disconnect() -> QRT queued behind any pending text")
        return True

    def cancel(self) -> None:
        self._go_idle()

    def queue_text(self, text) -> None:
        if not text:
            return
        if isinstance(text, str):
            raw = text.encode("utf-8")   # UTF-8: the frames carry 8-bit bytes; aeoeaa used to become "?"
        else:
            raw = bytes(text)
        self._tx_text.extend(raw)

    def queue_bytes(self, data: bytes) -> None:
        self.queue_text(data)

    def _go_idle(self) -> None:
        self.phase = self.IDLE
        self.is_master = False
        self.our_turn = False
        self.peer_call = ""
        self._reset_link()

    def _reset_link(self) -> None:
        self.tx_seq = 0
        self.rx_seq = 1
        self.disconnected = False
        self._tx_text = bytearray()
        self._tx_pos = 0
        self._chunk_in_flight = 0
        self._inflight_seq = None
        self._last_frame = None
        self._last_was_qrt = False
        self._qrt_queued = False
        self._send_conn_ack = False
        self._send_qrt_ack = False
        self._go_idle_after_tx = False
        self._harq_buffer.clear()
        self._harq_stats["buffered"] = 0

    # ------------------------------------------------------------ HARQ

    def _harq_active(self) -> bool:
        cfg = getattr(self.phy, "config", None)
        return (bool(getattr(cfg, "harq_enabled", False))
                and hasattr(self.phy, "find_frame_with_soft")
                and os.environ.get("WINTOR_HARQ_DISABLE", "0") != "1")

    def harq_stats(self) -> dict:
        """Snapshot of HARQ counters; a fresh copy, safe to mutate."""
        return dict(self._harq_stats)

    def _harq_expire_old(self) -> None:
        """Drop entries that never saw their retransmission in time.

        Protects against a false combine when the peer gave up and moved
        on to a new payload -- the old corrupt soft bits would be summed
        with a frame that is a different codeword.
        """
        cfg = self.phy.config
        max_age = float(getattr(cfg, "harq_entry_max_age_s", 30.0))
        now = time.monotonic()
        expired = [k for k, e in self._harq_buffer.items()
                   if now - e.first_seen_t > max_age]
        for k in expired:
            del self._harq_buffer[k]
            self._harq_stats["expired"] += 1
        if expired:
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._log(f"HARQ expired {len(expired)} entries")

    def _harq_try_combine(self, baud: int, new_soft):
        """Combine a CRC-failed attempt with the buffered one; decode the sum.

        Returns a CRC-OK DecodedFrame when the combine succeeds, else None
        (the entry was stored or updated). Polarity is already normalised
        (positive = bit 1) by find_frame_with_soft, so element-wise
        addition adds the signal coherently regardless of physical
        mark/space inversion at either attempt.
        """
        cfg = self.phy.config
        entry = self._harq_buffer.get(baud)
        if entry is None or entry.soft.size != new_soft.size:
            self._harq_buffer[baud] = HarqEntry(
                state_key=f"baud{baud}", baud=baud, soft=new_soft.copy(),
                n_combines=0, first_seen_t=time.monotonic(),
            )
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._log(f"HARQ store baud={baud} n_bits={new_soft.size}")
            return None

        combined = entry.soft + new_soft
        dec = None
        try:
            if hasattr(self.codec, "decode_frame_llr"):
                # Soft re-decode: keep the summed LLRs all the way into the
                # list decoder. Sign-deciding first and hard-decoding would
                # throw away roughly 2 dB (wintorfec_phy header).
                dec = self.codec.decode_frame_llr(combined, baud)
            else:
                raw = bits_to_bytes_lsb([1 if v > 0 else 0 for v in combined])
                dec = self.codec.decode_frame(raw)
        except Exception as e:
            self._log(f"HARQ combine decode raised: {e}")
            dec = None

        if dec is not None and dec.crc_ok:
            # v151: the CRC-16 does not cover the mark byte, so a chance CRC
            # pass of a sum that is not the codeword (a misaligned or noise
            # attempt summed in) carries a random marker. The PHY's rule -
            # the one its own decode loops apply - must pass too; a PHY
            # without one (V1) or with header None (FEC) is unchanged.
            rule = getattr(self.phy, "mark_byte_ok", None)
            if rule is not None and not rule(dec):
                self._log("HARQ combine baud=%d CRC-OK but mark byte %s "
                          "invalid -> not rescued" % (
                              baud, "0x%02X" % dec.header
                              if dec.header is not None else "None"))
            else:
                del self._harq_buffer[baud]
                self._harq_stats["buffered"] = len(self._harq_buffer)
                self._log(f"HARQ RESCUED baud={baud} "
                          f"after n_combines={entry.n_combines + 1}")
                return dec

        entry.soft = combined
        entry.n_combines += 1
        if entry.n_combines >= int(getattr(cfg, "harq_max_combines", 1)):
            del self._harq_buffer[baud]
            self._harq_stats["buffered"] = len(self._harq_buffer)
            self._harq_stats["max_combines_hit"] += 1
            self._log(f"HARQ give-up baud={baud} (hit max_combines)")
        return None

    @staticmethod
    def _is_teardown(dec) -> bool:
        """QRT in either encoding: the status bit or a control command."""
        if dec.qrt:
            return True
        return bool(dec.control and dec.payload_bytes
                    and dec.payload_bytes[0] in (CMD_QRT, CMD_QRT_ACK))

    # ------------------------------------------------------------ audio

    def feed(self, samples: np.ndarray) -> None:
        if samples is None or len(samples) == 0:
            return
        block = np.asarray(samples, dtype=np.float32).ravel()
        self._rx_buf = np.concatenate([self._rx_buf, block])
        # Keep a bounded window; a frame is far shorter than this.
        limit = int(self.phy.sample_rate * 12)
        if self._rx_buf.size > limit:
            drop = self._rx_buf.size - limit
            self._rx_buf = self._rx_buf[drop:]
            self._consumed_samples += drop

    def _consume(self, n: int) -> None:
        n = max(0, min(int(n), self._rx_buf.size))
        if n:
            self._rx_buf = self._rx_buf[n:]
            self._consumed_samples += n

    def drain_tx(self) -> np.ndarray:
        if not self._tx_audio:
            return np.zeros(0, dtype=np.float32)
        out = np.concatenate(self._tx_audio)
        self._tx_audio = []
        return out

    # ------------------------------------------------------------ frames

    def _encode(self, payload: bytes, control: bool = False,
                qrt: bool = False) -> bytes:
        return self.codec.encode_frame(
            payload=payload,
            baud=self.baud,
            counter=self.tx_seq & 0x03,
            compression="ascii",     # never huffman: it silently truncates
            breakin=False,
            qrt=qrt,
            ack=bool(self.rx_seq & 1),
            control=control,
        )

    def _build_frame(self) -> Optional[bytes]:
        """The frame to send now: control first, then text, then QRT."""
        if self.phase == self.CALLING:
            self._last_was_qrt = False
            call = self.peer_call.ljust(7)[:7].encode("ascii", "replace")
            return self._encode(bytes([CMD_CONN]) + call, control=True)

        if self._send_conn_ack:
            self._send_conn_ack = False
            self._last_was_qrt = False
            return self._encode(bytes([CMD_CONN_ACK]), control=True)

        if self._send_qrt_ack:
            self._send_qrt_ack = False
            self._last_was_qrt = True
            self._go_idle_after_tx = True
            return self._encode(bytes([CMD_QRT_ACK]), control=True)

        pending = len(self._tx_text) - self._tx_pos
        if self._qrt_queued and pending <= 0:
            self._last_was_qrt = True
            return self._encode(bytes([CMD_QRT]), control=True)

        self._last_was_qrt = False
        chunk = bytes(self._tx_text[self._tx_pos:self._tx_pos + self.cap])
        self._chunk_in_flight = len(chunk)
        # Remember WHICH sequence carried this chunk. Confirming on "the peer
        # acknowledged something" is not enough: empty keepalive frames flip
        # the sequence too, so a stale acknowledgement could retire a chunk
        # the peer never saw, and the text was lost while the sender believed
        # it delivered. Measured on WinTOR-FEC: sender at 16 of 16 bytes,
        # receiver holding 8.
        self._inflight_seq = self.tx_seq & 1
        return self._encode(chunk)

    def next_tx_frame(self) -> Optional[bytes]:
        if self.tx_inhibit or not self.our_turn or self.phase == self.IDLE:
            return None
        frame = self._build_frame()
        if frame is None:
            return None
        self._last_frame = frame
        self.our_turn = False
        self.cycles += 1
        if self._go_idle_after_tx:
            self._go_idle()
        return frame

    def repeat_last_frame(self) -> Optional[bytes]:
        """Hand back the previous frame unchanged, for a retransmission.

        Byte-identical on purpose: a fresh sequence bit would be read as new
        text and delivered twice.
        """
        if self._last_frame is None:
            return None
        self.our_turn = False
        return self._last_frame

    # ------------------------------------------------------------ receive

    def _absorb(self, dec, info: LinkStepInfo) -> None:
        seq = dec.counter & 1
        their_ack = 1 if dec.ack else 0

        # Our outstanding frame is confirmed when the peer echoes its label.
        if their_ack == (self.tx_seq & 1):
            if self._chunk_in_flight and self._inflight_seq == their_ack:
                self._tx_pos += self._chunk_in_flight
                self._chunk_in_flight = 0
                self._inflight_seq = None
            self.tx_seq ^= 1
            info.acked = True

        if dec.control and dec.payload_bytes:
            cmd = dec.payload_bytes[0]
            self._on_control(cmd, dec, seq, info)
            return

        if dec.qrt:
            self._on_control(CMD_QRT, dec, seq, info)
            return

        if dec.payload_bytes:
            if seq != self.rx_seq:
                self.rx_seq = seq
                self.rx_text.extend(dec.payload_bytes)
                info.rx_new_text = dec.payload_bytes
                self._log(f"absorb seq={seq} ack={their_ack} "
                          f"text={dec.payload_bytes!r}")
            else:
                self._log(f"duplicate seq={seq} -> acknowledged, not delivered")
        else:
            self._log(f"absorb empty seq={seq} ack={their_ack}")

        self.our_turn = True

    def _on_control(self, cmd: int, dec, seq: int, info: LinkStepInfo) -> None:
        name = _CMD_NAMES.get(cmd, f"0x{cmd:02X}")
        if cmd == CMD_CONN:
            want = (dec.payload_bytes[1:8].decode("ascii", "replace").strip()
                    if len(dec.payload_bytes) > 1 else "")
            if self.phase == self.IDLE:
                if want and want.upper() != self.my_call:
                    self._log(f"CONN for {want!r}, not us -> ignored")
                    return
                self._reset_link()
                self.is_master = False
                self.phase = self.LINKED
                self.peer_call = self.peer_hint
                self.rx_seq = seq
                self.our_turn = True
                self._send_conn_ack = True
                info.call_synced = True
                self._log(f"CONN received -> LINKED as answering station, "
                          f"peer {self.peer_call or '?'} (from the peer field; "
                          f"the CONN frame carries no caller sign)")
            elif self.phase == self.LINKED and not self.is_master:
                # Our CONN-ACK never arrived; answer again.
                self.rx_seq = seq
                self.our_turn = True
                self._send_conn_ack = True
                self._log("repeated CONN -> CONN-ACK again")
            return

        if cmd == CMD_CONN_ACK:
            if self.phase == self.CALLING:
                self.phase = self.LINKED
                self.rx_seq = seq
                self.our_turn = True
                info.call_synced = True
                self._log("CONN-ACK -> LINKED as calling station")
            else:
                self.our_turn = True
            return

        if cmd == CMD_QRT:
            self.disconnected = True
            self.rx_seq = seq
            self.our_turn = True
            self._send_qrt_ack = True
            info.disconnected = True
            self._log("QRT received -> confirming, then idle")
            return

        if cmd == CMD_QRT_ACK:
            self.disconnected = True
            info.disconnected = True
            self._log("QRT-ACK received -> idle")
            self._go_idle()
            return

        self._log(f"unknown control {name} -> ignored")
        self.our_turn = True

    # ------------------------------------------------------------ step

    def step(self) -> LinkStepInfo:
        info = LinkStepInfo(cycle=self.cycles, role_before=self.role,
                            state_before=self.phase)
        if self.phase == self.IDLE and not self._rx_buf.size:
            return info

        # 1. Anything decodable in the buffer?
        harq = self._harq_active()
        if harq:
            self._harq_expire_old()
        hit = None
        try:
            # find_frame_with_soft's stage 1 IS find_frame (same iteration
            # order, same bytes), so the CRC-OK path is bit-identical with
            # HARQ on. Stage 2 only fires when stage 1 found nothing, and
            # returns the best CRC-failed attempt with its soft bits.
            # v149: with HARQ off, a PHY whose stage 2 reuses the real sync
            # stage 1 rejected (v148, stage2_reuse_sync) is asked the same
            # way: a weak real burst whose CRC failed then comes back as a
            # CRC-failed hit and the else branch below consumes past its
            # sync header, so stage 1 no longer re-finds that burst and
            # spends 21 CRC-16 guesses on it on every tick until it leaves
            # the lookback (measured at channel noise 1.3: 143 700 guesses
            # with the true mark byte per QSO, one of them a wrong-speed
            # false accept of 20 garbage characters). Nothing is stored or
            # combined without HARQ. A PHY without that attribute (V1, the
            # FEC PHY with its own stage 2) keeps find_frame.
            find = (self.phy.find_frame_with_soft
                    if harq or getattr(self.phy, "stage2_reuse_sync", False)
                    else self.phy.find_frame)
            hit = find(self._rx_buf, self.baud)
            if hit is None and self.baud != 100:
                hit = find(self._rx_buf, 100)
        except Exception as e:
            self._log(f"find_frame raised: {e}")
        if hit is not None:
            dec = hit.result.decoded
            if harq:
                self._harq_stats["frames_seen"] += 1
            # Consume the whole burst, asking the PHY how long one is rather
            # than assuming the 2-FSK geometry - the forward-error-corrected
            # frame is roughly twice as long. This was changed while chasing
            # the WinTOR-FEC stall and did NOT turn out to be its cause (that
            # was the payload capacity, see the cap property). It is kept
            # because a PHY-agnostic layer has no business hardcoding one
            # PHY's frame length, not because it fixed the stall.
            try:
                span = int(getattr(self.phy, "samples_per_frame", 0))
                if span <= 0:
                    tones = self.phy.tones_for(hit.baud)
                    n_bytes = 12 if hit.baud == 100 else 24
                    span = n_bytes * 8 * tones.sps
            except Exception:
                span = 1
            if dec.crc_ok:
                self._consume(hit.offset + span)
                if harq:
                    # Clean decode invalidates any buffered attempt: the
                    # next CRC failure belongs to a different frame.
                    if hit.baud in self._harq_buffer:
                        del self._harq_buffer[hit.baud]
                        self._harq_stats["buffered"] = len(self._harq_buffer)
                    self._harq_stats["crc_ok_first"] += 1
                info.rx_frame = dec
                info.rx_cs = 1        # the modem's RTT logic keys on this
                self._absorb(dec, info)
            elif (harq and hit.result.soft_metrics is not None
                    and not self._is_teardown(dec)):
                # CRC failed but the soft bits were captured: chase-combine
                # with a buffered earlier attempt. A teardown is excluded
                # BEFORE and AFTER the combine -- dropping the link takes a
                # clean decode, not two garbled receptions that sum to one.
                rescued = self._harq_try_combine(hit.baud,
                                                 hit.result.soft_metrics)
                if rescued is not None and not self._is_teardown(rescued):
                    self._harq_stats["rescued"] += 1
                    self._consume(hit.offset + span)
                    info.rx_frame = rescued
                    info.rx_cs = 1
                    self._absorb(rescued, info)
                else:
                    if rescued is not None:
                        self._log("HARQ rescue produced a teardown -> "
                                  "discarded (QRT must decode cleanly)")
                    # Consume only past the sync header. A stage-2 hit can
                    # be a noise or echo lock; eating the whole burst here
                    # has been seen (live, on the old runner) to swallow
                    # the REAL frame audio that follows.
                    self._consume(max(1, hit.offset))
            else:
                # v147: this branch is reached only by a stage-2 (HARQ) hit
                # whose garbage decode looks like a teardown (find_frame never
                # returns a CRC-failed hit). Such a hit is a noise lock as
                # often as not; consuming a whole burst span from it ate the
                # first 80 ms of the peer's REAL burst arriving at that moment
                # (measured, channel noise 0.2: the link stalled at the first
                # reply while a single frame still decoded 30/30 up to 1.0).
                # Consume only past the sync header, like the HARQ branch.
                # v149: with HARQ off every stage-2 hit lands here (see the
                # find choice above) - the consume is the point, the frame is
                # left to the peer's retransmission.
                self._consume(max(1, hit.offset))
                self._log("frame found but CRC failed -> ignored")

        # 2. Transmit when it is our turn.
        if self.our_turn and not self.tx_inhibit and self.phase != self.IDLE:
            frame = self.next_tx_frame()
            if frame is not None:
                try:
                    audio = self.phy.render_frame(frame, self.baud)
                    self._tx_audio.append(audio)
                    info.tx_kind = "frame"
                except Exception as e:
                    self._log(f"render_frame raised: {e}")
        return info


def _self_check() -> None:
    """Two links talking to each other with no radio in between."""
    from wintor import WinTORCodec
    from wintor_phy import LoopbackChannel, WinTORPhy, WinTORPhyConfig

    sr = 8000
    cfg = WinTORPhyConfig(sample_rate=sr)
    cm, cs = WinTORCodec(mycall="LA1XXX"), WinTORCodec(mycall="LA1BBB")
    a = WinTORLink(WinTORPhy(cm, cfg), cm, my_call="LA1XXX", baud=200)
    b = WinTORLink(WinTORPhy(cs, cfg), cs, my_call="LA1BBB", baud=200)
    chan = LoopbackChannel(sample_rate=sr, snr_db=None, sample_loss_p=0.0, seed=0)

    assert a.connect("LA1BBB")
    a.queue_text("HELLO FROM A")
    queued_b = False
    for _ in range(400):
        if not queued_b and a.linked and b.linked:
            b.queue_text("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
            queued_b = True
        a.feed(chan.read_a())
        a.step()
        chan.write_a(a.drain_tx())
        b.feed(chan.read_b())
        b.step()
        chan.write_b(b.drain_tx())
        if (queued_b and bytes(b.rx_text).endswith(b"HELLO FROM A")
                and bytes(a.rx_text).endswith(b"0123456789")):
            break

    got_b = bytes(b.rx_text).decode("ascii", "replace")
    got_a = bytes(a.rx_text).decode("ascii", "replace")
    assert "HELLO FROM A" in got_b, f"A->B lost text: {got_b!r}"
    assert "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" in got_a, \
        f"B->A lost text: {got_a!r}"

    # Teardown.
    assert a.disconnect()
    for _ in range(200):
        a.feed(chan.read_a())
        a.step()
        chan.write_a(a.drain_tx())
        b.feed(chan.read_b())
        b.step()
        chan.write_b(b.drain_tx())
        if a.idle and b.idle:
            break
    assert a.idle and b.idle, f"teardown failed: a={a.phase} b={b.phase}"

    # ── HARQ chase combining through the real step() path ────────────────
    # Two fade-damaged copies of the same frame, each too damaged to decode
    # alone, must be delivered once their soft bits are summed. Fade-shaped
    # damage on purpose: the fade kills the signal, the noise stays, and
    # the two copies lose COMPLEMENTARY halves -- the pattern independent
    # fading actually produces, and the one combining exists for.
    from wintor_phy_v2 import WinTORPhyV2

    cm2 = WinTORCodec(mycall="LA1XXX")
    cs2 = WinTORCodec(mycall="LA1BBB")
    cfg2 = WinTORPhyConfig(sample_rate=sr, harq_enabled=True)
    phy_m2 = WinTORPhyV2(cm2, cfg2)

    frame = cm2.encode_frame(payload=b"HARQ RESCUE", baud=200, counter=0,
                             compression="ascii", ack=False, control=False)
    clean = phy_m2.render_frame(frame, 200)
    # Stage 2's audio-presence gate wants a peak above 5x squelch_rms
    # (0.75 at the default 0.15); scale to a strong received burst.
    clean = clean * (0.95 / float(np.max(np.abs(clean))))
    sync_n = phy_m2.sync_header_samples_200
    pay_n = clean.size - sync_n
    rng = np.random.default_rng(11)

    def _faded_copy(lo_frac: float, hi_frac: float) -> np.ndarray:
        c = clean.copy()
        lo = sync_n + int(lo_frac * pay_n)
        hi = sync_n + int(hi_frac * pay_n)
        c[lo:hi] *= 0.02                    # the fade hits the signal...
        return c + rng.normal(0.0, 0.05, c.size).astype(np.float32)

    c1 = _faded_copy(0.0, 0.5)              # front half of the payload gone
    c2 = _faded_copy(0.5, 1.0)              # back half gone
    pad = np.zeros(sr // 4, dtype=np.float32)

    def _linked_rx(harq_on: bool) -> WinTORLink:
        codec = WinTORCodec(mycall="LA1BBB")
        phy = WinTORPhyV2(codec, WinTORPhyConfig(sample_rate=sr,
                                                 harq_enabled=harq_on))
        link = WinTORLink(phy, codec, my_call="LA1BBB", baud=200)
        link.phase = link.LINKED
        return link

    # Each copy alone must fail -- otherwise the check proves nothing.
    for k, damaged in enumerate((c1, c2)):
        solo = _linked_rx(True)
        solo.feed(np.concatenate([pad, damaged, pad]))
        solo.step()
        assert not solo.rx_text, f"faded copy {k} decoded alone: {bytes(solo.rx_text)!r}"

    combo = _linked_rx(True)
    combo.feed(np.concatenate([pad, c1, pad]))
    combo.step()
    assert combo._harq_buffer, "first failed attempt was not buffered"
    combo.feed(np.concatenate([pad, c2, pad]))
    combo.step()
    assert bytes(combo.rx_text) == b"HARQ RESCUE", \
        f"HARQ rescue failed: {bytes(combo.rx_text)!r}"
    assert combo._harq_stats["rescued"] == 1, combo._harq_stats
    assert not combo._harq_buffer, "buffer not cleared after a rescue"

    # With HARQ off the same two copies must deliver nothing.
    off = _linked_rx(False)
    for damaged in (c1, c2):
        off.feed(np.concatenate([pad, damaged, pad]))
        off.step()
    assert not off.rx_text, "HARQ combined while disabled"

    print("wintor_link self-check OK "
          f"(A->B {len('HELLO FROM A')} chars, B->A 36 chars, both directions; "
          "HARQ rescue 2x verified)")


if __name__ == "__main__":
    _self_check()
