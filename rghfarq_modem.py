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
rghfarq_modem.py - ARQ-enabled Rattlegram-HF (RGHFARQ) mode for RadioTerminal.

The RGHF COFDM burst modem with an acknowledged link layer on top: every
frame is confirmed by the peer or sent again.  The COFDM waveform itself is
unchanged -- same 256 subcarriers, same 160 ms symbol, same rate-1/3 polar
code with CRC-32.  Only the wire profile differs (its own Schmidl-Cox and
preamble whitening polynomials and its own scrambler seed), so an RGHF
receiver never syncs on an RGHFARQ burst and the reverse.

Ported from Rattlegram by Ahmet Inan (aicodix), an open source project on the
internet; the HF retuning is RGHF's, see rghf_modem.py.

Timing is the event-driven scheme WinTOR runs (wintor_modem.py) -- peer
carrier gate with hysteresis, own-TX suppression, a first-principles floor on
the cycle time and a retransmission deadline that adapts to the measured
round trip.  The constants below are WinTOR's, re-derived here rather than
imported, because the two modes must not depend on each other.

Difference from WinTOR's ARQ: no separate control-signal burst, no tone
calibration and no baud negotiation.  The COFDM burst already carries sync,
CRC and the call sign, so the state machine is stop-and-wait with the
acknowledgement piggybacked on the reply frame -- each station acknowledges
the peer and sends its own text in the same burst.

Public API (mirrors WinTORModem so the GUI machinery is shared, not copied):

    RGHFARQModem(mycall, sample_rate=48000, debug=False)

    callbacks
      .set_sync_callback(fn)   fn(synced, score, protocol, freq_hz)
      .set_rx_callback(fn)     fn(text, crc_ok, fec_mode)
      .set_link_callback(fn)   fn(phase, role, peer_call, linked: bool)
      .set_dbg_callback(fn)    fn(msg_str)

    commands
      .connect(peer_call) / .disconnect() / .cancel() / .abort()
      .queue_text(text)

    audio I/O -- called from RadioTerminal's audio threads
      .feed_audio_block(block_f32)
      .pop_tx_burst()          -> (audio_f32, ptt_off_t, played_event) or None

    step-loop tick
      .step()                  one ARQ tick
