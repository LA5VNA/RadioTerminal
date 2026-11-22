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
fec_harq.py - HARQ Type II / Chase Combining for RadioTerminal.

Implements:
- HarqBuffer:       Per-link LLR accumulator. Stores soft channel values
                    from each transmission attempt and combines them before
                    passing to the underlying FEC decoder.
- HarqSession:      Manages multiple parallel HARQ processes (one per ARQ
                    sequence number), each backed by a HarqBuffer.
- HarqFecWrapper:   Drop-in wrapper around any existing BlockFECBase codec
                    (LDPC, Polar, Viterbi, Turbo, Golay, RS, BCH, Fountain …)
                    that adds HARQ Chase Combining to it transparently.

Design
------
Standard ARQ (as in fec_arq.py) works like this on failure:
    1. Transmitter sends block.
    2. Receiver decodes → fails → sends NACK.
    3. Transmitter re-sends the *same* block.
    4. Receiver decodes the new copy *independently* → still fails sometimes.

Chase Combining (HARQ Type II) improves step 4:
    Instead of discarding the failed attempt, the receiver soft-combines
    the LLR values from ALL received copies *before* decoding:

        LLR_combined[i] = LLR_attempt_1[i] + LLR_attempt_2[i] + ...

    This is optimal for AWGN and near-optimal for fading: each copy adds
    ~3 dB of SNR gain.  The gain is free — no extra bandwidth, no changes
    to the transmitter, no changes to the FEC code itself.

Integration with fec_arq.py
---------------------------
HarqFecWrapper wraps any existing codec and adds HARQ state.  The wrapper
exposes the same encode_block / decode_block interface as BlockFECBase, so
it is a drop-in replacement anywhere a FEC handler is used:

    from fec_ldpc import LdpcFecHandler
    from fec_harq import HarqFecWrapper

    base_fec = LdpcFecHandler(bits_per_symbol=3)
    harq_fec = HarqFecWrapper(base_fec, max_attempts=4)

    # Encoding — unchanged, HARQ is receiver-side only:
    symbols = harq_fec.encode_block(data_bytes)

    # Decoding — first attempt:
    result = harq_fec.decode_block(symbols, conf_block=conf, seq=0)
    if not result:
        # NACK → transmitter re-sends same block
        ...

    # Decoding — second attempt (same seq number):
    result = harq_fec.decode_block(symbols2, conf_block=conf2, seq=0)
    # LLRs from attempt 1 and 2 are combined before decoding.

    # On success or max_attempts reached, flush the buffer:
    harq_fec.flush(seq=0)

The seq parameter is a small integer (0..255) identifying the ARQ process.
It maps to a slot in the HarqSession.  If seq is not supplied, slot 0 is
used (compatible with single-stream operation).

LLR extraction
--------------
HARQ combining works at the LLR level.  The wrapper extracts LLRs from
the received (symbols, conf) pair using the same method already present in
LdpcFecHandler and ViterbiFecHandler:

    LLR[i] = sign(bit[i]) * llr_scale * confidence[i]

where sign = +1 if bit == 0 (more likely zero), −1 if bit == 1.

For codecs that do not expose _bits_conf_to_llr() (e.g. RS, BCH) the
wrapper falls back to byte-level confidence averaging, which still gives
meaningful gain from diversity combining even without true soft-decision.

Metrics
-------
After each decode_block() call, the wrapper populates:

    harq_fec.last_attempts   : int   — attempts combined so far for this seq
    harq_fec.last_gain_db    : float — estimated combining gain in dB
    harq_fec.last_status     : str   — "ok" / "partial" / "failed"
    harq_fec.last_metrics    : dict  — pass-through from inner codec + HARQ info
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

try:
    from fec_api import (
        BlockFECBase,
        bytes_to_symbols,
        symbols_to_bytes,
        symbols_conf_to_byte_conf,
    )
