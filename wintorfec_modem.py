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
WinTORFecModem - ARQ-enabled WinTOR-FEC mode for RadioTerminal.

Version 1.0 -- 2026-07-24.

Subclasses :class:`wintor_modem.WinTORModem` and swaps three objects:

    codec   WinTORCodec       -> WinTORFecCodec       (CRC-24 + coded frame)
    PHY     WinTORPhyV2       -> WinTORFecPhy         (soft-output receiver)
    runner  WinTORArqRunner   -> WinTORFecArqRunner   (FEC payload sizes)

Everything else in the modem -- the R38 event-driven step loop, PTT lead
and tail handling, peer-carrier gating, own-TX suppression, adaptive
retransmit timing, the TX burst queue, the incremental UTF-8 RX decoder and
every callback -- is inherited untouched, because none of it depends on how
the frame's bits are protected.

The public API is therefore identical to WinTORModem's, and the GUI drives
both modes through the same calls:

    WinTORFecModem(mycall, sample_rate=48000, debug=False)

    callbacks (all optional)
      .set_sync_callback(fn)   fn(synced, score, protocol, freq_hz)
      .set_rx_callback(fn)     fn(text, crc_ok, fec_mode)
      .set_link_callback(fn)   fn(phase, role, peer_call, linked: bool)
      .set_dbg_callback(fn)    fn(msg_str)

    commands
      .connect(peer_call) / .disconnect() / .cancel() / .queue_text(text)

    audio I/O
      .feed_audio_block(block_f32) / .pop_tx_burst()

    step loop
      .step()

Mode-specific additions are the FEC tuning setters at the bottom of the
class, which the GUI's Setup panel can drive live.

