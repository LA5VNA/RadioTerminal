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
WinTORModem – ARQ-enabled WinTOR mode for RadioTerminal.

Wraps the WinTORArqRunner (codec + V2 PHY + ARQ state machine + AUTO-CAL)
together with the R38 event-driven step-loop: peer-carrier-gate,
own-TX-suppression, adaptive T_retransmit, master/slave bookkeeping.

Public API:
    WinTORModem(mycall, sample_rate=48000, debug=False)

    # callbacks (all optional)
    .set_sync_callback(fn)        fn(synced, score, protocol, freq_hz)
    .set_rx_callback(fn)          fn(text, crc_ok, fec_mode)
    .set_link_callback(fn)        fn(phase, role, peer_call, linked: bool)
    .set_dbg_callback(fn)         fn(msg_str)

    # commands (return bool unless noted)
    .connect(peer_call)
    .disconnect()
    .cancel()
    .queue_text(text)

    # audio I/O — called from RadioTerminal's audio threads
    .feed_audio_block(block_f32)  feed an RX audio block (1-D)
    .pop_tx_burst()               returns (audio_f32, ptt_off_t) or None

    # step-loop tick — called from a 50-ms scheduler thread
    .step()                       runs one ARQ tick; returns True if alive

    # lifecycle
    ._reset()                     full reset (call on stop)
    .is_transmitting              bool – mirrors own-TX-active window
    .center_freq, .sample_rate    informational