except Exception:  # pragma: no cover
    BlockFECBase = object  # type: ignore
    bytes_to_symbols = None  # type: ignore
    symbols_to_bytes = None  # type: ignore
    symbols_conf_to_byte_conf = None  # type: ignore

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _bytes_to_bits(data: List[int]) -> List[int]:
    out: List[int] = []
    for b in (data or []):
        v = int(b) & 0xFF
        for i in range(7, -1, -1):
            out.append((v >> i) & 1)
    return out


def _conf_clamp(c: float) -> float:
    return max(0.05, min(1.0, float(c)))


# ---------------------------------------------------------------------------
# HarqBuffer — LLR accumulator for one ARQ process slot
# ---------------------------------------------------------------------------

class HarqBuffer:
    """Accumulates soft LLR values across retransmission attempts.

    Parameters
    ----------
    n_llr : expected LLR vector length (bits or bytes depending on mode)
    """

    def __init__(self, n_llr: int) -> None:
        self.n_llr = int(n_llr)
        self.accumulated: List[float] = [0.0] * self.n_llr
        self.attempts: int = 0
        self.resolved: bool = False

    def reset(self) -> None:
        self.accumulated = [0.0] * self.n_llr
        self.attempts = 0
        self.resolved = False

    def add(self, llr: List[float]) -> None:
        """Accumulate a new LLR vector (Chase Combining = simple addition)."""
        n = min(self.n_llr, len(llr))
        for i in range(n):
            self.accumulated[i] += float(llr[i])
        self.attempts += 1

    def get(self) -> List[float]:
        """Return the combined LLR vector."""
        return list(self.accumulated)

    @property
    def gain_db(self) -> float:
        """Theoretical combining gain: 10*log10(attempts) dB."""
        if self.attempts <= 1:
            return 0.0
        return 10.0 * math.log10(float(self.attempts))


# ---------------------------------------------------------------------------
# HarqSession — pool of HarqBuffer slots keyed by seq number
# ---------------------------------------------------------------------------

class HarqSession:
    """Manages HARQ buffers for up to `max_slots` parallel ARQ processes.

    Parameters
    ----------
    n_llr     : LLR vector length per slot
    max_slots : number of parallel ARQ sequence numbers (default 8)
    """

    def __init__(self, n_llr: int, max_slots: int = 8) -> None:
        self.n_llr = int(n_llr)
        self.max_slots = int(max_slots)
        self._slots: Dict[int, HarqBuffer] = {}

    def _slot(self, seq: int) -> HarqBuffer:
        key = int(seq) % self.max_slots
        if key not in self._slots:
            self._slots[key] = HarqBuffer(self.n_llr)
        return self._slots[key]

    def add(self, seq: int, llr: List[float]) -> HarqBuffer:
        """Add LLR vector to slot seq; return the updated buffer."""
        buf = self._slot(seq)
        if buf.resolved:
            buf.reset()
        buf.add(llr)
        return buf

    def get(self, seq: int) -> HarqBuffer:
        return self._slot(seq)

    def flush(self, seq: int) -> None:
        """Mark slot as resolved (ready for reuse on next transmission)."""
        key = int(seq) % self.max_slots
        if key in self._slots:
            self._slots[key].resolved = True

    def flush_all(self) -> None:
        for buf in self._slots.values():
            buf.resolved = True

    def reset(self, seq: int) -> None:
        """Hard-reset a slot (discard accumulated LLRs)."""
        key = int(seq) % self.max_slots
        if key in self._slots:
            self._slots[key].reset()

    def attempts(self, seq: int) -> int:
        return self._slot(seq).attempts


# ---------------------------------------------------------------------------
# LLR extraction helpers
# ---------------------------------------------------------------------------