The mode always runs at 200 baud. The ARQ layer only ever emits control
signals CS1, CS2 and CS3 -- CS4, the speed-down request, is never sent --
so a link that starts at 200 baud stays there. This matters because the
100-baud FEC frame carries 2 data bytes, too few for the 8-byte call-sync
payload. With 6.8 dB of coding gain the 200-baud FEC frame is in any case
more robust than plain WinTOR's 100-baud fallback ever was, so nothing is
lost by not having one.
"""

from __future__ import annotations

import dataclasses
from typing import Optional

from wintor_modem import WinTORModem
from wintorfec import FEC_DATA_BYTES_200, WinTORFecCodec
from wintorfec_phy import WinTORFecArqRunner, WinTORFecPhy, WinTORFecPhyConfig

__all__ = ["WinTORFecModem"]


class WinTORFecModem(WinTORModem):
    """ARQ-capable WinTOR-FEC modem."""

    def __init__(
        self,
        mycall: str = "NOCALL",
        sample_rate: int = 48000,
        center_freq: float = 1500.0,
        debug: bool = False,
        phy_version: str = "fec",
        start_200baud: bool = True,
        auto_speedup: bool = True,
        ptt_lead_s: float = 0.15,
        ptt_tail_s: float = 0.50,
        peer_settle_s: Optional[float] = None,
        block_s: float = 0.020,
        cal_cache_path: Optional[str] = None,
        harq_enabled: bool = True,
        harq_max_combines: int = 1,
        # Real-time defaults; see WinTORFecPhyConfig.fec_sps_candidates for
        # the measurements behind them.
        fec_list_size: int = 8,
        fec_sps_candidates: int = 1,
        fec_rice_weight: float = 0.0,
        fec_fade_window: int = 8,
    ) -> None:
        # Build the stock WinTOR modem first. It sets up all the timing,
        # PTT and threading state, none of which depends on the codec, and
        # it constructs a V2 PHY that we replace immediately below. The
        # throwaway construction is cheap (tone tables and one correlation
        # template) and far safer than duplicating a 100-line __init__ that
        # would then have to be kept in step with the original by hand.
        super().__init__(
            mycall=mycall,
            sample_rate=sample_rate,
            center_freq=center_freq,
            debug=debug,
            phy_version="v2",
            start_200baud=True,
            auto_speedup=auto_speedup,
            ptt_lead_s=ptt_lead_s,
            ptt_tail_s=ptt_tail_s,
            peer_settle_s=peer_settle_s,
            block_s=block_s,
            cal_cache_path=cal_cache_path,
            harq_enabled=harq_enabled,
            harq_max_combines=harq_max_combines,
        )

        # Widen the PHY config to the FEC variant, carrying every value the
        # parent already worked out (tones, squelch, AUTO-CAL, cs_repeat,
        # HARQ) so the two modes stay identical everywhere except the
        # decoder.
        base = dataclasses.asdict(self._phy.config)
        cfg = WinTORFecPhyConfig(
            **base,
            fec_list_size=int(fec_list_size),
            fec_sps_candidates=int(fec_sps_candidates),
            fec_rice_weight=float(fec_rice_weight),
            fec_fade_window=int(fec_fade_window),
            fec_verbose_decode=bool(debug),
        )

        codec = WinTORFecCodec(mycall=mycall)
        self._phy = WinTORFecPhy(codec, cfg)
        self.codec = codec
        self.phy_version = "fec"
        # v66: the piggyback link, same as plain WinTOR. It is PHY-agnostic,
        # so the forward-error-corrected PHY drives it unchanged and the
        # turn-taking deadlock is gone here too. NOT wire-compatible with
        # earlier WinTOR-FEC.
        from wintor_link import WinTORLink
        self.runner = WinTORLink(
            self._phy, codec,
            my_call=mycall,
            baud=200,
            debug=self.debug,
        )

        self._log(
            f"WinTORFecModem ready: K=9 tail-biting rate-1/2, CRC-24, "
            f"list={cfg.fec_list_size} sps_cand={cfg.fec_sps_candidates} "
            f"rice_w={cfg.fec_rice_weight:.2f} "
            f"payload={FEC_DATA_BYTES_200} B/frame @200 baud"
        )

    # ── FEC tuning (GUI Setup panel) ───────────────────────────────────────

    def set_fec_list_size(self, n: int) -> None:
        """Set the decoder's candidate list depth (useful range 8..32).

        Larger lists recover more frames at the cost of decode time, which
        is close to linear in the list size. Measured at Eb/N0 = 0 dB:
        8 -> 61 %, 16 -> 67 %, 32 -> 72 % of frames, at 28 / 44 / 80 ms.
        """
        with self._runner_lock:
            self._phy.config.fec_list_size = max(1, int(n))
            self._phy.apply_fec_config()
        self._log(f"FEC list size = {self._phy.config.fec_list_size}")

    def set_fec_sps_candidates(self, n: int) -> None:
        """Set how many symbol-timing hypotheses get a full list decode.

        Each one costs a complete decode, so this multiplies CPU directly.
        Raise it if the debug log shows frames failing while the reported
        timing score is close between candidates.
        """
        with self._runner_lock:
            self._phy.config.fec_sps_candidates = max(1, int(n))
        self._log(f"FEC sps candidates = {self._phy.config.fec_sps_candidates}")

    def set_fec_rice_weight(self, w: float) -> None:
        """Blend the fading model: 0.0 = Rayleigh, 1.0 = strong Rice.

        Rayleigh (the default) suits a multi-hop ionospheric path with no
        dominant ray. Move toward 1.0 on a short single-hop or ground-wave
        path where one stable ray dominates.
        """
        with self._runner_lock:
            self._phy.config.fec_rice_weight = min(1.0, max(0.0, float(w)))
        self._log(f"FEC Rice weight = {self._phy.config.fec_rice_weight:.2f}")

    def set_fec_fade_window(self, n: int) -> None:
        """Symbols averaged when estimating the local fade level."""
        with self._runner_lock:
            self._phy.config.fec_fade_window = max(1, int(n))
        self._log(f"FEC fade window = {self._phy.config.fec_fade_window} symbols")

    def fec_stats(self) -> dict:
        """Snapshot of the current FEC settings, for the GUI and the log."""
        cfg = self._phy.config
        return {
            "code": "tail-biting K=9 rate-1/2 (561,753)",
            "crc_bits": 24,
            "list_size": int(getattr(cfg, "fec_list_size", 16)),
            "sps_candidates": int(getattr(cfg, "fec_sps_candidates", 3)),
            "rice_weight": float(getattr(cfg, "fec_rice_weight", 0.0)),
            "fade_window": int(getattr(cfg, "fec_fade_window", 8)),
            "payload_bytes_per_frame": FEC_DATA_BYTES_200,
        }


def _demo() -> None:
    """Runnable check: `python wintorfec_modem.py`.

    Builds the modem the way RadioTerminal does and verifies that the swap
    of codec, PHY and runner actually took, that the object still presents
    the full WinTORModem API the GUI calls, and that a connect attempt
    produces a real 200-baud call-sync burst.
    """
    import numpy as np

    modem = WinTORFecModem(mycall="LA1XXX", sample_rate=48000, debug=False)

    # The swapped objects must be the FEC variants, driven by the v66
    # piggyback link, and PHY and link must share ONE codec instance --
    # two codecs would mean the PHY decoding against different settings
    # than the link encodes with.
    from wintor_link import WinTORLink
    assert isinstance(modem._phy, WinTORFecPhy), type(modem._phy)
    assert isinstance(modem.runner, WinTORLink), type(modem.runner)
    assert isinstance(modem.codec, WinTORFecCodec), type(modem.codec)
    assert modem.runner.codec is modem.codec
    assert modem._phy.codec is modem.codec
    assert modem.phy_version == "fec"

    # The GUI drives both WinTOR modes through the same API surface.
    for name in (
        "connect", "disconnect", "cancel", "queue_text", "step",
        "feed_audio_block", "pop_tx_burst", "set_sync_callback",
        "set_rx_callback", "set_link_callback", "set_dbg_callback",
    ):
        assert callable(getattr(modem, name, None)), f"missing API: {name}"

    # Payload capacity must follow the FEC codec, not WinTOR's 20 bytes.
    # Getting this wrong silently drops 12 of every 20 bytes of user text.
    # The link MEASURES it (cap property) rather than assuming.
    assert modem.runner.cap == FEC_DATA_BYTES_200, modem.runner.cap

    # v83: HARQ chase combining defaults ON, and the piggyback link is the
    # code that actually runs it (soft re-decode via decode_frame_llr).
    assert modem._phy.config.harq_enabled, "HARQ should default ON"
    assert modem.runner._harq_active(), "link HARQ path should be active"

    # Connecting must emit a CONN control frame at 200 baud, long enough to
    # hold a full 24-byte frame plus its preamble and sync word.
    modem.runner.connect("LA1BBB")
    info = modem.runner.step()
    audio = modem.runner.drain_tx()
    assert info.tx_kind == "frame", info.tx_kind
    expected = modem._phy.sync_header_samples_200 + 192 * modem._phy._tones_200.sps
    assert audio.size >= expected, (audio.size, expected)
    assert float(np.max(np.abs(audio))) > 0.1, "CONN burst is silent"

    stats = modem.fec_stats()
    print(f"code={stats['code']} CRC={stats['crc_bits']} bits "
          f"list={stats['list_size']} payload={stats['payload_bytes_per_frame']} B/frame")
    print(f"call-sync burst: {audio.size} samples "
          f"({audio.size / modem.sample_rate:.2f} s) at 200 baud")
    print("wintorfec_modem self-check OK")


if __name__ == "__main__":
    _demo()