"""

from __future__ import annotations

import collections
import math
import os
import threading
import time
from typing import Callable, Deque, List, Optional, Tuple

import numpy as np

from wintor import WinTORCodec
from wintor_link import WinTORLink
from wintor_phy import (
    WinTORPhy,
    WinTORPhyConfig,
    WinTORArqRunner,
    StepInfo,
    WINTOR_MARK_HZ,
    WINTOR_SPACE_HZ,
)

# V2 PHY (preamble + sync + matched filter) — strongly recommended over V1
try:
    from wintor_phy_v2 import WinTORPhyV2
    _V2_AVAILABLE = True
except Exception:
    WinTORPhyV2 = None
    _V2_AVAILABLE = False


# Tick cadences for the step loop
_TICK_LINKED_S = 0.050
_TICK_IDLE_S   = 0.500

# Peer-carrier hysteresis
_CARRIER_HIGH_MULT  = 2.0    # high threshold = squelch × 2.0
_CARRIER_LOW_MULT   = 0.8    # low  threshold = squelch × 0.8
_CARRIER_DEBOUNCE_BLOCKS = 2

# After our own audio is drained from the soundcard we still must allow
# the radio's TX-tail to decay before listening, otherwise own echo bleeds
# into the peer-carrier watcher (would mark peer as active mid-handshake).
_OWN_TX_GRACE_S = 0.30

# RTT bounds for adaptive T_retransmit
_RTT_FLOOR_FACTOR = 0.7    # do not accept RTT below 0.7 × T_floor
_RTT_CEIL_S       = 30.0   # do not accept RTT above 30 s (would lock T_retx absurdly long)
_RTT_EMA_OLD      = 0.7    # exponential moving average smoothing for adaptive T_retx
_RTT_EMA_NEW      = 0.3

# Watchdog
_WATCHDOG_POLL_S          = 1.0
_WATCHDOG_MASTER_MAX_RETX = 8         # give up after N retransmits (DATA frames)
# QRT teardown gives up much sooner than data: the slave leaves on the FIRST QRT
# it decodes and never returns an ack the master can confirm, so retrying the QRT
# up to 8x just keys the radio pointlessly after the peer is already gone. 3 tries
# still cover a lost first QRT. DATA keeps the full budget above, so delivery
# robustness — and A<->B sync — is completely unchanged.
_WATCHDOG_MASTER_QRT_MAX_RETX = 3    # give up the QRT (farewell) after N retransmits
_WATCHDOG_SLAVE_MIN_S     = 90.0      # slave silence-floor before giving up
_WATCHDOG_SLAVE_MULT      = 5         # slave timeout = N × T_retx (floor 90 s)


def _first_principles_t_rytme(
    sample_rate: int,
    cs_burst_s: float,
    ptt_lead_s: float,
    ptt_tail_s: float,
    peer_settle_s: float,
    debounce_blocks: int,
    block_s: float,
    decode_slack_s: float = 0.20,
    safety_s: float = 0.20,
) -> float:
    """First-principles minimum cycle time between TX bursts.

    Calling-station can't legally key its TX before the peer's carrier-watcher
    has confirmed peer down + settled, then its own PTT-lead, then the
    CS burst itself, then sound-card + decode latency, then a margin.
    """
    block_latency_s = block_s
    leftover_settle = max(0.0, peer_settle_s - ptt_tail_s + debounce_blocks * block_s + block_latency_s)
    return leftover_settle + ptt_lead_s + cs_burst_s + block_latency_s + decode_slack_s + safety_s


class WinTORModem:
    """ARQ-capable WinTOR modem."""

    def __init__(
        self,
        mycall: str = "NOCALL",
        sample_rate: int = 48000,
        center_freq: float = 1500.0,
        debug: bool = False,
        phy_version: str = "v2",
        start_200baud: bool = True,
        auto_speedup: bool = True,
        ptt_lead_s: float = 0.15,
        ptt_tail_s: float = 0.50,
        peer_settle_s: Optional[float] = None,
        block_s: float = 0.020,
        cal_cache_path: Optional[str] = None,
        harq_enabled: bool = True,
        harq_max_combines: int = 1,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.center_freq = float(center_freq)   # mark/space straddle 1500 by spec
        self.debug = bool(debug)

        # ── PHY + codec + runner ───────────────────────────────────────────
        mark_hz = self.center_freq + (WINTOR_MARK_HZ - 1500.0)
        space_hz = self.center_freq + (WINTOR_SPACE_HZ - 1500.0)
        phy_choice = (phy_version or "v2").lower().strip()
        if phy_choice == "v2" and not _V2_AVAILABLE:
            phy_choice = "v1"
        # V2 PHY uses matched-filter detection — single CS copy is enough.
        # Override the V1-era default (cs_repeat=3) for V2 to avoid
        # vote-failure (2-of-3 quorum can split when copies decode to
        # different CS codes — observed every CALL-SYNC in this code).
        cs_repeat = 1 if phy_choice == "v2" else 3
        cfg = WinTORPhyConfig(
            sample_rate=self.sample_rate,
            mark_hz=mark_hz,
            space_hz=space_hz,
            auto_calibrate=True,       # ESSENTIAL for over-air robustness
            verbose_decode=self.debug,
            cs_repeat=cs_repeat,
            # R39: AUTO-CAL periodic re-cal runs in a background thread by
            # default, so the slave's runner.step() doesn't stall for the
            # 150-300 ms FFT every ~30 s and miss the master's next frame.
            # Set environment variable WINTOR_RECAL_INLINE=1 to disable
            # the worker and fall back to the legacy synchronous path.
            recal_in_worker=(os.environ.get("WINTOR_RECAL_INLINE", "0") != "1"),
            # R39+: HARQ chase combining, v83: ON by default; flip via
            # :meth:`set_harq_enabled` (typically from the GUI Setup→HARQ
            # checkbox). The combine runs in the piggyback link
            # (wintor_link.WinTORLink). max_combines=1 means "store one
            # CRC-failure, combine once, give up".
            harq_enabled=bool(harq_enabled),
            harq_max_combines=int(harq_max_combines),
        )
        codec = WinTORCodec(mycall=mycall)
        self._phy = WinTORPhyV2(codec, cfg) if phy_choice == "v2" else WinTORPhy(codec, cfg)
        self.phy_version = phy_choice
        # v66: the piggyback link replaces WinTORArqRunner. Every frame now
        # carries the acknowledgement of the peer's last frame as well as its
        # own text, so there is no turn to hand over - which is what used to
        # deadlock the link whenever both stations wanted to send at once.
        # See wintor_link.py. NOT wire-compatible with earlier WinTOR.
        self.runner = WinTORLink(
            self._phy, codec,
            my_call=mycall,
            baud=200 if start_200baud else 100,
            debug=self.debug,
        )
        self.mycall = mycall

        # ── R38 timing parameters ──────────────────────────────────────────
        self._ptt_lead_s = float(ptt_lead_s)
        self._ptt_tail_s = float(ptt_tail_s)
        # peer_settle MUST account for peer's PTT-tail (their carrier outlives
        # their audio by ptt_tail seconds). Symmetric default: peer_settle =
        # our ptt_tail + 0.10 s slack (assumes peer uses same PTT timing).
        if peer_settle_s is None:
            peer_settle_s = self._ptt_tail_s + 0.10
        self._peer_settle_s = float(peer_settle_s)
        self._block_s = float(block_s)

        cs_burst_s = float(getattr(cfg, "cs_s", 0.12) * max(1, getattr(cfg, "cs_repeat", 1)))
        self._t_floor_s = _first_principles_t_rytme(
            self.sample_rate, cs_burst_s,
            self._ptt_lead_s, self._ptt_tail_s, self._peer_settle_s,
            _CARRIER_DEBOUNCE_BLOCKS, self._block_s,
        )
        # Retransmit timeout = EMA(round-trip) * margin (master waits this long
        # after its PTT-off for the slave's CS-ACK before re-sending the frame).
        # Raised 2.5 -> 3.5 to cut SPURIOUS retransmits: over real RF the ACK
        # round-trip jitters (PTT key-up/key-down on BOTH radios), and at 2.5x
        # the deadline occasionally expired a hair before a slightly-late ACK
        # arrived, so the master re-sent a frame the slave had already ACKed
        # (the slave was seen to ACK twice before A advanced). More margin =
        # the master waits long enough for the late ACK. This is SYNC-SAFE: it
        # only changes how long the master is patient, not the CS/ACK protocol,
        # frame format, alternating-bit logic, or the slave's behaviour. The
        # slave-silence watchdog scales with this too, so it stays consistent.
        self._t_retransmit_margin = 3.5
        self._t_retransmit_s = max(self._t_floor_s * self._t_retransmit_margin, self._t_floor_s)
        self._rtt_ema_s = 0.0

        # ── Peer-carrier-watcher state ─────────────────────────────────────
        self._squelch_rms = float(cfg.squelch_rms)
        self._last_block_rms = 0.0
        self._peer_carrier_active = False
        self._peer_carrier_dropped_t: Optional[float] = None
        self._carrier_loud_blocks = 0
        self._carrier_quiet_blocks = 0

        # ── Own-TX suppression window ──────────────────────────────────────
        self._own_tx_active_until_t = 0.0
        self._own_tx_grace_s = _OWN_TX_GRACE_S

        # ── Master gating ──────────────────────────────────────────────────
        self._pending_tx_audio: Optional[np.ndarray] = None
        self._master_awaiting_cs = False
        self._master_cs_deadline_t = 0.0
        self._master_tx_off_t = 0.0
        self._master_retx_count = 0

        # ── TX burst output queue (consumed by GUI's audio thread) ────────
        # Each entry: (audio_f32, ptt_off_monotonic_t, played_event)
        self._tx_bursts: Deque[Tuple[np.ndarray, float, threading.Event]] = collections.deque()
        self._tx_lock = threading.Lock()

        # ── RX bookkeeping ─────────────────────────────────────────────────
        self._last_peer_event_t = 0.0
        self._last_rx_text_len = 0
        self._last_emitted_phase: Optional[str] = None
        self._last_emitted_role: Optional[str] = None
        self._sync_currently_on = False

        # Stateful UTF-8 decoder for the RX text stream. WinTOR frames carry
        # 20 raw bytes of payload; a multi-byte UTF-8 character (aa/oe/ae
        # which are 2 bytes each) can straddle a frame boundary, so we MUST
        # carry the partial byte sequence into the next decode() call rather
        # than decoding each frame in isolation.
        import codecs
        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        # ── User callbacks ─────────────────────────────────────────────────
        self._cb_sync: Optional[Callable[[bool, float, str, Optional[float]], None]] = None
        self._cb_rx_text: Optional[Callable[[str, bool, str], None]] = None
        self._cb_link: Optional[Callable[[str, str, Optional[str], bool], None]] = None
        self._cb_dbg: Optional[Callable[[str], None]] = None

        # ── Concurrency: protect runner state across threads ──────────────
        # The runner is not thread-safe. step(), feed(), and drain_tx() are
        # all touched by feed_audio_block (RX thread), step() (step-loop)
        # and pop_tx_burst (TX thread). Single lock around all runner calls.
        self._runner_lock = threading.RLock()

        self._log(
            f"WinTORModem ready: phy={self.phy_version} mycall={mycall} "
            f"sr={self.sample_rate} mark={mark_hz:.1f} space={space_hz:.1f} "
            f"T_floor={self._t_floor_s:.2f}s T_retx={self._t_retransmit_s:.2f}s"
        )

    # ── Callback registration ──────────────────────────────────────────────

    def set_sync_callback(self, fn):
        self._cb_sync = fn

    def set_rx_callback(self, fn):
        self._cb_rx_text = fn

    def set_link_callback(self, fn):
        self._cb_link = fn

    def set_dbg_callback(self, fn):
        self._cb_dbg = fn

    # ── HARQ control ──────────────────────────────────────────────────────

    def set_harq_enabled(self, enabled: bool) -> None:
        """Toggle chase combining at runtime. Safe to call from the GUI.

        The change is immediate: subsequent frame absorbs use the new
        setting. Currently buffered HARQ entries are dropped on the
        transition off-to-on so we don't accidentally combine across a
        configuration change.
        """
        cfg = self.runner.phy.config
        was = bool(getattr(cfg, "harq_enabled", False))
        cfg.harq_enabled = bool(enabled)
        if was != cfg.harq_enabled:
            # v83: chase combining lives in the piggyback link
            # (wintor_link.WinTORLink._harq_try_combine). Drop the buffer on
            # every transition so attempts made under different settings are
            # never summed.
            try:
                self.runner._harq_buffer.clear()
                self.runner._harq_stats["buffered"] = 0
            except AttributeError:
                pass
            except Exception:
                pass
            self._log(f"HARQ {'ENABLED' if cfg.harq_enabled else 'DISABLED'}")

    def set_harq_max_combines(self, n: int) -> None:
        """Adjust max combines per frame at runtime (≥1)."""
        cfg = self.runner.phy.config
        cfg.harq_max_combines = max(1, int(n))
        self._log(f"HARQ max_combines = {cfg.harq_max_combines}")

    def harq_stats(self) -> dict:
        """Snapshot of HARQ counters. Returns empty dict if runner
        doesn't expose them (e.g., older builds, V1 PHY)."""
        try:
            return self.runner.harq_stats()
        except Exception:
            return {}

    # ── Internal helpers ───────────────────────────────────────────────────

    def _log(self, msg: str) -> None:
        if not self.debug:
            return
        line = f"[WINTOR] {msg}"
        if self._cb_dbg is not None:
            try:
                self._cb_dbg(line)
                return
            except Exception:
                pass
        print(line)

    def _emit_sync(self, synced: bool, score: float, freq_hz: Optional[float]) -> None:
        if self._cb_sync is None:
            return
        if synced == self._sync_currently_on:
            return
        self._sync_currently_on = synced
        try:
            self._cb_sync(synced, float(score), f"WinTOR {self.phy_version.upper()}", freq_hz)
        except Exception as e:
            self._log(f"sync_callback raised: {e}")

    def _emit_rx_text(self, text: str, crc_ok: bool) -> None:
        if not text or self._cb_rx_text is None:
            return
        try:
            self._cb_rx_text(text, crc_ok, f"WinTOR-ARQ")
        except Exception as e:
            self._log(f"rx_callback raised: {e}")

    def _emit_link_status(self, force: bool = False) -> None:
        if self._cb_link is None:
            return
        phase = self.runner.phase
        role = self.runner.role
        peer = self.runner.peer_call
        if not force and phase == self._last_emitted_phase and role == self._last_emitted_role:
            return
        self._last_emitted_phase = phase
        self._last_emitted_role = role
        try:
            self._cb_link(phase, role, peer, phase == self.runner.LINKED)
        except Exception as e:
            self._log(f"link_callback raised: {e}")

    # ── Public command API ────────────────────────────────────────────────

    def connect(self, peer_call: str) -> bool:
        with self._runner_lock:
            ok = self.runner.connect(peer_call)
        if ok:
            self._log(f"connect({peer_call}) accepted -> CALLING")
            self._emit_link_status(force=True)
        else:
            self._log(f"connect({peer_call}) rejected (phase={self.runner.phase})")
        return ok

    def disconnect(self) -> bool:
        """Ask for an orderly teardown.

        v66: the QRT is queued behind any text still waiting, and the link
        sends it once that text has been acknowledged.
        """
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
        """Aggressively tear down the current session and clear all queued TX.

        Used by RadioTerminal's Abort button. Unlike /disconnect (which does
        a clean QRT handshake) or /cancel (which only works during CALLING),
        abort() forces the runner back to IDLE immediately and drops any
        pending text, pending TX audio, and queued TX bursts so the operator
        can break out of a stuck link or runaway retransmits.
        """
        with self._runner_lock:
            try:
                self.runner._go_idle()
            except Exception as e:
                self._log(f"abort(): runner._go_idle raised: {e}")
            # Drop anything still queued at the runner level.
            try:
                # The link exposes its own reset; the remaining names are
                # from the old turn-taking runner and may not exist.
                if hasattr(self.runner, "_reset_link"):
                    self.runner._reset_link()
                else:
                    self.runner._tx_text = bytearray()
                    self.runner._tx_pos = 0
                    self.runner._qrt_queued = False
            except Exception:
                pass
            # Reset our own R38 bookkeeping.
            self._pending_tx_audio = None
            self._master_awaiting_cs = False
            self._master_retx_count = 0
            self._peer_carrier_active = False
            self._peer_carrier_dropped_t = None
            self._carrier_loud_blocks = 0
            self._carrier_quiet_blocks = 0
            self._own_tx_active_until_t = 0.0
        # Drop any queued TX bursts the pump hasn't picked up yet.
        with self._tx_lock:
            self._tx_bursts.clear()
        self._log("abort() -> runner IDLE, all queues drained")
        self._emit_link_status(force=True)

    def queue_text(self, text: str) -> None:
        """Queue text for transmission.

        v66: no role swap here any more. The link carries our acknowledgement
        and our text in the same frame, so there is no turn to seize - the
        queued text simply goes out on our next frame. The old forced swap was
        one of three competing takeover mechanisms and part of what deadlocked
        the link when both stations had something to say.
        """
        with self._runner_lock:
            self.runner.queue_text(text)

    # ── Audio I/O (called from RT's audio threads) ────────────────────────

    def feed_audio_block(self, block: np.ndarray) -> None:
        """Feed one RX audio block from the soundcard.

        Updates peer-carrier RMS and (unless suppressed by own-TX window)
        feeds the runner's RX buffer for sliding-window decode.
        """
        if block is None or block.size == 0:
            return
        if block.ndim > 1:
            block = block[:, 0]
        if block.dtype != np.float32:
            block = block.astype(np.float32)
        if not block.flags["C_CONTIGUOUS"]:
            block = np.ascontiguousarray(block)
        # RMS for peer-carrier watcher
        try:
            self._last_block_rms = float(np.sqrt(np.mean(block.astype(np.float64) ** 2)))
        except Exception:
            self._last_block_rms = 0.0
        # Suppress feed during own TX (incl. grace) — own audio looping back
        # into the runner would CRC-fail at best, masquerade as peer reply at worst.
        if time.monotonic() < self._own_tx_active_until_t:
            return
        with self._runner_lock:
            try:
                self.runner.feed(block)
            except Exception as e:
                self._log(f"runner.feed raised: {e}")

    def pop_tx_burst(self) -> Optional[Tuple[np.ndarray, float, threading.Event]]:
        """Pop one queued TX burst for the GUI to key+play+unkey.

        Returns (audio_f32, ptt_off_monotonic_t, played_event) or None.
        The GUI MUST call event.set() after audio has been played so the
        step-loop can release the own-TX-active window at the right time.
        """
        with self._tx_lock:
            if self._tx_bursts:
                return self._tx_bursts.popleft()
        return None

    # ── R38 peer-carrier-watcher ──────────────────────────────────────────

    def _update_peer_carrier(self) -> None:
        if time.monotonic() < self._own_tx_active_until_t:
            self._carrier_loud_blocks = 0
            self._carrier_quiet_blocks = 0
            return
        rms = self._last_block_rms
        high = self._squelch_rms * _CARRIER_HIGH_MULT
        low  = self._squelch_rms * _CARRIER_LOW_MULT
        if rms >= high:
            self._carrier_loud_blocks += 1
            self._carrier_quiet_blocks = 0
            if (self._carrier_loud_blocks >= _CARRIER_DEBOUNCE_BLOCKS
                    and not self._peer_carrier_active):
                self._peer_carrier_active = True
                self._log(f"peer-carrier UP (rms={rms:.4f} >= {high:.4f})")
                self._emit_sync(True, 1.0, self._phy.config.mark_hz)
        elif rms <= low:
            self._carrier_quiet_blocks += 1
            self._carrier_loud_blocks = 0
            if (self._carrier_quiet_blocks >= _CARRIER_DEBOUNCE_BLOCKS
                    and self._peer_carrier_active):
                self._peer_carrier_active = False
                self._peer_carrier_dropped_t = time.monotonic()
                self._log(f"peer-carrier DOWN (rms={rms:.4f} <= {low:.4f})")
                self._emit_sync(False, 0.0, None)

    def _peer_channel_clear(self) -> bool:
        now = time.monotonic()
        if self._peer_carrier_active:
            return False
        if now < self._own_tx_active_until_t:
            return False
        if self._peer_carrier_dropped_t is not None:
            if now < self._peer_carrier_dropped_t + self._peer_settle_s:
                return False
        return True

    # ── R38 step-loop tick ────────────────────────────────────────────────

    def step(self) -> bool:
        """Run one R38 ARQ tick. Returns True while the modem should keep ticking.

        TX audio is queued into self._tx_bursts (popped by the GUI)
        rather than sent into a sounddevice OutputStream directly.
        """
        self._update_peer_carrier()

        with self._runner_lock:
            is_master = bool(self.runner.is_master)
            phase = self.runner.phase
            session_role = self.runner.role  # "tx" or "rx" or "idle"

            # Treat any side currently in TX role (master, OR slave who has
            # role-swapped via want_iss/breakin) with master-style gating:
            # use tx_inhibit so the runner emits at most one frame and waits
            # for ACK. The IRS-side "no-step-while-pending" rule only applies
            # when we are actually in RX role, where double-step risks
            # emitting a second CS-burst that overwrites the queued ACK.
            tx_role = (session_role == "tx")

            if is_master or tx_role:
                tx_allowed = (self._pending_tx_audio is None
                              and not self._master_awaiting_cs)
                self.runner.tx_inhibit = not tx_allowed
                try:
                    info = self.runner.step()
                except Exception as e:
                    self._log(f"runner.step raised: {e}")
                    return True
                try:
                    new_audio = self.runner.drain_tx()
                except Exception as e:
                    self._log(f"runner.drain_tx raised: {e}")
                    new_audio = np.zeros(0, dtype=np.float32)
                if new_audio is not None and new_audio.size > 0 and self._pending_tx_audio is None:
                    self._pending_tx_audio = new_audio
            else:
                # RX-role path: NO-STEP while pending CS-ACK. Prevents
                # _maybe_send_nak from emitting a second CS that overwrites
                # the response we already queued.
                if self._pending_tx_audio is None:
                    try:
                        info = self.runner.step()
                    except Exception as e:
                        self._log(f"runner.step raised: {e}")
                        return True
                    try:
                        new_audio = self.runner.drain_tx()
                    except Exception as e:
                        self._log(f"runner.drain_tx raised: {e}")
                        new_audio = np.zeros(0, dtype=np.float32)
                    if new_audio is not None and new_audio.size > 0:
                        self._pending_tx_audio = new_audio
                else:
                    info = StepInfo(cycle=self.runner.cycles,
                                    role_before=self.runner.role,
                                    state_before=self.runner.phase)

            # ── RTT-EMA update on any peer event ──────────────────────────
            if is_master and (info.rx_cs is not None or info.acked or info.call_synced):
                now_m = time.monotonic()
                rtt = max(0.0, now_m - self._master_tx_off_t) if self._master_tx_off_t > 0 else 0.0
                lo = _RTT_FLOOR_FACTOR * self._t_floor_s
                if lo <= rtt <= _RTT_CEIL_S:
                    if self._rtt_ema_s <= 0.0:
                        self._rtt_ema_s = rtt
                    else:
                        self._rtt_ema_s = _RTT_EMA_OLD * self._rtt_ema_s + _RTT_EMA_NEW * rtt
                    new_t = max(self._rtt_ema_s * self._t_retransmit_margin, self._t_floor_s)
                    if abs(new_t - self._t_retransmit_s) > 0.05:
                        self._log(f"T_retransmit {self._t_retransmit_s:.2f}s -> {new_t:.2f}s "
                                  f"(rtt={rtt:.2f}s ema={self._rtt_ema_s:.2f}s)")
                    self._t_retransmit_s = new_t
                self._master_awaiting_cs = False
                self._master_retx_count = 0
                self._last_peer_event_t = time.monotonic()

            if not is_master and (info.rx_frame is not None
                                  or info.rx_cs is not None
                                  or info.call_synced):
                self._last_peer_event_t = time.monotonic()

            # ── Emit decoded text ─────────────────────────────────────────
            # Use a STATEFUL incremental UTF-8 decoder so multi-byte
            # characters split across frame boundaries (very common with
            # Norwegian aa/oe/ae which are 2 bytes in UTF-8) reassemble
            # correctly. A frame ending in 0xC3 alone would otherwise
            # decode as one replacement char, and the next frame starting
            # with 0xA5 would decode as another — turning a single "aa"
            # into the visible "??" pair.
            if info.rx_new_text:
                try:
                    new_text = self._utf8_decoder.decode(
                        info.rx_new_text, final=False
                    )
                except Exception:
                    new_text = repr(info.rx_new_text)
                if new_text:
                    self._emit_rx_text(new_text, True)

            # ── Disconnect event ──────────────────────────────────────────
            if info.disconnected:
                self._log("peer QRT -> back to IDLE")
                self._pending_tx_audio = None
                self._master_awaiting_cs = False

        # ── Flush pending TX if peer channel is clear ─────────────────────
        if self._pending_tx_audio is not None and self._peer_channel_clear():
            self._flush_pending_tx()

        # ── Retransmit if T_retransmit elapsed without a CS ─────────────
        # Applies to anyone currently in tx role (master from the start,
        # or post-swap slave).
        currently_tx = (self.runner.role == "tx")
        if (is_master or currently_tx) and self._master_awaiting_cs:
            if time.monotonic() > self._master_cs_deadline_t:
                self._master_awaiting_cs = False
                self._master_retx_count += 1
                self._log(f"T_retransmit elapsed -> re-render (retx#{self._master_retx_count})")
                # v66: the old runner re-rendered by itself because its
                # pending payload was still set. The piggyback link only
                # builds a frame when it believes it is its turn, and the
                # turn was spent on the frame that went unanswered - so it
                # has to be re-armed here or nothing is ever repeated and a
                # single lost frame ends the link.
                try:
                    self.runner.our_turn = True
                except Exception:
                    pass

        # ── Watchdog: master gives up after N retransmits ────────────────
        # QRT frames use a tighter cap than data so A stops keying the farewell
        # quickly once the (already-departed) slave stops acking. DATA frames keep
        # the full budget -> delivery/sync unaffected.
        _is_qrt_now = bool(getattr(self.runner, "_current_is_qrt", False))
        _max_retx = _WATCHDOG_MASTER_QRT_MAX_RETX if _is_qrt_now else _WATCHDOG_MASTER_MAX_RETX
        if is_master and self._master_retx_count >= _max_retx:
            self._log(f"watchdog: master retx limit reached ({'QRT' if _is_qrt_now else 'data'}, "
                      f"limit={_max_retx}) -> go IDLE")
            with self._runner_lock:
                self.runner._go_idle()
            self._master_retx_count = 0
            self._pending_tx_audio = None
            self._master_awaiting_cs = False

        # ── Watchdog: slave silence ───────────────────────────────────────
        if (not is_master and self.runner.phase == self.runner.LINKED
                and self._last_peer_event_t > 0.0):
            silence_s = time.monotonic() - self._last_peer_event_t
            limit = max(_WATCHDOG_SLAVE_MULT * self._t_retransmit_s, _WATCHDOG_SLAVE_MIN_S)
            if silence_s > limit:
                self._log(f"watchdog: slave silence {silence_s:.0f}s > {limit:.0f}s -> go IDLE")
                with self._runner_lock:
                    self.runner._go_idle()
                self._last_peer_event_t = 0.0
                self._pending_tx_audio = None

        # ── Emit link-status change ───────────────────────────────────────
        self._emit_link_status()

        return True

    def _flush_pending_tx(self) -> None:
        """Move pending TX audio into the burst queue + arm own-TX window."""
        audio = self._pending_tx_audio
        if audio is None or audio.size == 0:
            self._pending_tx_audio = None
            return
        now_m = time.monotonic()
        play_s = audio.size / self.sample_rate
        ptt_off_t = now_m + self._ptt_lead_s + play_s + self._ptt_tail_s
        self._own_tx_active_until_t = ptt_off_t + self._own_tx_grace_s
        # Arm awaiting-CS for whoever is in tx role (master from the start,
        # or slave after a role swap). Without this gate, the post-swap slave
        # would generate a new frame every step tick instead of waiting for
        # master's CS-ACK first.
        in_tx_role = (self.runner.role == "tx")
        if self.runner.is_master or in_tx_role:
            self._master_tx_off_t = ptt_off_t
            self._master_cs_deadline_t = ptt_off_t + self._t_retransmit_s
            self._master_awaiting_cs = True
        played = threading.Event()
        with self._tx_lock:
            self._tx_bursts.append((audio, ptt_off_t, played))
        self._pending_tx_audio = None
        self._log(f"flush_tx: {audio.size} samples ({play_s:.2f}s) "
                  f"ptt_off=+{ptt_off_t-now_m:.2f}s")

    # ── Lifecycle ──────────────────────────────────────────────────────────

    @property
    def is_transmitting(self) -> bool:
        return time.monotonic() < self._own_tx_active_until_t

    @property
    def tick_interval_s(self) -> float:
        """Suggested sleep between step() calls based on current phase."""
        return _TICK_IDLE_S if self.runner.phase == self.runner.IDLE else _TICK_LINKED_S

    def _reset(self) -> None:
        with self._runner_lock:
            try:
                self.runner._go_idle()
            except Exception:
                pass
        with self._tx_lock:
            self._tx_bursts.clear()
        self._pending_tx_audio = None
        self._master_awaiting_cs = False
        self._master_retx_count = 0
        self._peer_carrier_active = False
        self._peer_carrier_dropped_t = None
        self._carrier_loud_blocks = 0
        self._carrier_quiet_blocks = 0
        self._own_tx_active_until_t = 0.0
        self._sync_currently_on = False
        self._last_peer_event_t = 0.0
        self._last_emitted_phase = None
        self._last_emitted_role = None
        try:
            self._utf8_decoder.reset()
        except Exception:
            pass
