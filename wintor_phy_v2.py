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

"""V2 physical layer: preamble + sync-word + matched-filter frame detection.

Drop-in replacement for ``WinTORPhy`` that prepends a deterministic
preamble + 16-bit sync word to every burst (frame and CS), then uses
matched-filter cross-correlation on the demodulated mark/space energy
difference to find the burst in the RX buffer with sample-precise
alignment.

Wire format (per burst):

    [ PREAMBLE: alternating 0101... at baud, Np bits ]
    [ SYNC:     16-bit pattern SYNC_WORD at baud     ]
    [ PAYLOAD:  the original WINTOR frame (96/192 bits)
                or 12-bit CS, identical to V1          ]

The codec (``wintor.py``) is unchanged: the receiver demods the payload
bits and hands them to ``WinTORCodec.decode_frame`` exactly as before.
What changes is HOW the receiver finds the bit boundary:

V1 - sliding-window CRC-validated brute force over sample offsets,
     ``decode_frame_at`` is called once per sps/4 offset until CRC OK.
     Failure modes:
       * Sample-clock jitter (≥sps/4 random offset variance from audio
         pipeline) causes the open-loop bit slicer to land between symbols
       * CRC-16's 1/65536 false-positive rate accumulates over the many
         offsets searched, producing spurious "decoded" frames in noise
       * No symbol-timing anchor → drift across the 96-192 bit window
         slips by up to a full symbol with realistic radio USB CODEC
         clock offsets

V2 - matched-filter peak detection.
       * The TX-rendered FSK waveform of (preamble + sync) is a known
         signal. We compute the receiver-side "soft-bit" signal
         (mark-energy − space-energy at sample rate) and cross-correlate
         it against the known bipolar bit pattern of preamble + sync.
       * Peak position is sample-precise; the payload starts at a fixed
         number of samples after the sync end.
       * Peak-to-median ratio is the lock criterion → far stronger
         discrimination than CRC-only with vastly lower false-alarm rate
         (16 + Np ≈ 48 effective bits of sync gain at full SNR).
       * Once locked, each payload symbol is sliced at its exact center
         offset, eliminating sub-symbol jitter as a failure mode.

What is unchanged
-----------------

* ``wintor.WinTORCodec`` frame format, CRC, Huffman, ARQ session.
* ``WinTORArqRunner`` state machine and anchor logic.
* TX rendering uses spec mark/space tones (1600/1400 Hz).
* Polarity inversion per frame (WINTOR shift-lag): rendered by XOR-ing
  the FULL bit stream (preamble + sync + payload) with 1. The receiver
  resolves polarity from the sign of the correlation peak.

What changes for callers
------------------------

* ``samples_per_frame`` / ``samples_per_cs`` now include the
  preamble + sync prefix. ``samples_per_cycle`` is unchanged.
* ``config.cs_repeat`` should be set to 1 — the matched-filter detector
  needs only one CS copy, and the existing per-burst preamble already
  provides clean timing acquisition. (If left > 1, V2 still emits
  cs_repeat back-to-back bursts; this just wastes channel time.)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Tuple

import numpy as np

from wintor import WinTORCodec, decode_cs, encode_cs, WINTOR_HEADER1, WINTOR_HEADER2
from wintor_phy import (
    CsDecodeResult,
    FrameDecodeResult,
    FrameSearchHit,
    WinTORPhy,
    WinTORPhyConfig,
    WINTOR_MARK_HZ,
    WINTOR_SPACE_HZ,
    _make_tones,
    _render_bits,
    bits_to_bytes_lsb,
    bytes_to_bits_lsb,
)


# ---------------------------------------------------------------------------
# Wire-format constants
# ---------------------------------------------------------------------------

# Preamble = alternating 0101... at the burst's baud rate. Length chosen so
# the matched-filter has enough integration time to dominate noise even on
# weak signals (16 bits of preamble give ~12 dB of processing gain on its
# own, before the sync word adds another 16 bits of discrimination).
PREAMBLE_BITS_100 = 24    # 0.24 s at 100 baud
PREAMBLE_BITS_200 = 32    # 0.16 s at 200 baud

# Sync word: 16-bit pattern with good aperiodic autocorrelation. Chosen so
# the bit pattern is not a subsequence of common payload bytes (WINTOR
# header 0x55 0xAA = 0101010110101010 has 8 bits of run-length matching
# the preamble; we want sync that breaks that pattern decisively).
# 0xACFC = 1100111110110101 (LSB-first as transmitted)
SYNC_WORD = 0xACFC
SYNC_BITS = 16

# Matched-filter peak-to-noise-floor ratio required for a sync lock.
# Real bursts give ratios 50-500×; noise gives 2-4× from random walk.
# Setting 8× (was 5× in initial draft) preserves an enormous gap above
# noise while staying well below the smallest real-signal peak observed
# in self-tests. The earlier 5× allowed false positives on master's
# own-TX echo (which has the same preamble+sync as a CS) and on
# above-squelch noise, causing the runner's awaiting-CS gate to clear
# every step and triggering 200 ms-cadence retransmits.
SYNC_PEAK_RATIO = 6.0

# v146: the ratio above is scale-free but not noise-proof. On
# Gaussian noise the 20th percentile of |corr| is ~0.25 sigma and the maximum
# over the 6-s window ~4.9 sigma, so pure noise passes 6.0 on ~80 % of ticks -
# measured on an instrumented sweep: ~4000 "frames found" per 100-s QSO
# against ~85 real ones, 21 CRC-16 attempts each, ~1 false accept per QSO,
# and every false accept was such a noise lock (a false ACK, a false CONTROL
# frame, a false QRT that tore the link down). Two receiver-side gates, wire
# format unchanged:
#   SYNC_PEAK_MIN_RNORM - find_frame also requires the normalised correlation
#     at the peak, |corr| / (||template|| * ||segment||): real syncs measure
#     0.93 on the clean channel, the noise locks behind the false accepts
#     0.23-0.30. 0.0 disables. WinTOR-FEC keeps 0.0 (sync_min_rnorm on its
#     class): its CRC-24 never let a noise lock through.
#   MARK_BYTE_CHECK - a CRC-OK frame is accepted only with one of the two
#     mark bytes the sender alternates (0x55/0xAA). 9-10 % of noise-lock
#     attempts carry one by chance (the detector likes alternating patterns),
#     so this alone is a ~10x filter; it caught 3 of 3 measured false accepts.
SYNC_PEAK_MIN_RNORM = 0.4
MARK_BYTE_CHECK = True

# v148: stage 2 of find_frame_with_soft (the HARQ path) used to
# wake only when the last 1.3 s of audio peaked above 5 x squelch_rms = 0.75 -
# never on a clean 0.5-amplitude burst, on every tick of a loud noisy channel.
# That gate was the wrong way round: HARQ never ran on a wired link or the air,
# while a weak REAL burst whose CRC failed stayed in the buffer and was
# re-decoded 21x on every tick until it left the lookback (measured).
# Now find_frame remembers the sync it rejected (the peak passed the ratio test
# and the rnorm floor, every sps guess failed the CRC) and stage 2 decodes THAT
# position with soft bits: no audio gate, no second soft-bit pass, no second
# correlation. STAGE2_PEAK_RATIO keeps the stricter peak ratio stage 2 always
# required. WinTOR-FEC keeps the v147 stage 2 (stage2_reuse_sync = False on
# its class): audio gate + its own search, bit-identical.
STAGE2_PEAK_RATIO = 12.0

# v150: both decode loops returned their 'best' candidate with
# crc_ok True whenever it passed the CRC with an INVALID mark byte and no guess
# passed both checks - find_frame and stage 2 handed it to the link as a clean
# frame, bypassing MARK_BYTE_CHECK. Measured 6 times in 10 cliff trials: every
# time a REAL frame whose mark byte took exactly ONE bit error (0x15 / 0x45 /
# 0x5D / 0x75, all 1 bit from 0x55). A wrong-speed CRC false pass on the same
# burst carries a RANDOM byte, and sync quality cannot tell the two apart (both
# rnorm 0.73-0.84 at the cliff) - the marker's bit distance can. So a CRC-OK
# guess whose mark byte lies within MARK_BYTE_MAX_BIT_ERRORS of 0x55 / 0xAA may
# still become 'best' exactly as before, and one further off has its crc_ok
# cleared: stage 1 records the rejected sync, stage 2 keeps its soft bits for
# HARQ. 18 of 256 random bytes lie within 1 bit of a marker, so the door for a
# false pass shrinks from 100 % to 7 %. 0 = strict (no damaged marker is ever
# accepted), 8 = the v149 behaviour. The v66 link sends 0x55 on every frame;
# 0xAA is the old session's alternate. WinTOR-FEC has its own loops, no marker.
MARK_BYTE_MAX_BIT_ERRORS = 1


def _mark_byte_ok(dec) -> bool:
    """v146: a CRC-OK frame must also carry one of the sender's two mark bytes."""
    if not MARK_BYTE_CHECK or dec.header is None:
        return True
    return dec.header in (WINTOR_HEADER1, WINTOR_HEADER2)


