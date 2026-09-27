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

"""ifkp_psk.py - Optional DBPSK redundancy overlay for IFKP+.

Design:
- Completely isolated from IFKPModem / IFKPProtocol internals.
- Uses fec_api.load_fec_handler() to load any FEC plugin by name.
- Exposes a thin TX/RX API:
    encode_bits(frame_bytes, n_target_bits) -> List[int]   (bits 0/1)
    decode_bits(bits, conf=None)             -> List[int]   (decoded bytes)
    measure_dbpsk_bit(c_curr, c_prev, f_prev_hz, samples_per_symbol,
                      sample_rate)           -> (bit, soft_llr)

The overlay carries an independent FEC-coded copy of the *same framed
bytes* the MFSK layer already transmits. Legacy (MFSK-only) receivers
are unaffected: they read tone magnitudes, which ignore phase.

PSK layer details:
- 1 bit per MFSK payload symbol, modulated as a ±π phase offset added
  to the tone's starting phase at symbol boundaries.
- Uses a plain block interleaver (rows=depth, columns=ceil(n/depth))
  to spread impulse bursts across the FEC block.
- Truncates/zero-pads FEC output to fit the number of available PSK
  bits (one per MFSK data symbol).
"""

from __future__ import annotations

import math
import random
from typing import Any, List, Optional, Tuple

from fec_api import load_fec_handler, safe_decode_symbols

try:
    from fec_viterbi import ViterbiK7R12  # type: ignore
except Exception as _viterbi_err:  # pragma: no cover
    ViterbiK7R12 = None  # type: ignore
    print(f"[IFKP/PSK] Could not import ViterbiK7R12: {_viterbi_err}")


# Sentinel module name selecting the internal punctured-Viterbi encoder.
# Listed alongside regular fec_* plugin references in the preset table.
PUNCTURED_VITERBI_MODULE = "fec_viterbi_punctured"


# Standard IEEE-802.11 / NASA-style puncture matrices for K=7 R=1/2 code.
# Each entry is the 2-D puncture pattern (length = 2*k for rate k/n) read
# bit-by-bit over the rate-1/2 coded stream.  1 = keep, 0 = puncture.
_PUNCTURE_PATTERNS = {
    (2, 3): [1, 1, 1, 0],                    # keep 3 of 4  -> rate 2/3
    (3, 4): [1, 1, 0, 1, 1, 0],              # keep 4 of 6  -> rate 3/4
    (4, 5): [1, 1, 1, 0, 1, 0, 1, 0],        # keep 5 of 8  -> rate 4/5
    (5, 6): [1, 1, 1, 0, 1, 0, 1, 0, 1, 0],  # keep 6 of 10 -> rate 5/6
    (7, 8): [1, 1, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0],  # rate 7/8
}


def _encode_punctured_viterbi(
    framed_bytes: List[int],
    rate_num: int,
    rate_den: int,
) -> List[int]:
    """Encode `framed_bytes` via K=7 R=1/2 Viterbi and puncture to rate k/n.

    Uses ViterbiK7R12 from fec_viterbi.py (same codec the rest of the
    project already shares) via its semi-private _encode_bits API — the
    same pattern established in fhss_modem.py.  No fec_*.py file is
    modified.
    """
    if ViterbiK7R12 is None:
        return []
    pattern = _PUNCTURE_PATTERNS.get((int(rate_num), int(rate_den)))
    if pattern is None:
        return []
    codec = ViterbiK7R12()
    bits: List[int] = []
    for b in (framed_bytes or []):
        v = int(b) & 0xFF
        for i in range(7, -1, -1):
            bits.append((v >> i) & 1)
    coded = codec._encode_bits(bits, terminate=True)
    plen = len(pattern)
    out: List[int] = []
    for j, b in enumerate(coded):
        if pattern[j % plen] == 1:
            out.append(int(b) & 1)
    return out


