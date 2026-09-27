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
VGR4FSK modem — 4-FSK with triple-cascade FEC (Viterbi + Golay + Reed-Solomon).

Operates in the 800-1250 Hz audio band with 4-FSK, 50 baud.
Triple FEC: Viterbi K=7 R=1/2 → Golay (24,12,8) → Reed-Solomon RS(8,4).
Block interleaving (64-bit blocks) and Gray-coded dibit mapping.

Net data rate ~1.2 byte/sec — designed for extreme robustness.

TX frame:
  [Preamble: 16 sym binary FSK] [Sync word: 16 sym binary FSK] [Data: N sym 4-FSK]

RX: continuous listener — accumulate audio, correlate with reference tones,
    sync search, progressive FEC decode.

Public API (mirrors FHSSModem / CSSModem):
  modulate(payload)       → np.ndarray  (TX audio)
  process_buffer(block)   → str         (decoded text or "")
  _reset()
  set_sync_callback(cb)
  set_center_freq / set_tx_freq / set_rx_freq

Independent of all other modems (FHSS, CSS, Olivia, SCAMP, etc.).
"""

from __future__ import annotations

import math
import numpy as np
import threading
import time as _time_mod
from functools import lru_cache
from typing import Optional, List, Callable

try:
    import config as _default_config
except ImportError:
    _default_config = None

from vgr4fsk_protocol import VGR4FSKProtocol
from fec_viterbi import ViterbiK7R12, _bits_to_bytes as _vtb_bits_to_bytes
from fec_golay import Golay2412
from fec_rs import ReedSolomon84Enhanced

# ---------------------------------------------------------------------------
#  Module-level FEC instances (shared across all VGR4FSKModem instances)
# ---------------------------------------------------------------------------

_rs_fec = ReedSolomon84Enhanced()
_golay_fec = Golay2412()
_viterbi_fec = ViterbiK7R12()


# ---------------------------------------------------------------------------
#  Viterbi block cache
# ---------------------------------------------------------------------------
#
# The receiver decodes the WHOLE accumulated message every FEC round, so a
# 611-character reception Viterbi-decodes its first block 180 times.  Measured
# on a live capture: the last round costs 0.99 s, of which 0.86 s is
# _decode_from_llr over 812 blocks - and every one of those blocks except the
# handful at the end held exactly the same bits as the round before.
#
# That cost is not merely wasted, it loses audio.  The receiving station's
# PortAudio input holds 0.040 s and refuses to be configured past 0.100 s on
# the test PC, so a round that keeps the interpreter busy for a fifth of a second
# makes the driver throw input away.  Measured live: callback gaps rising from
# 60 ms early in a reception to 297 ms late in it, clustered on the 10-second
# FEC cadence, with "input overflow" logged once they passed ~150 ms.  Ten lost
# symbols displace every symbol after them and no FEC in the chain can undo it,
# which is why the message decoded perfectly to character 469 and was garbage
# from there.
#
# The de-interleaver works on fixed 64-bit chunks, so a complete chunk never
# changes as more audio arrives, and a Viterbi block built from complete chunks
# is settled for good.  Rather than reason about which blocks those are, this
# keys the cache on the block's own contents: identical input, identical
# output, by definition.  A stale or shifted block simply misses.
#
# 4096 entries is about 3000 characters of message; the receiver holds one
# reception at a time and the LRU order matches the order the rounds walk.
_VITERBI_BLOCK_CACHE_SIZE = int(
    getattr(_default_config, "VGR4FSK_VITERBI_BLOCK_CACHE", 4096))


@lru_cache(maxsize=_VITERBI_BLOCK_CACHE_SIZE)
def _viterbi_block_decode(coded_bytes: bytes, conf_bytes: bytes) -> tuple:
    """Viterbi-decode ONE block. Pure, and therefore safe to memoise.

    Takes the block's coded bits packed MSB-first into ``bytes`` and the
    per-bit confidences as raw float64 ``bytes`` (v92): the caller rebuilds
    every block's key each round, and hashing a bytes object is one C call
    where building two 60-element tuples for 800 blocks was a measurable
    share of the round.  Unpacking happens only on a miss.

    Returns ``(data_bytes, reencode_ratio)``.  ``data_bytes`` is None when
    the decoder returned too few bits - the caller turns that into the
    zero-bytes the downstream Golay/RS stages need to stay aligned - and the
    ratio is None with it, because there is nothing to re-encode and compare.
    The accept/reject threshold stays with the caller so it is not baked into
    a cache key.
    """
    coded = np.unpackbits(
        np.frombuffer(coded_bytes, dtype=np.uint8)
    )[:_viterbi_fec.coded_bits_per_block].tolist()
    coded_conf = np.frombuffer(conf_bytes, dtype=np.float64).tolist()
    avg_conf = sum(coded_conf) / len(coded_conf) if coded_conf else 0.5
    llr = _viterbi_fec._bits_conf_to_llr(coded, coded_conf, avg_conf)
    info_bits, _pm = _viterbi_fec._decode_from_llr(llr, terminated=True)
    if len(info_bits) < _viterbi_fec.data_bytes_per_block * 8:
        return None, None
    info_bits = info_bits[:_viterbi_fec.data_bytes_per_block * 8]
    reenc = _viterbi_fec._encode_bits(info_bits, terminate=True)
    match_count = sum(1 for a, b in zip(reenc, coded) if int(a) == int(b))
    ratio = match_count / len(reenc) if reenc else 0.0
    return bytes(_vtb_bits_to_bytes(list(info_bits))), ratio


# ---------------------------------------------------------------------------
#  Golay chunk cache
# ---------------------------------------------------------------------------
#
# Same disease one stage down (v92): the FEC round re-decodes the WHOLE
# accumulated message, and once the Viterbi stage was memoised (v70) the Golay
# stage became the round's cost.  Profiled on a failed live
# capture: 127.7 s of a 209 s replay in Golay decode, of
# which 83.9 s in _hard_nearest_neighbor - a pure-Python search over all 4096
# codewords that 37 % of the chunks fell back to, about 8 ms per call, 10404
# calls.  Worst single round 0.459 s against the 0.020 s of input the sound
# card can hold - the round loses audio exactly as the Viterbi comment above
# explains, and the callback gaps on both stations followed the FEC cadence.
#
# decode_chunk is called here WITHOUT conf, so it is a pure function of the
# 24-bit word: identical input, identical output.  Memoised, the same replay
# costs 6.9 s of FEC with a worst round of 0.089 s (95 % hit rate).
# fec_golay.py is shared through fec_api and stays untouched; the cache
# belongs here with the caller that guarantees the conf-less call.
#
# 4096 entries is about 3000 characters of message (a chunk carries 12 info
# bits and RS has doubled the byte count), the same reach as the Viterbi
# cache above.  Keyed on the chunk's own 24 bits: stale is a miss, never a
# wrong answer.
_GOLAY_CHUNK_CACHE_SIZE = int(
    getattr(_default_config, "VGR4FSK_GOLAY_CHUNK_CACHE", 4096))


@lru_cache(maxsize=_GOLAY_CHUNK_CACHE_SIZE)
def _golay_chunk_decode(val24: int) -> int:
    """Golay-decode ONE 24-bit chunk. Pure, and therefore safe to memoise."""
    return _golay_fec.decode_chunk(val24)


# ---------------------------------------------------------------------------
#  Bit/byte helpers
# ---------------------------------------------------------------------------

def _bits_to_bytes(bits: List[int]) -> List[int]:
    out: List[int] = []
    for i in range(0, len(bits), 8):
        if i + 8 > len(bits):
            break
        byte = 0
        for j in range(8):
            byte = (byte << 1) | bits[i + j]
        out.append(byte)
    return out


def _bytes_to_bits(data: List[int]) -> List[int]:
    bits: List[int] = []
    for b in data:
        for i in range(7, -1, -1):
            bits.append((b >> i) & 1)
    return bits


# ---------------------------------------------------------------------------
#  Block interleaver
# ---------------------------------------------------------------------------

def _build_perm(n: int, depth: int) -> List[int]:
    d = max(1, int(depth))
    cols = int(math.ceil(float(n) / float(d)))
    perm: List[int] = []
    for c in range(cols):
        for r in range(d):
            i = r * cols + c
            if i < n:
                perm.append(i)
    if len(perm) != n:
        return list(range(n))
    return perm


def _block_interleave(bits: List[int], block_size: int, depth: int = 8,
                      tail: bool = False) -> List[int]:
    """Block-interleave in `block_size`-bit blocks, `depth` rows.

    Default (64, depth 8, tail passthrough) is the plain VGR4FSK air format.
    The deep-interleave variant (v123) uses big blocks with more rows and
    ALSO interleaves the final partial block with a permutation of its own
    length, so a fade at the end of a message is spread like any other."""
    out: List[int] = []
    perm = _build_perm(block_size, depth)
    for start in range(0, len(bits), block_size):
        chunk = bits[start:start + block_size]
        if len(chunk) == block_size:
            out.extend([chunk[perm[i]] for i in range(block_size)])
        elif tail and len(chunk) > 1:
            tp = _build_perm(len(chunk), depth)
            out.extend([chunk[tp[i]] for i in range(len(chunk))])
        else:
            out.extend(chunk)
    return out


def _block_deinterleave(bits: List[int], block_size: int) -> List[int]:
    out: List[int] = []
    perm = _build_perm(block_size, 8)
    for start in range(0, len(bits), block_size):
        chunk = bits[start:start + block_size]
        if len(chunk) == block_size:
            restored = [0] * block_size
            for i in range(block_size):
                restored[perm[i]] = chunk[i]
            out.extend(restored)
        else:
            out.extend(chunk)
    return out


def _block_deinterleave_floats(vals: List[float], block_size: int) -> List[float]:
    out: List[float] = []
    perm = _build_perm(block_size, 8)
    for start in range(0, len(vals), block_size):
        chunk = vals[start:start + block_size]
        if len(chunk) == block_size:
            restored = [0.0] * block_size
            for i in range(block_size):
                restored[perm[i]] = chunk[i]
            out.extend(restored)
        else:
            out.extend(chunk)
    return out


# ---------------------------------------------------------------------------
#  Triple FEC encode/decode (Viterbi + Golay + RS)
# ---------------------------------------------------------------------------

def _triple_fec_encode(data: List[int], ilv_block: int, ilv_depth: int = 8,
                       ilv_tail: bool = False) -> List[int]:
    """Encode bytes through RS → Golay → Viterbi → interleave → bits."""
    padded = list(data)
    while len(padded) % 4 != 0:
        padded.append(0)
    rs_coded: List[int] = []
    for i in range(0, len(padded), 4):
        rs_coded.extend(_rs_fec.encode_block(padded[i:i + 4]))
    rs_bits = _bytes_to_bits(rs_coded)
    golay_bits: List[int] = []
    for i in range(0, len(rs_bits), 12):
        val12 = 0
        for b in rs_bits[i:i + 12]:
            val12 = (val12 << 1) | b
        val24 = _golay_fec.encode_chunk(val12)
        for j in range(23, -1, -1):
            golay_bits.append((val24 >> j) & 1)
    v_input = _bits_to_bytes(golay_bits)
    v_input.extend([0] * 16)
    bits = _bytes_to_bits(_viterbi_fec.encode(v_input))
    return _block_interleave(bits, ilv_block, ilv_depth, ilv_tail)


# Why the last squelch rejection happened, for the debug log.  The squelch
# judges the WHOLE accumulated message, so on a long reception it is worth
# knowing which of the two gates fired and how close it was.
_squelch_reason: List[str] = []


def _triple_fec_decode(
    all_data_dibits: List[tuple],
    all_data_confs: List[float],
    ilv_block: int,
    viterbi_reenc_min_ratio: float,
    demod_conf_floor: float,
    squelch_enabled: bool,
    squelch_viterbi_min_ratio: float,
    squelch_rs_max_fail_ratio: float,
    squelch_min_printable_ratio: float,
    rs_map_out: Optional[List[bool]] = None,
    ilv_depth: int = 8,
    ilv_tail: bool = False,
) -> str:
    """Decode dibits through de-interleave → Viterbi → Golay → RS → text.

    ilv_depth / ilv_tail mirror _block_interleave (v123 deep-interleave
    variant); the defaults are the plain air format and leave every earlier
    caller byte-identical.

    The whole-message bit shuffling in here is numpy (v92).  This function
    runs over the ENTIRE accumulated message every FEC round, and once both
    block decodes were memoised the round's cost WAS the shuffling: measured
    on the 26000-dibit reference message, a warm round spent nearly all of
    its 60 ms appending to lists in the pure-Python bit/byte helpers and
    building tuple cache keys - still over the audio budget, with both
    caches hitting on every block.  The same pass through packbits /
    unpackbits and a vectorised de-interleave costs a few milliseconds.
    """
    n_dib = len(all_data_dibits)
    bits = np.fromiter(
        (b for d in all_data_dibits for b in d), dtype=np.uint8, count=2 * n_dib)
    conf = np.repeat(
        np.fromiter(all_data_confs, dtype=np.float64, count=n_dib), 2)

    # De-interleave, vectorised: complete ilv_block-bit blocks are gathered
    # through the inverse permutation; the tail passes through unchanged,
    # exactly as _block_deinterleave does.
    perm = np.asarray(_build_perm(ilv_block, ilv_depth), dtype=np.intp)
    inv = np.empty_like(perm)
    inv[perm] = np.arange(len(perm), dtype=np.intp)
    nfull = (len(bits) // ilv_block) * ilv_block
    tail_b, tail_c = bits[nfull:], conf[nfull:]
    if ilv_tail and len(tail_b) > 1:
        # Deep-interleave variant: the final partial block was interleaved
        # with a permutation of its own length (see _block_interleave); the
        # caller has already cut the stream to the true message length.
        tp = np.asarray(_build_perm(len(tail_b), ilv_depth), dtype=np.intp)
        tinv = np.empty_like(tp)
        tinv[tp] = np.arange(len(tp), dtype=np.intp)
        tail_b, tail_c = tail_b[tinv], tail_c[tinv]
    if nfull:
        bits = np.concatenate(
            [bits[:nfull].reshape(-1, ilv_block)[:, inv].reshape(-1),
             tail_b])
        conf = np.concatenate(
            [conf[:nfull].reshape(-1, ilv_block)[:, inv].reshape(-1),
             tail_c])
    elif ilv_tail:
        bits, conf = tail_b, tail_c
    pad = (-len(bits)) % 8
    if pad:
        bits = np.concatenate([bits, np.zeros(pad, dtype=np.uint8)])
        conf = np.concatenate([conf, np.full(pad, demod_conf_floor)])

    cbpb = _viterbi_fec.coded_bytes_per_block
    cbits = _viterbi_fec.coded_bits_per_block
    nblocks = (len(bits) // 8) // cbpb
    vit_total = 0
    vit_ok = 0
    vit_fail = 0
    vit_ratios: List[float] = []

    # Number of data bytes each Viterbi block contributes to g_out.
    # On any per-block failure we MUST emit this many zero-bytes (treated as
    # erasures) so that downstream Golay (12->24 bit chunks) and RS (8-byte
    # blocks) stay aligned with the encoder layout. Skipping silently
    # de-aligns the bit stream and destroys all subsequent decoding.
    _DBPB = _viterbi_fec.data_bytes_per_block

    g_out = bytearray()
    if nblocks:
        blk_bits = bits[:nblocks * cbpb * 8].reshape(nblocks, cbpb * 8)
        blk_conf = conf[:nblocks * cbpb * 8].reshape(nblocks, cbpb * 8)
        coded_packed = np.packbits(blk_bits[:, :cbits], axis=1)
        for k in range(nblocks):
            # Memoised on the block's own contents: every round but the first
            # re-decodes blocks it has already decoded, unchanged.
            data_bytes, ratio = _viterbi_block_decode(
                coded_packed[k].tobytes(), blk_conf[k, :cbits].tobytes())
            vit_total += 1
            if data_bytes is None:
                vit_fail += 1
                g_out.extend(b"\x00" * _DBPB)
                continue
            vit_ratios.append(ratio)
            if ratio < viterbi_reenc_min_ratio:
                vit_fail += 1
                g_out.extend(b"\x00" * _DBPB)
                continue
            vit_ok += 1
            g_out.extend(data_bytes)

    g_bits = np.unpackbits(np.frombuffer(bytes(g_out), dtype=np.uint8))
    n24 = len(g_bits) // 24
    rs_bytes: List[int] = []
    if n24:
        w24 = (np.int64(1) << np.arange(23, -1, -1, dtype=np.int64))
        vals = g_bits[:n24 * 24].reshape(n24, 24).astype(np.int64) @ w24
        # Memoised on the chunk's own bits: every round but the first
        # re-decodes chunks it has already decoded, unchanged.
        v12 = np.fromiter(
            (_golay_chunk_decode(int(v)) for v in vals),
            dtype=np.int64, count=n24)
        rs_bits = ((v12[:, None] >> np.arange(11, -1, -1)) & 1).astype(np.uint8)
        rs_bits = rs_bits.reshape(-1)
        rs_bytes = np.packbits(rs_bits[:(len(rs_bits) // 8) * 8]).tolist()
    decoded_data: List[int] = []
    rs_total = 0
    rs_ok = 0
    rs_fail = 0
    for i in range(0, len(rs_bytes), 8):
        if i + 8 > len(rs_bytes):
            break
        block = rs_bytes[i:i + 8]
        rs_total += 1
        decoded = _rs_fec.decode_block(block)
        if rs_map_out is not None:
            rs_map_out.append(bool(decoded))
        if decoded:
            rs_ok += 1
            decoded_data.extend(decoded)
        else:
            rs_fail += 1
            # A failed block used to contribute NOTHING, which breaks the same
            # rule the Viterbi stage above documents and enforces: every stage
            # must emit its block's worth of bytes or everything after it moves
            # to the wrong position.  Measured on a captured live reception,
            # that is what froze the decode at 468 bytes while thousands more
            # dibits arrived - the message could not grow past its first failed
            # block.  RS(8,4) is systematic, so the first four bytes of the
            # block are the data as received: emitting those keeps every later
            # block aligned AND keeps the characters the channel got right,
            # which is nearly all of them.  A few wrong characters beat a hole
            # that stops the message (v69).
            decoded_data.extend(block[:4])

    avg_vit = sum(vit_ratios) / len(vit_ratios) if vit_ratios else 0
    rs_fail_ratio = rs_fail / rs_total if rs_total > 0 else 1.0

    if squelch_enabled and vit_total > 0:
        if avg_vit < squelch_viterbi_min_ratio:
            _squelch_reason.append(
                "viterbi avg=%.3f < %.3f (blocks=%d)"
                % (avg_vit, squelch_viterbi_min_ratio, vit_total))
            return []
        if rs_fail_ratio > squelch_rs_max_fail_ratio:
            _squelch_reason.append(
                "rs fail=%.3f > %.3f (%d of %d blocks)"
                % (rs_fail_ratio, squelch_rs_max_fail_ratio, rs_fail, rs_total))
            return []

    return decoded_data


# ---------------------------------------------------------------------------
#  4-FSK demodulate helper
# ---------------------------------------------------------------------------

def _demodulate_symbol(
    symbol: np.ndarray,
    ref_sin: np.ndarray,
    ref_cos: np.ndarray,
    conf_floor: float,
    conf_ceil: float,
) -> tuple:
    s = ref_sin @ symbol
    c = ref_cos @ symbol
    energies = np.sqrt(s ** 2 + c ** 2)
    match = int(np.argmax(energies))
    total = float(np.sum(energies)) + 1e-10
    confidence = float(energies[match]) / total
    if match == 0:
        b1, b2 = 0, 0
    elif match == 1:
        b1, b2 = 0, 1
    elif match == 2:
        b1, b2 = 1, 1
    else:
        b1, b2 = 1, 0
    return (b1, b2), max(conf_floor, min(conf_ceil, confidence)), energies


# ===========================================================================
#  VGR4FSKModem
# ===========================================================================

class VGR4FSKModem:
    """4-FSK modem with triple FEC (Viterbi + Golay + Reed-Solomon).

    Public API mirrors FHSSModem / CSSModem:
      modulate(payload)       → np.ndarray  (TX audio)
      process_buffer(block)   → str         (decoded text or "")
      _reset()
      set_sync_callback(cb)
      set_center_freq / set_tx_freq / set_rx_freq
    """

    def __init__(
        self,
        protocol: Optional[VGR4FSKProtocol] = None,
        config_obj=None,
        debug: bool = False,
    ):
        cfg = config_obj or _default_config
        self.config = cfg
        self.debug = debug

        # --- core parameters ---
        self.sample_rate: float = float(getattr(cfg, "VGR4FSK_SAMPLE_RATE", 48000))
        self.baud_rate: float = float(getattr(cfg, "VGR4FSK_BAUD_RATE", 50))
        self.center_freq: float = float(getattr(cfg, "VGR4FSK_CENTER_FREQ", 1500.0))
        self.tone_spacing: float = float(getattr(cfg, "VGR4FSK_TONE_SPACING", 150.0))
        self.tx_volume: float = float(getattr(cfg, "VGR4FSK_TX_VOLUME", 0.8))
        self.ilv_block: int = int(getattr(cfg, "VGR4FSK_ILV_BLOCK", 64))

        # tone frequencies (Gray-coded dibit mapping)
        self.freq_00: float = self.center_freq - 1.5 * self.tone_spacing
        self.freq_01: float = self.center_freq - 0.5 * self.tone_spacing
        self.freq_11: float = self.center_freq + 0.5 * self.tone_spacing
        self.freq_10: float = self.center_freq + 1.5 * self.tone_spacing

        # amplitude / phase keying
        self.amp_0: float = float(getattr(cfg, "VGR4FSK_AMP_0", 0.7))
        self.amp_1: float = float(getattr(cfg, "VGR4FSK_AMP_1", 1.0))
        self.phase_0: float = float(getattr(cfg, "VGR4FSK_PHASE_0", 0.0))
        self.phase_1: float = float(getattr(cfg, "VGR4FSK_PHASE_1", 3.141592653589793))

        # sync
        self.sync_preamble: List[int] = list(
            getattr(cfg, "VGR4FSK_SYNC_PREAMBLE",
                    [1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0])
        )
        self.sync_word: List[int] = list(
            getattr(cfg, "VGR4FSK_SYNC_WORD",
                    [1, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 1, 0, 1, 1, 1])
        )
        # The unlocked search keeps preamble+sync bits of history per
        # hypothesis, so the preamble gate can look at the bits that preceded
        # a sync-word match (see _sync_preamble_min_match).
        self._sync_hist_len: int = len(self.sync_preamble) + len(self.sync_word)

        # Stream markers (v96).  SCAMP-style periodic resync: every
        # VGR4FSK_MARKER_INTERVAL_DIBITS data dibits the transmitter inserts
        # a fixed 16-dibit marker - the bitwise complement of the sync word,
        # on the same two outer tones, so it correlates 0/16 against the
        # lock search and can never cause a false lock.  The receiver
        # re-finds each marker near its expected position; a marker found
        # off-nominal measures EXACTLY how many symbols a mid-reception
        # audio stall dropped (or inserted), and the dibit counting is
        # corrected at that marker - so a slip damages at most the one
        # inter-marker segment that contained it instead of the whole tail.
        self._markers_enabled: bool = bool(
            getattr(cfg, "VGR4FSK_STREAM_MARKERS_ENABLED", True))
        self._marker_interval: int = max(
            0, int(getattr(cfg, "VGR4FSK_MARKER_INTERVAL_DIBITS", 500) or 0))
        self._marker_search_win: int = max(
            1, int(getattr(cfg, "VGR4FSK_MARKER_SEARCH_WINDOW", 16) or 16))
        self._marker_min_match: int = max(
            1, int(getattr(cfg, "VGR4FSK_MARKER_MIN_MATCH", 13) or 13))
        _marker_src = [0 if b else 1 for b in self.sync_word]
        self._marker_dibits: List[tuple] = [
            (1, 0) if b else (0, 0) for b in _marker_src]
        self._marker_bits: List[int] = [
            bit for d in self._marker_dibits for bit in d]

        # Deep-interleave variant (v123): see config.VGR4FSK_FEC_VARIANT.
        # "VGR" = plain air format (64-bit depth-8 blocks, tail passthrough);
        # "DI" = _di_block-bit blocks, _di_depth rows, tail interleaved too.
        # self.ilv_block stays the plain 64 in both variants: slip repair
        # keys its search step and its minimum-length guard on it.
        self._fec_variant: str = str(
            getattr(cfg, "VGR4FSK_FEC_VARIANT", "VGR") or "VGR").upper().strip()
        if self._fec_variant != "DI":
            self._fec_variant = "VGR"
        self._di_block: int = max(
            64, int(getattr(cfg, "VGR4FSK_DI_ILV_BLOCK", 2048) or 2048))
        self._di_depth: int = max(
            1, int(getattr(cfg, "VGR4FSK_DI_ILV_DEPTH", 32) or 32))
        self._di_search_bits: int = max(
            64, int(getattr(cfg, "VGR4FSK_DI_EOS_TAIL_SEARCH_BITS", 512) or 512))
        self._di_eos_bits: Optional[int] = None

        # RX thresholds
        self.threshold: float = float(getattr(cfg, "VGR4FSK_THRESHOLD", 0.02))
        self.silence_timeout: int = int(getattr(cfg, "VGR4FSK_SILENCE_TIMEOUT", 25))
        # End-of-signal after a weak signal (v130, config.py VGR4FSK_EOS_*):
        # the fraction of the running mean energy that counts as silence,
        # whether that mean is frozen to signal-like symbols, how many silent
        # symbols the stall rules need, and the demod-confidence fallback.
        # The defaults here are the pre-v130 behaviour.
        self._eos_signal_frac: float = float(getattr(cfg, "VGR4FSK_EOS_SIGNAL_FRAC", 0.15))
        self._eos_freeze_avg: bool = bool(getattr(cfg, "VGR4FSK_EOS_FREEZE_AVG", False))
        self._eos_min_silence: int = int(getattr(cfg, "VGR4FSK_EOS_MIN_SILENCE_SYMBOLS", 10))
        self._eos_conf_ema_n: int = int(getattr(cfg, "VGR4FSK_EOS_CONF_EMA_N", 0) or 0)
        self._eos_conf_floor: float = float(getattr(cfg, "VGR4FSK_EOS_CONF_FLOOR", 0.45))
        self._eos_conf_floor_adapt: bool = bool(
            getattr(cfg, "VGR4FSK_EOS_CONF_FLOOR_ADAPT", False))
        self.min_data_symbols: int = int(getattr(cfg, "VGR4FSK_MIN_DATA_SYMBOLS", 50))
        self.demod_conf_floor: float = float(getattr(cfg, "VGR4FSK_DEMOD_CONF_FLOOR", 0.05))
        self.demod_conf_ceil: float = float(getattr(cfg, "VGR4FSK_DEMOD_CONF_CEIL", 1.0))
        self.viterbi_reenc_min_ratio: float = float(
            getattr(cfg, "VGR4FSK_VITERBI_REENC_MIN_RATIO", 0.55)
        )

        # AGC
        self._agc_enabled: bool = bool(getattr(cfg, "VGR4FSK_AGC_ENABLED", True))
        self._agc_noise_window: int = int(getattr(cfg, "VGR4FSK_AGC_NOISE_WINDOW", 200))
        self._agc_multiplier: float = float(getattr(cfg, "VGR4FSK_AGC_MULTIPLIER", 4.0))
        self._agc_min_samples: int = int(getattr(cfg, "VGR4FSK_AGC_MIN_SAMPLES", 30))

        # FFT sync
        self._fft_sync_enabled: bool = bool(getattr(cfg, "VGR4FSK_FFT_SYNC_ENABLED", True))
        self._fft_sync_min_match: int = int(getattr(cfg, "VGR4FSK_FFT_SYNC_MIN_MATCH", 16))
        self._fft_sync_fallback_match: int = int(
            getattr(cfg, "VGR4FSK_FFT_SYNC_FALLBACK_MATCH", 15)
        )
        # The sync word alone is not enough evidence to lock on: with eight
        # phase hypotheses at 50 symbols/s, a 15-16/16 sync-word match walks
        # out of plain noise every few minutes, and the RSID burst that
        # precedes every transmission is a real signal the energy gate below
        # cannot reject (measured live: B locked match=15/16
        # conf=0.392 energy=3.32 on the RSID sweep, four seconds BEFORE the
        # real preamble, which then passed unseen into the dead lock - the
        # whole message was lost; A locked 16/16 on bare noise four times in
        # the same run).  A real transmission always sends the alternating
        # preamble immediately before the sync word, on the same two outer
        # tones the sync word uses, so requiring the preamble in the bits
        # before the sync word costs a healthy signal nothing.
        self._sync_preamble_min_match: int = int(
            getattr(cfg, "VGR4FSK_SYNC_PREAMBLE_MIN_MATCH", 13)
        )
        # Combined-evidence floor over BOTH pattern gates (v97).  Passing each
        # gate at its own minimum is not the same as being a real preamble:
        # measured live, B locked on the rising front of A's call at
        # exactly the per-gate minima - match=15/16 pre=13/16 (sum 28,
        # conf 0.355, energy 3.23) - while every one of the 62 healthy locks
        # across the v95/v96 sweeps read 16/16 + 16/16 (sum 32, energy
        # 25-182).  Confidence and energy cannot arbitrate: healthy locks go
        # down to conf 0.384, and an absolute energy floor would reject
        # genuinely weak signals the FEC could still decode.  The combined
        # pattern evidence separates cleanly - 30 sits two bits above the
        # observed junk and two below every observed real lock.
        self._sync_min_total_match: int = int(
            getattr(cfg, "VGR4FSK_SYNC_MIN_TOTAL_MATCH", 30)
        )
        self._high_conf_nosync_count: int = int(
            getattr(cfg, "VGR4FSK_HIGH_CONF_SYNC_NOSYNC_COUNT", 8)
        )
        # Parallel sub-symbol phase hypotheses for the unlocked sync search.
        # The search correlates 16 HARD bits, one per symbol, and the slicer is
        # free-running while unlocked - so which sub-symbol phase those bits
        # are sampled at is pure chance.  At a skewed phase the matched-filter
        # energy splits between neighbouring symbols, and on a live capture
        # that split costs sync bits: measured on three captures, the best sync match stops at 14 of 16
        # against a requirement of 15, the confidence gate starves alongside
        # it, and a healthy signal is never locked.  Replaying the same
        # capture shifted by fractions of a symbol decoded it perfectly from
        # 3 of 16 phases and not at all from the other 13 - live, luck decides
        # which phase the receiver stands in when the 0.64 s preamble+sync
        # passes.  Running the same search at 8 phases an eighth of a symbol
        # apart caps the skew at a sixteenth of a symbol, where the energy
        # split (94/6) no longer costs sync bits.  1 restores the v80 single-
        # phase search.
        self._sync_phase_hyps: int = max(
            1, int(getattr(cfg, "VGR4FSK_SYNC_PHASE_HYPOTHESES", 8) or 1)
        )

        # squelch
        self._squelch_enabled: bool = bool(getattr(cfg, "VGR4FSK_SQUELCH_ENABLED", True))
        self._squelch_min_conf: float = float(
            getattr(cfg, "VGR4FSK_SQUELCH_MIN_CONFIDENCE", 0.40)
        )
        self._squelch_viterbi_min_ratio: float = float(
            getattr(cfg, "VGR4FSK_SQUELCH_VITERBI_MIN_RATIO", 0.62)
        )
        self._squelch_rs_max_fail_ratio: float = float(
            getattr(cfg, "VGR4FSK_SQUELCH_RS_MAX_FAIL_RATIO", 0.50)
        )
        self._squelch_min_printable: float = float(
            getattr(cfg, "VGR4FSK_SQUELCH_MIN_PRINTABLE_RATIO", 0.80)
        )
        # Symbol-timing gate (see process_buffer).  The probe distance is what
        # makes it work at all: one sample either side of a 960-sample symbol
        # moves the matched-filter energy by well under a percent, which is
        # unmeasurable, so a gate probing that close either never fires or
        # dithers on noise.  An eighth of a symbol gives a difference far above
        # the noise, and the parabola through the three points then puts a
        # number on the offset instead of just its sign.
        self._timing_gate_enable: bool = bool(
            getattr(cfg, "VGR4FSK_RX_TIMING_GATE_ENABLE", True)
        )
        self._tg_probe: int = max(
            1, int(getattr(cfg, "VGR4FSK_RX_TIMING_PROBE_DIV", 8) or 8)
        )
        self._tg_gain: float = float(
            getattr(cfg, "VGR4FSK_RX_TIMING_GATE_GAIN", 0.25)
        )
        self._tg_hyst: float = float(
            getattr(cfg, "VGR4FSK_RX_TIMING_GATE_HYST", 0.05)
        )
        # Sub-symbol phase acquisition, run once per lock.  The timing gate
        # above TRACKS; it cannot ACQUIRE, because its discriminator is a
        # parabola through probes an eighth of a symbol either side and that
        # only has meaning near the peak.  Half a symbol away it is measuring
        # the trough, where the curvature has the wrong sign and the gate
        # either stalls or crawls.  So the phase is searched directly instead,
        # over one symbol period, at this many candidate positions.
        self._phase_acq_steps: int = max(
            0, int(getattr(cfg, "VGR4FSK_RX_PHASE_ACQ_STEPS", 120) or 0)
        )
        # How many symbols each candidate phase is scored over.  Four is
        # measured, not guessed: fewer lets a same-tone pair of neighbours tie
        # with the true phase, more delays the search behind another audio
        # block for no gain.
        self._phase_acq_symbols: int = max(
            1, int(getattr(cfg, "VGR4FSK_RX_PHASE_ACQ_SYMBOLS", 4) or 4)
        )
        self._phase_acq_pending: bool = False
        # Frame alignment, settled once per reception against the FEC.
        self._frame_offset_max: int = max(
            0, int(getattr(cfg, "VGR4FSK_FRAME_ALIGN_MAX_SYMBOLS", 2) or 0)
        )
        self._frame_align_min_bytes: int = max(
            4, int(getattr(cfg, "VGR4FSK_FRAME_ALIGN_MIN_BYTES", 16) or 16)
        )
        self._frame_offset: int = 0
        self._frame_offset_found: bool = False
        self._tg_hist: Optional[np.ndarray] = None
        self._tg_mu: float = 0.0
        self._tg_shifts: int = 0

        # bandpass filter
        self._bp_enabled: bool = bool(getattr(cfg, "VGR4FSK_BP_ENABLED", True))
        self._bp_order: int = int(getattr(cfg, "VGR4FSK_BP_ORDER", 4))
        bp_margin = float(getattr(cfg, "VGR4FSK_BP_MARGIN_HZ", 100.0))
        self._bp_low: float = self.freq_00 - bp_margin
        self._bp_high: float = self.freq_10 + bp_margin

        # timing
        self._lock_silence_end_min_s: float = float(
            getattr(cfg, "VGR4FSK_LOCK_SILENCE_END_MIN_LOCK_SEC", 2.5)
        )
        self._lock_no_text_sec: float = float(
            getattr(cfg, "VGR4FSK_LOCK_NO_NEW_TEXT_SEC", 6.0)
        )
        self._lock_min_age_text_stall: float = float(
            getattr(cfg, "VGR4FSK_LOCK_MIN_AGE_FOR_TEXT_STALL_SEC", 8.0)
        )
        self._lock_min_age_no_text: float = float(
            getattr(cfg, "VGR4FSK_LOCK_MIN_AGE_FOR_NO_TEXT_SEC", 12.0)
        )

        self._dot_every: int = int(
            getattr(cfg, "VGR4FSK_DOT_EVERY_SYMBOLS", 20)
        )
        self._decode_try_every: int = int(
            getattr(cfg, "VGR4FSK_DECODE_TRY_EVERY_SYMBOLS", 50)
        )

        # derived
        self.sps: int = int(self.sample_rate / self.baud_rate)
        self.samples_per_symbol: int = self.sps
        # One sync hypothesis every sps/K samples; the last one reads span
        # samples past the hypothesis-0 window, so the unlocked slicer must
        # hold that much extra audio before it processes a symbol.
        self._sync_hyp_step: int = max(1, self.sps // self._sync_phase_hyps)
        self._sync_hyp_span: int = (self._sync_phase_hyps - 1) * self._sync_hyp_step
        self._tx_freq: float = self.center_freq
        self._rx_freq: float = self.center_freq

        # reference tones for RX correlation
        t = np.arange(self.sps) / self.sample_rate
        freqs = [self.freq_00, self.freq_01, self.freq_11, self.freq_10]
        self._ref_sin = np.array([np.sin(2 * np.pi * f * t) for f in freqs], dtype=np.float32)
        self._ref_cos = np.array([np.cos(2 * np.pi * f * t) for f in freqs], dtype=np.float32)

        # FFT sync bin indices
        self._fft_window = np.hanning(self.sps).astype(np.float32)
        freq_res = self.sample_rate / self.sps
        self._fft_bin_00 = int(round(self.freq_00 / freq_res))
        self._fft_bin_10 = int(round(self.freq_10 / freq_res))

        # bandpass filter state
        self._bp_sos = None
        self._bp_zi = None
        if self._bp_enabled:
            try:
                from scipy.signal import butter, sosfilt_zi
                nyq = self.sample_rate / 2.0
                lo = max(0.001, min(self._bp_low / nyq, 0.999))
                hi = max(lo + 0.001, min(self._bp_high / nyq, 0.999))
                self._bp_sos = butter(self._bp_order, [lo, hi], btype="band", output="sos")
                self._bp_zi = sosfilt_zi(self._bp_sos).astype("float32")
            except Exception:
                self._bp_sos = None
                self._bp_zi = None

        # protocol
        self.proto = protocol if protocol is not None else VGR4FSKProtocol()

        # sync callback
        self._sync_callback: Optional[Callable] = None
        self._sync_lock = threading.Lock()

        # progress callback (dots / partial text)
        self._progress_callback: Optional[Callable] = None
        self._progress_lock = threading.Lock()

        # RX state
        self._decode_result_lock = threading.Lock()
        self._decode_result: Optional[str] = None
        self._decode_running = False

        # RX timeline follows the AUDIO stream (samples/sample_rate), not the
        # wall clock: lock-age and text-stall gating must behave identically
        # when blocks arrive in a burst (queue backlog, RSID buffered-replay
        # after a mode switch). Monotone — never reset.
        self._stream_t: float = 0.0

        self._reset()

    # --------------------------------------------------------------- reset
    def _reset(self):
        self._log("STATE", f"_reset() locked={getattr(self, '_is_locked', '?')} "
                  f"dibits={len(getattr(self, '_data_dibits', []))}")
        self._buffer = np.array([], dtype="float32")
        self._frame_offset = 0
        self._frame_offset_found = False
        self._tg_hist = None
        self._tg_mu = 0.0
        self._bit_histories: List[List[int]] = [
            [] for _ in range(self._sync_phase_hyps)]
        self._fft_bit_histories: List[List[int]] = [
            [] for _ in range(self._sync_phase_hyps)]
        self._is_locked = False
        self._dots_count = 0
        self._data_dibits: List[tuple] = []
        self._data_confs: List[float] = []
        self._markers_present: Optional[bool] = None
        self._di_eos_bits = None
        self._silence_count = 0
        self._nosync_signal_counts = [0] * self._sync_phase_hyps
        self._nosync_silence = 0
        self._noise_history: List[float] = []
        self._adaptive_threshold: float = self.threshold
        self._locked_energy_sum: float = 0.0
        self._locked_energy_n: int = 0
        self._conf_ema: float = 0.0
        self._conf_sum: float = 0.0
        self._conf_n: int = 0
        self._lock_time: float = 0.0
        self._last_new_text_time: float = 0.0
        self._printed_text_len = 0
        self._last_decoded_text = ""
        with self._decode_result_lock:
            self._decode_result = None
        self._emit_sync(False, 0.0)
        self._emit_progress("done", "")

    # --------------------------------------------------------------- sync callback
    def set_sync_callback(self, cb):
        with self._sync_lock:
            self._sync_callback = cb

    def _emit_sync(self, synced: bool, score: float, extra: str = ""):
        with self._sync_lock:
            cb = self._sync_callback
        if cb is None:
            return
        try:
            proto = "VGR4FSK/V+G+RS"
            if extra:
                proto = f"{proto} {extra}"
            cb(synced, float(score), proto, self._rx_freq)
        except Exception:
            pass

    # --------------------------------------------------------------- progress callback
    def set_progress_callback(self, cb):
        with self._progress_lock:
            self._progress_callback = cb

    def _emit_progress(self, event: str, data: str = ""):
        """Emit progress events: 'dot', 'text', 'done'."""
        with self._progress_lock:
            cb = self._progress_callback
        if cb is None:
            return
        try:
            cb(event, data)
        except Exception:
            pass

    # --------------------------------------------------------------- freq management
    def set_center_freq(self, freq_hz: float):
        old = self.center_freq
        self.center_freq = float(freq_hz)
        self._tx_freq = self.center_freq
        self._rx_freq = self.center_freq
        self._rebuild_tone_refs()
        self._log("FREQ", f"set_center_freq {old:.1f} -> {self.center_freq:.1f} Hz")

    def set_tx_freq(self, freq_hz: float):
        self._tx_freq = float(freq_hz)
        self._log("FREQ", f"set_tx_freq -> {self._tx_freq:.1f} Hz")

    def set_rx_freq(self, freq_hz: float):
        old = self.center_freq
        self._rx_freq = float(freq_hz)
        self.center_freq = float(freq_hz)
        self._rebuild_tone_refs()
        self._log("FREQ", f"set_rx_freq {old:.1f} -> {self.center_freq:.1f} Hz")

    def _rebuild_tone_refs(self):
        """Recalculate tone frequencies and reference matrices after center freq change."""
        self.freq_00 = self.center_freq - 1.5 * self.tone_spacing
        self.freq_01 = self.center_freq - 0.5 * self.tone_spacing
        self.freq_11 = self.center_freq + 0.5 * self.tone_spacing
        self.freq_10 = self.center_freq + 1.5 * self.tone_spacing

        t = np.arange(self.sps) / self.sample_rate
        freqs = [self.freq_00, self.freq_01, self.freq_11, self.freq_10]
        self._ref_sin = np.array([np.sin(2 * np.pi * f * t) for f in freqs], dtype=np.float32)
        self._ref_cos = np.array([np.cos(2 * np.pi * f * t) for f in freqs], dtype=np.float32)

        freq_res = self.sample_rate / self.sps
        self._fft_bin_00 = int(round(self.freq_00 / freq_res))
        self._fft_bin_10 = int(round(self.freq_10 / freq_res))

        if self._bp_enabled:
            try:
                from scipy.signal import butter, sosfilt_zi
                bp_margin = float(getattr(self.config, "VGR4FSK_BP_MARGIN_HZ", 100.0))
                nyq = self.sample_rate / 2.0
                lo = max(0.001, min((self.freq_00 - bp_margin) / nyq, 0.999))
                hi = max(lo + 0.001, min((self.freq_10 + bp_margin) / nyq, 0.999))
                self._bp_sos = butter(self._bp_order, [lo, hi], btype="band", output="sos")
                self._bp_zi = sosfilt_zi(self._bp_sos).astype("float32")
            except Exception:
                pass

    def fec_from_name(self, name: str) -> str:
        """"DI" for the deep-interleave variant (RSID label, config value or
        the FEC-menu label), "VGR" for everything else."""
        n = str(name or "").upper().strip()
        return "DI" if (n == "DI" or "DEEP" in n) else "VGR"

    # ===================================================================
    #  TX — modulate
    # ===================================================================

    def _log(self, tag: str, msg: str) -> None:
        if not self.debug:
            return
        try:
            print(f"[VGR4FSK:{tag}] {msg}")
        except UnicodeEncodeError:
            # A decoded character the console cannot represent must not take a
            # decode round down with it: the log line sits inside the try that
            # wraps the FEC decode, so the exception was costing that round's
            # text (seen on a cp1252 console as "exception: 'charmap' codec
            # can't encode character").
            safe = msg.encode("ascii", "replace").decode("ascii")
            print(f"[VGR4FSK:{tag}] {safe}")

    def modulate(self, payload, fec_type: Optional[str] = None) -> np.ndarray:
        """Encode payload → VGR4FSK audio waveform (float32).

        fec_type "VGR" = plain air format, "DI" = deep-interleave variant
        (v123); None = the variant this modem was built with
        (config.VGR4FSK_FEC_VARIANT), which is what the offline harnesses
        rely on."""
        fec = self.fec_from_name(fec_type) if fec_type else self._fec_variant
        frame = self.proto.encode(payload)
        if fec == "DI":
            bits = _triple_fec_encode(frame, self._di_block, self._di_depth, True)
        else:
            bits = _triple_fec_encode(frame, self.ilv_block)

        sps = self.sps
        t_sym = np.linspace(0, 1.0 / self.baud_rate, sps, endpoint=False)
        if len(bits) % 2 != 0:
            bits.append(0)

        # Stream markers: a fixed 16-dibit resync pattern after every
        # _marker_interval data dibits (only where more data follows), so
        # the receiver can re-anchor its dibit counting mid-reception.
        n_markers = 0
        if self._markers_enabled and self._marker_interval > 0:
            step = 2 * self._marker_interval
            with_markers: List[int] = []
            for i in range(0, len(bits), step):
                with_markers.extend(bits[i:i + step])
                if i + step < len(bits):
                    with_markers.extend(self._marker_bits)
                    n_markers += 1
            bits = with_markers

        sync_bits = list(self.sync_preamble) + list(self.sync_word)
        parts: List[np.ndarray] = []

        for b in sync_bits:
            f = self.freq_10 if b == 1 else self.freq_00
            parts.append(self.amp_1 * np.sin(2 * np.pi * f * t_sym))

        for i in range(0, len(bits), 2):
            b1, b2 = bits[i], bits[i + 1]
            if b1 == 0 and b2 == 0:
                f = self.freq_00
            elif b1 == 0 and b2 == 1:
                f = self.freq_01
            elif b1 == 1 and b2 == 1:
                f = self.freq_11
            else:
                f = self.freq_10
            amp = self.amp_1 if b1 == 1 else self.amp_0
            phase = self.phase_1 if b2 == 1 else self.phase_0
            window = np.hanning(sps)
            parts.append(amp * np.sin(2 * np.pi * f * t_sym + phase) * window)

        audio = np.concatenate(parts).astype(np.float32)
        audio *= self.tx_volume
        self._log("TX", f"payload={len(payload) if isinstance(payload,str) else '?'} chars, "
                  f"fec={fec}, frame={len(frame)}B, bits={len(bits)}, markers={n_markers}, "
                  f"symbols={len(bits)//2}, audio={len(audio)} samples "
                  f"({len(audio)/self.sample_rate:.1f}s), "
                  f"cf={self.center_freq:.0f}Hz, vol={self.tx_volume}")
        return audio

    # ===================================================================
    #  RX — process_buffer (called from audio callback)
    # ===================================================================

    def process_buffer(self, block: np.ndarray) -> str:
        """Process incoming audio block. Returns decoded text or ''."""
        if self._bp_sos is not None and self._bp_zi is not None:
            try:
                from scipy.signal import sosfilt
                chunk, self._bp_zi = sosfilt(self._bp_sos, block.flatten(), zi=self._bp_zi)
                chunk = chunk.astype("float32")
            except Exception:
                chunk = block.flatten()
        else:
            chunk = block.flatten()

        self._stream_t += len(chunk) / float(self.sample_rate)
        self._buffer = np.concatenate([self._buffer, chunk])
        sps = self.sps
        result_text = ""

        d = max(1, sps // self._tg_probe)
        # Room for the late probe, which reads d samples past the symbol -
        # or, while unlocked, for the last sync phase hypothesis, which reads
        # span samples past it.  Re-evaluated every iteration because a lock
        # or an end-of-signal flips the requirement mid-loop.
        while len(self._buffer) >= sps + (
                d if self._is_locked else max(d, self._sync_hyp_span)):
            if self._phase_acq_pending:
                # The last candidate starts just under a symbol in and is
                # scored over _phase_acq_symbols, so the whole search needs one
                # symbol more than it scores.  Short of that the search would
                # quietly give up on the later candidates and leave the phase
                # where it was - it did, and half the phases stayed wrong.  If
                # the block did not carry them, wait for the next one; nothing
                # is lost by waiting, the audio stays in the buffer.
                if len(self._buffer) < (self._phase_acq_symbols + 1) * sps:
                    break
                off = self._acquire_phase()
                self._phase_acq_pending = False
                self._tg_mu = 0.0
                self._tg_hist = None
                self._buffer = self._buffer[off:]
                self._log("SYNC", f"phase acquisition: boundary moved "
                          f"{off - sps:+d} samples ({(off - sps) / sps:+.2f} "
                          f"symbol) from where the sync lock left it")
                continue

            symbol = self._buffer[:sps]

            s = self._ref_sin @ symbol
            c = self._ref_cos @ symbol
            energies = np.sqrt(s ** 2 + c ** 2)
            match = int(np.argmax(energies))
            total_energy = float(np.sum(energies))
            confidence = float(energies[match]) / (total_energy + 1e-10)

            # Symbol-timing gate.  Symbols used to be sliced at a fixed cadence
            # with no tracking at all, so any difference between the two
            # stations' sample clocks slid the sampling window until nothing
            # decoded: measured offline, 20 ppm over a 611-character message
            # (530 s, 26500 symbols) already produced zero characters.  The
            # winning tone's matched-filter energy is measured an eighth of a
            # symbol early and late, a parabola through the three points gives
            # the offset in samples, and the symbol boundary moves by at most
            # one sample per symbol - about 1000 ppm of correction authority.
            shift = 0
            if (self._timing_gate_enable and self._is_locked
                    and self._tg_hist is not None and len(self._tg_hist) >= d
                    and total_energy >= self._adaptive_threshold):
                rs = self._ref_sin[match]
                rc = self._ref_cos[match]
                late = self._buffer[d:sps + d]
                e_late = float(np.hypot(rs @ late, rc @ late))
                early = np.concatenate((self._tg_hist[-d:], symbol[:sps - d]))
                e_early = float(np.hypot(rs @ early, rc @ early))
                e0 = float(energies[match])
                denom = e_early - 2.0 * e0 + e_late
                if (denom < -1e-12
                        and abs(e_late - e_early) >= self._tg_hyst * max(e0, 1e-9)):
                    # Peak of the parabola, in units of the probe distance.
                    frac = 0.5 * (e_early - e_late) / denom
                    offset = max(-1.0, min(1.0, frac)) * float(d)
                    self._tg_mu += self._tg_gain * offset
                    if self._tg_mu >= 1.0:
                        shift = 1
                        self._tg_mu -= 1.0
                    elif self._tg_mu <= -1.0:
                        shift = -1
                        self._tg_mu += 1.0
                    if shift:
                        self._tg_shifts += 1

            consumed = sps + shift
            self._tg_hist = self._buffer[max(0, consumed - d):consumed].copy()
            self._buffer = self._buffer[consumed:]

            # AGC
            if self._agc_enabled:
                if total_energy < self._adaptive_threshold:
                    self._noise_history.append(total_energy)
                    if len(self._noise_history) > self._agc_noise_window:
                        self._noise_history.pop(0)
                if len(self._noise_history) >= self._agc_min_samples:
                    noise_floor = sum(self._noise_history) / len(self._noise_history)
                    self._adaptive_threshold = max(
                        self.threshold, noise_floor * self._agc_multiplier
                    )

            if not self._is_locked:
                result_text = self._process_unlocked(
                    symbol, match, total_energy, confidence
                )
            else:
                result_text = self._process_locked(
                    symbol, match, total_energy, confidence
                )

            if result_text:
                break

        with self._decode_result_lock:
            if self._decode_result is not None:
                result_text = self._decode_result
                self._decode_result = None

        return result_text or ""

    def _acquire_phase(self) -> int:
        """Search one symbol period for the best sub-symbol sampling phase.

        The sync search correlates 16 hard bits, and a hard bit survives a
        sampling window that straddles two symbols - so a lock can be declared
        at any sub-symbol phase, including the worst one.  Measured with a
        lead-in of 0.44 symbol before the audio: sync word 16/16, per-symbol
        tone confidence collapsing from 0.99 to 0.42 over the first 350 dibits,
        and not one character delivered out of a ten-character line.

        The lock has already handed one symbol back to the buffer, so index
        sps is the boundary the slicer believes in and the search runs over
        [0, sps) - that is, the boundary only ever moves BACKWARDS, by less
        than a symbol.  The two answers a phase search can give are the same
        boundary one symbol apart, and only this one is safe: moving back at
        worst captures one extra leading dibit, which `_decode_aligned`
        removes, while moving forward would DROP the first data dibit, and no
        offset search can put a dibit back.  Measured: a forward move of 0.49
        symbol delivered nothing while the backward move of the same boundary
        delivered the line.

        The score is the per-symbol tone confidence - the same number the
        demodulator uses - averaged over the first `_phase_acq_symbols`
        symbols.  Absolute energy is the wrong score here: the modulator
        varies the amplitude with the first bit of the dibit, so the energy of
        a window says as much about which symbols it covers as about how well
        it covers them.  Confidence over one symbol is wrong too, because each
        symbol is Hanning-windowed, so a window straddling two symbols carrying
        the SAME tone also scores 1.0; averaging over four symbols makes that
        coincidence cost more than it wins.

        Run once per lock.  A residual of up to `sps // _phase_acq_steps`
        samples is left to the timing gate, which is what it is good at.
        """
        sps = self.sps
        n = self._phase_acq_symbols
        step = max(1, sps // max(1, self._phase_acq_steps))
        best_off, best_q = sps, -1.0
        for off in range(0, sps, step):
            if off + n * sps > len(self._buffer):
                break
            q = 0.0
            for k in range(n):
                w = self._buffer[off + k * sps:off + (k + 1) * sps]
                e = np.hypot(self._ref_sin @ w, self._ref_cos @ w)
                q += float(np.max(e)) / (float(np.sum(e)) + 1e-10)
            if q > best_q:
                best_q, best_off = q, off
        return best_off

    def _process_unlocked(
        self, symbol, match, total_energy, confidence
    ) -> str:
        """Process one symbol while not sync-locked.

        The sync search runs at `_sync_phase_hyps` sub-symbol phases in
        parallel, each an eighth of a symbol apart with its own preamble+sync
        bit history and its own confidence gate.  Hypothesis 0 is the slicer's own
        boundary and behaves exactly as the single search did; hypothesis k
        reads its window k*step samples later.  A match on hypothesis k moves
        the symbol boundary by k*step and locks - the per-lock phase search
        (`_acquire_phase`) then fine-tunes from there as before.  See the
        constructor comment for the measured failure this covers: at a skewed
        phase the sync match of a healthy signal stops at 14 of 16 and the
        lock never happens.
        """
        sps = self.sps
        step = self._sync_hyp_step
        span = self._sync_hyp_span
        # The consumed symbol plus the next span samples: window k is
        # ext[k*step : k*step + sps].  process_buffer only enters here with
        # span samples still in the buffer, so ext is always complete.
        ext = (symbol if span == 0
               else np.concatenate([symbol, self._buffer[:span]]))

        squelch_conf = (
            self._squelch_min_conf if self._squelch_enabled
            else 0.30
        )

        best_k = -1
        best_match = 0
        best_conf = 0.0
        best_energy = 0.0
        best_pre = 0
        for k in range(self._sync_phase_hyps):
            if k == 0:
                w = symbol
                m, te, conf = match, total_energy, confidence
            else:
                w = ext[k * step:k * step + sps]
                s = self._ref_sin @ w
                c = self._ref_cos @ w
                energies = np.sqrt(s ** 2 + c ** 2)
                m = int(np.argmax(energies))
                te = float(np.sum(energies))
                conf = float(energies[m]) / (te + 1e-10)

            bit = 1 if m >= 2 else 0
            hist = self._bit_histories[k]
            hist.append(bit)
            if len(hist) > self._sync_hist_len:
                hist.pop(0)

            fft_bit = bit
            if self._fft_sync_enabled:
                fft_mag = np.abs(np.fft.rfft(w * self._fft_window))
                e00 = float(fft_mag[self._fft_bin_00]) if self._fft_bin_00 < len(fft_mag) else 0.0
                e10 = float(fft_mag[self._fft_bin_10]) if self._fft_bin_10 < len(fft_mag) else 0.0
                fft_bit = 1 if e10 > e00 else 0
            fft_hist = self._fft_bit_histories[k]
            fft_hist.append(fft_bit)
            if len(fft_hist) > self._sync_hist_len:
                fft_hist.pop(0)

            if conf > squelch_conf and te > self._adaptive_threshold:
                self._nosync_signal_counts[k] += 1
            else:
                self._nosync_signal_counts[k] = max(0, self._nosync_signal_counts[k] - 1)

            if k == 0:
                if total_energy < self._adaptive_threshold and self._nosync_signal_counts[0] > 0:
                    self._nosync_silence += 1
                else:
                    if total_energy >= self._adaptive_threshold:
                        self._nosync_silence = 0

            if len(hist) == self._sync_hist_len:
                n_pre = len(self.sync_preamble)
                sync_match = sum(
                    1 for a, b in zip(hist[n_pre:], self.sync_word) if a == b
                )
                fft_match = (
                    sum(1 for a, b in zip(fft_hist[n_pre:], self.sync_word) if a == b)
                    if len(fft_hist) == self._sync_hist_len
                    else 0
                )

                fft_sync = (
                    self._fft_sync_enabled
                    and fft_match >= self._fft_sync_min_match
                    and self._nosync_signal_counts[k] > self._high_conf_nosync_count
                )
                fallback_sync = (
                    sync_match >= self._fft_sync_fallback_match
                    and self._nosync_signal_counts[k] > self._high_conf_nosync_count
                )
                exact_sync = hist[n_pre:] == self.sync_word

                hyp_match = max(sync_match, fft_match)
                # The sync word's last symbol carries the transmitter's tone,
                # so a match whose own symbol sits at the noise floor is junk
                # bits, not a signal.  Measured live:
                # the RSID burst before a transmission charged the signal
                # gate, and in the silent gap between RSID and preamble one
                # of the eight hypotheses hit 15/16 on junk - LOCKED at
                # energy 0.00 against threshold 0.02, three seconds BEFORE
                # the real sync word, which then passed unseen while the
                # slicer captured "data".  The whole 18.6 s reply was eaten
                # by one premature lock and the QSO died on it.
                #
                # The energy gate cannot catch a premature lock on the RSID
                # burst itself, which is a real signal in the same band
                # (measured live, see _sync_preamble_min_match), so
                # every lock type also has to see the alternating preamble in
                # the bits that came before the sync word.  Either history may
                # supply it: the same slicer that met the sync gate is the
                # natural witness, but at a skewed phase one of the two reads
                # the preamble better, exactly as with the sync word itself.
                pre_match = sum(
                    1 for a, b in zip(hist[:n_pre], self.sync_preamble) if a == b
                )
                fft_pre_match = (
                    sum(1 for a, b in zip(fft_hist[:n_pre], self.sync_preamble) if a == b)
                    if len(fft_hist) == self._sync_hist_len
                    else 0
                )
                pre_best = max(pre_match, fft_pre_match)
                preamble_ok = pre_best >= self._sync_preamble_min_match
                if ((exact_sync or fft_sync or fallback_sync)
                        and preamble_ok
                        and te > self._adaptive_threshold):
                    if hyp_match + pre_best < self._sync_min_total_match:
                        # Both pattern gates at their individual minima at
                        # once is junk territory, not a weak signal - see
                        # _sync_min_total_match.  Say so, so a live log shows
                        # the near-lock instead of hiding it.
                        self._log("SYNC", f"REJECT match={hyp_match}/16 "
                                  f"pre={pre_best}/{len(self.sync_preamble)} "
                                  f"sum<{self._sync_min_total_match} "
                                  f"conf={conf:.3f} energy={te:.2f} "
                                  f"hyp={k}/{self._sync_phase_hyps}")
                    # Neighbouring hypotheses can both clear the bar on the
                    # same symbol; the one that read the signal best wins.
                    elif (hyp_match > best_match
                            or (hyp_match == best_match and conf > best_conf)):
                        best_k, best_match = k, hyp_match
                        best_conf, best_energy = conf, te
                        best_pre = pre_best

        if best_k >= 0:
            k = best_k
            self._is_locked = True
            if self._phase_acq_steps > 0:
                # Hand hypothesis k's last sync symbol back, so the phase
                # search can move the boundary BACKWARDS - see _acquire_phase
                # for why it must never move forwards.  symbol[k*step:] plus
                # the buffer is exactly the audio from that symbol's start:
                # the timing gate does not run while unlocked, so the consumed
                # samples are exactly `symbol`.  For k=0 this is the whole
                # consumed symbol, as before.
                self._phase_acq_pending = True
                self._buffer = np.concatenate([symbol[k * step:], self._buffer])
            elif k * step:
                # No phase search configured: move the boundary to hypothesis
                # k directly.  The gate history predates the move, so let the
                # next symbol re-prime it.
                self._buffer = self._buffer[k * step:]
                self._tg_mu = 0.0
                self._tg_hist = None
            self._frame_offset = 0
            self._frame_offset_found = False
            self._data_dibits = []
            self._data_confs = []
            self._printed_text_len = 0
            self._last_decoded_text = ""
            self._nosync_signal_counts = [0] * self._sync_phase_hyps
            self._nosync_silence = 0
            self._fft_bit_histories = [
                [] for _ in range(self._sync_phase_hyps)]
            self._lock_time = self._stream_t
            self._last_new_text_time = 0.0
            self._silence_count = 0
            self._dots_count = 0
            self._log("SYNC", f"LOCKED match={best_match}/16 "
                      f"pre={best_pre}/{len(self.sync_preamble)} "
                      f"conf={best_conf:.3f} "
                      f"energy={best_energy:.2f} thr={self._adaptive_threshold:.2f} "
                      f"cf={self.center_freq:.0f}Hz "
                      f"hyp={k}/{self._sync_phase_hyps} boundary+{k * step}smp")
            self._emit_sync(True, best_conf)
            self._emit_progress("start", f"{best_match}/16")

        return ""

    def _marker_match(self, dibits: list, q: int) -> int:
        """Hard-match score (0-16) of the stream marker at dibit position q."""
        m = 0
        for i, md in enumerate(self._marker_dibits):
            if dibits[q + i] == md:
                m += 1
        return m

    def _strip_markers(self, dibits: list, confs: list,
                       seams_out: Optional[list] = None) -> tuple:
        """Remove the periodic stream markers and repair the dibit counting.

        Markers sit after every _marker_interval data dibits.  Each is
        searched within +/-_marker_search_win of its expected position -
        relative to the previous marker's FOUND position, so corrections
        accumulate across multiple stalls.  A marker found d dibits early
        means d symbols vanished from the segment before it (found late:
        d symbols were inserted); the segment is padded with erasure
        dibits (or trimmed) AT ITS END, so everything after the marker
        counts correctly again and the damage stays inside the one
        segment that contained the stall.  The seam segment itself is
        then a normal case for _repair_slips, which now searches one
        bounded segment instead of the whole stream.

        Old-format compatibility: a reception that shows no marker at the
        first two expected positions is a markerless (pre-v96) stream and
        passes through untouched, so old recordings and peers still
        decode; the decision is cached per reception.  A single marker
        lost to a fade mid-stream is skipped at its nominal position
        without correction.
        """
        if (not self._markers_enabled or self._marker_interval <= 0
                or self._markers_present is False):
            return dibits, confs
        interval = self._marker_interval
        mlen = len(self._marker_dibits)
        win = self._marker_search_win
        if self._markers_present is None:
            hits = 0
            checked = 0
            for k in (1, 2):
                nominal = k * interval + (k - 1) * mlen
                if nominal + mlen + win > len(dibits):
                    break
                checked += 1
                best = 0
                for q in range(max(0, nominal - win), nominal + win + 1):
                    s = self._marker_match(dibits, q)
                    if s > best:
                        best = s
                if best >= self._marker_min_match:
                    hits += 1
                    break
            if hits:
                self._markers_present = True
                self._log("MARKER", "stream markers detected")
            else:
                if checked >= 2:
                    self._markers_present = False
                    self._log("MARKER", "no stream markers "
                              "(old-format reception), decoding as-is")
                return dibits, confs
        out_d: list = []
        out_c: list = []
        pos = 0
        k = 0
        while True:
            nominal = pos + interval
            if nominal + mlen > len(dibits):
                out_d.extend(dibits[pos:])
                out_c.extend(confs[pos:])
                break
            k += 1
            q_lo = max(pos, nominal - win)
            q_hi = min(nominal + win, len(dibits) - mlen)
            best_q, best_s = nominal, -1
            for q in range(q_lo, q_hi + 1):
                s = self._marker_match(dibits, q)
                if s > best_s:
                    best_s, best_q = s, q
            if best_s >= self._marker_min_match:
                q = best_q
            else:
                # Marker faded out: assume the nominal position and
                # correct nothing here.
                q = nominal
                self._log("MARKER", f"marker {k} not found "
                          f"(best {best_s}/{mlen}), assuming nominal")
            seg_d = dibits[pos:q]
            seg_c = confs[pos:q]
            delta = len(seg_d) - interval
            if delta < 0:
                # Lost symbols: pad with erasures at the segment end so the
                # tail counts right; the true slip position inside the
                # segment is unknown here, so the seam is reported to
                # _repair_slips, which moves the erasures to the position
                # the FEC likes best (a length-preserving rotation).
                seg_d = seg_d + [(0, 0)] * (-delta)
                seg_c = seg_c + [self.demod_conf_floor] * (-delta)
                if seams_out is not None:
                    seams_out.append((len(out_d), len(out_d) + interval,
                                      delta))
            elif delta > 0:
                seg_d = seg_d[:interval]
                seg_c = seg_c[:interval]
                if seams_out is not None:
                    seams_out.append((len(out_d), len(out_d) + interval,
                                      delta))
            if delta:
                self._log("MARKER", f"marker {k} found {delta:+d} dibit(s) "
                          f"off nominal ({best_s}/{mlen} match) - counting "
                          f"corrected, seam in segment {k}")
            out_d.extend(seg_d)
            out_c.extend(seg_c)
            pos = q + mlen
        return out_d, out_c

    def _fec_decode(self, db: list, cf: list, squelch: bool = True,
                    rs_map_out: Optional[list] = None) -> list:
        """_triple_fec_decode with this modem's variant (plain or deep) applied."""
        di = self._fec_variant == "DI"
        return _triple_fec_decode(
            db, cf, self._di_block if di else self.ilv_block,
            self.viterbi_reenc_min_ratio, self.demod_conf_floor,
            self._squelch_enabled if squelch else False,
            self._squelch_viterbi_min_ratio, self._squelch_rs_max_fail_ratio,
            self._squelch_min_printable, rs_map_out=rs_map_out,
            ilv_depth=self._di_depth if di else 8, ilv_tail=di)

    def _di_decode(self, db: list, cf: list, eos: bool) -> list:
        """Deep-interleave decode (v123).

        Mid-reception only completed blocks can be de-interleaved, so the
        partial tail is dropped (progressive text advances per block).  At
        end-of-signal the tail's length is unknown: the receiver counts
        trailing noise symbols after the sender stops (26 live, ~180 in the
        offline harness) and the message length sits inside the very block
        it cannot de-interleave yet.  The transmitted bit count is always a
        multiple of 64 (8-byte Viterbi blocks), so every multiple of 64
        within _di_search_bits below the received length is tried; the
        first that passes CRC with EVERY RS block intact wins outright
        (v131), else the CRC-passing length with the best RS map, else the
        one that decodes the most RS blocks.  The winning length is kept
        for _repair_slips.

        Why the RS map gates the CRC (v131): the protocol's CRC check is
        lenient - it accepts a 2-bit CRC difference or one flipped payload
        bit - so a WRONG tail length passes it roughly once in 120 tries
        for a 53-character message.  Since the v130 end-of-signal comes
        2-3 s after the sender stops, 100-150 trailing noise dibits sit
        above the true length and 3-5 wrong lengths are tried first; on the
        air the length 5504 + 192 passed the CRC with
        12/16 RS blocks and B showed 'FEMTEN ORD0TA..' instead of 'FEMTEN
        ORD TILBAKE' (reproduced offline on the recording).  A wrong length
        always fails the tail's RS blocks; the true one passes them all.
        """
        blk = self._di_block // 2
        if not eos:
            keep = (len(db) // blk) * blk
            return self._fec_decode(db[:keep], cf[:keep]) if keep else []
        hi = ((2 * len(db)) // 64) * 64
        lo = max(64, hi - self._di_search_bits)
        best_raw: list = []
        best_score, best_bits = -1, None
        crc_raw: list = []
        crc_score, crc_bits, crc_n = -1, None, 0
        for nbits in range(hi, lo - 1, -64):
            k = nbits // 2
            rs_map: List[bool] = []
            raw = self._fec_decode(db[:k], cf[:k], squelch=False, rs_map_out=rs_map)
            rs_ok = sum(rs_map)
            if raw and self.proto.decode(raw, check_crc=True):
                if rs_ok == len(rs_map):
                    self._di_eos_bits = nbits
                    self._log("DI", f"tail search: {nbits} bits CRC OK "
                              f"({rs_ok}/{len(rs_map)} RS blocks)")
                    return raw
                self._log("DI", f"tail search: {nbits} bits CRC OK but only "
                          f"{rs_ok}/{len(rs_map)} RS blocks - suspect, searching on")
                if rs_ok > crc_score:
                    crc_raw, crc_score, crc_bits, crc_n = raw, rs_ok, nbits, len(rs_map)
            if rs_ok > best_score:
                best_raw, best_score, best_bits = raw, rs_ok, nbits
        if crc_bits is not None and crc_score >= best_score:
            self._di_eos_bits = crc_bits
            self._log("DI", f"tail search: {crc_bits} bits CRC OK "
                      f"({crc_score}/{crc_n} RS blocks, the best RS map)")
            return crc_raw
        self._di_eos_bits = best_bits
        self._log("DI", f"tail search: no CRC in {hi}..{lo} bits, best "
                  f"{best_bits} ({best_score} RS blocks OK)")
        if best_bits and self._squelch_enabled:
            k = best_bits // 2
            return self._fec_decode(db[:k], cf[:k])   # squelch verdict on the text shown
        return best_raw

    def _decode_aligned(self, eos: bool = False) -> list:
        """FEC-decode the captured dibits, finding the frame alignment once.

        eos=True marks the end-of-signal decode: the deep-interleave
        variant then runs its tail-length search (see _di_decode), and an
        alignment that passes CRC beats a longer one that does not.

        The sync search declares a lock on a 16-symbol binary correlation, and
        that correlation can match while the data stream is a WHOLE SYMBOL off
        the transmitter's frame - measured, sync 16/16 and per-symbol tone
        confidence 0.99 with every RS block failing from the first one.  Since
        each symbol carries exactly one dibit, a whole-symbol frame error is a
        one-dibit offset in the captured list, so it is cheap to settle it
        against the FEC itself instead of trusting the correlation: try the
        first few offsets, keep the one that decodes, and stay on it for the
        rest of the reception.  Sub-sample timing is a separate problem and is
        handled by the timing gate in process_buffer.
        """
        if self._frame_offset_found:
            offsets = [self._frame_offset]
        else:
            offsets = list(range(self._frame_offset_max + 1))

        best_raw: list = []
        best_off = 0
        best_ok = False
        for off in offsets:
            if off >= len(self._data_dibits):
                break
            db, cf = self._strip_markers(
                self._data_dibits[off:], self._data_confs[off:])
            if self._fec_variant == "DI":
                raw = self._di_decode(db, cf, eos)
                ok = bool(raw) and eos and bool(
                    self.proto.decode(raw, check_crc=True))
            else:
                raw = self._fec_decode(db, cf)
                ok = False
            # A wrong alignment still returns a few bytes of nonsense, so the
            # test is which offset decodes MOST - taking the first non-empty
            # answer settles on the wrong one and never recovers.  (Plain
            # variant: ok is always False, so this is the length test alone.)
            if raw and (ok, len(raw)) > (best_ok, len(best_raw)):
                best_raw = raw
                best_off = off
                best_ok = ok
                if ok:
                    break

        if (not self._frame_offset_found
                and len(best_raw) >= self._frame_align_min_bytes):
            self._frame_offset = best_off
            self._frame_offset_found = True
            if best_off:
                self._log("SYNC", f"frame alignment: sync was {best_off} symbol(s) "
                          f"off, decoding from dibit {best_off} "
                          f"({len(best_raw)} bytes against the alternatives)")
        return best_raw

    def _repair_slips(self) -> str:
        """Realign the captured dibit stream after a mid-reception sample slip.

        An audio stall drops samples silently (no PortAudio flag, measured
        live) and shifts every later symbol against the frame
        grid: demod confidence stays high because the tones are still clean,
        but every RS block after the slip fails and the tail decodes as
        garbage.  Since each symbol is one dibit, a whole-symbol slip is a
        one-dibit insertion or deletion in the captured list - the same
        insight _decode_aligned uses for the initial frame alignment - so it
        can be settled against the FEC itself: find the first run of failed
        RS blocks, map it back to a stream position (the interleaver only
        permutes within 64-bit blocks, so position survives the pipeline),
        and retry the decode with 1-3 dibits inserted or deleted near that
        position.  The alignment that repairs the most RS blocks wins; a
        repaired stream that passes CRC ends the search outright.  Up to
        VGR4FSK_SLIP_REPAIR_MAX_SLIPS separate slips are repaired (a 531 s
        reception can take more than one stall), each searched past the
        previous fix.  The block containing the seam itself stays corrupt,
        so the whole-message CRC may still fail after a correct repair;
        best-effort text is then returned exactly as progressive decode
        already does, because the value is the realigned tail.

        Runs ONLY at end-of-signal after the plain decode failed, so the
        clean path never pays for it.  Cost is bounded by
        VGR4FSK_SLIP_REPAIR_BUDGET_S, kept below the RX audio queue depth.
        """
        if not getattr(self.config, "VGR4FSK_SLIP_REPAIR_ENABLED", True):
            return ""
        off = self._frame_offset if self._frame_offset_found else 0
        # Markers first: they both remove the marker dibits and pre-correct
        # any slip they could see, so the search below only has to handle
        # what is left (a seam inside one segment, or a markerless stream).
        seams: list = []
        dibits, confs = self._strip_markers(
            list(self._data_dibits[off:]), list(self._data_confs[off:]),
            seams_out=seams)
        n = len(dibits)
        if n < 4 * self.ilv_block:
            return ""
        budget_s = float(getattr(self.config, "VGR4FSK_SLIP_REPAIR_BUDGET_S", 10.0))
        max_slips = int(getattr(self.config, "VGR4FSK_SLIP_REPAIR_MAX_SLIPS", 3))
        t0 = _time_mod.perf_counter()

        def _dec(db, cf):
            # Squelch off: the repair needs the RS map even when the fail
            # ratio is past the squelch gate (an early slip fails most
            # blocks, which is exactly the case worth repairing).
            # Deep-interleave variant: cut to the tail length the EOS
            # search settled on, so the tail block de-interleaves.  The
            # generic anchor below (first failed RS run -> stream position)
            # is only approximate there, because the de-interleaver
            # scatters one stream position over many RS blocks; the marker
            # seams (v96) stay exact.
            rs_map: List[bool] = []
            if self._fec_variant == "DI" and self._di_eos_bits:
                k = self._di_eos_bits // 2
                db, cf = db[:k], cf[:k]
            raw = self._fec_decode(db, cf, squelch=False, rs_map_out=rs_map)
            return raw, rs_map

        def _first_bad_run(m, start):
            run = 0
            for i in range(start, len(m)):
                run = run + 1 if not m[i] else 0
                if run >= 3:
                    return i - 2
            return -1

        raw, rs_map = _dec(dibits, confs)
        fixes = 0

        # Seam rotation: each marker-corrected loss left its erasure filler
        # at the END of the damaged segment, while the real slip sits
        # somewhere inside it.  Moving the filler to the right position is
        # length-preserving, so the tail stays aligned and only the blocks
        # between the two positions change - the FEC scores each candidate
        # the same way the generic search below does.  This also anchors on
        # seams too small for _first_bad_run to see (a slip near a segment
        # end damages only one or two RS blocks).
        step = self.ilv_block // 2
        for (s_lo, s_hi, delta) in seams:
            if _time_mod.perf_counter() - t0 > budget_s:
                break
            d_abs = abs(delta)
            if s_hi > n or d_abs == 0:
                continue
            base_ok = sum(rs_map)
            best = None
            best_score = base_ok + 1
            fill_d = [(0, 0)] * d_abs
            fill_c = [self.demod_conf_floor] * d_abs
            for p in range(s_lo, s_hi - d_abs + 1, step):
                if _time_mod.perf_counter() - t0 > budget_s:
                    break
                if delta < 0:
                    # Lost symbols: move the erasure filler from the
                    # segment end to the candidate slip position.
                    db = (dibits[:p] + fill_d + dibits[p:s_hi - d_abs]
                          + dibits[s_hi:])
                    cf = (confs[:p] + fill_c + confs[p:s_hi - d_abs]
                          + confs[s_hi:])
                else:
                    # Inserted symbols: delete the duplicates at the
                    # candidate position; the real dibits the end-trim
                    # discarded are gone, so erase the segment tail.
                    db = (dibits[:p] + dibits[p + d_abs:s_hi] + fill_d
                          + dibits[s_hi:])
                    cf = (confs[:p] + confs[p + d_abs:s_hi] + fill_c
                          + confs[s_hi:])
                r2, m2 = _dec(db, cf)
                if sum(m2) >= best_score:
                    best_score = sum(m2)
                    best = (p, db, cf, r2, m2)
            if best is None:
                continue
            p, dibits, confs, raw, rs_map = best
            fixes += 1
            self._log("REPAIR", f"seam rotated: {d_abs} dibit(s) "
                      f"({'lost' if delta < 0 else 'inserted'}) at dibit "
                      f"{p} - {sum(rs_map)}/{len(rs_map)} RS blocks OK "
                      f"(was {base_ok})")
            txt = self.proto.decode(raw, check_crc=True)
            if txt:
                self._log("REPAIR", f"CRC OK after seam rotation: "
                          f"{len(txt)} chars")
                return txt

        search_from = 0
        while fixes < max_slips:
            bad = _first_bad_run(rs_map, search_from)
            if bad < 2:
                # No failure run, or the stream is broken from the start
                # (junk lock / slip inside the header) - nothing to anchor
                # a repair on.
                break
            p0 = int(bad / max(1, len(rs_map)) * n)
            step = self.ilv_block // 2  # one interleaver block of dibits
            base_ok = sum(rs_map)
            best_score = base_ok + 2   # demand a real improvement
            best = None
            out_of_time = False
            for dist in range(0, 9):
                for sign in ((0,) if dist == 0 else (-1, 1)):
                    p = p0 + sign * dist * step
                    if p < 0 or p >= n:
                        continue
                    for s in (1, -1, 2, -2, 3, -3):
                        if _time_mod.perf_counter() - t0 > budget_s:
                            out_of_time = True
                            break
                        if s > 0:
                            db = dibits[:p] + [dibits[p]] * s + dibits[p:]
                            cf = (confs[:p] + [self.demod_conf_floor] * s
                                  + confs[p:])
                        else:
                            if p - s > n:
                                continue
                            db = dibits[:p] + dibits[p - s:]
                            cf = confs[:p] + confs[p - s:]
                        r2, m2 = _dec(db, cf)
                        if sum(m2) >= best_score:
                            best_score = sum(m2)
                            best = (p, s, db, cf, r2, m2)
                    if out_of_time:
                        break
                if out_of_time:
                    break
            if best is None:
                if out_of_time:
                    self._log("REPAIR", f"budget {budget_s:.0f}s exhausted "
                              f"after {fixes} fix(es)")
                break
            p, s, dibits, confs, raw, rs_map = best
            n = len(dibits)
            fixes += 1
            self._log("REPAIR", f"slip repaired: {s:+d} dibit(s) at dibit "
                      f"{p} - {sum(rs_map)}/{len(rs_map)} RS blocks OK "
                      f"(was {base_ok})")
            search_from = bad + 3  # past this slip's seam blocks
            txt = self.proto.decode(raw, check_crc=True)
            if txt:
                self._log("REPAIR", f"CRC OK after {fixes} slip fix(es): "
                          f"{len(txt)} chars")
                return txt
        if (fixes or seams) and raw:
            # A marker-corrected stream is already tail-realigned even when
            # no further fix improved it, so its best-effort text is worth
            # returning too.
            txt = self.proto.decode(raw, check_crc=False)
            if txt:
                self._log("REPAIR", f"CRC still failing after {fixes} slip "
                          f"fix(es) ({len(seams)} marker seam(s)); "
                          f"best-effort text, {len(txt)} chars")
                return txt
        return ""

    def _process_locked(
        self, symbol, match, total_energy, confidence
    ) -> str:
        """Process one symbol while sync-locked."""
        sps = self.sps
        if match == 0:
            b1, b2 = 0, 0
        elif match == 1:
            b1, b2 = 0, 1
        elif match == 2:
            b1, b2 = 1, 1
        else:
            b1, b2 = 1, 0

        self._data_dibits.append((b1, b2))
        self._data_confs.append(
            max(self.demod_conf_floor, min(self.demod_conf_ceil, confidence))
        )
        self._emit_sync(True, confidence)

        # Track signal energy during reception so the adaptive threshold
        # reflects the actual signal level.  When TX ends (energy drops to
        # noise floor), silence_count will rise because the threshold is
        # now calibrated against the received signal, not the pre-lock noise.
        # With VGR4FSK_EOS_FREEZE_AVG the mean only takes symbols that look
        # like signal (energy >= 50 % of the mean so far), so band noise after
        # the sender stops cannot pull the threshold down to its own level
        # (on the air: thr decayed 3.6 -> 0.95 over 120 s of
        # noise at ~14 % of the signal energy, and silence never counted).
        _n0 = self._locked_energy_n
        _signal_like = (not self._eos_freeze_avg or _n0 < 20
                        or total_energy >= 0.5 * (self._locked_energy_sum / _n0))
        if _signal_like:
            self._locked_energy_sum += total_energy
            self._locked_energy_n = _n0 + 1
        if self._locked_energy_n >= 20:
            avg_signal = self._locked_energy_sum / self._locked_energy_n
            self._adaptive_threshold = max(
                self.threshold, avg_signal * self._eos_signal_frac)

        n_dibits = len(self._data_dibits)

        if self._dot_every > 0 and n_dibits % self._dot_every == 0:
            self._dots_count += 1
            self._emit_progress("dot", ".")

        # Adaptive FEC interval: frequent for small buffers (fast decode),
        # infrequent for large buffers (heavy decode that would block the
        # audio callback and cause PortAudio overflow / lost samples).
        # Up to 2000 dibits: every 50 (1 s) — responsive progressive text.
        # 2000-6000: every 200 (4 s) — still progressive but lighter load.
        # 6000+: every 500 (10 s) — minimal load, rely on EOS for final.
        if n_dibits <= 2000:
            _fec_interval = self._decode_try_every  # 50
        elif n_dibits <= 6000:
            _fec_interval = 200
        else:
            _fec_interval = 500
        if n_dibits % _fec_interval == 0:
            last_text_age = (
                self._stream_t - self._last_new_text_time
                if self._last_new_text_time > 0 else -1.0
            )
            self._log("RX", f"dibits={n_dibits} energy={total_energy:.2f} "
                      f"conf={confidence:.3f} silence={self._silence_count} "
                      f"thr={self._adaptive_threshold:.2f} "
                      f"txt_age={last_text_age:.1f}s "
                      f"lock_age={self._stream_t - self._lock_time:.1f}s")
            try:
                raw_bytes = self._decode_aligned()
                if raw_bytes:
                    txt = self.proto.decode(raw_bytes, check_crc=False)
                    self._log("FEC", f"raw={len(raw_bytes)}B decoded={len(txt)} chars")
                    if len(txt) > self._printed_text_len:
                        new_chars = txt[self._printed_text_len:]
                        self._last_decoded_text = txt
                        self._printed_text_len = len(txt)
                        self._last_new_text_time = self._stream_t
                        self._emit_progress("text", new_chars)
                        self._dots_count = 0
                        self._log("TEXT", f"+{len(new_chars)} chars: {new_chars[:40]!r}")
                else:
                    why = _squelch_reason.pop() if _squelch_reason else "FEC produced nothing"
                    self._log("FEC", f"no raw bytes: {why}")
            except Exception as e:
                self._log("FEC", f"exception: {e}")

        end_of_signal = False
        # Demod-confidence fallback (v130).  At -6..0 dB the 4-tone energy
        # sum of band noise is 40-63 % of the signal's (measured
        # offline), so no energy fraction separates them;
        # the demod confidence of noise sits at 0.38 (4 tones, independent
        # of the SNR) while a decodable signal sits higher.  An EMA over
        # VGR4FSK_EOS_CONF_EMA_N symbols below the floor counts as silence.
        # The floor rises with the mean confidence of the signal-like symbols
        # (seeded at the first locked symbol), so a strong signal's tail is
        # caught at once and a click in the noise does not reset the count.
        _conf_gone = False
        if self._eos_conf_ema_n > 0:
            if self._locked_energy_n <= 1:
                self._conf_ema = confidence
                self._conf_sum, self._conf_n = 0.0, 0
            else:
                self._conf_ema += (confidence - self._conf_ema) / float(self._eos_conf_ema_n)
            if _signal_like:
                self._conf_sum += confidence
                self._conf_n += 1
            _floor = self._eos_conf_floor
            if self._eos_conf_floor_adapt and self._conf_n >= 20:
                _floor = max(_floor, 0.38 + 0.4 * (self._conf_sum / self._conf_n - 0.38))
            _conf_gone = self._conf_ema < _floor
        if total_energy < self._adaptive_threshold or _conf_gone:
            self._silence_count += 1
        else:
            self._silence_count = 0

        now = self._stream_t
        secs_since_lock = now - self._lock_time if self._lock_time > 0 else 0

        if (self._silence_count > self.silence_timeout
                and secs_since_lock > self._lock_silence_end_min_s):
            end_of_signal = True
            self._log("EOS", f"silence timeout: silence={self._silence_count} > {self.silence_timeout}")
        has_signal = (self._silence_count == 0)
        # Require sustained silence (VGR4FSK_EOS_MIN_SILENCE_SYMBOLS, 100 =
        # 2 s since v130; was 10) — an energy dip during valid reception must
        # not trigger premature EOS.  With the 30 % fraction a 10-symbol fade
        # plus 6 s without new text ended 24-30 of 60 fading trials early;
        # 100 symbols ended none (measured offline).
        _TEXT_STALL_MIN_SILENCE = self._eos_min_silence
        if (not end_of_signal
                and self._silence_count >= _TEXT_STALL_MIN_SILENCE
                and self._last_new_text_time > 0
                and (now - self._last_new_text_time) > self._lock_no_text_sec
                and secs_since_lock > self._lock_min_age_text_stall):
            end_of_signal = True
            self._log("EOS", f"text stall: no new text for {now - self._last_new_text_time:.1f}s "
                      f"silence={self._silence_count}")
        # No time-based EOS while energy is present.  The block interleaver
        # (depth 64) causes progressive decode to plateau at ~70% of data
        # received; the remaining 30% of TX time produces no new text but is
        # essential for the final CRC-checked decode.  Silence-based EOS
        # (via _adaptive_threshold calibrated to VGR4FSK_EOS_SIGNAL_FRAC of
        # the signal-like mean energy, plus the confidence fallback) fires
        # 2-3 s after TX end (was 0.5 s with the 25-symbol timeout, but only
        # from about +10 dB up).
        if (not end_of_signal
                and self._silence_count >= _TEXT_STALL_MIN_SILENCE
                and self._last_new_text_time == 0
                and self._lock_time > 0
                and secs_since_lock > self._lock_min_age_no_text):
            end_of_signal = True
            self._log("EOS", f"no text ever: locked for {secs_since_lock:.1f}s "
                      f"silence={self._silence_count}")
        # The stall window has to outlast the decode cadence, or it ends a
        # reception that is simply between decode rounds.  The FEC decode runs
        # every _fec_interval dibits - 10 s once past 6000 dibits - so a flat
        # 15 s meant ONE round yielding no new characters, which is normal on a
        # long message, ended the frame while the sender was still transmitting
        # and the carrier still present (silence=0).  That is how a 611-
        # character message died at 435 s of 530 s (v69).
        _symbol_rate = float(self.sample_rate) / float(max(1, self.sps))
        _stall_window = max(
            float(getattr(self.config, "VGR4FSK_TEXT_STALL_SEC", 15.0)),
            3.0 * float(_fec_interval) / max(1e-6, _symbol_rate),
        )
        if self._silence_count < _TEXT_STALL_MIN_SILENCE:
            # The carrier is still there, so the sender is still sending, and
            # ending the reception now throws away the rest of the message
            # along with the chance to decode it whole at the end.  Measured on
            # a captured live reception: 466 of 611 characters were already
            # decoded and correct when a 30 s window ended it at 430 s of a
            # 530 s transmission.  A stall while the signal is present is
            # normal - the tail of a long message sits in RS blocks that are
            # not complete yet - so wait much longer before giving up on it.
            _stall_window = max(
                _stall_window,
                float(getattr(self.config, "VGR4FSK_CARRIER_STALL_SEC", 120.0)),
            )
        if (not end_of_signal
                and self._last_new_text_time > 0
                and (now - self._last_new_text_time) > _stall_window
                and secs_since_lock > self._lock_min_age_text_stall):
            end_of_signal = True
            self._log("EOS", f"text stall absolute: no new text for "
                      f"{now - self._last_new_text_time:.1f}s > {_stall_window:.1f}s "
                      f"(fec_interval={_fec_interval} dibits, no silence required)")
        # A lock that has NEVER produced text has no other way out while the
        # AGC holds post-signal noise above the silence threshold: the silence
        # gates above never count a silent symbol (measured live: energy
        # 2.29 against thr 0.71 for 1010 s of plain noise), and the absolute
        # text-stall guard requires _last_new_text_time > 0.  Station B sat in
        # exactly that state for 1010 s - locked at demod conf 0.36, 50500
        # dibits of garbage, every FEC round re-grinding the whole buffer
        # across all frame offsets until the CPU spiral starved its own audio
        # callback (v92).  Progressive decode runs at least every 10 s, so
        # this window is 12+ barren rounds on a lock that is hopeless by then;
        # ending it frees the receiver to sync on the next transmission.
        if (not end_of_signal
                and self._last_new_text_time == 0
                and self._lock_time > 0
                and secs_since_lock > float(getattr(
                    self.config, "VGR4FSK_LOCK_NO_TEXT_ABS_SEC", 120.0))):
            end_of_signal = True
            self._log("EOS", f"no text ever (absolute): locked {secs_since_lock:.1f}s "
                      f"with carrier present and nothing decoded")

        if end_of_signal:
            self._log("EOS", f"END dibits={len(self._data_dibits)} "
                      f"lock_age={secs_since_lock:.1f}s silence={self._silence_count}")
            decoded_text = ""
            if len(self._data_dibits) >= self.min_data_symbols:
                try:
                    raw_bytes = self._decode_aligned(eos=True)
                    if raw_bytes:
                        txt = self.proto.decode(raw_bytes, check_crc=True)
                        if txt:
                            decoded_text = txt
                            self._log("DECODE", f"CRC OK: {len(txt)} chars")
                        elif not self.proto.crc_check_enabled:
                            decoded_text = self.proto.decode(raw_bytes, check_crc=False)
                            self._log("DECODE", f"no-CRC: {len(decoded_text)} chars")
                        else:
                            self._log("DECODE", f"CRC FAIL, raw={len(raw_bytes)}B")
                    else:
                        self._log("DECODE", "no raw bytes from FEC")
                    if not decoded_text:
                        # A failed full decode with high demod confidence is
                        # the signature of a mid-reception sample slip; try
                        # to realign the captured stream against the FEC.
                        decoded_text = self._repair_slips()
                except Exception as e:
                    self._log("DECODE", f"exception: {e}")
            else:
                self._log("DECODE", f"too few dibits: {len(self._data_dibits)} < {self.min_data_symbols}")

            already_shown = self._printed_text_len
            _shown_text = self._last_decoded_text
            self._is_locked = False
            self._bit_histories = [
                [] for _ in range(self._sync_phase_hyps)]
            self._data_dibits = []
            self._data_confs = []
            self._markers_present = None
            self._silence_count = 0
            self._printed_text_len = 0
            self._last_decoded_text = ""
            self._last_new_text_time = 0.0
            self._lock_time = 0.0
            self._dots_count = 0
            self._emit_sync(False, 0.0)
            # Progressive text is a strict prefix of the final decode on the
            # clean path, so emitting from already_shown appends exactly the
            # missing tail.  A slip REPAIR rewrites characters that were
            # already shown as garbage; re-emit from the first character
            # that changed, so the repaired tail (which holds the text the
            # progressive rounds got wrong) reaches the receive window.
            shown = _shown_text[:already_shown]
            div = already_shown
            lim = min(already_shown, len(decoded_text), len(shown))
            for i in range(lim):
                if decoded_text[i] != shown[i]:
                    div = i
                    break
            else:
                div = lim
            remaining = decoded_text[div:] if len(decoded_text) > div else ""
            if div < already_shown and remaining:
                # The characters shown from `div` on were wrong (a REPAIR
                # rewrote them).  Tell the display how many of them to take
                # back before it appends the corrected text, so the garbled
                # progressive block does not stay in front of the repaired
                # message (measured on the air: 'ALT ER ROLIG OG
                # FORUVINDEN STROK ...').  Counted the way the receive window
                # counts: it drops '\xff' before inserting.
                self._emit_progress(
                    "retract", str(len(shown[div:].replace('\xff', ''))))
            self._emit_progress("done", remaining)

            return decoded_text

        return ""