def _extract_llr_generic(
    symbols: List[int],
    conf: Optional[List[float]],
    bits_per_symbol: int,
    n_bits: int,
    llr_scale: float = 4.0,
) -> List[float]:
    """Extract per-bit LLR from symbols + confidence (generic, no codec needed).

    LLR[i] = sign(bit[i]) * llr_scale * confidence[symbol_j]
    Positive LLR = bit more likely 0.
    """
    bps = max(1, int(bits_per_symbol))
    sym_mask = (1 << bps) - 1
    llr: List[float] = []

    for si, s in enumerate(symbols):
        sv = int(s) & sym_mask
        c = _conf_clamp(conf[si]) if conf is not None and si < len(conf) else 0.6
        for bi in range(bps - 1, -1, -1):
            bit = (sv >> bi) & 1
            sign = 1.0 if bit == 0 else -1.0
            llr.append(sign * llr_scale * c)
        if len(llr) >= n_bits:
            break

    while len(llr) < n_bits:
        llr.append(0.0)

    return llr[:n_bits]


def _extract_llr_via_codec(
    codec: Any,
    symbols: List[int],
    conf: Optional[List[float]],
    bits_per_symbol: int,
    enc_bytes: int,
    snr_db: Optional[float],
) -> List[float]:
    """Extract LLR using the inner codec's _bits_conf_to_llr if available.

    Falls back to _extract_llr_generic if the codec doesn't expose the method.
    This covers LDPCCodec, ViterbiK7R12 (both have _bits_conf_to_llr).
    """
    n_bits = enc_bytes * 8
    raw_bytes = symbols_to_bytes(symbols, bits_per_symbol, enc_bytes)
    byte_conf = symbols_conf_to_byte_conf(conf, bits_per_symbol, enc_bytes)

    # Prefer codec's own LLR converter for correct SNR-adaptive scaling
    if hasattr(codec, "_bits_conf_to_llr"):
        bits = _bytes_to_bits(raw_bytes)[:n_bits]
        if len(bits) < n_bits:
            bits += [0] * (n_bits - len(bits))

        if byte_conf is not None:
            conf_bits: List[float] = []
            for c in byte_conf:
                conf_bits.extend([_conf_clamp(c)] * 8)
            conf_bits = conf_bits[:n_bits]
        else:
            conf_bits = None  # type: ignore[assignment]

        try:
            return codec._bits_conf_to_llr(bits, conf_bits, snr_db)
        except Exception:
            pass

    # Fallback: generic extraction
    return _extract_llr_generic(
        symbols, conf, bits_per_symbol, n_bits
    )


# ---------------------------------------------------------------------------
# HarqFecWrapper — main public class
# ---------------------------------------------------------------------------