def _decode_punctured_viterbi(
    soft_bits: List[float],
    n_info_bytes: int,
    rate_num: int,
    rate_den: int,
) -> List[int]:
    """De-puncture + Viterbi soft-decode.

    soft_bits: signed soft values in [-1, 1].  +1 means strong bit=0,
    -1 means strong bit=1, 0 means erasure.  Missing / truncated
    positions beyond the received length are treated as additional
    erasures (LLR=0) at the very end of the coded stream.

    n_info_bytes: number of information bytes the encoder was given
    (so we can reconstruct the original rate-1/2 coded length and the
    puncture pattern alignment).
    """
    if ViterbiK7R12 is None or n_info_bytes <= 0:
        return []
    pattern = _PUNCTURE_PATTERNS.get((int(rate_num), int(rate_den)))
    if pattern is None:
        return []
    codec = ViterbiK7R12()
    n_info_bits = int(n_info_bytes) * 8
    n_coded = 2 * (n_info_bits + codec.term_bits)
    plen = len(pattern)
    scale = 4.0
    full_llr = [0.0] * n_coded
    src_idx = 0
    for j in range(n_coded):
        if pattern[j % plen] == 1:
            if src_idx < len(soft_bits):
                s = float(soft_bits[src_idx])
                if s > 1.0:
                    s = 1.0
                elif s < -1.0:
                    s = -1.0
                full_llr[j] = scale * s
                src_idx += 1
            # else: leave 0 (erasure — truncated tail)
        # else: leave 0 (punctured position)
    try:
        decoded, _pm = codec._decode_from_llr(full_llr, terminated=True)
    except Exception:
        return []
    bits_out = list(decoded)[: n_info_bits]
    out: List[int] = []
    cur = 0
    cnt = 0
    for b in bits_out:
        cur = (cur << 1) | (int(b) & 1)
        cnt += 1
        if cnt == 8:
            out.append(cur & 0xFF)
            cur = 0
            cnt = 0
    return out


def _build_perm(n: int, depth: int) -> List[int]:
    """Deterministic pseudorandom permutation of [0, n).

    Seeded by n and depth so TX and RX produce the identical permutation
    without having to transmit a descriptor.  Using a proper permutation
    (rather than a block-transpose with truncation) guarantees that every
    input bit ends up in exactly one output position — a plain block
    interleaver would drop input bits whenever n is not a multiple of
    the depth.
    """
    if n <= 1:
        return list(range(max(0, n)))
    rng = random.Random((int(depth) & 0xFFFF) * 1000003 + int(n))
    perm = list(range(n))
    rng.shuffle(perm)
    return perm


def _interleave_bits(bits: List[int], depth: int) -> List[int]:
    """Interleave: out[i] = bits[perm[i]]."""
    n = len(bits)
    if depth <= 1 or n <= 1:
        return list(bits)
    perm = _build_perm(n, depth)
    return [int(bits[perm[i]]) & 1 for i in range(n)]


def _deinterleave_bits(bits: List[int], depth: int) -> List[int]:
    """Inverse of _interleave_bits."""
    n = len(bits)
    if depth <= 1 or n <= 1:
        return list(bits)
    perm = _build_perm(n, depth)
    out = [0] * n
    for i in range(n):
        out[perm[i]] = int(bits[i]) & 1
    return out


def _deinterleave_floats(vals: List[float], depth: int) -> List[float]:
    """Inverse permutation for confidence / LLR values."""
    n = len(vals)
    if depth <= 1 or n <= 1:
        return list(vals)
    perm = _build_perm(n, depth)
    out = [0.0] * n
    for i in range(n):
        out[perm[i]] = float(vals[i])
    return out