"""

from __future__ import annotations

import collections
import threading
import time
from typing import Callable, Deque, Optional, Tuple

import numpy as np

from rghf_modem import (
    RGHFEncoder,
    RGHFDecoder,
    STATUS_DONE,
    STATUS_FAIL,
    STATUS_NOPE,
    STATUS_SYNC,
    _AGC,
    _ARQ_COR_SEQ_POLY,
    _ARQ_PRE_SEQ_POLY,
    _ARQ_SCRAMBLE_SEED,
    _MODE_TABLE,
    _SoftCombineSlot,
    _Xorshift32,
)
from rghfarq_protocol import (
    FRAME_ACK,
    FRAME_BYTES,
    FRAME_CONN,
    FRAME_CONN_ACK,
    FRAME_DATA,
    FRAME_QRT,
    FRAME_QRT_ACK,
    RGHFARQFrame,
    RGHFARQProtocol,
    decode_frame,
    encode_frame,
    type_name,
)
from rghfarq_sync import RGHFARQSyncSystem, get_rghfarq_sync_system

try:
    import config as _cfg
except Exception:
    _cfg = None


# ── Timing constants, as WinTOR runs them (wintor_modem.py) ────────────────
# Tick cadences for the step loop.
_TICK_LINKED_S = 0.050
_TICK_IDLE_S = 0.500

# Peer-carrier hysteresis, as multiples of the TRACKED NOISE FLOOR rather than
# of a fixed absolute level.
#
# WinTOR can use an absolute squelch because its tones are narrow and loud. A
# COFDM burst measured as wideband RMS cannot: at 8 dB SNR in a 3 kHz
# reference the burst lifts the wideband block RMS by only 34 %, which no
# fixed threshold can separate from a level change. Measured in the occupied
# 1600 Hz band instead, the same burst lifts the level 3.6x, and referencing
# that to the measured noise floor makes the gate independent of how much
# audio the soundcard happens to deliver.
#
# Without this the watcher fails in BOTH directions: deaf to a weak burst that
# still decodes perfectly, and triggered by plain noise once the noise is
# loud enough to cross the fixed threshold on its own.
_CARRIER_SNR_HIGH = 1.8         # carrier present above 1.8x the noise floor
_CARRIER_SNR_LOW = 1.3          # channel clear below 1.3x
_CARRIER_DEBOUNCE_BLOCKS = 2

# Noise-floor tracker. Falls quickly so a fresh start settles within about a
# second of quiet, rises slowly so a long burst cannot drag the floor up
# behind it.
_NOISE_EMA_DOWN = 0.25
_NOISE_EMA_UP = 0.01

# Hold the floor after the peer's burst ends (v157).  Measured on
# the air (22 RX recordings):
# right after a received burst the radio's USB audio dips to 18-43 % of its
# quiet level and climbs back within 1.0-1.5 s - the receiver's AGC releasing.
# The fast downward EMA followed that dip to its bottom within 0.1 s, the
# recovering noise then read as 1.8x "floor" and the gate declared a peer
# carrier on nothing, holding our own reply until the STUCK release 7.6 s
# later (3-7 holds per QSO, 25-45 s per QSO, the farewell pushed past the test
# budget in 7 of 10 QSOs).  For this long after a peer-carrier DOWN the floor
# may rise but not fall.  Config RGHFARQ_FLOOR_HOLD_S; 0 restores the old
# behaviour.
_FLOOR_HOLD_S = 2.0

# A peer's burst lasts one burst length.  A carrier that reads active for many
# times longer than that is not a burst, so the noise floor these thresholds
# ride on must be wrong -- measured during a quiet moment that no longer
# exists, or the band has come up underneath us.  Re-baseline from what is
# really on the channel rather than stay deaf: the gate feeds
# _peer_channel_clear(), so one stuck at "busy" inhibits transmission for good,
# and no amount of retransmission repairs two stations that never key up.
_CARRIER_STUCK_BURSTS = 6.0

# Half-width of the measurement band around the centre frequency. The burst
# occupies 1600 Hz; 900 Hz each side covers it with a little margin.
_CARRIER_BAND_HALF_HZ = 900.0

# After our own audio has drained the soundcard the radio's TX tail is still
# decaying.  Feeding the decoder before it has gone would let our own echo
# masquerade as the peer's reply.
_OWN_TX_GRACE_S = 0.30

# Bounds on the adaptive retransmission deadline.
_RTT_FLOOR_FACTOR = 0.7         # ignore a round trip below 0.7 x T_floor
_RTT_CEIL_S = 30.0              # ignore one above 30 s
_RTT_EMA_OLD = 0.7
_RTT_EMA_NEW = 0.3
_T_RETX_MARGIN = 3.5            # deadline = EMA(round trip) x this

# Watchdogs.
_WATCHDOG_MAX_RETX = 8          # give up on a data frame after N retries
_WATCHDOG_QRT_MAX_RETX = 3      # a farewell gives up sooner than data
_WATCHDOG_SILENCE_MIN_S = 90.0
_WATCHDOG_SILENCE_MULT = 5

# Decoder is polled this many times per fed block before giving up on progress.
_DECODE_STEPS_PER_BLOCK = 30

# A single 20 ms block can at most complete one burst, but leave headroom so a
# backlog drains instead of accumulating.
_MAX_FRAMES_PER_BLOCK = 4


def _first_principles_t_floor(
    burst_s: float,
    ptt_lead_s: float,
    ptt_tail_s: float,
    peer_settle_s: float,
    debounce_blocks: int,
    block_s: float,
    decode_slack_s: float = 0.20,
    safety_s: float = 0.20,
) -> float:
    """First-principles minimum cycle time between our own TX bursts.

    We cannot key up before the carrier watcher has confirmed the peer down
    and settled, then our own PTT lead, then the burst itself, then the
    soundcard and decode latency, then margin.  Same derivation as
    wintor_modem._first_principles_t_rytme; only the burst length differs.
    """
    block_latency_s = block_s
    leftover_settle = max(
        0.0,
        peer_settle_s - ptt_tail_s + debounce_blocks * block_s + block_latency_s,
    )
    return (leftover_settle + ptt_lead_s + burst_s
            + block_latency_s + decode_slack_s + safety_s)


# ======================================================================
#  PHY adapter
# ======================================================================

class RGHFARQPhy:
    """RGHF COFDM burst encoder/decoder on the RGHFARQ wire profile.

    Frames in, audio out; audio in, frames out.  Knows nothing about ARQ.
    """

    def __init__(self, sample_rate: int = 48000, center_freq: float = 1500.0,
                 tx_volume: float = 0.8, mycall: str = "NOCALL",
                 config=None) -> None:
        cfg = config or _cfg
        self.sample_rate = int(sample_rate)
        self.center_freq = float(center_freq)
        self.tx_volume = float(tx_volume)
        self.mycall = str(mycall or "NOCALL")

        self._encoder = RGHFEncoder(
            self.sample_rate,
            cor_poly=_ARQ_COR_SEQ_POLY,
            pre_poly=_ARQ_PRE_SEQ_POLY,
            scramble_seed=_ARQ_SCRAMBLE_SEED,
        )
        self._decoder = RGHFDecoder(
            self.sample_rate,
            # Not the decoder's built-in 0.35: that gate simply never detects
            # the burst.  See the measured sweep in config.py.
            sc_threshold=float(getattr(cfg, "RGHFARQ_SC_THRESHOLD", 0.08)),
            weight_k=float(getattr(cfg, "RGHFARQ_CARRIER_WEIGHT_K", 3.0)),
            erasure_amp_hi=float(getattr(cfg, "RGHFARQ_ERASURE_AMP_HI", 3.0)),
            erasure_amp_lo=float(getattr(cfg, "RGHFARQ_ERASURE_AMP_LO", 0.25)),
            cor_poly=_ARQ_COR_SEQ_POLY,
            pre_poly=_ARQ_PRE_SEQ_POLY,
            scramble_seed=_ARQ_SCRAMBLE_SEED,
        )
        self._agc_enable = bool(getattr(cfg, "RGHFARQ_RX_AGC_ENABLE", True))
        self._agc = _AGC(
            target_rms=float(getattr(cfg, "RGHFARQ_RX_AGC_TARGET_RMS", 0.15)),
            max_gain=float(getattr(cfg, "RGHFARQ_RX_AGC_MAX_GAIN", 100.0)),
        )
        self.last_call = ""
        self.last_flips = 0
        self.receiving = False
        self._fed_since_poll = False
        self._extended_length = int(self._encoder._extended_length)
        self._accum: list[np.ndarray] = []
        self._accum_n = 0

        # ── Chase combining (memory ARQ) ──────────────────────────────────
        # A CRC-failed burst's soft bits are kept and summed with the
        # retransmission before re-decoding. Valid because a retransmitted
        # RGHFARQ frame is byte-identical (RGHFARQRunner.repeat_last_frame);
        # a frame REBUILT via next_tx_frame can carry a flipped ACK bit and
        # therefore a different codeword, which is why combining is capped
        # and aged out rather than allowed to accumulate forever. Measured
        # offline:
        # 14/15 combinable pairs rescued with two receptions, 15/15 with
        # three, including every pair at poor/4 dB where not one single
        # decode succeeded in 120 attempts.
        self.soft_combine = bool(getattr(cfg, "RGHFARQ_SOFT_COMBINE", True))
        self._sc_max_combines = int(getattr(cfg, "RGHFARQ_SOFT_COMBINE_MAX", 3))
        self._sc_max_age_s = float(getattr(cfg, "RGHFARQ_SOFT_COMBINE_MAX_AGE_S", 35.0))
        self._sc_slot: Optional[_SoftCombineSlot] = None
        self.last_combined = 0   # receptions merged into the last frame (0 = clean)

    @property
    def burst_seconds(self) -> float:
        """Length of one rendered frame, in seconds.

        Sync symbol + preamble + payload symbols + the trailing silence
        symbol, each one symbol plus its guard interval.
        """
        ext = self._encoder._extended_length
        from rghf_modem import _SYMBOL_COUNT
        return (_SYMBOL_COUNT + 3) * ext / float(self.sample_rate)

    def set_center_freq(self, freq: float) -> None:
        self.center_freq = float(freq)

    def render_frame(self, frame_bytes: bytes) -> np.ndarray:
        """Encode one 85-byte wire frame into a float32 burst."""
        self._encoder.configure(
            bytes(frame_bytes),
            call_sign=self.mycall,
            carrier_frequency=int(self.center_freq),
        )
        audio = self._encoder.produce()
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak > 1e-6:
            audio = audio * (self.tx_volume / peak)
        return audio.astype(np.float32)

    def feed(self, block: np.ndarray) -> None:
        """Accumulate audio and hand the decoder one whole symbol at a time.

        The ARQ family's input stream delivers 20 ms blocks, which suits
        WinTOR's 2-FSK carrier watcher. Running the Schmidl-Cox search on
        chunks that small is ruinous here though: the search cost is mostly
        per call rather than per sample, and measured on the test PC a 20 ms
        chunk costs 155 % of real time while doing nothing but listening to
        noise, so the audio queue backs up and bursts are lost. One extended
        symbol (180 ms, the same block size plain RGHF asks its stream for)
        costs 11 %.

        The caller still sees every 20 ms block for the carrier watcher; only
        the decoder is fed in symbol-sized pieces.
        """
        if block is None or block.size == 0:
            return
        self._accum.append(np.asarray(block, dtype=np.float32).ravel())
        self._accum_n += self._accum[-1].size
        if self._accum_n < self._extended_length:
            return
        chunk = np.concatenate(self._accum)
        self._accum = []
        self._accum_n = 0
        if self._agc_enable:
            chunk = self._agc.process(chunk)
        self._decoder.feed_block(chunk.astype(np.float32).ravel())
        self._fed_since_poll = True

    def poll(self) -> Optional[bytes]:
        """Advance the decoder; return one received frame's bytes, or None.

        Mirrors the decode loop in RGHFModem.process_buffer, but hands back
        raw bytes instead of text -- the ARQ header is binary and would not
        survive a UTF-8 decode.

        Only runs when audio has arrived since the last call. The step loop
        ticks whether or not the soundcard has delivered anything -- and while
        we are transmitting, feed() drops the blocks entirely -- so without
        this gate the decoder is asked to work on an empty buffer and raises
        "Invalid number of FFT data points (0)" on every tick.
        """
        if not self._fed_since_poll:
            return None
        self._fed_since_poll = False
        prev_state = self._decoder._state
        for _ in range(_DECODE_STEPS_PER_BLOCK):
            status = self._decoder.process()

            if status == STATUS_SYNC:
                self.receiving = True
                prev_state = self._decoder._state
                continue

            if status == STATUS_DONE:
                self.receiving = False
                # The call sign rides in the preamble metadata, which is only
                # staged once the frame is complete -- at sync time it still
                # reads as empty.  Reading it here is what lets the ARQ layer
                # know who it is talking to without spending payload bytes.
                _, _, call = self._decoder.staged_info()
                self.last_call = call
                # The raw soft vector must be captured BEFORE fetch(): it is
                # valid at STATUS_DONE even when the CRC fails, and fetch()
                # is what consumes the frame.
                frame_code = (list(self._decoder._code)
                              if self.soft_combine else None)
                frame_mode = self._decoder._operation_mode
                result = self._decoder.fetch()
                if result is None:
                    return self._try_soft_combine(frame_code, frame_mode, call)
                message, flips = result
                self.last_flips = int(flips)
                self.last_combined = 0
                self._sc_slot = None   # a clean decode invalidates the buffer
                return bytes(message[:FRAME_BYTES])

            if status in (STATUS_FAIL, STATUS_NOPE):
                self.receiving = False
                return None

            cur_state = self._decoder._state
            if cur_state != prev_state:
                prev_state = cur_state
                continue
            return None
        return None

    def _try_soft_combine(self, frame_code, frame_mode, call) -> Optional[bytes]:
        """Chase-combine a CRC-failed burst with a buffered earlier attempt.

        Same recipe as RGHFModem._handle_frame_done: both attempts were
        interleaved with the same map, so their soft vectors accumulate in
        transmit order; _polar_decode de-interleaves and checks the CRC-32,
        then the message is descrambled.  Returns the rescued frame bytes,
        or None (stored / gave up).
        """
        if frame_code is None:
            return None
        now = time.monotonic()
        slot = self._sc_slot
        # Aging guard: T_retransmit is capped at 30 s (_RTT_CEIL_S), so two
        # attempts at the SAME frame can never be further apart than that.
        # Anything older belongs to an earlier exchange and must not be
        # summed with this one.
        if slot is not None and (now - slot.timestamp) > self._sc_max_age_s:
            slot = self._sc_slot = None
        if (slot is not None
                and slot.call == call
                and slot.mode == frame_mode
                and len(slot.code) == len(frame_code)):
            combined = [a + b for a, b in zip(slot.code, frame_code)]
            count = slot.count + 1
            if frame_mode in _MODE_TABLE:
                data_bits, frozen = _MODE_TABLE[frame_mode]
                res = self._decoder._polar_decode(
                    combined, frozen, data_bits,
                    skip_crc=not self._decoder.crc_check_enabled)
                if res is not None:
                    message, flips = res
                    scrambler = _Xorshift32(self._decoder._scramble_seed)
                    for i in range(data_bits // 8):
                        message[i] ^= scrambler()
                    self._sc_slot = None
                    raw = bytes(message[:FRAME_BYTES])
                    # A teardown must decode cleanly: a QRT rescued out of
                    # two garbled receptions is not enough evidence to drop
                    # the link (same rule as the WinTOR family).
                    parsed = decode_frame(raw)
                    if parsed is not None and parsed.ftype in (FRAME_QRT,
                                                               FRAME_QRT_ACK):
                        return None
                    self.last_flips = int(flips)
                    self.last_combined = count
                    return raw
            if count > self._sc_max_combines:
                # ACK-bit trap: after this many failed merges the buffered
                # energy is more likely a different codeword than a bad
                # channel.  Start fresh from the next failure.
                self._sc_slot = None
            else:
                slot.code = combined
                slot.count = count
        else:
            self._sc_slot = _SoftCombineSlot(call, frame_mode, frame_code, now)
        return None

    def set_soft_combine_enabled(self, enabled: bool) -> None:
        """Toggle chase combining at runtime.  Buffered state is dropped on
        every transition so attempts made under different settings are never
        summed."""
        self.soft_combine = bool(enabled)
        self._sc_slot = None

    def reset(self) -> None:
        self._decoder._state = "search"
        self._decoder._frame_start = -1
        self.receiving = False
        self._fed_since_poll = False
        self._accum = []
        self._accum_n = 0
        self._sc_slot = None
        self.last_combined = 0


# ======================================================================
#  ARQ state machine
# ======================================================================

class RGHFARQRunner:
    """Stop-and-wait ARQ with the acknowledgement piggybacked on the reply.

    Deliberately free of audio, threads and wall-clock time: it decides what
    to send next and what an arriving frame means, and nothing else.  The
    modem owns every deadline.  That split is what makes the link logic
    testable without a soundcard.

    Sequence handling is the classic alternating bit.  ``tx_seq`` labels the
    frame we are sending now; the peer confirms it by echoing that bit in its
    ACK field.  ``rx_seq`` is the label of the last payload we accepted, so a
    repeat of it is a retransmission to be acknowledged again but not
    delivered twice.
    """

    # Lower case, matching WinTORArqRunner (wintor_phy.py). The shared GUI
    # machinery and the wintor-tx/rx autotest roles compare the phase string
    # literally -- an upper-case "LINKED" here reads as "not linked" to every
    # one of them, and the station sits in a working link that nothing above
    # it can see.
    IDLE = "idle"
    CALLING = "calling"
    LINKED = "linked"

    def __init__(self, mycall: str = "NOCALL",
                 protocol: Optional[RGHFARQProtocol] = None,
                 log: Optional[Callable[[str], None]] = None) -> None:
        self.mycall = str(mycall or "NOCALL").upper()
        self.protocol = protocol or RGHFARQProtocol()
        self._log = log or (lambda _msg: None)

        self.phase = self.IDLE
        self.is_master = False
        self.peer_call = ""
        self.tx_inhibit = False
        self.cycles = 0

        self.tx_seq = 0
        self.rx_seq = 1          # so the peer's first frame (seq 0) reads as new
        self.our_turn = False
        self.disconnected = False

        self._last_frame: Optional[bytes] = None
        self._last_was_qrt = False
        self._qrt_sent = False
        self._chunk_in_flight = False
        self._send_conn_ack = False
        self._send_qrt_ack = False
        self._go_idle_after_tx = False

    # ------------------------------------------------------------ role

    @property
    def role(self) -> str:
        if self.phase == self.IDLE:
            return "idle"
        return "tx" if self.our_turn else "rx"

    # ------------------------------------------------------------ commands

    def connect(self, peer_call: str) -> bool:
        if self.phase != self.IDLE:
            return False
        peer = str(peer_call or "").upper().strip()
        if not peer:
            return False
        self._reset_link_state()
        self.peer_call = peer
        self.is_master = True
        self.phase = self.CALLING
        self.our_turn = True
        self._log(f"connect({peer}) -> CALLING")
        return True

    def disconnect(self) -> bool:
        """Ask for an orderly teardown.  Returns False when there is no link."""
        if self.phase != self.LINKED or self.disconnected:
            return False
        self._qrt_sent = True
        self._log("disconnect() -> QRT queued")
        return True

    def cancel(self) -> None:
        self._go_idle()

    def queue_text(self, text: str) -> None:
        if not text:
            return
        self.protocol.queue_text(text)

    def _go_idle(self) -> None:
        self.phase = self.IDLE
        self.is_master = False
        self.our_turn = False
        self.peer_call = ""
        self._reset_link_state()

    def _reset_link_state(self) -> None:
        self.tx_seq = 0
        self.rx_seq = 1
        self.disconnected = False
        self._last_frame = None
        self._last_was_qrt = False
        self._qrt_sent = False
        self._chunk_in_flight = False
        self._send_conn_ack = False
        self._send_qrt_ack = False
        self._go_idle_after_tx = False
        self.protocol.reset()

    # ------------------------------------------------------------ TX side

    def next_tx_frame(self) -> Optional[bytes]:
        """Build the frame to send now, or None when it is not our turn.

        The frame is remembered so a retransmission is byte-identical -- a
        re-sent frame with a fresh sequence bit would be read as new text.
        """
        if self.tx_inhibit or not self.our_turn:
            return None

        if self.phase == self.CALLING:
            frame = encode_frame(FRAME_CONN, seq=self.tx_seq, ack=self.rx_seq)
        elif self.phase == self.LINKED:
            frame = self._build_linked_frame()
        else:
            return None

        self._last_frame = frame
        self.our_turn = False
        self.cycles += 1
        if self._go_idle_after_tx:
            # The farewell has been handed over for transmission; there is
            # nothing left to acknowledge, so the link is done.
            self._go_idle()
        return frame

    def _build_linked_frame(self) -> bytes:
        # The caller stays in CALLING until it sees a CONN-ACK, so that has to
        # be the slave's first frame -- and its answer again whenever a
        # repeated CONN says the first one never arrived.
        if self._send_conn_ack:
            self._send_conn_ack = False
            self._last_was_qrt = False
            return encode_frame(FRAME_CONN_ACK, seq=self.tx_seq, ack=self.rx_seq)

        if self._send_qrt_ack:
            self._send_qrt_ack = False
            self._last_was_qrt = True
            self._go_idle_after_tx = True
            return encode_frame(FRAME_QRT_ACK, seq=self.tx_seq, ack=self.rx_seq)

        if self._qrt_sent and not self.protocol.has_pending():
            self._last_was_qrt = True
            return encode_frame(FRAME_QRT, seq=self.tx_seq, ack=self.rx_seq)

        self._last_was_qrt = False
        payload = self.protocol.next_chunk()
        more = self.protocol.more_after_chunk()
        self._chunk_in_flight = bool(payload)
        ftype = FRAME_DATA if payload else FRAME_ACK
        return encode_frame(ftype, seq=self.tx_seq, ack=self.rx_seq,
                            more=more, payload=payload)

    def repeat_last_frame(self) -> Optional[bytes]:
        """Hand back the previous frame unchanged, for a retransmission."""
        if self._last_frame is None:
            return None
        self.our_turn = False
        return self._last_frame

    @property
    def last_was_qrt(self) -> bool:
        return self._last_was_qrt

    # ------------------------------------------------------------ RX side

    def on_frame(self, raw: bytes, from_call: str = "") -> Tuple[str, bool]:
        """Consume one received frame.

        Returns (text, progressed).  ``text`` is whatever new payload the
        frame delivered, ``progressed`` is True when the frame advanced the
        link -- which is what clears the retransmission deadline.
        """
        frame = decode_frame(raw)
        if frame is None:
            return ("", False)

        peer = (from_call or "").upper().strip()

        if self.phase == self.IDLE:
            return self._on_frame_idle(frame, peer)
        if self.phase == self.CALLING:
            return self._on_frame_calling(frame, peer)
        return self._on_frame_linked(frame)

    def _on_frame_idle(self, frame: RGHFARQFrame, peer: str) -> Tuple[str, bool]:
        # Only a call gets us out of idle; anything else is another QSO.
        if frame.ftype != FRAME_CONN:
            return ("", False)
        self._reset_link_state()
        self.peer_call = peer
        self.is_master = False
        self.phase = self.LINKED
        self.rx_seq = frame.seq
        self.our_turn = True
        self._send_conn_ack = True
        self._log(f"CONN from {peer or '?'} -> LINKED (slave)")
        return ("", True)

    def _on_frame_calling(self, frame: RGHFARQFrame, peer: str) -> Tuple[str, bool]:
        if frame.ftype == FRAME_CONN_ACK:
            self.phase = self.LINKED
            if peer:
                self.peer_call = peer
            self.rx_seq = frame.seq
            self.tx_seq ^= 1
            self.our_turn = True
            self._log(f"CONN-ACK from {self.peer_call} -> LINKED (master)")
            return ("", True)
        if frame.ftype == FRAME_CONN:
            # Both stations called at the same time.  The higher call sign
            # yields, so exactly one of the two ends up as slave and the link
            # forms instead of both sides calling into each other forever.
            if peer and peer < self.mycall:
                self._reset_link_state()
                self.peer_call = peer
                self.is_master = False
                self.phase = self.LINKED
                self.rx_seq = frame.seq
                self.our_turn = True
                self._log(f"call collision with {peer}: yielding, we are slave")
                return ("", True)
            self._log(f"call collision with {peer or '?'}: holding master")
            return ("", False)
        return ("", False)

    def _on_frame_linked(self, frame: RGHFARQFrame) -> Tuple[str, bool]:
        # Our outstanding frame is confirmed when the peer echoes its label.
        if frame.ack == self.tx_seq:
            if self._chunk_in_flight:
                self.protocol.confirm_chunk()
                self._chunk_in_flight = False
            self.tx_seq ^= 1

        if frame.ftype == FRAME_CONN and not self.is_master:
            # Our CONN-ACK never arrived, so the caller is still calling.
            # Answer it again rather than letting both sides wait out the
            # watchdog on a link that is otherwise fine.
            self.rx_seq = frame.seq
            self.our_turn = True
            self._send_conn_ack = True
            self._log("repeated CONN -> CONN-ACK sent again")
            return ("", True)

        text = ""
        if frame.ftype in (FRAME_QRT, FRAME_QRT_ACK):
            self.disconnected = True
            self._log(f"{type_name(frame.ftype)} received -> link down")
            if frame.ftype == FRAME_QRT:
                # Confirm once, then go quiet; the peer is already leaving.
                self.rx_seq = frame.seq
                self.our_turn = True
                self._send_qrt_ack = True
                return ("", True)
            self._go_idle()
            return ("", True)

        if frame.carries_payload:
            if frame.seq != self.rx_seq:
                self.rx_seq = frame.seq
                text = self.protocol.accept_payload(frame.payload)
            else:
                self._log(f"duplicate seq={frame.seq} -> re-acknowledged, not delivered")
        # An empty frame must NOT touch rx_seq. It labels the last payload we
        # accepted, and that is the only thing standing between us and
        # delivering a retransmitted frame twice: let a bare acknowledgement
        # overwrite it and a late repeat of the previous DATA frame no longer
        # matches, so its text is handed to the operator a second time.

        self.our_turn = True
        return (text, True)

    # ------------------------------------------------------------ status

    @property
    def idle_cycle(self) -> bool:
        """True when neither side has anything to send.

        Used by the modem to space out empty keepalive cycles instead of
        keying the radio flat out on a link with no traffic.
        """
        return self.phase == self.LINKED and not self.protocol.has_pending()


# ======================================================================
#  Modem
# ======================================================================

class RGHFARQModem:
    """ARQ-capable Rattlegram-HF modem."""

    def __init__(
        self,
        mycall: str = "NOCALL",
        sample_rate: int = 48000,
        center_freq: float = 1500.0,
        debug: bool = False,
        ptt_lead_s: float = 0.15,
        ptt_tail_s: float = 0.50,
        peer_settle_s: Optional[float] = None,
        block_s: float = 0.020,
        config=None,
        time_source: Callable[[], float] = time.monotonic,
    ) -> None:
        cfg = config or _cfg
        # Every deadline in this class reads the clock through _now.  The
        # offline loopback test drives a virtual clock through it, so the test
        # exercises the real deadlines without depending on how fast the
        # machine running it happens to decode.
        self._now = time_source
        self.sample_rate = int(sample_rate)
        self.center_freq = float(center_freq)
        self._debug = bool(debug)
        self.mycall = str(mycall or "NOCALL").upper()

        self.phy = RGHFARQPhy(
            sample_rate=self.sample_rate,
            center_freq=self.center_freq,
            tx_volume=float(getattr(cfg, "RGHFARQ_TX_VOLUME", 0.8)),
            mycall=self.mycall,
            config=cfg,
        )
        self.sync_system: RGHFARQSyncSystem = get_rghfarq_sync_system("RGHFARQ", cfg)
        self.runner = RGHFARQRunner(mycall=self.mycall, log=self._log)

        # ── Timing ────────────────────────────────────────────────────────
        self._ptt_lead_s = float(ptt_lead_s)
        self._ptt_tail_s = float(ptt_tail_s)
        # The peer is not listening the moment its audio stops.  Its carrier
        # outlives the audio by its own PTT tail, and after that its own-TX
        # grace window is still rejecting input so its own echo cannot be read
        # as our reply.  Key up before all of that has passed and the start of
        # our burst is simply not heard.
        #
        # For a COFDM burst that is fatal rather than merely lossy: the first
        # symbol IS the Schmidl-Cox sync symbol, so a clipped start is a lost
        # frame, not a degraded one.  Assuming symmetric PTT timing, the
        # default therefore covers tail + grace + slack.
        if peer_settle_s is None:
            peer_settle_s = self._ptt_tail_s + _OWN_TX_GRACE_S + 0.10
        self._peer_settle_s = float(peer_settle_s)
        self._block_s = float(block_s)
        self._burst_s = self.phy.burst_seconds

        self._t_floor_s = _first_principles_t_floor(
            self._burst_s,
            self._ptt_lead_s, self._ptt_tail_s, self._peer_settle_s,
            _CARRIER_DEBOUNCE_BLOCKS, self._block_s,
        )
        self._t_retransmit_s = max(self._t_floor_s * _T_RETX_MARGIN, self._t_floor_s)
        self._rtt_ema_s = 0.0

        # ponytail: empty keepalive cycles are spaced by this gap instead of
        # running the strict cycle flat out.  A 85-byte burst is 1.26 s, so an
        # idle link would otherwise key the radio roughly half the time for no
        # traffic.  Raise it for quieter idling, lower it for a link that
        # reacts faster after a silence.
        self._idle_gap_s = float(getattr(cfg, "RGHFARQ_IDLE_CYCLE_GAP_S", 3.0))
        self._idle_hold_until_t = 0.0

        # ── Peer-carrier watcher ──────────────────────────────────────────
        # Absolute floor only, so a dead or muted input cannot divide its way
        # into a carrier. The working thresholds come from the tracked noise
        # floor below, not from this.
        self._squelch_rms = float(getattr(cfg, "RGHFARQ_SQUELCH_RMS", 0.0008))
        self._carrier_snr_high = float(getattr(cfg, "RGHFARQ_CARRIER_SNR_HIGH",
                                               _CARRIER_SNR_HIGH))
        self._carrier_snr_low = float(getattr(cfg, "RGHFARQ_CARRIER_SNR_LOW",
                                              _CARRIER_SNR_LOW))
        self._floor_hold_s = max(0.0, float(getattr(cfg, "RGHFARQ_FLOOR_HOLD_S", _FLOOR_HOLD_S)))
        self._noise_floor_rms: Optional[float] = None
        self._band_bins: Optional[np.ndarray] = None
        self._band_bins_n = 0
        self._last_block_rms = 0.0
        self._peer_carrier_active = False
        self._peer_carrier_active_since_t = 0.0
        self._carrier_stuck_s = self._burst_s * _CARRIER_STUCK_BURSTS
        self._peer_carrier_dropped_t: Optional[float] = None
        self._carrier_loud_blocks = 0
        self._carrier_quiet_blocks = 0

        # ── Own-TX suppression ────────────────────────────────────────────
        self._own_tx_active_until_t = 0.0
        self._own_tx_grace_s = _OWN_TX_GRACE_S

        # ── TX gating ─────────────────────────────────────────────────────
        self._pending_tx_audio: Optional[np.ndarray] = None
        self._awaiting_reply = False
        self._reply_deadline_t = 0.0
        self._tx_off_t = 0.0
        self._retx_count = 0

        # ── Frames decoded on the audio thread, consumed by the step loop ──
        self._rx_frames: Deque[Tuple[bytes, str, int, int]] = collections.deque(maxlen=8)

        # ── TX burst queue, drained by the GUI's TX pump ───────────────────
        self._tx_bursts: Deque[Tuple[np.ndarray, float, threading.Event]] = collections.deque()
        self._tx_lock = threading.Lock()
        self._runner_lock = threading.RLock()

        # ── RX bookkeeping ────────────────────────────────────────────────
        self._last_peer_event_t = 0.0
        self._last_emitted_phase: Optional[str] = None
        self._last_emitted_role: Optional[str] = None
        self._sync_currently_on = False

        self._cb_sync: Optional[Callable] = None
        self._cb_rx_text: Optional[Callable] = None
        self._cb_link: Optional[Callable] = None
        self._cb_dbg: Optional[Callable] = None

        self._log(
            f"RGHFARQModem call={self.mycall} sr={self.sample_rate} "
            f"cf={self.center_freq:.0f}Hz burst={self._burst_s:.2f}s "
            f"T_floor={self._t_floor_s:.2f}s T_retx={self._t_retransmit_s:.2f}s "
            f"floor_hold={self._floor_hold_s:.1f}s"
        )

    # ── Callback registration ─────────────────────────────────────────────

    def set_sync_callback(self, fn):
        self._cb_sync = fn

    def set_rx_callback(self, fn):
        self._cb_rx_text = fn

    def set_link_callback(self, fn):
        self._cb_link = fn

    def set_dbg_callback(self, fn):
        self._cb_dbg = fn

    # ── Properties ────────────────────────────────────────────────────────

    @property
    def debug(self) -> bool:
        return self._debug

    @debug.setter
    def debug(self, value: bool) -> None:
        self._debug = bool(value)

    @property
    def bandwidth_hz(self) -> float:
        return float(getattr(_cfg, "RGHFARQ_BANDWIDTH_HZ", 1600.0))

    @property
    def is_transmitting(self) -> bool:
        return self._now() < self._own_tx_active_until_t

    @property
    def tick_interval_s(self) -> float:
        return _TICK_IDLE_S if self.runner.phase == self.runner.IDLE else _TICK_LINKED_S

    def set_center_freq(self, freq: float) -> None:
        self.center_freq = float(freq)
        self.phy.set_center_freq(freq)
        self._log(f"set_center_freq -> {freq:.1f} Hz")

    def set_soft_combine_enabled(self, enabled: bool) -> None:
        """Toggle chase combining (memory ARQ) at runtime.  GUI hook, same
        pattern as WinTORModem.set_harq_enabled."""
        with self._runner_lock:
            self.phy.set_soft_combine_enabled(enabled)
        self._log(f"soft combine {'ENABLED' if enabled else 'DISABLED'}")

    # ── Internal helpers ──────────────────────────────────────────────────

    def _log(self, msg: str) -> None:
        if not self._debug:
            return
        line = f"[RGHFARQ] {msg}"
        if self._cb_dbg is not None:
            try:
                self._cb_dbg(line)
                return
            except Exception:
                pass
        print(line)

    def _emit_sync(self, synced: bool, score: float = 0.0,
                   freq_hz: Optional[float] = None) -> None:
        if self._cb_sync is None:
            return
        if synced == self._sync_currently_on:
            return
        self._sync_currently_on = synced
        try:
            self._cb_sync(synced, score, "RGHFARQ", freq_hz)
        except Exception as e:
            self._log(f"sync_callback raised: {e}")

    def _emit_rx_text(self, text: str) -> None:
        if self._cb_rx_text is None or not text:
            return
        try:
            self._cb_rx_text(text, True, "RGHFARQ")
        except Exception as e:
            self._log(f"rx_callback raised: {e}")

    def _emit_link_status(self, force: bool = False) -> None:
        if self._cb_link is None:
            return
        phase = self.runner.phase
        role = self.runner.role
        if not force and phase == self._last_emitted_phase and role == self._last_emitted_role:
            return
        self._last_emitted_phase = phase
        self._last_emitted_role = role
        try:
            self._cb_link(phase, role, self.runner.peer_call, phase == self.runner.LINKED)
        except Exception as e:
            self._log(f"link_callback raised: {e}")

    # ── Public commands ───────────────────────────────────────────────────

    def connect(self, peer_call: str) -> bool:
        with self._runner_lock:
            ok = self.runner.connect(peer_call)
        if ok:
            self._retx_count = 0
            self._awaiting_reply = False
            self._last_peer_event_t = self._now()
            self._emit_link_status(force=True)
        else:
            self._log(f"connect({peer_call}) rejected (phase={self.runner.phase})")
        return ok

    def disconnect(self) -> bool:
        with self._runner_lock:
            ok = self.runner.disconnect()
        self._log(f"disconnect() -> {ok}")
        return ok

    def cancel(self) -> None:
        with self._runner_lock:
            self.runner.cancel()
        self._log("cancel() -> IDLE")
        self._emit_link_status(force=True)

    def abort(self) -> None:
        """Hard stop: drop the link and every queued burst immediately."""
        with self._runner_lock:
            self.runner.cancel()
        self._pending_tx_audio = None
        self._awaiting_reply = False
        self._retx_count = 0
        self._peer_carrier_active = False
        self._peer_carrier_active_since_t = 0.0
        self._peer_carrier_dropped_t = None
        self._carrier_loud_blocks = 0
        self._carrier_quiet_blocks = 0
        self._own_tx_active_until_t = 0.0
        with self._tx_lock:
            self._tx_bursts.clear()
        self._log("abort() -> IDLE, all queues drained")
        self._emit_link_status(force=True)

    def queue_text(self, text: str) -> None:
        with self._runner_lock:
            self.runner.queue_text(text)
        # Text queued during an idle keepalive pause must not wait it out.
        self._idle_hold_until_t = 0.0

    # ── Audio I/O ─────────────────────────────────────────────────────────

    def feed_audio_block(self, block: np.ndarray) -> None:
        """Feed one RX audio block from the soundcard."""
        if block is None or block.size == 0:
            return
        if block.ndim > 1:
            block = block[:, 0]
        if block.dtype != np.float32:
            block = block.astype(np.float32)
        if not block.flags["C_CONTIGUOUS"]:
            block = np.ascontiguousarray(block)

        try:
            self._last_block_rms = self._band_rms(block)
        except Exception:
            self._last_block_rms = 0.0
        else:
            # The floor is seeded HERE, from audio that really arrived, and
            # nowhere else.  step() runs on its own tick and calls the carrier
            # watcher before the first block has ever landed; seeding it there
            # took the initial 0.0 and pinned the floor at the absolute squelch
            # minimum.  Any genuine noise floor then sits above the resulting
            # threshold, the gate latched "busy", and because it stops tracking
            # while active it could never come back down.
            if self._noise_floor_rms is None:
                self._noise_floor_rms = max(self._last_block_rms, self._squelch_rms)

        # Suppress while our own audio is on the air, including the grace
        # window -- our own burst looping back would decode as a peer reply.
        if self._now() < self._own_tx_active_until_t:
            return

        with self._runner_lock:
            try:
                self.phy.feed(block)
            except Exception as e:
                self._log(f"phy.feed raised: {e}")
                return
            # Decode HERE, where the audio arrives, not on the step-loop tick.
            # The step loop drops to one tick every 500 ms while idle, but
            # audio arrives 50 times a second; polling the decoder on that
            # cadence starves it, and the burst ages out of the ring buffer
            # (16 extended symbols, about 2.9 s) before it has been searched.
            # Symptom is a station that reports a healthy carrier for every
            # burst and never decodes one. RGHF's own RX worker decodes on
            # the audio thread for the same reason.
            for _ in range(_MAX_FRAMES_PER_BLOCK):
                try:
                    raw = self.phy.poll()
                except Exception as e:
                    self._log(f"phy.poll raised: {e}")
                    break
                if raw is None:
                    break
                self._rx_frames.append((raw, self.phy.last_call,
                                        self.phy.last_flips,
                                        self.phy.last_combined))

    def pop_tx_burst(self) -> Optional[Tuple[np.ndarray, float, threading.Event]]:
        """Pop one queued TX burst for the GUI to key, play and unkey.

        The GUI must call event.set() once the audio has played, so the
        own-TX window is released at the right moment.
        """
        with self._tx_lock:
            if self._tx_bursts:
                return self._tx_bursts.popleft()
        return None

    # ── Peer-carrier watcher ──────────────────────────────────────────────

    def _band_rms(self, block: np.ndarray) -> float:
        """RMS of one block restricted to the occupied band.

        Measuring the whole 0-24 kHz span buries the burst in noise that is
        nowhere near it: at 8 dB SNR the wideband level rises 34 %, the
        in-band level 3.6x. The bin set is cached because the block size and
        centre frequency do not change during a session.
        """
        n = block.size
        spec = np.fft.rfft(block.astype(np.float64))
        if self._band_bins is None or self._band_bins_n != n:
            freqs = np.fft.rfftfreq(n, 1.0 / float(self.sample_rate))
            lo = max(0.0, self.center_freq - _CARRIER_BAND_HALF_HZ)
            hi = self.center_freq + _CARRIER_BAND_HALF_HZ
            self._band_bins = np.where((freqs >= lo) & (freqs <= hi))[0]
            self._band_bins_n = n
        bins = self._band_bins
        if bins.size == 0:
            return float(np.sqrt(np.mean(block.astype(np.float64) ** 2)))
        # Parseval: mean square of the band-limited signal from its bins.
        power = float(np.sum(np.abs(spec[bins]) ** 2)) * 2.0 / (n * n)
        return float(np.sqrt(max(0.0, power)))

    def _update_peer_carrier(self) -> None:
        if self._now() < self._own_tx_active_until_t:
            self._carrier_loud_blocks = 0
            self._carrier_quiet_blocks = 0
            return

        # No audio has been measured yet, so there is nothing to compare
        # against.  Guessing a floor from a stale 0.0 is what used to jam the
        # gate shut -- see the seeding comment in feed_audio_block.
        if self._noise_floor_rms is None:
            return

        rms = self._last_block_rms

        # Thresholds ride on the measured noise floor, so the gate works the
        # same whether the soundcard delivers a hot signal or a whisper.
        floor = max(self._noise_floor_rms, self._squelch_rms)
        high = floor * self._carrier_snr_high
        low = floor * self._carrier_snr_low

        # A burst cannot last this long, so the floor must be wrong.  Take the
        # channel as it is now rather than stay inhibited for the rest of the
        # session.
        if self._peer_carrier_active:
            stuck_for = self._now() - self._peer_carrier_active_since_t
            if stuck_for > self._carrier_stuck_s:
                self._noise_floor_rms = max(rms, self._squelch_rms)
                self._peer_carrier_active = False
                self._peer_carrier_dropped_t = self._now()
                self._carrier_loud_blocks = 0
                self._carrier_quiet_blocks = 0
                self._log(f"peer-carrier STUCK {stuck_for:.1f}s -> noise floor "
                          f"re-baselined {floor:.5f} -> {self._noise_floor_rms:.5f}")
                self._emit_sync(False, 0.0, None)
                return

        # Track the floor only while the channel reads as quiet, so a long
        # burst cannot drag it up behind itself.  For _floor_hold_s after the
        # peer's burst ended the floor may rise but not fall: the receiver's
        # AGC dip that follows a burst is not the noise floor (see
        # _FLOOR_HOLD_S).
        if not self._peer_carrier_active and rms < high:
            falling = rms < self._noise_floor_rms
            held = (falling and self._peer_carrier_dropped_t is not None
                    and self._now() < self._peer_carrier_dropped_t + self._floor_hold_s)
            if not held:
                a = _NOISE_EMA_DOWN if falling else _NOISE_EMA_UP
                self._noise_floor_rms = (1.0 - a) * self._noise_floor_rms + a * rms

        if rms > high:
            self._carrier_loud_blocks += 1
            self._carrier_quiet_blocks = 0
            if (self._carrier_loud_blocks >= _CARRIER_DEBOUNCE_BLOCKS
                    and not self._peer_carrier_active):
                self._peer_carrier_active = True
                self._peer_carrier_active_since_t = self._now()
                self._log(f"peer-carrier UP (band rms={rms:.5f} > {high:.5f}, "
                          f"floor={floor:.5f})")
                self._emit_sync(True, 1.0, self.center_freq)
        elif rms <= low:
            self._carrier_quiet_blocks += 1
            self._carrier_loud_blocks = 0
            if (self._carrier_quiet_blocks >= _CARRIER_DEBOUNCE_BLOCKS
                    and self._peer_carrier_active):
                self._peer_carrier_active = False
                self._peer_carrier_dropped_t = self._now()
                self._log(f"peer-carrier DOWN (band rms={rms:.5f} <= {low:.5f}, "
                          f"floor={floor:.5f})")
                self._emit_sync(False, 0.0, None)

    def _peer_channel_clear(self) -> bool:
        now = self._now()
        if self._peer_carrier_active:
            return False
        if now < self._own_tx_active_until_t:
            return False
        if self._peer_carrier_dropped_t is not None:
            if now < self._peer_carrier_dropped_t + self._peer_settle_s:
                return False
        return True

    # ── Step loop ─────────────────────────────────────────────────────────

    def step(self) -> bool:
        """Run one ARQ tick.  Returns True while the modem should keep ticking."""
        self._update_peer_carrier()

        # The GUI's TX pump raises runner.tx_inhibit before it plays a burst
        # and never lowers it again -- WinTOR's modem re-derives the flag on
        # every tick, so the pump can afford to be blunt. Do the same here.
        # Without it the flag latches after the first burst and the station
        # can only ever repeat its last frame, never build a new one.
        self.runner.tx_inhibit = (self._pending_tx_audio is not None
                                  or self._awaiting_reply)

        # 1. Drain whatever the decoder has finished.
        self._poll_receive()

        # 2. Build the next frame when it is our turn.
        self._maybe_build_tx()

        # 3. Put it on the air once the channel is genuinely clear.
        if self._pending_tx_audio is not None and self._peer_channel_clear():
            self._flush_pending_tx()

        # 4. Retransmission deadline.
        self._check_retransmit()

        # 5. Watchdogs.
        self._check_watchdogs()

        self._emit_link_status()
        return True

    def _poll_receive(self) -> None:
        with self._runner_lock:
            if not self._rx_frames:
                return
            raw, from_call, flips, combined = self._rx_frames.popleft()

            now = self._now()
            frame = decode_frame(raw)
            if frame is None:
                self._log("burst decoded but is not an RGHFARQ frame -- ignored")
                return
            self._log(f"RX {type_name(frame.ftype)} seq={frame.seq} ack={frame.ack} "
                      f"more={int(frame.more)} payload={len(frame.payload)}B "
                      f"call={from_call or '?'} flips={flips}"
                      + (f" SOFT-COMBINED {combined}x" if combined else ""))

            was_awaiting = self._awaiting_reply
            text, progressed = self.runner.on_frame(raw, from_call=from_call)

        if progressed:
            if was_awaiting:
                self._update_rtt(now)
            self._awaiting_reply = False
            self._retx_count = 0
            self._last_peer_event_t = now
            # A frame that carried nothing means the peer is idling too; hold
            # off the reply so an empty link does not key both radios flat out.
            if self.runner.idle_cycle and not text:
                self._idle_hold_until_t = now + self._idle_gap_s
            else:
                self._idle_hold_until_t = 0.0

        if text:
            self._emit_rx_text(text)

        if self.runner.phase == self.runner.IDLE:
            self._emit_link_status(force=True)

    def _update_rtt(self, now: float) -> None:
        rtt = max(0.0, now - self._tx_off_t) if self._tx_off_t > 0 else 0.0
        lo = _RTT_FLOOR_FACTOR * self._t_floor_s
        if not (lo <= rtt <= _RTT_CEIL_S):
            return
        if self._rtt_ema_s <= 0.0:
            self._rtt_ema_s = rtt
        else:
            self._rtt_ema_s = _RTT_EMA_OLD * self._rtt_ema_s + _RTT_EMA_NEW * rtt
        new_t = max(self._rtt_ema_s * _T_RETX_MARGIN, self._t_floor_s)
        if abs(new_t - self._t_retransmit_s) > 0.05:
            self._log(f"T_retransmit {self._t_retransmit_s:.2f}s -> {new_t:.2f}s "
                      f"(rtt={rtt:.2f}s ema={self._rtt_ema_s:.2f}s)")
        self._t_retransmit_s = new_t

    def _maybe_build_tx(self) -> None:
        if self._pending_tx_audio is not None or self._awaiting_reply:
            return
        if self._now() < self._idle_hold_until_t:
            return
        with self._runner_lock:
            frame = self.runner.next_tx_frame()
            if frame is None:
                return
            parsed = decode_frame(frame)
            try:
                audio = self.phy.render_frame(frame)
            except Exception as e:
                self._log(f"render_frame raised: {e}")
                return
        self._pending_tx_audio = audio
        if parsed is not None:
            self._log(f"TX {type_name(parsed.ftype)} seq={parsed.seq} ack={parsed.ack} "
                      f"more={int(parsed.more)} payload={len(parsed.payload)}B")

    def _flush_pending_tx(self) -> None:
        audio = self._pending_tx_audio
        if audio is None or audio.size == 0:
            self._pending_tx_audio = None
            return
        now_m = self._now()
        play_s = audio.size / float(self.sample_rate)
        ptt_off_t = now_m + self._ptt_lead_s + play_s + self._ptt_tail_s
        self._own_tx_active_until_t = ptt_off_t + self._own_tx_grace_s
        self._tx_off_t = ptt_off_t
        self._reply_deadline_t = ptt_off_t + self._t_retransmit_s
        self._awaiting_reply = True

        played = threading.Event()
        with self._tx_lock:
            self._tx_bursts.append((audio, ptt_off_t, played))
        self._pending_tx_audio = None
        self._log(f"flush_tx: {audio.size} samples ({play_s:.2f}s), "
                  f"ptt_off=+{ptt_off_t - now_m:.2f}s, "
                  f"reply due +{self._reply_deadline_t - now_m:.2f}s")

    def _check_retransmit(self) -> None:
        if not self._awaiting_reply:
            return
        if self._now() < self._reply_deadline_t:
            return
        self._awaiting_reply = False
        self._retx_count += 1
        with self._runner_lock:
            frame = self.runner.repeat_last_frame()
            if frame is None:
                return
            # Logged only here: after a QRT-ACK there is no frame left and nothing is sent.
            self._log(f"T_retransmit elapsed -> repeat frame (retx#{self._retx_count})")
            try:
                self._pending_tx_audio = self.phy.render_frame(frame)
            except Exception as e:
                self._log(f"render_frame raised on retransmit: {e}")

    def _check_watchdogs(self) -> None:
        now = self._now()

        # Give up after N retries.  A farewell gives up sooner than data: once
        # the peer has gone there is nothing to deliver, and keying the radio
        # eight times to say goodbye helps nobody.
        limit = _WATCHDOG_QRT_MAX_RETX if self.runner.last_was_qrt else _WATCHDOG_MAX_RETX
        if self._retx_count >= limit:
            self._log(f"watchdog: {self._retx_count} retries "
                      f"({'QRT' if self.runner.last_was_qrt else 'data'}, limit={limit}) -> IDLE")
            with self._runner_lock:
                self.runner._go_idle()
            self._retx_count = 0
            self._awaiting_reply = False
            self._pending_tx_audio = None
            self._emit_link_status(force=True)
            return

        # Silence watchdog: a linked station that hears nothing at all for a
        # long time has lost the peer without either side saying so.
        if self.runner.phase == self.runner.LINKED and self._last_peer_event_t > 0.0:
            silence_s = now - self._last_peer_event_t
            silence_limit = max(_WATCHDOG_SILENCE_MULT * self._t_retransmit_s,
                                _WATCHDOG_SILENCE_MIN_S)
            if silence_s > silence_limit:
                self._log(f"watchdog: {silence_s:.0f}s silence -> IDLE")
                with self._runner_lock:
                    self.runner._go_idle()
                self._last_peer_event_t = 0.0
                self._awaiting_reply = False
                self._pending_tx_audio = None
                self._emit_link_status(force=True)

    # ── Lifecycle ─────────────────────────────────────────────────────────

    def _reset(self) -> None:
        with self._runner_lock:
            try:
                self.runner._go_idle()
            except Exception:
                pass
            self.phy.reset()
        with self._tx_lock:
            self._tx_bursts.clear()
        self._rx_frames.clear()
        self._pending_tx_audio = None
        self._awaiting_reply = False
        self._retx_count = 0
        self._peer_carrier_active = False
        self._peer_carrier_active_since_t = 0.0
        self._peer_carrier_dropped_t = None
        self._carrier_loud_blocks = 0
        self._carrier_quiet_blocks = 0
        self._own_tx_active_until_t = 0.0
        self._idle_hold_until_t = 0.0
        self._sync_currently_on = False
        self._last_peer_event_t = 0.0
        self._last_emitted_phase = None
        self._last_emitted_role = None


# ======================================================================
#  Self-check
# ======================================================================

def _self_check() -> None:
    """Link-layer check with no audio: two runners talking to each other.

    Covers what the state machine can get wrong on its own -- handshake,
    alternating sequence, piggybacked reverse traffic, a lost frame that has
    to be repeated byte-identically, and an orderly teardown.
    """
    a = RGHFARQRunner(mycall="LA1XXX")
    b = RGHFARQRunner(mycall="LA1YYY")

    def pass_frame(src: RGHFARQRunner, dst: RGHFARQRunner, drop: bool = False) -> str:
        frame = src.next_tx_frame()
        assert frame is not None, "sender had nothing to send"
        assert len(frame) == FRAME_BYTES
        if drop:
            return ""
        text, progressed = dst.on_frame(frame, from_call=src.mycall)
        assert progressed, "receiver ignored a valid frame"
        return text

    # Handshake.
    assert a.connect("LA1YYY") and a.phase == a.CALLING
    pass_frame(a, b)                       # CONN
    assert b.phase == b.LINKED and not b.is_master
    pass_frame(b, a)                       # CONN-ACK
    assert a.phase == a.LINKED and a.is_master

    # Master sends two frames' worth; slave answers with its own text, so the
    # acknowledgement and the reverse payload share one burst.
    long_text = "A" * 100
    a.queue_text(long_text)
    b.queue_text("hei fra B")

    got_b = pass_frame(a, b)               # DATA #1
    assert got_b == "A" * 82, len(got_b)
    got_a = pass_frame(b, a)               # ACK + reverse payload
    assert got_a == "hei fra B", got_a
    got_b += pass_frame(a, b)              # DATA #2
    assert got_b == long_text, len(got_b)
    # Still in flight until the peer confirms it -- that is the whole point.
    assert a.protocol.has_pending(), "unacknowledged text was dropped from the queue"
    pass_frame(b, a)                       # ACK, confirms DATA #2
    assert not a.protocol.has_pending(), "confirmed text still queued"

    # A dropped frame is repeated byte-identically and must not be delivered
    # twice when it finally lands.
    a.queue_text("XYZ")
    dropped = a.next_tx_frame()
    assert dropped is not None
    a.our_turn = True                      # the modem's deadline does this
    again = a.repeat_last_frame()
    assert again == dropped, "retransmission changed the frame"
    text1, _ = b.on_frame(again, from_call="LA1XXX")
    assert text1 == "XYZ", text1
    text2, _ = b.on_frame(again, from_call="LA1XXX")
    assert text2 == "", "duplicate frame was delivered twice"

    # A late retransmission, arriving AFTER an empty acknowledgement has been
    # exchanged, must still be recognised as a duplicate. This is the sequence
    # that delivered text twice on the air: an empty frame used to overwrite
    # rx_seq, so the repeat no longer matched and was handed over as new text.
    late = again                            # the DATA frame b already accepted
    b_before = b.rx_seq
    pass_frame(b, a)                        # empty ACK, b -> a
    pass_frame(a, b)                        # empty ACK, a -> b
    assert b.rx_seq == b_before, "an empty frame moved the payload sequence label"
    text3, _ = b.on_frame(late, from_call="LA1XXX")
    assert text3 == "", "a late retransmission was delivered a second time"

    # Teardown.
    pass_frame(b, a)
    assert a.disconnect()
    pass_frame(a, b)                       # QRT
    assert b.disconnected
    pass_frame(b, a)                       # QRT-ACK
    assert a.phase == a.IDLE, a.phase

    # Timing floor: the derived numbers must be sane, not merely computable.
    burst = 1.26
    t_floor = _first_principles_t_floor(burst, 0.20, 0.20, 0.30, 2, 0.020)
    assert burst < t_floor < burst + 1.5, t_floor

    # ── Carrier gate against a genuine noise floor ────────────────────────
    # A wired virtual cable is digitally silent between bursts, so at first
    # the gate had never met a real noise floor. It jammed shut the first time
    # it did: step() runs on its own tick and seeded the floor from
    # _last_block_rms while that was still 0.0, pinning it at the absolute
    # squelch minimum. Every real noise floor then read as a carrier, and
    # because tracking stops while the carrier is active it never came back.
    clock = [0.0]
    modem = RGHFARQModem(mycall="LA1XXX", time_source=lambda: clock[0])
    n_block = int(round(modem.sample_rate * 0.020))
    rng = np.random.default_rng(4)

    def _noise(level: float) -> np.ndarray:
        return rng.normal(scale=level, size=n_block).astype(np.float32)

    # Ticking before any audio has arrived must not invent a floor.
    modem._update_peer_carrier()
    assert modem._noise_floor_rms is None, "floor seeded before any audio arrived"
    assert not modem._peer_carrier_active, "carrier detected before any audio"

    # A steady noise floor well above the absolute squelch is noise, not a peer.
    for _ in range(30):
        clock[0] += 0.020
        modem.feed_audio_block(_noise(0.02))
        modem._update_peer_carrier()
    assert not modem._peer_carrier_active, (
        f"a steady noise floor read as a carrier "
        f"(floor={modem._noise_floor_rms}, rms={modem._last_block_rms})")

    # If a floor does end up wrong anyway, the gate must recover rather than
    # inhibit transmission for the rest of the session.
    modem._noise_floor_rms = modem._squelch_rms
    modem._carrier_loud_blocks = 0
    modem._carrier_quiet_blocks = 0
    for _ in range(4):
        clock[0] += 0.020
        modem.feed_audio_block(_noise(0.02))
        modem._update_peer_carrier()
    assert modem._peer_carrier_active, "a level far above the floor was not detected"
    clock[0] += modem._carrier_stuck_s + 0.1
    modem.feed_audio_block(_noise(0.02))
    modem._update_peer_carrier()
    assert not modem._peer_carrier_active, "gate stayed stuck at busy"
    assert modem._noise_floor_rms > modem._squelch_rms, "floor was not re-baselined"

    # ── Floor hold after a peer burst (v157) ──────────────────────────────
    # The shape measured on the air:
    # quiet 0.008, a 1.26-s burst, then the receiver's AGC dip to 0.18x the
    # quiet level, back to 0.008 within 1.5 s.  With the hold the recovering
    # noise must NOT read as a peer carrier; with hold 0 (the old tracker) it
    # must - so the check can fail.  Afterwards a genuine drop of the quiet
    # level must still be followed once the hold window has passed.
    class _Cfg:
        pass

    def _agc_dip_scenario(hold_s: float) -> tuple:
        cfg = _Cfg()
        cfg.RGHFARQ_FLOOR_HOLD_S = hold_s
        clk = [0.0]
        m = RGHFARQModem(mycall="LA1XXX", time_source=lambda: clk[0], config=cfg)
        ups = []
        m.set_dbg_callback(lambda line: ups.append(line) if "peer-carrier UP" in line else None)
        m.debug = True
        quiet, dip = 0.008, 0.0015
        nb = int(round(m.sample_rate * 0.020))
        r = np.random.default_rng(7)

        def _feed(level):
            clk[0] += 0.020
            m.feed_audio_block(r.normal(scale=level, size=nb).astype(np.float32))
            m._update_peer_carrier()

        for _ in range(100):                     # 2 s of quiet: floor ~0.008
            _feed(quiet)
        for _ in range(63):                      # the peer's 1.26-s burst
            _feed(0.2)
        assert m._peer_carrier_active, "burst not seen as a carrier"
        ups.clear()
        for _ in range(15):                      # 0.3 s at the bottom of the dip
            _feed(dip)
        assert not m._peer_carrier_active, "carrier did not drop after the burst"
        for k in range(75):                      # 1.5-s climb back to the quiet level
            _feed(dip + (quiet - dip) * (k + 1) / 75.0)
        for _ in range(50):                      # 1 s settled
            _feed(quiet)
        false_ups = len(ups)
        for _ in range(150):                     # 3 s later the band really gets quieter
            _feed(0.004)
        return false_ups, m._noise_floor_rms

    fu_hold, floor_after = _agc_dip_scenario(_FLOOR_HOLD_S)
    assert fu_hold == 0, f"floor hold: the AGC dip still produced {fu_hold} false carrier(s)"
    # levels are in-band rms (600-2400 Hz of white noise = 0.27x the block scale): the quiet
    # 0.008 reads ~0.0022, the later 0.004 ~0.0011 - the floor must have followed it down.
    assert floor_after < 0.0015, f"floor did not follow a genuine drop after the hold ({floor_after:.5f})"
    fu_old, _ = _agc_dip_scenario(0.0)
    assert fu_old >= 1, "the old tracker (hold 0) no longer trips on the dip - the check cannot fail"
    print(f"floor-hold check: hold {_FLOOR_HOLD_S:.1f}s -> {fu_hold} false carrier(s) on the AGC dip, "
          f"hold 0 (old tracker) -> {fu_old}; floor after a genuine drop {floor_after:.5f}")

    # ── Chase combining through the real poll() path ──────────────────────
    # Two fade-damaged copies of the same burst, each too damaged to decode
    # alone, must decode once their soft bits are summed -- and the rescue
    # must come out of the ordinary poll() path with the slot bookkeeping
    # intact.  The damage is fade-shaped on purpose (signal collapses, noise
    # stays): under flat heavy noise both copies are erasure-weighted to
    # nothing everywhere and combining cannot help, which mirrors the
    # offline measurement -- combining rescues fading losses, not uniform
    # noise.
    from rghfarq_protocol import encode_frame as _enc, FRAME_DATA as _FD
    from rghf_modem import _SYMBOL_COUNT as _NSYM
    tx = RGHFARQPhy(sample_rate=48000, mycall="LA1XXX")
    frame = _enc(_FD, seq=0, ack=0, more=False, payload=b"COMBINE CHECK")
    clean = tx.render_frame(frame)
    ext = tx._extended_length
    pay_lo, pay_hi = 2 * ext, (2 + _NSYM) * ext
    span = pay_hi - pay_lo

    def _run_bursts(phy: RGHFARQPhy, bursts) -> list:
        """Feed bursts with silence tails; collect every decoded frame."""
        got = []
        sil = np.zeros(48000 // 2, dtype=np.float32)
        tail = np.zeros(3 * 48000, dtype=np.float32)
        stream = [sil]
        for b in bursts:
            stream += [b, tail]
        stream = np.concatenate(stream)
        for i in range(0, stream.size, 960):
            phy.feed(stream[i:i + 960])
            raw = phy.poll()
            if raw is not None:
                got.append((raw, phy.last_combined))
        return got

    def _faded(lo_frac: float, hi_frac: float, seed_rng) -> np.ndarray:
        c = clean.copy()
        lo = pay_lo + int(lo_frac * span)
        hi = pay_lo + int(hi_frac * span)
        c[lo:hi] *= 0.02                    # the fade hits the signal...
        return c + seed_rng.normal(0.0, 0.05, c.size).astype(np.float32)

    fade_rng = np.random.default_rng(7)
    pair = [_faded(0.0, 0.6, fade_rng),     # front 60 % of the payload gone
            _faded(0.4, 1.0, fade_rng)]     # back 60 % gone

    # Each copy alone must fail -- otherwise the check proves nothing.
    for k, damaged in enumerate(pair):
        alone = _run_bursts(RGHFARQPhy(sample_rate=48000, mycall="LA1YYY"), [damaged])
        assert not alone, f"faded copy {k} decoded on its own; deepen the fade"

    combo_phy = RGHFARQPhy(sample_rate=48000, mycall="LA1YYY")
    assert combo_phy.soft_combine, "soft combine should default ON"
    got = _run_bursts(combo_phy, pair)
    assert got, "soft combine failed to rescue two individually dead bursts"
    raw, combined = got[0]
    assert raw == bytes(frame), "combined decode returned the wrong bytes"
    assert combined == 2, f"expected a 2x combine, got {combined}"
    assert combo_phy._sc_slot is None, "slot not cleared after a rescue"

    # With combining off the same stream must deliver nothing.
    off_phy = RGHFARQPhy(sample_rate=48000, mycall="LA1YYY")
    off_phy.set_soft_combine_enabled(False)
    assert not _run_bursts(off_phy, pair), "combining ran while disabled"

    print("rghfarq_modem self-check OK "
          f"(T_floor={t_floor:.2f}s for a {burst:.2f}s burst; "
          "soft-combine rescue 2x verified)")


if __name__ == "__main__":
    _self_check()