class HarqFecWrapper(BlockFECBase):
    """HARQ Chase Combining wrapper around any BlockFECBase codec.

    Wraps an existing FEC handler and adds HARQ soft-combining state.
    All BlockFECBase attributes are proxied from the inner codec so the
    wrapper is a transparent drop-in replacement.

    Parameters
    ----------
    inner_codec  : any BlockFECBase subclass (LdpcFecHandler, PolarFecHandler,
                   ViterbiFecHandler, RSFecHandler, GolayFecHandler, etc.)
    max_attempts : maximum HARQ rounds before forced decode (default 4)
    max_slots    : parallel ARQ process slots (default 8)
    llr_scale    : LLR magnitude for generic extraction (default 4.0)
    """

    # These will be proxied from inner_codec in __init__
    name: str = "harq_wrapper"
    display_name: str = "HARQ/Chase"

    # BlockFECBase defaults (overridden by inner codec via __getattr__)
    tx_pad_blocks: int = 0
    sync_lock_blocks: int = 1
    ascii_guard: bool = True
    prelock_ascii_min: float = 0.60
    locked_ascii_min: float = 0.40
    trim_trailing_nuls: bool = False
    trim_noise_prefix: bool = True
    tail_max_blocks: int = 3
    tail_min_reencode_match: float = 0.40
    tail_min_printable_ratio: float = 0.30
    tail_ascii_min = None
    is_walsh: bool = False

    def __init__(
        self,
        inner_codec: Any,
        max_attempts: int = 4,
        max_slots: int = 8,
        llr_scale: float = 4.0,
    ) -> None:
        self._inner = inner_codec
        self.max_attempts = max(1, int(max_attempts))
        self.llr_scale = float(llr_scale)

        # Proxy key attributes from inner codec
        for attr in (
            "name", "display_name", "bytes_per_block", "symbols_per_block",
            "tx_pad_blocks", "sync_lock_blocks", "ascii_guard",
            "prelock_ascii_min", "locked_ascii_min", "trim_trailing_nuls",
            "trim_noise_prefix", "tail_max_blocks", "tail_min_reencode_match",
            "tail_min_printable_ratio", "tail_ascii_min", "is_walsh",
            "min_reencode_match", "min_reencode_match_locked",
            "min_reencode_match_tail",
        ):
            if hasattr(inner_codec, attr):
                setattr(self, attr, getattr(inner_codec, attr))

        self.name = "harq_" + str(getattr(inner_codec, "name", "fec"))
        self.display_name = "HARQ/" + str(
            getattr(inner_codec, "display_name", "FEC")
        )

        # Determine LLR vector length from inner codec
        bps = int(getattr(inner_codec, "bits_per_symbol", 3))
        spb = int(getattr(inner_codec, "_base_symbols_per_block",
                  getattr(inner_codec, "symbols_per_block", 0)))
        self._bits_per_symbol = bps
        self._n_llr = spb * bps if spb > 0 else 64
        self._enc_bytes = int(getattr(inner_codec, "_enc_bytes",
                              getattr(inner_codec, "bytes_per_block", 8)))
        self._base_symbols_per_block = spb

        self._session = HarqSession(self._n_llr, max_slots=max_slots)

        # Public diagnostics
        self.last_attempts: int = 0
        self.last_gain_db: float = 0.0
        self.last_status: str = "ok"
        self.last_metrics: Dict[str, Any] = {}

    def __getattr__(self, name: str) -> Any:
        """Proxy any unknown attribute access to the inner codec."""
        try:
            return getattr(self._inner, name)
        except AttributeError:
            raise AttributeError(
                f"'{type(self).__name__}' and inner codec have no attribute '{name}'"
            )

    # -- Encoding (pass-through, HARQ is receive-side only) -------------------

    def encode_block(self, data_block: List[int]) -> List[int]:
        """Encode via inner codec — HARQ combining is receiver-side only."""
        return self._inner.encode_block(data_block)

    # -- LLR extraction -------------------------------------------------------

    def _symbols_to_llr(
        self,
        symbols: List[int],
        conf: Optional[List[float]],
        snr_db: Optional[float],
    ) -> List[float]:
        """Extract channel LLR from received symbols + confidence.

        Delegates to the inner codec's LLR machinery if available,
        otherwise uses the generic symbol→bit→LLR path.
        """
        inner = self._inner

        # If inner codec has its own _symbols_to_chunk_llrs (PolarFecHandler)
        if hasattr(inner, "_symbols_to_chunk_llrs"):
            # Polar handler deinterleaves internally; extract raw LLR here
            base = self._base_symbols_per_block
            deint_syms = (
                inner._deinterleave_symbols(symbols[:base])
                if hasattr(inner, "_deinterleave_symbols") else symbols[:base]
            )
            deint_conf = (
                inner._deinterleave_conf(conf[:base] if conf else None)
                if hasattr(inner, "_deinterleave_conf") else conf
            )
            l0, l1 = inner._symbols_to_chunk_llrs(deint_syms, deint_conf)
            return l0 + l1  # 64 LLR bits total for Polar(32,16)×2

        # If inner codec has a nested .codec with _bits_conf_to_llr (LDPC, Viterbi)
        # Only use this path when _bits_conf_to_llr is actually available;
        # otherwise _extract_llr_via_codec falls back to generic with enc_bytes*8
        # bits which mismatches _n_llr for codecs with interleaving (e.g. RS).
        inner_codec = getattr(inner, "codec", None)
        if inner_codec is not None and hasattr(inner_codec, "_bits_conf_to_llr"):
            # Deinterleave first if supported
            base = self._base_symbols_per_block
            syms = symbols[:base] if base > 0 else symbols
            c = conf[:base] if conf is not None and base > 0 else conf
            if hasattr(inner, "_deinterleave_symbols"):
                syms = inner._deinterleave_symbols(syms)
            if hasattr(inner, "_deinterleave_conf"):
                c = inner._deinterleave_conf(c)
            return _extract_llr_via_codec(
                inner_codec, syms, c,
                self._bits_per_symbol, self._enc_bytes, snr_db
            )

        # Generic fallback
        return _extract_llr_generic(
            symbols, conf, self._bits_per_symbol, self._n_llr, self.llr_scale
        )

    # -- Decode with HARQ combining -------------------------------------------

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        seq: int = 0,
        force_decode: bool = False,
        **kwargs: Any,
    ) -> List[int]:
        """Decode with HARQ Chase Combining.

        Parameters
        ----------
        symbols_block : received symbols for this attempt
        conf_block    : per-symbol confidence [0,1] from demodulator
        snr_db        : channel SNR estimate
        seq           : ARQ sequence number (0..255); identifies which
                        HARQ buffer slot to accumulate into
        force_decode  : accepted and ignored. Every call already tries a
                        decode. As a named parameter it is not passed on
                        to the inner codec through **kwargs.

        Returns
        -------
        Decoded data bytes, or [] if decoding failed.
        After a successful decode, call flush(seq) to reset the buffer.
        """
        bps = self._bits_per_symbol
        sym_mask = (1 << bps) - 1
        syms = [int(s) & sym_mask for s in (symbols_block or [])]

        conf = list(conf_block) if conf_block is not None else None

        # Extract channel LLR for this attempt
        llr = self._symbols_to_llr(syms, conf, snr_db)

        # Accumulate into HARQ buffer
        buf = self._session.add(seq, llr)
        self.last_attempts = buf.attempts
        self.last_gain_db = round(buf.gain_db, 1)

        # Try to decode on every attempt (early termination on success)
        combined_llr = buf.get()

        # Reconstruct symbols + confidence from combined LLR for inner codec
        # We synthesize a "virtual" conf_block from the combined LLR magnitude.
        len(combined_llr)
        base = self._base_symbols_per_block
        bps = self._bits_per_symbol

        # Build virtual confidence from combined LLR: conf = tanh(|LLR| / 2)
        # clipped to [0.05, 1.0] — higher combined LLR = higher confidence.
        virtual_conf_bits: List[float] = []
        for llr_val in combined_llr:
            mag = abs(llr_val)
            c = math.tanh(mag / 2.0)
            virtual_conf_bits.append(max(0.05, min(1.0, c)))

        # Convert combined LLR hard decisions back to bits → symbols → bytes
        hard_bits = [0 if v >= 0.0 else 1 for v in combined_llr]

        # Pack bits → symbols (MSB-first within symbol)
        virtual_syms: List[int] = []
        virtual_sym_conf: List[float] = []
        i = 0
        while i + bps <= len(hard_bits):
            sym = 0
            c_acc = 0.0
            for j in range(bps):
                sym = (sym << 1) | (hard_bits[i + j] & 1)
                c_acc += virtual_conf_bits[i + j]
            virtual_syms.append(sym)
            virtual_sym_conf.append(c_acc / bps)
            i += bps

        # Pad to expected block size
        while len(virtual_syms) < base:
            virtual_syms.append(0)
            virtual_sym_conf.append(0.5)

        # Pass combined virtual block to inner codec's decode_block
        result = self._inner.decode_block(
            virtual_syms[:base],
            conf_block=virtual_sym_conf[:base],
            snr_db=snr_db,
            **kwargs,
        )

        success = len(result) > 0

        self.last_status = "ok" if success else (
            "partial" if buf.attempts < self.max_attempts else "failed"
        )
        self.last_metrics = {
            "harq_attempts": buf.attempts,
            "harq_gain_db": self.last_gain_db,
            "harq_max_attempts": self.max_attempts,
            "harq_seq": seq,
            "harq_status": self.last_status,
            "inner_codec": getattr(self._inner, "name", "unknown"),
        }
        if hasattr(self._inner, "last_metrics"):
            self.last_metrics.update(self._inner.last_metrics)

        if success:
            self._session.flush(seq)

        return result

    # -- Session management ---------------------------------------------------

    def flush(self, seq: int = 0) -> None:
        """Explicitly flush HARQ buffer for seq (call after ACK sent)."""
        self._session.flush(seq)

    def flush_all(self) -> None:
        """Flush all HARQ buffers (call on link reset or mode change)."""
        self._session.flush_all()

    def reset(self, seq: int = 0) -> None:
        """Hard-reset HARQ buffer for seq (discard all accumulated LLRs)."""
        self._session.reset(seq)

    def attempts(self, seq: int = 0) -> int:
        """Return number of accumulated attempts for seq."""
        return self._session.attempts(seq)

    def gain_db(self, seq: int = 0) -> float:
        """Estimated combining gain in dB for seq."""
        return self._session.get(seq).gain_db