class IFKPPSKOverlay:
    """IFKP+ DBPSK redundancy overlay.

    Three operating modes:
      * RAW (default): carries the MFSK-framed bytes as raw bits with a
        deep bit-level interleaver.  Relies on the MFSK frame's CRC for
        validation — a single bit error defeats the decode, so RAW works
        best when PSK bit accuracy is high (good signal, stable timing).
      * Plugin FEC (any fec_*.py plugin): encodes bytes via the chosen
        block FEC at bits_per_symbol=1.  All project plugins are rate-1/2
        block codes, so the PSK bit budget only fits a truncated prefix
        of the encoded frame; useful mainly for short messages.
      * Punctured Viterbi: a K=7 R=1/2 convolutional code (via the shared
        ViterbiK7R12 codec in fec_viterbi.py) punctured down to a higher
        rate that actually fits the 10-bits-per-framed-byte budget,
        selected by fec_module=PUNCTURED_VITERBI_MODULE with fec_kwargs
        {"rate_num": k, "rate_den": n} (supported rates listed in
        _PUNCTURE_PATTERNS).  Soft decoding from signed cos(Δ) values.
    """

    def __init__(
        self,
        fec_module: Optional[str] = None,
        fec_class: Optional[str] = None,
        fec_kwargs: Optional[dict] = None,
        interleave_depth: int = 16,
    ) -> None:
        self.interleave_depth = max(1, int(interleave_depth))
        self._fec_module_name = fec_module
        self._fec_class_name = fec_class
        self._punctured_rate: Optional[Tuple[int, int]] = None
        if fec_module == PUNCTURED_VITERBI_MODULE:
            kwargs = dict(fec_kwargs or {})
            rn = int(kwargs.get("rate_num", 3))
            rd = int(kwargs.get("rate_den", 4))
            if (rn, rd) not in _PUNCTURE_PATTERNS:
                raise ValueError(
                    f"Unsupported punctured-Viterbi rate {rn}/{rd}"
                )
            if ViterbiK7R12 is None:
                raise RuntimeError(
                    "fec_viterbi.ViterbiK7R12 is required for punctured-Viterbi PSK"
                )
            self._punctured_rate = (rn, rd)
            self._fec_kwargs = kwargs
            self.fec_handler = None
            self.display_name = f"PSK/VIT_P{rn}{rd}"
            self.bytes_per_block = 0
            self.symbols_per_block = 0
        elif fec_module and fec_class:
            kwargs = dict(fec_kwargs or {})
            # PSK carries 1 bit per MFSK symbol.  Request bits_per_symbol=1
            # so FEC plugin "symbols" map 1:1 to PSK bits.
            kwargs["bits_per_symbol"] = 1
            self._fec_kwargs = kwargs
            self.fec_handler = load_fec_handler(fec_module, fec_class, **kwargs)
            self.display_name = str(
                getattr(self.fec_handler, "display_name", f"PSK/{fec_class}")
            )
            self.bytes_per_block = int(getattr(self.fec_handler, "bytes_per_block", 0))
            self.symbols_per_block = int(getattr(self.fec_handler, "symbols_per_block", 0))
        else:
            self._fec_kwargs = {}
            self.fec_handler = None
            self.display_name = "PSK/RAW"
            self.bytes_per_block = 0
            self.symbols_per_block = 0

    # ------------------------------------------------------------------
    # TX path
    # ------------------------------------------------------------------
    def encode_bits(self, frame_bytes: List[int], n_target_bits: int) -> List[int]:
        """Encode framed bytes to a PSK bit stream of length n_target_bits.

        Returns a list of exactly n_target_bits 0/1 bits.  Output is
        interleaved so a short impulse burst is spread across many bytes
        of the deinterleaved stream.
        """
        if n_target_bits <= 0:
            return []
        src = [int(b) & 0xFF for b in (frame_bytes or [])]

        if self._punctured_rate is not None:
            rn, rd = self._punctured_rate
            bits = _encode_punctured_viterbi(src, rn, rd)
        elif self.fec_handler is None:
            bits = []
            for b in src:
                for i in range(7, -1, -1):
                    bits.append((b >> i) & 1)
        else:
            try:
                coded = list(self.fec_handler.encode_bytes(src))
            except Exception:
                return [0] * n_target_bits
            bits = [int(s) & 1 for s in coded]

        if len(bits) >= n_target_bits:
            bits = bits[:n_target_bits]
        else:
            bits = bits + [0] * (n_target_bits - len(bits))
        return _interleave_bits(bits, self.interleave_depth)

    def encode_bits_repeated(
        self,
        frame_bytes: List[int],
        n_target_bits: int,
    ) -> Tuple[List[int], int]:
        """Encode framed_bytes once, then REPEAT to fill n_target_bits.

        Returns ``(bits, rep_size)`` where ``bits`` is exactly
        ``n_target_bits`` long (with zero padding for any unused tail) and
        ``rep_size`` is the number of bits per single repetition.  This
        is what RX needs to slice the deinterleaved stream into per-rep
        chunks for majority-voting / soft-bit summation.

        Returns ``([], 0)`` when one repetition does not fit in
        ``n_target_bits`` (caller should then skip PSK injection for the
        frame).  Used by the IFKP+ "PSK signature" mode where the same
        few bytes are sent many times within one MFSK frame.
        """
        if n_target_bits <= 0:
            return [], 0
        src = [int(b) & 0xFF for b in (frame_bytes or [])]
        if not src:
            return [], 0

        if self._punctured_rate is not None:
            rn, rd = self._punctured_rate
            bits_one = _encode_punctured_viterbi(src, rn, rd)
        elif self.fec_handler is None:
            bits_one = []
            for b in src:
                for i in range(7, -1, -1):
                    bits_one.append((b >> i) & 1)
        else:
            try:
                coded = list(self.fec_handler.encode_bytes(src))
            except Exception:
                return [], 0
            bits_one = [int(s) & 1 for s in coded]

        rep_size = len(bits_one)
        if rep_size <= 0 or rep_size > n_target_bits:
            return [], rep_size

        out: List[int] = []
        while len(out) + rep_size <= n_target_bits:
            out.extend(bits_one)
        if len(out) < n_target_bits:
            out.extend([0] * (n_target_bits - len(out)))
        return _interleave_bits(out, self.interleave_depth), rep_size

    # ------------------------------------------------------------------
    # RX path
    # ------------------------------------------------------------------
    def decode_bits(
        self,
        bits: List[int],
        conf: Optional[List[float]] = None,
        soft: Optional[List[float]] = None,
        n_coded_bytes: Optional[int] = None,
    ) -> List[int]:
        """Deinterleave + decode PSK bit stream to raw bytes.

        Parameters:
          bits : hard bit decisions (0/1).
          conf : per-bit confidence in [0, 1] (optional).
          soft : signed soft values in [-1, 1] giving sign(+=bit0)
                 and magnitude of the LLR (optional; used by the
                 punctured-Viterbi mode for optimal soft decoding).
          n_coded_bytes : number of information bytes the encoder was
                 given (needed by the punctured Viterbi decoder to
                 reconstruct the coded-stream length and puncture
                 alignment).  Ignored by other modes.
        """
        if not bits:
            return []
        raw_bits = _deinterleave_bits(list(bits), self.interleave_depth)
        raw_conf: Optional[List[float]] = None
        if conf is not None:
            raw_conf = _deinterleave_floats(list(conf), self.interleave_depth)
        raw_soft: Optional[List[float]] = None
        if soft is not None:
            raw_soft = _deinterleave_floats(list(soft), self.interleave_depth)

        if self._punctured_rate is not None:
            if not n_coded_bytes:
                return []
            if raw_soft is None:
                # Reconstruct signed soft from hard bits + confidence.
                if raw_conf is None:
                    raw_conf = [1.0] * len(raw_bits)
                raw_soft = [
                    (1.0 - 2.0 * int(b)) * float(c)
                    for b, c in zip(raw_bits, raw_conf)
                ]
            rn, rd = self._punctured_rate
            return _decode_punctured_viterbi(raw_soft, int(n_coded_bytes), rn, rd)

        if self.fec_handler is None:
            n_bytes = len(raw_bits) // 8
            out: List[int] = []
            for i in range(n_bytes):
                v = 0
                for j in range(8):
                    v = (v << 1) | (int(raw_bits[i * 8 + j]) & 1)
                out.append(v & 0xFF)
            return out

        spb = int(getattr(self.fec_handler, "symbols_per_block", 0) or 0)
        if spb > 0:
            rem = len(raw_bits) % spb
            if rem != 0:
                pad = spb - rem
                raw_bits = raw_bits + [0] * pad
                if raw_conf is not None:
                    raw_conf = raw_conf + [0.0] * pad

        try:
            decoded = safe_decode_symbols(self.fec_handler, raw_bits, conf=raw_conf)
        except Exception:
            return []
        return [int(b) & 0xFF for b in (decoded or [])]

    def decode_bits_repeated(
        self,
        bits: List[int],
        rep_size: int,
        n_info_bytes: int,
        conf: Optional[List[float]] = None,
        soft: Optional[List[float]] = None,
    ) -> List[int]:
        """Deinterleave, slice into per-repetition chunks, sum the soft
        evidence across chunks, then run a single FEC decode on the
        combined soft bits.

        Equivalent to majority-voting over ``n_reps`` independent copies
        of the same coded payload.  Each repetition contributes its own
        signed soft value to the same coded-bit position; summing them
        gives a sqrt(n_reps) SNR boost before the Viterbi decoder runs.

        Caller supplies ``rep_size`` (the per-rep coded-bit length, as
        returned by :py:meth:`encode_bits_repeated`) and ``n_info_bytes``
        (the original framed-byte count used by the punctured Viterbi
        decoder).  Returns the decoded bytes (length ``n_info_bytes``)
        or ``[]`` on failure.
        """
        if not bits or rep_size <= 0 or n_info_bytes <= 0:
            return []
        raw_bits = _deinterleave_bits(list(bits), self.interleave_depth)
        raw_soft: Optional[List[float]] = None
        if soft is not None:
            raw_soft = _deinterleave_floats(list(soft), self.interleave_depth)
        raw_conf: Optional[List[float]] = None
        if conf is not None:
            raw_conf = _deinterleave_floats(list(conf), self.interleave_depth)

        n_reps = len(raw_bits) // rep_size
        if n_reps <= 0:
            return []

        if raw_soft is None:
            if raw_conf is None:
                raw_conf = [1.0] * len(raw_bits)
            raw_soft = [
                (1.0 - 2.0 * int(b)) * float(c)
                for b, c in zip(raw_bits, raw_conf)
            ]

        combined_soft = [0.0] * rep_size
        for r in range(n_reps):
            base = r * rep_size
            for i in range(rep_size):
                combined_soft[i] += float(raw_soft[base + i])
        # Re-normalise into [-1, 1] so the punctured-Viterbi decoder
        # treats the summed values consistently with single-rep paths.
        peak = max((abs(s) for s in combined_soft), default=0.0)
        if peak > 1.0:
            combined_soft = [s / peak for s in combined_soft]
        combined_bits = [0 if s >= 0.0 else 1 for s in combined_soft]
        combined_conf = [min(1.0, abs(s)) for s in combined_soft]

        if self._punctured_rate is not None:
            rn, rd = self._punctured_rate
            return _decode_punctured_viterbi(
                combined_soft, int(n_info_bytes), rn, rd
            )
        if self.fec_handler is None:
            out: List[int] = []
            for i in range(int(n_info_bytes)):
                v = 0
                for j in range(8):
                    if (i * 8 + j) < len(combined_bits):
                        v = (v << 1) | (int(combined_bits[i * 8 + j]) & 1)
                    else:
                        v <<= 1
                out.append(v & 0xFF)
            return out
        try:
            decoded = safe_decode_symbols(
                self.fec_handler, combined_bits, conf=combined_conf
            )
        except Exception:
            return []
        return [int(b) & 0xFF for b in (decoded or [])]

    # ------------------------------------------------------------------
    # DBPSK bit measurement helper (pure math, no state)
    # ------------------------------------------------------------------
    @staticmethod
    def measure_dbpsk_bit(
        c_curr: complex,
        c_prev: complex,
        f_prev_hz: float,
        samples_per_symbol: int,
        sample_rate: float,
    ) -> Tuple[int, float]:
        """Measure a DBPSK bit from two consecutive complex correlations.

        c_k carries the starting phase of symbol k at its tone frequency.
        The natural phase advance across one symbol at tone f_prev is
        2π * f_prev * N / sr.  Any residue (modulo 2π) beyond that is the
        transmitted ±π data bit (plus a small residual CFO offset).

        Returns (bit, soft_llr) where soft_llr is cos(Δ) in [-1, 1].
        """
        try:
            expected = 2.0 * math.pi * float(f_prev_hz) * float(samples_per_symbol) / float(sample_rate)
        except Exception:
            expected = 0.0
        try:
            phi_curr = math.atan2(c_curr.imag, c_curr.real)
            phi_prev = math.atan2(c_prev.imag, c_prev.real)
        except Exception:
            return 0, 0.0
        delta = phi_curr - phi_prev - expected
        # Normalize to (-π, π]
        while delta > math.pi:
            delta -= 2.0 * math.pi
        while delta <= -math.pi:
            delta += 2.0 * math.pi
        c = math.cos(delta)
        bit = 0 if c >= 0.0 else 1
        return int(bit), float(c)