def _mark_byte_near(dec) -> bool:
    """v150: the mark byte is within MARK_BYTE_MAX_BIT_ERRORS of a valid one."""
    if not MARK_BYTE_CHECK or dec.header is None:
        return True
    return min(bin(dec.header ^ h).count("1")
               for h in (WINTOR_HEADER1, WINTOR_HEADER2)) <= MARK_BYTE_MAX_BIT_ERRORS

# Maximum lookback (in samples at the over-the-air 48 kHz reference rate)
# used by find_frame/find_cs to bound the soft-bits + correlation cost.
# Scales with sample_rate at call time. 6 s covers more than two CS
# round-trip times on a real link; older audio cannot contain an unseen
# CS because the runner's anchor / watchdog / peer-carrier gate would
# already have fired. At 48 kHz this caps the per-find soft-bits +
# correlation work at ~290 k samples — over 4× faster than searching
# the runner's 3-cycle (~24 s) buffer.
_RX_LOOKBACK_SAMPLES_AT_48K = 48000 * 6


def _sync_bit_list(invert: bool = False) -> List[int]:
    bits = [(SYNC_WORD >> i) & 1 for i in range(SYNC_BITS)]
    if invert:
        bits = [b ^ 1 for b in bits]
    return bits


def _preamble_bit_list(n: int) -> List[int]:
    # 0,1,0,1,... — alternating at the symbol rate.
    return [i & 1 for i in range(n)]


def _preamble_n_for_baud(baud: int) -> int:
    return PREAMBLE_BITS_100 if baud == 100 else PREAMBLE_BITS_200


def _sync_header_bits(baud: int, invert: bool = False) -> List[int]:
    n_pre = _preamble_n_for_baud(baud)
    bits = _preamble_bit_list(n_pre) + _sync_bit_list()
    if invert:
        bits = [b ^ 1 for b in bits]
    return bits


# ---------------------------------------------------------------------------
# Soft-bit and matched-filter helpers
# ---------------------------------------------------------------------------


def _compute_soft_bits(
    buf: np.ndarray,
    mark_hz: float,
    space_hz: float,
    sample_rate: int,
    sps: int,
    carrier_cache: Optional[dict] = None,
) -> np.ndarray:
    """Sample-rate bipolar signal: positive when mark dominates, negative when space.

    Per-sample matched-filter envelope detection: complex demod at mark
    and space, integrate magnitude over one symbol period, return the
    difference. The result has the same length as ``buf`` and is the
    signal we cross-correlate against the known bit pattern.
    """
    n = buf.size
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    # Carrier exponentials are the same for every find_cs / find_frame
    # call as long as mark/space and the sample rate do not change. They
    # cost ~30 ms each to build at 290 k samples, which dwarfs the rest
    # of the per-call work. The phy instance hands us a cache keyed on
    # (mark, space, sample_rate); we slice from it (or extend it once)
    # so subsequent calls are O(0) for carrier construction.
    mark_carrier, space_carrier = _carrier_pair(
        carrier_cache, mark_hz, space_hz, sample_rate, n
    )
    buf_c = buf.astype(np.complex64, copy=False)
    mark_iq = buf_c * mark_carrier[:n]
    space_iq = buf_c * space_carrier[:n]
    # Boxcar matched filter, one symbol long. The convolution can be
    # computed in O(N) via cumulative sum (the kernel is uniform), which
    # is ~sps × faster than np.convolve. At sample_rate=48k, sps_100=480
    # this matters — the naive convolve over a 24 s buffer is ~550 M ops
    # per tone and kills the step loop. mode='same' alignment: output[k]
    # is the average of input[k - sps/2 .. k + sps/2 - 1].
    mark_lp = _boxcar_lp(mark_iq, sps)
    space_lp = _boxcar_lp(space_iq, sps)
    diff = (np.abs(mark_lp) ** 2 - np.abs(space_lp) ** 2)
    return diff.astype(np.float32)


def _build_carrier(freq_hz: float, sample_rate: int, n: int) -> np.ndarray:
    """Construct exp(-j·2π·freq·t / sample_rate) for n samples, complex64."""
    if n <= 0:
        return np.zeros(0, dtype=np.complex64)
    t_idx = np.arange(n, dtype=np.float32)
    phase = -np.float32(2.0 * np.pi * freq_hz / float(sample_rate)) * t_idx
    return np.exp(1j * phase).astype(np.complex64, copy=False)


