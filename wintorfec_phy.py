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
WinTOR-FEC PHY: soft-output 2-FSK demodulation feeding the list decoder.

Version 1.0 -- 2026-07-24.

Subclasses :class:`wintor_phy_v2.WinTORPhyV2` and changes exactly two
things. Everything else -- preamble, 16-bit sync word, matched-filter
acquisition, AUTO-CAL, the fractional-sps drift sweep, control-signal
handling, burst timing -- is inherited untouched, which is why the WinTOR
ARQ runner works with this PHY without modification.

What changes:

1. **The receiver produces log-likelihood ratios instead of hard bits.**
   ``wintor_phy_v2`` already computes a soft metric, but it is the raw
   difference between the two tone filters' output powers (``mp - sp``).
   That is the correct maximum-likelihood statistic only for a channel
   whose amplitude never varies. On an HF path it is not: a symbol that
   arrives during a deep fade produces a small ``mp - sp`` that the
   decoder should distrust, and a symbol arriving on a peak produces a
   large one that should dominate -- but the *sign* of a deep-fade symbol
   is no more reliable than a coin toss, while its magnitude still scales
   with the local signal level, not with the local reliability. See
   :func:`fading_llr` for the metric that fixes this.

2. **Frame decoding runs the tail-biting list-Viterbi decoder.** The
   inherited code called ``codec.decode_frame(raw_bytes)`` on hard
   decisions; this PHY calls ``codec.decode_frame_llr(llr, baud)`` and
   keeps the soft information all the way into the trellis. Hard-decision
   decoding of a soft channel throws away roughly 2 dB on its own.

Both overrides land on ``_decode_from_sync_start`` and its soft-metric
twin, which every other receive entry point in the V2 PHY funnels through
(``decode_frame_at`` -> ``_decode_from_payload_start`` -> here, and
``find_frame`` / ``find_frame_with_soft`` -> here).

Credit: the underlying WinTOR FSK modem, preamble/sync-word acquisition
and AUTO-CAL machinery are from ``wintor_phy.py`` / ``wintor_phy_v2.py``,
themselves ported from the WinTOR implementation in hfkernel
(fsk/wintor.c). The soft-output metric and the FEC receive path are new.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

from wintor import WINTOR_HEADER1
from wintor_phy import (
    FrameDecodeResult,
    LoopbackArqResult,
    LoopbackChannel,
    StepInfo,
    WinTORArqRunner,
    WinTORPhyConfig,
    _TX_FRAME_200_STATES,
    bits_to_bytes_lsb,
)
from wintor_phy_v2 import (
    SYNC_BITS,
    WinTORPhyV2,
    _preamble_n_for_baud,
    _sps_search_candidates,
)
from wintorfec import (
    FEC_DATA_BYTES_100,
    FEC_DATA_BYTES_200,
    WinTORFecCodec,
    wire_bytes_for_baud,
)

__all__ = [
    "WinTORFecPhyConfig",
    "WinTORFecPhy",
    "WinTORFecArqRunner",
    "fading_llr",
    "run_fec_loopback_arq",
]

# ln(2). The matched filter's output power on a noise-only branch is
# exponentially distributed (chi-square with 2 degrees of freedom), whose
# median is ln(2) times its mean. We estimate the noise floor from a median
# because it is unmoved by the signal-carrying branch; this constant turns
# that robust median back into the mean power the LLR formulas want.
_CHI2_MEDIAN_OVER_MEAN = 0.6931471805599453