# ---------------------------------------------------------------------------
# Convenience factory functions
# ---------------------------------------------------------------------------

def make_harq_ldpc(
    bits_per_symbol: int = 3,
    max_attempts: int = 4,
    **kwargs: Any,
) -> "HarqFecWrapper":
    """HARQ wrapper around LdpcFecHandler."""
    from fec_ldpc import LdpcFecHandler
    inner = LdpcFecHandler(bits_per_symbol=bits_per_symbol, **kwargs)
    return HarqFecWrapper(inner, max_attempts=max_attempts)


def make_harq_polar(
    bits_per_symbol: int = 3,
    max_attempts: int = 4,
    **kwargs: Any,
) -> "HarqFecWrapper":
    """HARQ wrapper around PolarFecHandler."""
    from fec_polar import PolarFecHandler
    inner = PolarFecHandler(bits_per_symbol=bits_per_symbol, **kwargs)
    return HarqFecWrapper(inner, max_attempts=max_attempts)


def make_harq_viterbi(
    bits_per_symbol: int = 3,
    max_attempts: int = 4,
    **kwargs: Any,
) -> "HarqFecWrapper":
    """HARQ wrapper around ViterbiFecHandler."""
    from fec_viterbi import ViterbiFecHandler
    inner = ViterbiFecHandler(bits_per_symbol=bits_per_symbol, **kwargs)
    return HarqFecWrapper(inner, max_attempts=max_attempts)


def make_harq_turbo(
    bits_per_symbol: int = 3,
    max_attempts: int = 4,
    **kwargs: Any,
) -> "HarqFecWrapper":
    """HARQ wrapper around TurboFecHandler."""
    from fec_turbo import TurboFecHandler
    inner = TurboFecHandler(bits_per_symbol=bits_per_symbol, **kwargs)
    return HarqFecWrapper(inner, max_attempts=max_attempts)


def make_harq_fountain(
    bits_per_symbol: int = 3,
    max_attempts: int = 4,
    **kwargs: Any,
) -> "HarqFecWrapper":
    """HARQ wrapper around FountainFecHandler (Raptor/LT)."""
    from fec_fountain import FountainFecHandler
    inner = FountainFecHandler(bits_per_symbol=bits_per_symbol, **kwargs)
    return HarqFecWrapper(inner, max_attempts=max_attempts)


# ---------------------------------------------------------------------------
# __all__
# ---------------------------------------------------------------------------

__all__ = [
    "HarqBuffer",
    "HarqSession",
    "HarqFecWrapper",
    "make_harq_ldpc",
    "make_harq_polar",
    "make_harq_viterbi",
    "make_harq_turbo",
    "make_harq_fountain",
]

# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True