def _carrier_pair(
    cache: Optional[dict],
    mark_hz: float,
    space_hz: float,
    sample_rate: int,
    n: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Return (mark_carrier, space_carrier) of length >= n, using a cache.

    The cache (a dict supplied by the phy instance) keys on
    (mark_hz, space_hz, sample_rate) and stores the longest carrier we
    have built so far. When the buffer grows past the cached length we
    extend rather than rebuild — extension is O(extra_samples), which
    keeps even the first long call cheap.
    """
    if cache is None:
        return (
            _build_carrier(mark_hz, sample_rate, n),
            _build_carrier(space_hz, sample_rate, n),
        )
    key = (float(mark_hz), float(space_hz), int(sample_rate))
    entry = cache.get(key)
    if entry is None or entry[0].size < n:
        cache.clear()  # invalidate other (stale) frequency entries
        mark = _build_carrier(mark_hz, sample_rate, n)
        space = _build_carrier(space_hz, sample_rate, n)
        cache[key] = (mark, space)
        return mark, space
    return entry[0], entry[1]


def _boxcar_lp(x: np.ndarray, win: int) -> np.ndarray:
    """O(N) boxcar low-pass equivalent to np.convolve(x, ones(win)/win, mode='same').

    Output[k] is the average of x in the window [k - win//2, k - win//2 + win),
    clipped to [0, n) at the buffer edges (= zero-padded convolution).
    Vectorised via prefix sums so the whole RX buffer is processed in a
    handful of numpy calls regardless of window size.
    """
    n = x.size
    if win <= 1 or n == 0:
        return x.astype(x.dtype, copy=True)
    pad = np.empty(n + 1, dtype=x.dtype)
    pad[0] = 0
    np.cumsum(x, out=pad[1:])
    half = win // 2
    k = np.arange(n)
    lo = np.maximum(0, k - half)
    hi = np.minimum(n, k - half + win)
    return (pad[hi] - pad[lo]) / np.asarray(win, dtype=x.dtype)


def _make_correlation_template(baud: int, sps: int) -> np.ndarray:
    """Build the ±1 sample-rate template for matched-filter sync detection.

    The template has length ``(preamble_n + 16) * sps``. Each bit expands
    to ``sps`` samples of value +1 (mark) or -1 (space). Correlating
    ``soft_bits`` against this template peaks (positive) where the
    preamble+sync waveform begins in the RX signal, with the same
    polarity as transmitted; negative peak indicates inverted polarity.
    """
    bits = _sync_header_bits(baud, invert=False)
    samples = np.repeat(
        np.array([1.0 if b else -1.0 for b in bits], dtype=np.float32),
        sps,
    )
    return samples


def _template_rfft(template: np.ndarray, nfft: int, cache: Optional[dict]) -> np.ndarray:
    """Cache the rfft of the (reversed) template inside ``cache``.

    The correlation template is fixed for the lifetime of a PHY (it only
    changes when AUTO-CAL rebuilds tones, which clears the cache). The
    rfft of the reversed template is ~25 ms at sample_rate=48 k and
    template length 19 k — wasted on every find_* call without caching.
    Cache MUST be per-instance: id(template) collides across PHY
    instances when arrays are freed and re-allocated at the same address.
    """
    if cache is not None:
        cached = cache.get(nfft)
        if cached is not None:
            return cached
    rev = template[::-1].astype(np.float32, copy=False)
    out = np.fft.rfft(rev, nfft)
    if cache is not None:
        cache[nfft] = out
    return out


def _fft_xcorr_valid(
    signal: np.ndarray,
    template: np.ndarray,
    template_cache: Optional[dict] = None,
) -> np.ndarray:
    """Cross-correlation, same output as np.correlate(signal, template, mode='valid').

    Computed via real FFT for O(N log N) instead of O(N*M). The output
    length is len(signal) - len(template) + 1 (only positions where the
    template fully fits inside the signal).
    """
    n_sig = signal.size
    n_tpl = template.size
    if n_sig < n_tpl:
        return np.zeros(0, dtype=np.float32)
    # Convolution of signal with REVERSED template is the cross-correlation.
    n_full = n_sig + n_tpl - 1
    # Round up to a friendly FFT length. numpy's rfft handles arbitrary
    # lengths but next-pow-2 (or even pow-of-small-primes) is faster.
    nfft = 1
    while nfft < n_full:
        nfft <<= 1
    SIG = np.fft.rfft(signal.astype(np.float32, copy=False), nfft)
    TPL = _template_rfft(template, nfft, template_cache)
    conv = np.fft.irfft(SIG * TPL, nfft)[:n_full]
    # Trim to "valid" region (indices where the full template overlaps).
    return conv[n_tpl - 1 : n_sig].astype(np.float32, copy=False)


def _find_sync_peak(
    soft_bits: np.ndarray,
    template: np.ndarray,
    start_offset: int = 0,
    max_offset: Optional[int] = None,
    peak_ratio: float = SYNC_PEAK_RATIO,
    template_cache: Optional[dict] = None,
) -> Optional[Tuple[int, bool, float, float]]:
    """Cross-correlate soft_bits against template, peak restricted to range.

    Returns (peak_start_offset, inverted, peak_value, median_abs) or None
    if no peak inside [start_offset, max_offset] crosses the peak-to-
    noise-floor threshold. peak_start_offset is the sample index in
    soft_bits where the preamble begins.

    The noise floor is the 20th percentile of |corr| over the FULL
    correlation output (not the restricted range), so a small search
    window does not artificially inflate the noise estimate.
    """
    n_soft = soft_bits.size
    n_tpl = template.size
    if n_soft < n_tpl + 1:
        return None
    full_upper_excl = n_soft - n_tpl + 1
    upper_excl = (
        full_upper_excl if max_offset is None else min(max_offset + 1, full_upper_excl)
    )
    lower = max(0, start_offset)
    if lower >= upper_excl:
        return None
    # FFT-based cross-correlation. np.correlate is direct O(N*M) and
    # collapses at sample_rate=48000 where the per-burst template is
    # ~19200 samples and the rx_buf can hold ~1.15M samples (24 s × 48k):
    # a single call is then ~22 G multiplies and dominates step latency,
    # which in turn delays the CS-arrival window and breaks the link.
    # FFT brings this down to O((N+M) log (N+M)) ≈ 80 M ops — fast
    # enough to run every 50 ms tick over the entire buffer.
    corr = _fft_xcorr_valid(soft_bits, template, template_cache)
    if corr.size == 0:
        return None
    abs_corr = np.abs(corr)
    # Restrict peak search to the requested range.
    window = abs_corr[lower:upper_excl]
    peak_idx_in_window = int(np.argmax(window))
    peak_idx_abs = lower + peak_idx_in_window
    peak_val = float(corr[peak_idx_abs])
    peak_abs = float(abs_corr[peak_idx_abs])
    # Noise floor from the full correlation output (a low percentile is
    # well below the signal lobe and stable across short/long buffers).
    noise_floor = float(np.percentile(abs_corr, 20.0))
    if noise_floor <= 0.0:
        noise_floor = 1e-12
    if peak_abs < peak_ratio * noise_floor:
        return None
    inverted = peak_val < 0.0
    return peak_idx_abs, inverted, peak_abs, noise_floor


def _demod_payload_bits(
    samples: np.ndarray,
    n_bits: int,
    start: float,
    tones,
    sps_actual: Optional[float] = None,
) -> List[int]:
    """Slice ``n_bits`` symbols from ``samples`` starting at float ``start``.

    Each bit's window is centred on ``start + (k + 0.5) * sps_actual`` and
    spans the nominal ``tones.sps`` samples around that centre. Using a
    fractional symbol period lets us track sample-clock drift through the
    frame: with 5000 ppm offset the 96th symbol slides by ~0.5 samples,
    and that is enough to flip its DFT output when the open-loop integer
    stride misses the symbol boundary by half a window.

    ``sps_actual`` defaults to the integer ``tones.sps`` — equivalent to
    the V1 demod. Callers that want drift tolerance should sweep a few
    candidate values around the nominal (see ``find_frame``).
    """
    sps_int = tones.sps
    sps_step = float(sps_actual) if sps_actual is not None else float(sps_int)
    out: List[int] = []
    n = samples.size
    half = sps_int / 2.0
    for k in range(n_bits):
        center = float(start) + (k + 0.5) * sps_step
        s = int(round(center - half))
        e = s + sps_int
        if s < 0 or e > n:
            out.append(0)
            continue
        seg = samples[s:e]
        sm = float(np.dot(seg, tones.mark_ref_sin))
        cm = float(np.dot(seg, tones.mark_ref_cos))
        mp = sm * sm + cm * cm
        ss = float(np.dot(seg, tones.space_ref_sin))
        cs = float(np.dot(seg, tones.space_ref_cos))
        sp = ss * ss + cs * cs
        out.append(1 if mp >= sp else 0)
    return out


def _demod_payload_soft(
    samples: np.ndarray,
    n_bits: int,
    start: float,
    tones,
    sps_actual: Optional[float] = None,
) -> Tuple[List[int], np.ndarray]:
    """Same per-symbol DFT as :func:`_demod_payload_bits` but also returns
    the soft metric ``mark_pwr - space_pwr`` per symbol.

    The soft metric is the natural maximum-likelihood quantity for 2-FSK
    coherent demod: its sign IS the hard decision (positive → mark/1,
    negative → space/0) and its magnitude scales with the per-symbol SNR.
    HARQ chase-combining sums these metrics across retransmits before
    re-deciding, gaining ~3 dB per combine when the noise is independent.

    Out-of-range symbols (when the runner asks us to decode past the end
    of ``samples``) get hard=0 and soft=0.0 — neutral contribution to
    a subsequent combine.
    """
    sps_int = tones.sps
    sps_step = float(sps_actual) if sps_actual is not None else float(sps_int)
    out_bits: List[int] = []
    out_soft = np.zeros(n_bits, dtype=np.float32)
    n = samples.size
    half = sps_int / 2.0
    for k in range(n_bits):
        center = float(start) + (k + 0.5) * sps_step
        s = int(round(center - half))
        e = s + sps_int
        if s < 0 or e > n:
            out_bits.append(0)
            continue
        seg = samples[s:e]
        sm = float(np.dot(seg, tones.mark_ref_sin))
        cm = float(np.dot(seg, tones.mark_ref_cos))
        mp = sm * sm + cm * cm
        ss = float(np.dot(seg, tones.space_ref_sin))
        cs = float(np.dot(seg, tones.space_ref_cos))
        sp = ss * ss + cs * cs
        out_bits.append(1 if mp >= sp else 0)
        out_soft[k] = mp - sp
    return out_bits, out_soft


def _sps_search_candidates(sps_int: int) -> List[float]:
    """Candidate symbol-period values to try when decoding the payload.

    Step size 0.1 samples covers ±12500 ppm clock drift with at most a
    half-sample error per symbol (small enough that the per-symbol
    integration window still captures most of each symbol's energy).
    At low sample-rates the integer-rounded ``sps_override`` from
    AUTO-CAL cannot represent sub-sample drift, so this fine sweep is
    what bridges the residual offset. Total 21 candidates — each costs
    one matmul-free per-symbol DFT pass per frame, negligible.
    """
    candidates: List[float] = []
    base = float(sps_int)
    for k in range(-10, 11):
        v = base + 0.1 * k
        if v >= 2.0:
            candidates.append(round(v, 1))
    return candidates


# ---------------------------------------------------------------------------
# WinTORPhyV2
# ---------------------------------------------------------------------------


class WinTORPhyV2(WinTORPhy):
    """V2 PHY: preamble + sync word + matched-filter detection.

    v146: find_frame applies SYNC_PEAK_MIN_RNORM (see the constant) unless the
    class attribute ``sync_min_rnorm`` overrides it (None = the module constant).

    Subclasses WinTORPhy and overrides render_frame / render_cs /
    decode_frame_at / decode_cs_at / find_frame / find_cs. The runner
    sees the same interface — only the wire format and sync algorithm
    change.
    """

    sync_min_rnorm: Optional[float] = None   # v146: None = SYNC_PEAK_MIN_RNORM
    stage2_reuse_sync: bool = True           # v148: False = the v147 stage 2 (audio gate + own search)
    # v151: the mark-byte rule the link applies to a HARQ-combined frame (the
    # sum passes the CRC-16, which does not cover the mark byte) - the same
    # function and constant the two decode loops apply. WinTOR-FEC inherits
    # it harmlessly: its codec returns header None, for which the rule is True.
    mark_byte_ok = staticmethod(_mark_byte_near)

    def __init__(self, codec: WinTORCodec, config: Optional[WinTORPhyConfig] = None) -> None:
        super().__init__(codec, config)
        # v148: (baud, sync_start, inverted, peak ratio) of the real sync the
        # last find_frame call rejected because every sps guess failed the CRC;
        # None when it found nothing or decoded a frame. Read by stage 2 of
        # find_frame_with_soft, which runs right after that find_frame call.
        self._stage1_rejected: Optional[Tuple[int, int, bool, float]] = None
        # Per-baud TX sync header (preamble + sync), pre-rendered as audio
        # to avoid re-building it on every frame. RX-side templates live
        # on the receiver tones (rebuilt by recalibrate_tones).
        self._carrier_cache: dict = {}
        # Per-template FFT cache. Keys: nfft size → cached rfft of reversed
        # template. Separate dict per template (100-baud, 200-baud, etc.)
        # so we don't have to disambiguate which template is being looked
        # up — each call passes its own cache.
        self._template_fft_cache_100: dict = {}
        self._template_fft_cache_200: dict = {}
        self._rebuild_v2_caches()

    def _rebuild_v2_caches(self) -> None:
        """Pre-render TX preamble+sync audio and build RX correlation templates."""
        # Invalidate carrier cache so the next find_* rebuilds at the new
        # mark/space frequencies (AUTO-CAL just changed them).
        if hasattr(self, "_carrier_cache"):
            self._carrier_cache.clear()
        # Invalidate per-template FFT caches: the templates themselves
        # are about to be rebuilt at the new sps (clock-drift compensation).
        if hasattr(self, "_template_fft_cache_100"):
            self._template_fft_cache_100.clear()
        if hasattr(self, "_template_fft_cache_200"):
            self._template_fft_cache_200.clear()
        self._tx_sync_header_100 = _render_bits(
            _sync_header_bits(100, invert=False),
            self._tx_tones_100,
            self.config.amplitude,
        )
        self._tx_sync_header_200 = _render_bits(
            _sync_header_bits(200, invert=False),
            self._tx_tones_200,
            self.config.amplitude,
        )
        self._tx_sync_header_100_inv = _render_bits(
            _sync_header_bits(100, invert=True),
            self._tx_tones_100,
            self.config.amplitude,
        )
        self._tx_sync_header_200_inv = _render_bits(
            _sync_header_bits(200, invert=True),
            self._tx_tones_200,
            self.config.amplitude,
        )
        self._corr_template_100 = _make_correlation_template(
            100, self._tones_100.sps
        )
        self._corr_template_200 = _make_correlation_template(
            200, self._tones_200.sps
        )
        # Total samples per burst, including sync header. Used by the
        # runner to advance buffer past a decoded burst.
        n_pre_100 = _preamble_n_for_baud(100)
        n_pre_200 = _preamble_n_for_baud(200)
        sync_hdr_samples_100 = (n_pre_100 + SYNC_BITS) * self._tones_100.sps
        sync_hdr_samples_200 = (n_pre_200 + SYNC_BITS) * self._tones_200.sps
        # Frame@100: header + 96 bits; Frame@200: header + 192 bits.
        self.sync_header_samples_100 = sync_hdr_samples_100
        self.sync_header_samples_200 = sync_hdr_samples_200
        self._samples_per_frame_100 = sync_hdr_samples_100 + 96 * self._tones_100.sps
        self._samples_per_frame_200 = sync_hdr_samples_200 + 192 * self._tones_200.sps
        # CS: header + 12 bits (always 100 baud).
        self._samples_per_cs_v2 = sync_hdr_samples_100 + 12 * self._tones_100.sps
        # The runner uses self.samples_per_frame to size search windows
        # and to bound buffer growth. Set it to the bigger of the two
        # frame variants to be safe.
        self.samples_per_frame = self._samples_per_frame_200
        self.samples_per_cs = self._samples_per_cs_v2

    def recalibrate_tones(self, mark_hz: float, space_hz: float) -> None:
        # V2 keeps sps fixed at the nominal sample_rate/baud — the matched
        # filter template is far more sensitive to sps quantization shifts
        # than to small mark/space offsets. Observed over the air
        # with a long message: slave AUTO-CAL re-cal from 1591 to 1590 Hz
        # crossed the sps_200 rounding boundary (241 → 242). Actual signal
        # sps was 241.5, so the OLD template (sps=241) was 0.5 samples off
        # per bit toward late; the NEW template (sps=242) is 0.5 samples
        # off per bit toward early. Cumulative drift across the 48-bit
        # sync header doubles after the recal, peak-to-noise ratio drops
        # below the lock threshold, and matched filter stops finding any
        # frame until either the original cal is restored or the drift
        # crosses back. Solution: keep sps nominal, update only the
        # mark/space reference frequencies. Per-symbol drift in the
        # payload is then absorbed by the fractional sps sweep in
        # _decode_from_sync_start (covers ±1 sample of drift in 0.1
        # increments, i.e. ±~12500 ppm at 48 kHz).
        self.config.mark_hz = float(mark_hz)
        self.config.space_hz = float(space_hz)
        nominal_sps_100 = int(round(self.config.sample_rate / 100))
        nominal_sps_200 = int(round(self.config.sample_rate / 200))
        self._tones_100 = _make_tones(
            self.config.sample_rate, 100, mark_hz, space_hz,
            sps_override=nominal_sps_100,
        )
        self._tones_200 = _make_tones(
            self.config.sample_rate, 200, mark_hz, space_hz,
            sps_override=nominal_sps_200,
        )
        # Keep samples_per_frame / samples_per_cs / samples_per_cycle in
        # sync with nominal sps so the runner's buffer trimming and
        # anchor math stay correct.
        self.samples_per_frame = int(round(self.config.sample_rate * self.config.frame_s))
        self.samples_per_cs = int(round(self.config.sample_rate * self.config.cs_s))
        self.samples_per_cycle = int(round(self.config.sample_rate * self.config.cycle_s))
        self._rebuild_v2_caches()

    # ------------------------------------------------------------------
    # TX rendering
    # ------------------------------------------------------------------

    def render_frame(self, frame_bytes: bytes, baud: int, invert: bool = False) -> np.ndarray:
        if baud not in (100, 200):
            raise ValueError("baud must be 100 or 200")
        expected = 12 if baud == 100 else 24
        if len(frame_bytes) != expected:
            raise ValueError(
                f"frame must be {expected} bytes for baud={baud}, got {len(frame_bytes)}"
            )
        # Render preamble + sync + payload as one continuous-phase CPFSK
        # stream so the phase across the sync→payload boundary is clean.
        # The renderer's per-sample phase accumulator already handles
        # this; we just concatenate the bit lists.
        hdr_bits = _sync_header_bits(baud, invert=invert)
        payload_bits = bytes_to_bits_lsb(frame_bytes)
        if invert:
            payload_bits = [b ^ 1 for b in payload_bits]
        all_bits = hdr_bits + payload_bits
        tones = self._tx_tones_100 if baud == 100 else self._tx_tones_200
        return _render_bits(all_bits, tones, self.config.amplitude)

    def render_cs(self, cs_code: int, invert: bool = False) -> np.ndarray:
        bits12 = encode_cs(cs_code)
        cs_bits = [(bits12 >> i) & 1 for i in range(12)]
        if invert:
            cs_bits = [b ^ 1 for b in cs_bits]
        hdr_bits = _sync_header_bits(100, invert=invert)
        all_bits = hdr_bits + cs_bits
        # cs_repeat in V2: each copy is a SEPARATE burst with its own
        # preamble+sync, with a short gap between, so the receiver gets
        # multiple sync-acquisition shots. With matched-filter detection,
        # one good copy is enough; the default cs_repeat=1 wastes no
        # channel time. Keep the loop for compatibility.
        single = _render_bits(all_bits, self._tx_tones_100, self.config.amplitude)
        repeat = max(1, int(self.config.cs_repeat))
        if repeat == 1:
            return single
        gap_n = max(0, int(round(self.config.cs_repeat_gap_s * self.config.sample_rate)))
        gap = np.zeros(gap_n, dtype=np.float32) if gap_n > 0 else None
        pieces: List[np.ndarray] = []
        for i in range(repeat):
            pieces.append(single)
            if gap is not None and i < repeat - 1:
                pieces.append(gap)
        return np.concatenate(pieces)

    # ------------------------------------------------------------------
    # RX decoding
    # ------------------------------------------------------------------

    def _decode_from_sync_start(
        self,
        samples: np.ndarray,
        baud: int,
        sync_start: int,
        inverted: bool,
    ) -> Optional[FrameDecodeResult]:
        """Decode a frame given the sample index where the SYNC HEADER begins.

        Sweeps a small set of fractional ``sps_actual`` values around the
        nominal symbol period to absorb the sample-clock drift that
        accumulates over the (preamble + sync + payload) window. For
        each candidate, the payload start is recomputed at
        ``sync_start + (preamble_bits + sync_bits) * sps_actual`` so the
        per-bit windows stay aligned even when the radios' clocks differ.
        """
        tones = self._tones_100 if baud == 100 else self._tones_200
        n_bytes = 12 if baud == 100 else 24
        n_bits = n_bytes * 8
        preamble_n = _preamble_n_for_baud(baud)
        hdr_bits = preamble_n + SYNC_BITS
        # Conservative availability check using the largest candidate sps.
        max_sps = float(tones.sps) + 1.0
        max_end = sync_start + int(round((hdr_bits + n_bits) * max_sps))
        if sync_start < 0 or max_end > samples.size:
            # Fall back to nominal-only attempt rather than refuse outright.
            nominal_end = sync_start + (hdr_bits + n_bits) * tones.sps
            if sync_start < 0 or nominal_end > samples.size:
                return None
        best: Optional[FrameDecodeResult] = None
        for sps_actual in _sps_search_candidates(tones.sps):
            payload_start = float(sync_start) + hdr_bits * sps_actual
            bits = _demod_payload_bits(
                samples, n_bits, payload_start, tones, sps_actual=sps_actual
            )
            if inverted:
                bits = [b ^ 1 for b in bits]
            raw = bits_to_bytes_lsb(bits)
            try:
                dec = self.codec.decode_frame(raw)
            except Exception:
                continue
            if dec.crc_ok and _mark_byte_ok(dec):
                return FrameDecodeResult(decoded=dec, raw=raw, inverted=inverted)
            if dec.crc_ok and not _mark_byte_near(dec):
                # v150: the CRC passed but the mark byte is more than
                # MARK_BYTE_MAX_BIT_ERRORS off - the v146 gate rejected this
                # guess, and it must not come back as a CRC-OK 'best'.
                dec.crc_ok = False
            if best is None:
                best = FrameDecodeResult(decoded=dec, raw=raw, inverted=inverted)
        return best

    def _decode_from_sync_start_with_soft(
        self,
        samples: np.ndarray,
        baud: int,
        sync_start: int,
        inverted: bool,
    ) -> Optional[FrameDecodeResult]:
        """HARQ-aware variant of :meth:`_decode_from_sync_start`.

        Sweeps the same fractional-sps candidate set, picks the same
        best/first hit, AND attaches the post-inversion soft metrics
        from the chosen candidate to the returned
        :class:`FrameDecodeResult`. The soft metrics survive on CRC
        failure too, which is the whole point — the caller can stash
        them and combine with the next attempt's metrics.
        """
        tones = self._tones_100 if baud == 100 else self._tones_200
        n_bytes = 12 if baud == 100 else 24
        n_bits = n_bytes * 8
        preamble_n = _preamble_n_for_baud(baud)
        hdr_bits = preamble_n + SYNC_BITS
        max_sps = float(tones.sps) + 1.0
        max_end = sync_start + int(round((hdr_bits + n_bits) * max_sps))
        if sync_start < 0 or max_end > samples.size:
            nominal_end = sync_start + (hdr_bits + n_bits) * tones.sps
            if sync_start < 0 or nominal_end > samples.size:
                return None
        best: Optional[FrameDecodeResult] = None
        best_score = 0.0
        for sps_actual in _sps_search_candidates(tones.sps):
            payload_start = float(sync_start) + hdr_bits * sps_actual
            bits, soft = _demod_payload_soft(
                samples, n_bits, payload_start, tones, sps_actual=sps_actual
            )
            if inverted:
                bits = [b ^ 1 for b in bits]
                soft = -soft  # flip sign so positive always = bit 1
            raw = bits_to_bytes_lsb(bits)
            try:
                dec = self.codec.decode_frame(raw)
            except Exception:
                continue
            result = FrameDecodeResult(
                decoded=dec, raw=raw, inverted=inverted, soft_metrics=soft,
            )
            if dec.crc_ok and _mark_byte_ok(dec):
                return result
            if dec.crc_ok and not _mark_byte_near(dec):
                # v150: as in the hard loop. Its soft bits stay with the
                # result, so the link stores and combines them like any
                # other CRC failure instead of absorbing the frame unchecked.
                dec.crc_ok = False
            # Best CRC-failed candidate by soft-metric energy, NOT first-
            # seen. The candidate sweep starts at sps-1.0, and one sample
            # per symbol of timing error walks the late bit windows several
            # symbols off the frame; soft metrics taken there are strong
            # but WRONG, and chase-combining them poisons the buffer.
            # Aligned windows put each symbol's energy into one tone
            # filter, so mean |mp - sp| peaks at the true sps (measured:
            # nominal 180 vs 158 for its 0.1-step neighbours on a
            # half-faded frame). CRC-OK behaviour is unchanged.
            score = float(np.mean(np.abs(soft))) if soft.size else 0.0
            if best is None or score > best_score:
                best = result
                best_score = score
        return best

    def find_frame_with_soft(
        self,
        buf: np.ndarray,
        baud: int,
        payload_must_contain: Optional[bytes] = None,
        step_samples: Optional[int] = None,
        start_offset: int = 0,
        max_offset: Optional[int] = None,
    ) -> Optional[FrameSearchHit]:
        """HARQ-aware ``find_frame`` wrapper.

        Stage 1 — fast path: delegate to :meth:`find_frame`. If a CRC-OK
        hit comes back, attach soft metrics derived from the SAME
        sync-start as the hit and return. This guarantees the success
        path is bit-identical to the legacy code (same iteration order
        over sps candidates, same byte output) so callers that flip
        HARQ on don't accidentally regress decode quality.

        Stage 2 — fallback: if no CRC-OK hit, return the BEST failed-CRC
        attempt with soft metrics so the runner can chase-combine. Since
        v148 (``stage2_reuse_sync``) this decodes the real sync stage 1
        just rejected (see ``_stage1_rejected``), at any audio level and
        without a second soft-bit pass; when stage 1 rejected nothing,
        stage 2 has nothing to do. With ``stage2_reuse_sync`` False
        (WinTOR-FEC) the v147 stage 2 runs instead: an audio-presence
        gate, then its own sync search over the same window.

        ``payload_must_contain`` is enforced on CRC-OK hits in stage 1
        (find_frame's own behaviour) and IGNORED in stage 2 — garbage
        bytes can't be filtered usefully. (v148: a CRC-OK frame that
        fails ``payload_must_contain`` is not a rejected sync, so the
        reuse path returns None for it.)
        """
        if baud not in (100, 200):
            return None
        # Stage 1: fast path = find_frame's exact behaviour, then bolt
        # soft metrics onto the result for the caller's convenience.
        hit = self.find_frame(
            buf, baud,
            payload_must_contain=payload_must_contain,
            step_samples=step_samples,
            start_offset=start_offset,
            max_offset=max_offset,
        )
        if hit is not None:
            # CRC-OK hit — compute soft metrics from the same payload
            # window and attach. We can't recover the exact sps_actual
            # that find_frame chose, but for a CRC-OK frame the symbol
            # decisions are unambiguous; the soft metrics derived at the
            # nominal sps are good enough for chase-combine (HARQ only
            # matters when CRC FAILS anyway, and on success we just
            # carry soft along so the runner has uniform data to look at).
            tones = self._tones_100 if baud == 100 else self._tones_200
            sync_hdr_samples = (
                self.sync_header_samples_100 if baud == 100
                else self.sync_header_samples_200
            )
            n_bits = (12 if baud == 100 else 24) * 8
            payload_start = float(hit.offset)
            try:
                _bits, soft = _demod_payload_soft(
                    buf, n_bits, payload_start, tones,
                )
                if hit.result.inverted:
                    soft = -soft
                hit.result.soft_metrics = soft
            except Exception:
                pass
            return hit
        # Stage 2: no CRC-OK frame found. Re-run sync detection looking
        # for a possible CRC-failed attempt we can buffer for HARQ.
        tones = self._tones_100 if baud == 100 else self._tones_200
        sps = tones.sps
        template = self._corr_template_100 if baud == 100 else self._corr_template_200
        n_bytes = 12 if baud == 100 else 24
        payload_bits = n_bytes * 8
        sync_hdr_samples = (
            self.sync_header_samples_100 if baud == 100 else self.sync_header_samples_200
        )
        total_burst = sync_hdr_samples + payload_bits * sps
        if buf.size < total_burst:
            return None
        upper = max_offset if max_offset is not None else (buf.size - total_burst)
        upper = min(upper, buf.size - total_burst)
        lower = max(0, start_offset)
        if lower > upper:
            return None
        if self.stage2_reuse_sync:
            # v148: decode the real sync stage 1 just rejected, whatever the
            # audio level. Same position, same polarity, same 21 sps guesses
            # (with soft bits); the stricter stage-2 ratio and the v147 edge
            # guard (a leading-edge lock on a burst still arriving sits
            # within one sync header of the range's end - stage 1 finds the
            # full burst a few ticks later) apply as before.
            rejected, self._stage1_rejected = self._stage1_rejected, None
            if rejected is None or rejected[0] != baud:
                return None
            _, sync_start_in_buf, inverted, ratio = rejected
            if ratio < STAGE2_PEAK_RATIO:
                return None
            if sync_start_in_buf > upper - sync_hdr_samples:
                return None
            result = self._decode_from_sync_start_with_soft(
                buf, baud, sync_start_in_buf, inverted,
            )
            if result is None:
                return None
            payload_offset = sync_start_in_buf + sync_hdr_samples
            return FrameSearchHit(offset=payload_offset, baud=baud, result=result)
        # v147 stage 2 (kept for WinTOR-FEC, stage2_reuse_sync = False).
        # Audio-presence gate: only run the expensive failed-CRC search
        # when there's been recent loud audio in the buffer, suggesting a
        # frame is actually present. Stage 2 firing during quiet periods
        # locks the matched filter onto stray correlation peaks in noise,
        # and the runner's subsequent consume eats real-frame audio that
        # arrives moments later. Use peak amplitude over the most recent
        # ~1.3 s (one frame burst), thresholded at 5× squelch RMS — well
        # above ambient noise but below real signal levels.
        recent_n = min(int(self.config.sample_rate * 1.3), buf.size)
        recent_peak = float(np.max(np.abs(buf[-recent_n:])))
        if recent_peak < max(5.0 * self.config.squelch_rms, 0.10):
            return None
        lookback_n = min(
            buf.size,
            _RX_LOOKBACK_SAMPLES_AT_48K * self.config.sample_rate // 48000,
        )
        window_lo = max(lower, buf.size - lookback_n)
        if window_lo > upper:
            window_lo = lower
        soft_lo = max(0, window_lo)
        soft_hi = min(buf.size, upper + total_burst + sps)
        soft_window = buf[soft_lo:soft_hi]
        if soft_window.size < (upper - window_lo) + template.size:
            soft_window = buf
            soft_lo = 0
        soft = _compute_soft_bits(
            soft_window,
            self.config.mark_hz,
            self.config.space_hz,
            self.config.sample_rate,
            sps,
            carrier_cache=self._carrier_cache,
        )
        tpl_cache = (
            self._template_fft_cache_100 if baud == 100
            else self._template_fft_cache_200
        )
        # Stage-2 peak threshold is RAISED relative to Stage 1's default
        # SYNC_PEAK_RATIO=6.0. Reasoning: Stage 1 (=find_frame) found no
        # CRC-OK frame anywhere in this buffer slice, so any peak we'd
        # accept here is either (a) a real frame whose payload bits
        # decoded to CRC fail (genuine HARQ candidate), or (b) a noise
        # / echo lobe that the matched filter weakly latches onto. A
        # real-frame's sync peak typically sits 10-15× above noise
        # floor; raising the bar here keeps category (a) and rejects
        # category (b). Without this, Stage-2 returned ~6× more "hits"
        # than there were actual frame attempts over the radio, and the
        # subsequent buffer consume ate real-frame audio.
        peak = _find_sync_peak(
            soft, template,
            start_offset=window_lo - soft_lo,
            max_offset=upper - soft_lo,
            template_cache=tpl_cache,
            peak_ratio=STAGE2_PEAK_RATIO,
        )
        if peak is None:
            return None
        peak_idx_in_soft, inverted, peak_abs, _ = peak
        # v147: the same normalised-correlation floor as find_frame. Stage 2
        # wakes only when the recent audio is loud (the gate above), which a
        # noisy channel satisfies on every tick; its ratio test then passes on
        # pure noise like stage 1's, and every such lock costs 21 CRC attempts
        # plus a runner consume that can eat the start of a real burst arriving
        # at that moment (measured at channel noise 0.2: the link stalled at
        # its first reply). White-noise rnorm never exceeded 0.369; a real
        # sync keeps >= 0.70 wherever its frame still decodes.
        min_rnorm = SYNC_PEAK_MIN_RNORM if self.sync_min_rnorm is None else self.sync_min_rnorm
        if min_rnorm > 0.0:
            seg = soft[peak_idx_in_soft: peak_idx_in_soft + template.size]
            denom = float(np.linalg.norm(template)) * float(np.linalg.norm(seg))
            if denom <= 0.0 or float(peak_abs) / denom < min_rnorm:
                return None
        # v147: a burst that is still arriving locks the template on its
        # leading edge - a real-signal peak (rnorm ~0.5-0.6) sitting at the top
        # of the search range, one preamble period ahead of the true sync.
        # Stage 1 finds the full burst a few ticks later, but a stage-2 hit here
        # is consumed by the runner and eats that burst's real sync header
        # (measured: 160 ms of the peer's first reply at channel noise 0.2).
        # Ignore a peak within one sync-header length of the range's end.
        if peak_idx_in_soft > (upper - soft_lo) - sync_hdr_samples:
            return None
        sync_start_in_buf = peak_idx_in_soft + soft_lo
        result = self._decode_from_sync_start_with_soft(
            buf, baud, sync_start_in_buf, inverted,
        )
        if result is None:
            return None
        # On the failed-CRC path we ignore payload_must_contain — the
        # bytes are garbage by definition.
        payload_offset = sync_start_in_buf + sync_hdr_samples
        return FrameSearchHit(offset=payload_offset, baud=baud, result=result)

    def _decode_cs_from_sync_start(
        self,
        samples: np.ndarray,
        sync_start: int,
        inverted: bool,
    ) -> Optional[CsDecodeResult]:
        tones = self._tones_100
        preamble_n = _preamble_n_for_baud(100)
        hdr_bits = preamble_n + SYNC_BITS
        max_sps = float(tones.sps) + 1.0
        max_end = sync_start + int(round((hdr_bits + 12) * max_sps))
        if sync_start < 0 or max_end > samples.size:
            nominal_end = sync_start + (hdr_bits + 12) * tones.sps
            if sync_start < 0 or nominal_end > samples.size:
                return None
        for sps_actual in _sps_search_candidates(tones.sps):
            payload_start = float(sync_start) + hdr_bits * sps_actual
            bits = _demod_payload_bits(
                samples, 12, payload_start, tones, sps_actual=sps_actual
            )
            if inverted:
                bits = [b ^ 1 for b in bits]
            bits12 = 0
            for i, b in enumerate(bits):
                bits12 |= (b & 1) << i
            code = decode_cs(bits12)
            if code in (1, 2, 3, 4):
                return CsDecodeResult(code=code, inverted=inverted)
            if code in (9, 10, 11, 12):
                return CsDecodeResult(code=code - 8, inverted=not inverted)
        return None

    # Backward-compat wrappers used by decode_*_at when the caller hands us
    # a payload-start (post-sync) offset rather than the sync-start. They
    # subtract the nominal header length to recover the sync position.
    def _decode_from_payload_start(
        self,
        samples: np.ndarray,
        baud: int,
        payload_start: int,
        inverted: bool,
    ) -> Optional[FrameDecodeResult]:
        sync_hdr = (
            self.sync_header_samples_100 if baud == 100 else self.sync_header_samples_200
        )
        return self._decode_from_sync_start(
            samples, baud, payload_start - sync_hdr, inverted
        )

    def _decode_cs_from_payload_start(
        self,
        samples: np.ndarray,
        payload_start: int,
        inverted: bool,
    ) -> Optional[CsDecodeResult]:
        return self._decode_cs_from_sync_start(
            samples, payload_start - self.sync_header_samples_100, inverted
        )

    def decode_frame_at(
        self,
        samples: np.ndarray,
        baud: int,
        offset: int = 0,
        try_invert: bool = True,
        squelch_rms: Optional[float] = None,
    ) -> Optional[FrameDecodeResult]:
        """V2 decode at a known payload-start offset.

        The runner reaches this via the find_frame path (which returns a
        FrameSearchHit whose .offset is the payload-start). For
        compatibility we also expose direct decoding when the caller
        already knows the offset.
        """
        if baud not in (100, 200):
            return None
        # Use the same squelch logic so silent buffers cost no CPU.
        tones = self._tones_100 if baud == 100 else self._tones_200
        n_bytes = 12 if baud == 100 else 24
        n_bits = n_bytes * 8
        end = offset + n_bits * tones.sps
        if offset < 0 or end > samples.size:
            return None
        sq = self.config.squelch_rms if squelch_rms is None else float(squelch_rms)
        if sq > 0.0:
            window = samples[offset:end]
            rms = float(np.sqrt(np.mean(np.square(window))))
            if rms < sq:
                return None
        polarities = (False, True) if try_invert else (False,)
        best: Optional[FrameDecodeResult] = None
        for inv in polarities:
            r = self._decode_from_payload_start(samples, baud, offset, inv)
            if r is None:
                continue
            if r.decoded.crc_ok:
                return r
            if best is None:
                best = r
        return best

    def decode_cs_at(
        self,
        samples: np.ndarray,
        offset: int = 0,
        try_invert: bool = True,
        squelch_rms: Optional[float] = None,
    ) -> Optional[CsDecodeResult]:
        tones = self._tones_100
        end = offset + 12 * tones.sps
        if offset < 0 or end > samples.size:
            return None
        sq = self.config.squelch_rms if squelch_rms is None else float(squelch_rms)
        if sq > 0.0:
            window = samples[offset:end]
            rms = float(np.sqrt(np.mean(np.square(window))))
            if rms < sq:
                return None
        polarities = (False, True) if try_invert else (False,)
        for inv in polarities:
            r = self._decode_cs_from_payload_start(samples, offset, inv)
            if r is not None:
                return r
        return None

    # ------------------------------------------------------------------
    # Sync-locked search
    # ------------------------------------------------------------------

    def find_frame(
        self,
        buf: np.ndarray,
        baud: int,
        payload_must_contain: Optional[bytes] = None,
        step_samples: Optional[int] = None,
        start_offset: int = 0,
        max_offset: Optional[int] = None,
    ) -> Optional[FrameSearchHit]:
        """V2 frame search: matched-filter sync detect → decode payload.

        ``step_samples`` is accepted for API compatibility but ignored —
        the matched filter does sample-precise alignment internally.
        """
        self._stage1_rejected = None   # v148
        if baud not in (100, 200):
            return None
        tones = self._tones_100 if baud == 100 else self._tones_200
        sps = tones.sps
        template = self._corr_template_100 if baud == 100 else self._corr_template_200
        n_bytes = 12 if baud == 100 else 24
        payload_bits = n_bytes * 8
        sync_hdr_samples = (
            self.sync_header_samples_100 if baud == 100 else self.sync_header_samples_200
        )
        total_burst = sync_hdr_samples + payload_bits * sps
        if buf.size < total_burst:
            return None
        # The correlation search range must allow the WHOLE burst to fit:
        # we need (peak_idx + sync_hdr_samples + payload_samples) ≤ buf.size.
        # Convert to soft_bits index space (same as buf, since soft_bits
        # is length-preserving).
        upper = max_offset if max_offset is not None else (buf.size - total_burst)
        upper = min(upper, buf.size - total_burst)
        lower = max(0, start_offset)
        if lower > upper:
            return None
        # Restrict the soft-bit computation + correlation to a recent
        # window of the buffer. A real burst can never be more than
        # ~2 cycles old (the runner's anchor logic, watchdog and
        # peer-carrier gate all enforce that) so searching the whole
        # 3-cycle = ~24 s buffer wastes a 4-5× time budget on samples
        # that cannot contain a useful sync. Without this cap, soft-bits
        # + FFT correlation at 48 kHz takes ~750 ms per call and the
        # runner's 50 ms step tick collapses, breaking the link.
        lookback_n = min(buf.size, _RX_LOOKBACK_SAMPLES_AT_48K * self.config.sample_rate // 48000)
        window_lo = max(lower, buf.size - lookback_n)
        if window_lo > upper:
            window_lo = lower
        soft_lo = max(0, window_lo)
        soft_hi = min(buf.size, upper + total_burst + sps)
        soft_window = buf[soft_lo:soft_hi]
        if soft_window.size < (upper - window_lo) + template.size:
            soft_window = buf  # fall back to full search if window too tight
            soft_lo = 0
        soft = _compute_soft_bits(
            soft_window,
            self.config.mark_hz,
            self.config.space_hz,
            self.config.sample_rate,
            sps,
            carrier_cache=self._carrier_cache,
        )
        tpl_cache = (
            self._template_fft_cache_100 if baud == 100 else self._template_fft_cache_200
        )
        peak = _find_sync_peak(
            soft, template,
            start_offset=window_lo - soft_lo,
            max_offset=upper - soft_lo,
            template_cache=tpl_cache,
        )
        if peak is None:
            return None
        peak_idx_in_soft, inverted, peak_abs, noise_floor = peak
        # v146: a noise lock passes the ratio test on most ticks; a real sync
        # also has a high normalised correlation. See SYNC_PEAK_MIN_RNORM.
        min_rnorm = SYNC_PEAK_MIN_RNORM if self.sync_min_rnorm is None else self.sync_min_rnorm
        if min_rnorm > 0.0:
            seg = soft[peak_idx_in_soft: peak_idx_in_soft + template.size]
            denom = float(np.linalg.norm(template)) * float(np.linalg.norm(seg))
            if denom <= 0.0 or float(peak_abs) / denom < min_rnorm:
                return None
        sync_start_in_buf = peak_idx_in_soft + soft_lo
        result = self._decode_from_sync_start(buf, baud, sync_start_in_buf, inverted)
        if result is None:
            return None
        if not result.decoded.crc_ok:
            # v148: a real sync (ratio + floor passed) whose 21 guesses all
            # failed. Stage 2 of find_frame_with_soft decodes this position
            # with soft bits for HARQ instead of searching again.
            self._stage1_rejected = (
                baud, sync_start_in_buf, bool(inverted),
                float(peak_abs) / float(noise_floor),
            )
            return None
        if payload_must_contain is not None and payload_must_contain not in result.decoded.payload_bytes:
            return None
        # Return offset such that the runner's
        #   consumed = offset + n_bytes*8*sps + guard
        # advances past the entire burst. offset = sync_start + sync_hdr
        # puts the runner's payload-end calculation at the nominal end of
        # the burst (drift fluctuations of < 1 sample/symbol are absorbed
        # by the existing decode_guard_s margin).
        payload_offset = sync_start_in_buf + sync_hdr_samples
        return FrameSearchHit(offset=payload_offset, baud=baud, result=result)

    def find_cs(
        self,
        buf: np.ndarray,
        step_samples: Optional[int] = None,
        start_offset: int = 0,
        max_offset: Optional[int] = None,
    ) -> Optional[Tuple[int, CsDecodeResult]]:
        tones = self._tones_100
        sps = tones.sps
        template = self._corr_template_100
        total_burst = self._samples_per_cs_v2
        if buf.size < total_burst:
            return None
        upper = max_offset if max_offset is not None else (buf.size - total_burst)
        upper = min(upper, buf.size - total_burst)
        lower = max(0, start_offset)
        if lower > upper:
            return None
        # See find_frame for why the search window is capped.
        lookback_n = min(buf.size, _RX_LOOKBACK_SAMPLES_AT_48K * self.config.sample_rate // 48000)
        window_lo = max(lower, buf.size - lookback_n)
        if window_lo > upper:
            window_lo = lower
        soft_lo = max(0, window_lo)
        soft_hi = min(buf.size, upper + total_burst + sps)
        soft_window = buf[soft_lo:soft_hi]
        if soft_window.size < (upper - window_lo) + template.size:
            soft_window = buf
            soft_lo = 0
        soft = _compute_soft_bits(
            soft_window,
            self.config.mark_hz,
            self.config.space_hz,
            self.config.sample_rate,
            sps,
            carrier_cache=self._carrier_cache,
        )
        peak = _find_sync_peak(
            soft, template,
            start_offset=window_lo - soft_lo,
            max_offset=upper - soft_lo,
            template_cache=self._template_fft_cache_100,
        )
        if peak is None:
            return None
        peak_idx_in_soft, inverted, _, _ = peak
        sync_start_in_buf = peak_idx_in_soft + soft_lo
        cs = self._decode_cs_from_sync_start(buf, sync_start_in_buf, inverted)
        if cs is None:
            return None
        payload_offset = sync_start_in_buf + self.sync_header_samples_100
        return payload_offset, cs