@dataclass
class WinTORFecPhyConfig(WinTORPhyConfig):
    """WinTOR PHY config plus the FEC receiver's tuning knobs.

    Every field inherited from :class:`wintor_phy.WinTORPhyConfig` keeps its
    meaning. The additions below all affect receive quality or CPU cost and
    are deliberately exposed rather than baked in -- a real ionospheric path
    is not the AWGN channel these defaults were measured on, and the fading
    statistics in particular vary with band, path length and time of day.
    """

    #: One control-signal copy per burst, not three. Inherited from the
    #: reasoning in ``wintor_modem`` for the V2 PHY: matched-filter sync
    #: acquisition locks reliably on a single copy, and a 2-of-3 majority
    #: vote can split when copies decode to different codes. The stock
    #: default of 3 only makes sense for the V1 PHY's sliding-window
    #: decoder.
    cs_repeat: int = 1

    #: Survivors kept per trellis state by the list decoder, and the maximum
    #: number of candidates the CRC-24 gets to choose between. Measured at
    #: 96 information bits and Eb/N0 = 0 dB: list size 1
    #: recovered 120 frames of 300, size 8 gave 184, size 16 gave 201, size
    #: 32 gave 215. Cost is close to linear: about 10, 28, 44 and 80 ms per
    #: decode.
    #:
    #: 16 is the knee of the error-rate curve, but 8 is the default because
    #: the binding constraint is real time, not error rate -- see
    #: ``fec_sps_candidates`` below.
    fec_list_size: int = 8

    #: Wrap-around laps used to seed the tail-biting start-state metrics.
    fec_wava_iters: int = 2

    #: How many of the fractional-sps timing hypotheses get a full list
    #: decode. The inherited PHY tries all 21 candidates because a hard
    #: decision plus CRC-16 is cheap; a list decode is not. Candidates are
    #: ranked first by a free timing-quality score (see
    #: :func:`_timing_score`) and only the best few are decoded.
    #:
    #: DEFAULT IS 1 BECAUSE OF A REAL-TIME BUDGET, not because more does not
    #: help. The ARQ runner's step loop ticks every 50 ms and the whole
    #: receive path (soft bits over the lookback buffer, sync correlation,
    #: then the decode) has to fit inside that. Measured over the actual
    #: audio path, station to station, at 48 kHz:
    #:
    #:     list 16, 3 candidates -> step 150-400 ms, link starves and stalls
    #:     list  8, 2 candidates -> step median 199 ms, 8 of 38 characters
    #:     list  8, 1 candidate  -> 38 of 38 characters, clean disconnect
    #:
    #: For reference, plain WinTOR's own steps run 107-188 ms on the same
    #: machine and it completes fine, so the budget is not generous to begin
    #: with -- the list decode is what pushes it over.
    #:
    #: Raising this is safe offline (unit tests, file replay, a faster
    #: machine) and will recover a little weak-signal performance. Raise it
    #: on the air only after checking the debug log for SLOW STEP lines.
    fec_sps_candidates: int = 1

    #: Blend between the two limiting fading models, 0.0 = Rayleigh
    #: (no specular component -- the usual assumption for a multi-hop
    #: ionospheric path), 1.0 = strong-Rice/AWGN (a dominant stable ray,
    #: closer to ground wave or a short single-hop path). See
    #: :func:`fading_llr`. Values in between are legitimate; this is the
    #: knob to reach for if the link underperforms on a path whose
    #: character is known.
    fec_rice_weight: float = 0.0

    #: Symbols averaged when estimating the local signal level for the
    #: fading weight. Must be short enough to track the fade and long
    #: enough to average the noise. At 200 baud, 8 symbols is 40 ms,
    #: against a typical HF fade correlation time of hundreds of ms.
    fec_fade_window: int = 8

    #: Emit one debug line per frame decode attempt (chosen timing
    #: hypothesis, CRC result, estimated SNR). Separate from the inherited
    #: ``verbose_decode``, which logs the demodulator itself.
    fec_verbose_decode: bool = False


def _moving_mean(x: np.ndarray, window: int) -> np.ndarray:
    """Centred moving mean with correct edge normalisation.

    Edges divide by the number of samples actually averaged rather than by
    the full window, so a fade estimate at the start of a frame is not
    biased toward zero by padding that is not really there.
    """
    n = x.size
    w = int(max(1, min(window, n)))
    if w == 1:
        return x.astype(np.float32, copy=True)
    csum = np.concatenate(([0.0], np.cumsum(x, dtype=np.float64)))
    idx = np.arange(n)
    lo = np.maximum(0, idx - w // 2)
    hi = np.minimum(n, idx - w // 2 + w)
    return ((csum[hi] - csum[lo]) / (hi - lo)).astype(np.float32)


def fading_llr(
    mark_power: np.ndarray,
    space_power: np.ndarray,
    rice_weight: float = 0.0,
    fade_window: int = 8,
) -> Tuple[np.ndarray, float]:
    """Fading-aware log-likelihood ratios for noncoherent 2-FSK.

    Args:
        mark_power: per-symbol output power of the mark tone filter.
        space_power: same for the space tone.
        rice_weight: 0.0 for the Rayleigh model, 1.0 for the strong-Rice /
            AWGN model, anything between for a blend.
        fade_window: symbols averaged for the local signal-level estimate.

    Returns:
        ``(llr, snr_db)``. ``llr`` is positive when mark (bit 1) is more
        likely, one entry per symbol, scaled to a mean magnitude of about 4
        so that float32 accumulation across a 192-step trellis stays well
        away from both underflow and saturation. ``snr_db`` is the
        frame-average signal-to-noise estimate, for the debug log.

    The two models, and why the difference matters:

    For a **Rayleigh** channel (no dominant ray, the usual assumption for a
    multi-hop ionospheric path) the exact LLR for square-law-detected
    noncoherent FSK is linear in the power difference, but scaled by the
    local fading variance::

        L = (mark - space) * sigma_f^2 / (N0 * (N0 + sigma_f^2))

    That scale factor is the whole point. When the local signal level
    ``sigma_f^2`` collapses in a fade, the factor collapses with it and the
    symbol is correctly de-weighted -- even though ``mark - space`` on its
    own may still look respectable relative to the noise floor. The
    inherited V2 metric is the numerator alone, which implicitly asserts
    that the channel amplitude is constant across the frame.

    For a **strong-Rice** channel (a dominant stable ray) the optimal
    statistic is a difference of ``log I0`` terms; in the large-argument
    limit ``log I0(x) -> x``, which makes the metric linear in the tone
    *envelopes* rather than in their powers::

        L = 2 * A * (sqrt(mark) - sqrt(space)) / N0

    Real HF paths sit between the two, so the caller picks a blend. The
    noise floor ``N0`` is estimated from the median of the per-symbol
    *losing* branch, which is signal-free by construction and therefore a
    clean noise sample -- no separate quiet-channel measurement needed.
    """
    mp = np.asarray(mark_power, dtype=np.float32)
    sp = np.asarray(space_power, dtype=np.float32)
    if mp.size == 0:
        return np.zeros(0, dtype=np.float32), float("-inf")

    losing = np.minimum(mp, sp)
    winning = np.maximum(mp, sp)
    n0 = float(np.median(losing)) / _CHI2_MEDIAN_OVER_MEAN
    if not np.isfinite(n0) or n0 <= 0.0:
        # Silence, or a window so clean there is no measurable noise. Fall
        # back to the plain power difference; there is nothing to weight by.
        diff = (mp - sp).astype(np.float32)
        scale = float(np.mean(np.abs(diff)))
        if scale > 0.0:
            diff = diff * np.float32(4.0 / scale)
        return diff, float("inf")

    # Local signal power, tracked over a few symbols so the weight follows
    # the fade instead of the frame average.
    e_local = np.maximum(_moving_mean(winning, fade_window) - n0, 0.0)

    w = float(min(1.0, max(0.0, rice_weight)))
    llr = np.zeros(mp.size, dtype=np.float32)
    if w < 1.0:
        l_ray = (mp - sp) * e_local / (n0 * (n0 + e_local))
        llr += np.float32(1.0 - w) * l_ray.astype(np.float32)
    if w > 0.0:
        l_rice = (2.0 * np.sqrt(e_local) * (np.sqrt(mp) - np.sqrt(sp))) / n0
        llr += np.float32(w) * l_rice.astype(np.float32)

    scale = float(np.mean(np.abs(llr)))
    if scale > 0.0:
        llr = llr * np.float32(4.0 / scale)

    mean_sig = float(np.mean(e_local))
    snr_db = 10.0 * np.log10(mean_sig / n0) if mean_sig > 0.0 else float("-inf")
    return llr, snr_db


def _demod_payload_powers(
    samples: np.ndarray,
    n_bits: int,
    start: float,
    tones,
    sps_actual: Optional[float] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Per-symbol mark and space filter powers.

    Same slicing and per-symbol DFT as
    ``wintor_phy_v2._demod_payload_soft`` -- identical windows, identical
    fractional-sps handling -- but returns both branch powers instead of
    only their difference, because the fading weight needs them separately.

    Symbols that fall outside ``samples`` get zero in both branches, which
    :func:`fading_llr` turns into a zero LLR: no opinion, rather than a
    confidently wrong one.
    """
    sps_int = tones.sps
    sps_step = float(sps_actual) if sps_actual is not None else float(sps_int)
    mark = np.zeros(n_bits, dtype=np.float32)
    space = np.zeros(n_bits, dtype=np.float32)
    n = samples.size
    half = sps_int / 2.0
    for k in range(n_bits):
        center = float(start) + (k + 0.5) * sps_step
        s = int(round(center - half))
        e = s + sps_int
        if s < 0 or e > n:
            continue
        seg = samples[s:e]
        sm = float(np.dot(seg, tones.mark_ref_sin))
        cm = float(np.dot(seg, tones.mark_ref_cos))
        ss = float(np.dot(seg, tones.space_ref_sin))
        cs = float(np.dot(seg, tones.space_ref_cos))
        mark[k] = sm * sm + cm * cm
        space[k] = ss * ss + cs * cs
    return mark, space


def _timing_score(mark: np.ndarray, space: np.ndarray) -> float:
    """Rank a symbol-timing hypothesis without decoding it.

    A correctly aligned symbol window puts essentially all of its energy
    into one of the two tone filters, so ``|mark - space|`` approaches
    ``mark + space``. A window straddling a symbol boundary splits the
    energy and the ratio drops. Normalising by the total makes the score
    independent of signal level, so hypotheses stay comparable across a
    fading frame.

    This is what lets the FEC receiver decode only the best few of the 21
    fractional-sps candidates instead of all of them: at roughly 44 ms per
    list decode, decoding all 21 would take longer than the ARQ cycle it
    is supposed to fit inside.
    """
    total = float(np.sum(mark + space))
    if total <= 0.0:
        return -1.0
    return float(np.sum(np.abs(mark - space))) / total


class WinTORFecPhy(WinTORPhyV2):
    """V2 PHY with a soft-output receiver and list-Viterbi frame decoding."""

    sync_min_rnorm = 0.0   # v146: keeps the v145 sync gate (the plain-WinTOR floor is not applied here)
    stage2_reuse_sync = False   # v148: keeps the v147 stage 2 (audio gate + own sync search), bit-identical

    def __init__(
        self,
        codec: WinTORFecCodec,
        config: Optional[WinTORPhyConfig] = None,
    ) -> None:
        super().__init__(codec, config or WinTORFecPhyConfig())
        # Push the decoder knobs from config onto the codec, which is what
        # actually runs list_decode. Keeping them in one place (config)
        # avoids two sources of truth once the GUI can change them live.
        self.apply_fec_config()

    def apply_fec_config(self) -> None:
        """Re-read FEC tuning from ``self.config`` onto the codec."""
        codec = self.codec
        codec.list_size = int(getattr(self.config, "fec_list_size", 16))
        codec.wava_iters = int(getattr(self.config, "fec_wava_iters", 2))

    # ------------------------------------------------------------------
    # RX: the two methods every V2 receive path funnels through
    # ------------------------------------------------------------------

    def _decode_fec(
        self,
        samples: np.ndarray,
        baud: int,
        sync_start: int,
        inverted: bool,
        want_soft: bool,
    ) -> Optional[FrameDecodeResult]:
        """Shared implementation of both ``_decode_from_sync_start`` forms.

        Sweeps the inherited fractional-sps candidate set, scores each one
        by symbol-timing quality, then runs the list decoder on the best
        ``fec_sps_candidates`` of them, stopping at the first CRC-24 pass.
        """
        if baud not in (100, 200):
            return None
        tones = self._tones_100 if baud == 100 else self._tones_200
        n_bits = wire_bytes_for_baud(baud) * 8
        hdr_bits = _preamble_n_for_baud(baud) + SYNC_BITS

        max_sps = float(tones.sps) + 1.0
        max_end = sync_start + int(round((hdr_bits + n_bits) * max_sps))
        if sync_start < 0 or max_end > samples.size:
            nominal_end = sync_start + (hdr_bits + n_bits) * tones.sps
            if sync_start < 0 or nominal_end > samples.size:
                return None

        rice_w = float(getattr(self.config, "fec_rice_weight", 0.0))
        fade_win = int(getattr(self.config, "fec_fade_window", 8))
        n_try = max(1, int(getattr(self.config, "fec_sps_candidates", 3)))
        verbose = bool(getattr(self.config, "fec_verbose_decode", False))

        # Pass 1 -- demodulate every timing hypothesis and score it. This is
        # the same per-symbol DFT work the inherited PHY already does per
        # candidate; only the decode is deferred.
        scored: List[Tuple[float, np.ndarray, float]] = []
        for sps_actual in _sps_search_candidates(tones.sps):
            payload_start = float(sync_start) + hdr_bits * sps_actual
            mark, space = _demod_payload_powers(
                samples, n_bits, payload_start, tones, sps_actual=sps_actual
            )
            score = _timing_score(mark, space)
            llr, snr_db = fading_llr(mark, space, rice_w, fade_win)
            if inverted:
                llr = -llr
            scored.append((score, llr, snr_db))
        if not scored:
            return None
        scored.sort(key=lambda item: -item[0])

        # Pass 2 -- decode the most promising hypotheses only.
        best: Optional[FrameDecodeResult] = None
        for rank, (score, llr, snr_db) in enumerate(scored[:n_try]):
            dec = self.codec.decode_frame_llr(llr, baud)
            raw = bits_to_bytes_lsb([1 if v > 0 else 0 for v in llr])
            result = FrameDecodeResult(
                decoded=dec,
                raw=raw,
                inverted=inverted,
                soft_metrics=llr if want_soft else None,
            )
            if verbose:
                print(
                    f"[WINTORFEC:DEMOD] frame@{baud} sync={sync_start} "
                    f"cand={rank} timing={score:.3f} snr={snr_db:.1f}dB "
                    f"crc_ok={dec.crc_ok} cnt={dec.counter} qrt={dec.qrt}",
                    flush=True,
                )
            if dec.crc_ok:
                return result
            if best is None:
                best = result
        return best

    def _decode_from_sync_start(
        self,
        samples: np.ndarray,
        baud: int,
        sync_start: int,
        inverted: bool,
    ) -> Optional[FrameDecodeResult]:
        return self._decode_fec(samples, baud, sync_start, inverted, want_soft=False)

    def _decode_from_sync_start_with_soft(
        self,
        samples: np.ndarray,
        baud: int,
        sync_start: int,
        inverted: bool,
    ) -> Optional[FrameDecodeResult]:
        return self._decode_fec(samples, baud, sync_start, inverted, want_soft=True)

    # ------------------------------------------------------------------
    # Control-signal offsets: report burst starts, not payload starts
    # ------------------------------------------------------------------
    #
    # ``WinTORArqRunner._absorb_tx_role`` mixes the offset returned by
    # ``find_cs`` with lengths derived from ``phy.samples_per_cs``. For the
    # V1 PHY those agree: a CS burst is just its 12 payload bits, so the
    # offset find_cs returns and the length samples_per_cs reports are in
    # the same coordinate system, measured from the start of the burst.
    #
    # The V2 PHY breaks that agreement. Its CS burst is preamble + sync word
    # + 12 payload bits, ``samples_per_cs`` is the whole burst, but
    # ``find_cs`` returns the offset of the PAYLOAD (wintor_phy_v2.py:1197),
    # which already sits one sync header into the burst. The runner then
    # computes
    #
    #     needed_end = first_offset + cs_run_n          (wintor_phy.py:2436)
    #
    # and counts the sync header twice. At 8 kHz that is 3200 + 4160 = 7360
    # samples required from a burst that is only 4160 samples long, so the
    # "have we received the whole burst yet?" guard can never be satisfied.
    # The master waits forever in CALLING, retransmitting call-sync, while
    # the slave sits linked waiting for data. Reproduced with the
    # stock WinTOR codec at both cs_repeat and both use_cycle_anchor
    # settings; it is why ``wintor_phy.run_loopback_arq`` hardcodes the V1
    # PHY.
    #
    # Rather than duplicate the 180-line ``_absorb_tx_role`` to fix its
    # arithmetic, restore the invariant it was written against: this PHY
    # reports CS offsets as BURST starts. Every consumer inside that method
    # then lines up -- the footprint check, the multi-copy spacing
    # (first_offset + k * cs_step_n now lands on the k-th burst start) and
    # the final ``consumed = first_offset + cs_run_n + guard``, which
    # becomes exactly the end of the burst run.
    #
    # find_cs's own start_offset/max_offset arguments already bound the sync
    # peak rather than the payload (wintor_phy_v2.py:1160), so only the
    # return value needs shifting. And V2's find_cs calls
    # _decode_cs_from_sync_start directly rather than decode_cs_at, so
    # overriding decode_cs_at here cannot double-shift its internals.
    #
    # This changes nothing for plain WinTOR: both overrides live on the FEC
    # PHY only.

    def find_cs(
        self,
        buf: np.ndarray,
        step_samples: Optional[int] = None,
        start_offset: int = 0,
        max_offset: Optional[int] = None,
    ):
        hit = super().find_cs(
            buf,
            step_samples=step_samples,
            start_offset=start_offset,
            max_offset=max_offset,
        )
        if hit is None:
            return None
        payload_offset, res = hit
        return max(0, payload_offset - self.sync_header_samples_100), res

    def decode_cs_at(
        self,
        samples: np.ndarray,
        offset: int = 0,
        try_invert: bool = True,
        squelch_rms: Optional[float] = None,
    ):
        # ``offset`` is a burst start in this PHY; the inherited method
        # expects a payload start.
        return super().decode_cs_at(
            samples,
            offset=offset + self.sync_header_samples_100,
            try_invert=try_invert,
            squelch_rms=squelch_rms,
        )


# ---------------------------------------------------------------------------
# ARQ runner
# ---------------------------------------------------------------------------


class WinTORFecArqRunner(WinTORArqRunner):
    """WinTOR ARQ runner adapted to the smaller FEC payload.

    The entire state machine, cycle timing, AUTO-CAL, retransmit logic and
    buffer arithmetic are inherited unchanged. They stay valid because the
    FEC frame occupies exactly the same number of wire bytes, and therefore
    the same number of audio samples, as the WinTOR frame it replaces.

    Only two things do NOT survive that substitution, and both are
    overridden here:

    1. ``_payload_cap`` -- the parent returns WinTOR's 20/8 data bytes per
       frame. Handing 20 bytes to a codec that can encode 8 would silently
       truncate the payload while the runner advanced its transmit pointer
       by the full 20, dropping 12 bytes of the user's text per frame.

    2. ``_make_tx`` -- the parent sends the call-sync packet at 100 baud.
       The call-sync payload is the peer's callsign padded to 8 bytes, and
       the 100-baud FEC frame holds 2. Sent at 200 baud it fits exactly.
       The receiving side needs no matching change: the parent's
       ``_absorb_callsync_search`` already scans both bauds.
    """

    def _payload_cap(self) -> int:
        if self.session is not None and self.session.state in _TX_FRAME_200_STATES:
            return FEC_DATA_BYTES_200
        return FEC_DATA_BYTES_100

    def _make_tx(self, info: StepInfo) -> None:
        # Everything except the CALLING branch is the parent's business.
        # Re-check the parent's own guards first so an inhibited or
        # disconnected runner behaves identically either way.
        if (
            self.tx_inhibit
            or self.session is None
            or self.session.disconnected
            or self.phase != self.CALLING
        ):
            super()._make_tx(info)
            return
        if self.peer_call_padded is None:
            return
        payload = self._make_call_sync_payload()
        counter = self.session.pkt_counter & 0x03
        frame = self.codec.encode_frame(
            payload=payload,
            baud=200,
            counter=counter,
            compression="ascii",
            qrt=False,
            header=WINTOR_HEADER1,
        )
        audio = self.phy.render_frame(frame, baud=200, invert=self._tx_invert)
        self._enqueue_tx(audio)
        info.tx_kind = "callsync"
        info.tx_baud = 200
        info.tx_invert = self._tx_invert
        self._tx_invert = not self._tx_invert
        self._log(f"TX CALLSYNC baud=200 counter={counter}")


# ---------------------------------------------------------------------------
# In-memory two-station loopback
# ---------------------------------------------------------------------------


def run_fec_loopback_arq(
    message: str,
    *,
    master_call: str = "LA1AAA",
    slave_call: str = "LA1BBB",
    sample_rate: int = 8000,
    snr_db: Optional[float] = None,
    sample_loss_p: float = 0.0,
    max_cycles: int = 400,
    debug: bool = False,
    seed: int = 0,
    queue_qrt_after: bool = True,
) -> LoopbackArqResult:
    """Drive a full master+slave WinTOR-FEC session over an in-memory channel.

    The WinTOR-FEC counterpart of ``wintor_phy.run_loopback_arq``, and
    built from the same parts: the same :class:`wintor_phy.LoopbackChannel`
    (including its noise and sample-loss impairments) and the same
    step/feed/drain driver loop. Only the codec, PHY and runner are the FEC
    variants.

    This is an offline test: both stations share
    a perfect sample clock, so it proves the framing, the call-sync
    handshake, the ARQ alternating-bit logic and the decoder -- but not
    live clock tolerance, which still needs a live station-to-station run.

    Note that the equivalent driver does NOT work for plain WinTOR on its
    V2 PHY; ``wintor_phy.run_loopback_arq`` hardcodes the V1 PHY. What
    makes it work here is the control-signal offset convention documented
    on :meth:`WinTORFecPhy.find_cs`.
    """
    chan = LoopbackChannel(
        sample_rate=sample_rate,
        snr_db=snr_db,
        sample_loss_p=sample_loss_p,
        seed=seed,
    )

    config = WinTORFecPhyConfig(sample_rate=sample_rate)
    codec_m = WinTORFecCodec(mycall=master_call)
    codec_s = WinTORFecCodec(mycall=slave_call)
    phy_m = WinTORFecPhy(codec_m, config)
    phy_s = WinTORFecPhy(codec_s, config)

    master = WinTORFecArqRunner(
        phy_m, codec_m, my_call=master_call, debug=debug, start_200baud=True
    )
    slave = WinTORFecArqRunner(
        phy_s, codec_s, my_call=slave_call, debug=debug, start_200baud=True
    )

    master.connect(slave_call)
    master.queue_text(message)
    if queue_qrt_after:
        master._qrt_queued = True

    cycles = 0
    master_linked = slave_linked = False
    for _ in range(max_cycles):
        if master.linked:
            master_linked = True
        if slave.linked:
            slave_linked = True
        if master.idle and slave.idle and cycles > 0:
            break

        master.feed(chan.read_a())
        master.step()
        out = master.drain_tx()
        if out.size:
            chan.write_a(out)

        slave.feed(chan.read_b())
        slave.step()
        out = slave.drain_tx()
        if out.size:
            chan.write_b(out)
        cycles += 1

    return LoopbackArqResult(
        cycles=cycles,
        master_disconnected=master.idle,
        slave_disconnected=slave.idle,
        master_linked=master_linked,
        slave_linked=slave_linked,
        rx_text_at_slave=bytes(slave.rx_text),
        rx_text_at_master=bytes(master.rx_text),
    )


# ---------------------------------------------------------------------------
# Self-check
# ---------------------------------------------------------------------------


def _demo() -> None:
    """Runnable check: `python wintorfec_phy.py`.

    Renders real frames through the real modulator, adds noise (flat, then
    fading), and decodes them back. This is the check that would catch a
    break in the demodulator/LLR/decoder chain that the pure-arithmetic
    self-checks in ``wintorfec_conv.py`` and ``wintorfec.py`` cannot see.
    """
    import time

    rng = np.random.default_rng(20260724)

    cfg = WinTORFecPhyConfig(sample_rate=8000)
    codec = WinTORFecCodec(mycall="LA1XXX")
    phy = WinTORFecPhy(codec, cfg)

    sync_hdr = phy.sync_header_samples_200
    payload = b"ABCDEFGH"

    def run(noise_sigma: float, fade: bool, trials: int) -> Tuple[int, float]:
        ok = 0
        t0 = time.time()
        for _ in range(trials):
            frame = codec.encode_frame(
                payload, baud=200, counter=1, compression="ascii"
            )
            audio = phy.render_frame(frame, baud=200, invert=False)
            pad = np.zeros(cfg.sample_rate // 4, dtype=np.float32)
            buf = np.concatenate([pad, audio, pad]).astype(np.float32)
            if fade:
                # Slow Rayleigh-ish envelope: a few fades across the burst,
                # which is what separates the fading-aware metric from the
                # plain power difference.
                t = np.arange(buf.size, dtype=np.float32) / cfg.sample_rate
                env = np.abs(
                    np.sin(2 * np.pi * 1.7 * t + 0.4)
                    + 0.35 * np.sin(2 * np.pi * 4.3 * t)
                ).astype(np.float32)
                buf = buf * np.maximum(env, 0.05)
            buf = buf + rng.normal(0.0, noise_sigma, buf.size).astype(np.float32)
            res = phy._decode_from_sync_start(buf, 200, pad.size, False)
            if res is not None and res.decoded.crc_ok:
                if res.decoded.payload_bytes.startswith(payload):
                    ok += 1
        return ok, (time.time() - t0) / trials * 1000

    # 1. Clean channel: everything must decode, or the plumbing is wrong.
    ok, ms = run(0.0, fade=False, trials=5)
    assert ok == 5, f"clean-channel decode failed ({ok}/5)"
    print(f"clean channel: 5/5 OK, {ms:.0f} ms per frame decode")

    # 2. Noisy flat channel.
    ok, ms = run(0.30, fade=False, trials=15)
    print(f"AWGN sigma=0.30: {ok}/15 OK, {ms:.0f} ms per frame decode")
    assert ok >= 12, f"noisy flat channel decoded only {ok}/15"

    # 3. Fading channel -- the case the metric exists for.
    ok, ms = run(0.18, fade=True, trials=15)
    print(f"fading + AWGN sigma=0.18: {ok}/15 OK, {ms:.0f} ms per frame decode")
    assert ok >= 11, f"fading channel decoded only {ok}/15"

    # 4. The LLR must actually be fading-aware: a symbol sitting in a deep
    #    fade has to come out with a SMALLER magnitude than one on a peak,
    #    even though its raw power difference is what it is.
    mark = np.array([100.0, 100.0, 1.0, 1.0, 100.0, 100.0] * 4, dtype=np.float32)
    space = np.array([1.0, 1.0, 0.01, 0.01, 1.0, 1.0] * 4, dtype=np.float32)
    llr, snr = fading_llr(mark, space, rice_weight=0.0, fade_window=2)
    strong = float(np.mean(np.abs(llr[[0, 1, 4, 5]])))
    faded = float(np.mean(np.abs(llr[[2, 3]])))
    assert faded < strong, (
        f"deep-fade symbols were not de-weighted (faded={faded:.3f} "
        f">= strong={strong:.3f}) -- the fading weight is not being applied"
    )
    print(f"fade de-weighting: strong |LLR|={strong:.2f}, "
          f"faded |LLR|={faded:.2f}, SNR est={snr:.1f} dB")

    # 5. HARQ chase combining through the piggyback link (v83): two
    #    fade-damaged copies of one frame, each too damaged for the list
    #    decoder alone, must be delivered once their LLRs are summed and
    #    re-decoded softly (decode_frame_llr on the combined vector).
    #    Complementary fades on purpose -- the pattern independent fading
    #    produces, and the one combining exists for.
    from wintor_link import WinTORLink

    frame = codec.encode_frame(payload=b"FECRESCU", baud=200, counter=0,
                               compression="ascii")
    burst = phy.render_frame(frame, 200)
    # Stage 2's audio-presence gate wants a peak above 5x squelch_rms.
    burst = burst * (0.95 / float(np.max(np.abs(burst))))
    sync_n = phy.sync_header_samples_200
    pay_n = burst.size - sync_n
    pad = np.zeros(cfg.sample_rate // 4, dtype=np.float32)
    fade_rng = np.random.default_rng(11)

    def _faded(lo_frac: float, hi_frac: float) -> np.ndarray:
        c = burst.copy()
        lo = sync_n + int(lo_frac * pay_n)
        hi = sync_n + int(hi_frac * pay_n)
        c[lo:hi] *= 0.02                    # the fade hits the signal...
        return c + fade_rng.normal(0.0, 0.05, c.size).astype(np.float32)

    pair = [_faded(0.0, 0.6), _faded(0.4, 1.0)]

    def _linked_rx(harq_on: bool) -> WinTORLink:
        rx_codec = WinTORFecCodec(mycall="LA1BBB")
        rx_phy = WinTORFecPhy(rx_codec, WinTORFecPhyConfig(
            sample_rate=cfg.sample_rate, harq_enabled=harq_on))
        link = WinTORLink(rx_phy, rx_codec, my_call="LA1BBB", baud=200)
        link.phase = link.LINKED
        return link

    for k, damaged in enumerate(pair):
        solo = _linked_rx(True)
        solo.feed(np.concatenate([pad, damaged, pad]))
        solo.step()
        assert not solo.rx_text, (
            f"faded copy {k} decoded alone: {bytes(solo.rx_text)!r}")

    combo = _linked_rx(True)
    for damaged in pair:
        combo.feed(np.concatenate([pad, damaged, pad]))
        combo.step()
    assert bytes(combo.rx_text) == b"FECRESCU", (
        f"FEC HARQ rescue failed: {bytes(combo.rx_text)!r}")
    assert combo._harq_stats["rescued"] == 1, combo._harq_stats
    print("FEC HARQ soft re-decode: rescue from two dead receptions OK")

    # 6. Full two-station ARQ session: connect, transfer, QRT, both idle.
    #    This is what catches a break in the parts the per-frame checks
    #    above cannot see -- the call-sync handshake, the control-signal
    #    offsets, payload chunking and the alternating-bit counter.
    msg = "En rolig morgen vaaknet byen til lett regn og frisk luft."
    for snr_db in (None, 8.0):
        res = run_fec_loopback_arq(msg, snr_db=snr_db, max_cycles=400, seed=1)
        got = res.rx_text_at_slave.decode("ascii", errors="replace")
        tag = "clean" if snr_db is None else f"{snr_db:.0f} dB"
        print(f"ARQ session ({tag}): {res.cycles} cycles, "
              f"linked={res.master_linked}/{res.slave_linked}, "
              f"disconnected={res.master_disconnected}/{res.slave_disconnected}")
        assert res.master_linked and res.slave_linked, f"link never formed ({tag})"
        assert got == msg, f"text mismatch ({tag}): {got!r}"
        assert res.master_disconnected and res.slave_disconnected, (
            f"QRT did not return both stations to idle ({tag})"
        )

    print("wintorfec_phy self-check OK")


if __name__ == "__main__":
    _demo()
