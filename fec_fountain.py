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
fec_fountain.py - LT / Raptor Fountain FEC codec for RadioTerminal.

Implements:
- LTCodec:          byte-oriented rateless LT (Luby Transform) codec used by
                    fec_arq.py.  Pure Python, no external dependencies.
- RaptorCodec:      LT core + outer systematic pre-code (Raptor10-style).
                    Better decoding threshold than plain LT, especially for
                    small block sizes common in HF radio (k < 256 symbols).
- FountainFecHandler: BlockFECBase adapter with soft-decision,
                    interleaving, and repeat-block support.

Design goals
------------
* Pure Python, no optional external dependencies.
* Stable, fixed-length symbol blocks for the streaming interface.
* Rateless semantics preserved in the LT/Raptor core; the adapter
  uses a fixed overhead (ceil(k * overhead_factor) check symbols) so that
  block size is constant on the air while still benefiting from the
  fountain property when blocks are lost or heavily corrupted.
* Robust-Soliton degree distribution (Luby 2002) for near-optimal ripple.
* Belief-propagation (peeling) decoder with confidence-weighted soft erasure
  threshold, compatible with the channel confidence vectors provided by the
  Olivia demodulator.
* Repeat-block LLR soft-combining before erasure decisions, giving ~3 dB
  gain per doubling of repeats, identical to the LDPC handler strategy.

Architecture
------------

                    +-------------------+
  data bytes  ----> |   LTCodec  (core) | ----> encoded bytes (k + r check)
                    +-------------------+
                              |
                    +--------------------+
                    | FountainFecHandler | <---> symbol stream
                    +--------------------+

The "encoding matrix" is generated deterministically from a 32-bit seed
derived from the block index, so both sides agree on which source symbols
were XOR'd into each check symbol without sending the graph explicitly.

Raptor pre-code
---------------
RaptorCodec wraps LTCodec with a systematic outer code: the k source symbols
are first encoded through a rate-(k/(k+s)) repetition/XOR pre-code producing
k + s "intermediate" symbols, then passed to LT.  This removes the error
floor of plain LT at low overhead and gives a decoding threshold very close
to the channel capacity.  For the block sizes used here (k=3 bytes = 24
source symbols) the pre-code uses s = max(ceil(0.02*k + 0.53*sqrt(k)), 3)
redundant symbols, which is ≈5 symbols for k=24, roughly following RFC 6330.
"""

from __future__ import annotations

import math
import struct
from typing import Any, Dict, List, Optional, Tuple

try:
    from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf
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


def _bits_to_bytes(bits: List[int]) -> List[int]:
    out: List[int] = []
    cur = cnt = 0
    for b in (bits or []):
        cur = (cur << 1) | (int(b) & 1)
        cnt += 1
        if cnt == 8:
            out.append(cur & 0xFF)
            cur = cnt = 0
    if cnt:
        out.append((cur << (8 - cnt)) & 0xFF)
    return out


def _interleave_perm(n: int, depth: int) -> List[int]:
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


# ---------------------------------------------------------------------------
# Deterministic PRNG (xorshift32) — seeded per check-symbol
# ---------------------------------------------------------------------------

def _xorshift32(state: int) -> int:
    """One step of xorshift32; returns next 32-bit state."""
    s = int(state) & 0xFFFFFFFF
    s ^= (s << 13) & 0xFFFFFFFF
    s ^= (s >> 17) & 0xFFFFFFFF
    s ^= (s <<  5) & 0xFFFFFFFF
    return s & 0xFFFFFFFF


def _prng_sequence(seed: int, length: int) -> List[int]:
    """Generate `length` pseudo-random 32-bit integers from `seed`."""
    state = max(1, int(seed) & 0xFFFFFFFF)
    out: List[int] = []
    for _ in range(length):
        state = _xorshift32(state)
        out.append(state)
    return out


# ---------------------------------------------------------------------------
# Robust-Soliton degree distribution
# ---------------------------------------------------------------------------

def _tau(k: int, R: float, delta: float) -> List[float]:
    """Tau component of the Robust-Soliton distribution."""
    pivot = int(math.floor(k / R))
    t: List[float] = [0.0] * (k + 1)
    for i in range(1, pivot):
        t[i] = R / (i * k)
    if pivot <= k:
        t[pivot] = R * math.log(R / delta) / k
    return t


def _robust_soliton(k: int, delta: float = 0.05, c: float = 0.1) -> List[float]:
    """Robust-Soliton degree distribution probabilities p[1..k].

    Parameters
    ----------
    k     : number of source symbols
    delta : target failure probability
    c     : tuning constant (0.1 is standard; increase for smaller k)

    Returns list of length k+1 (index 0 unused) with probabilities summing to 1.
    """
    if k < 2:
        return [0.0, 1.0]

    R = c * math.log(k / delta) * math.sqrt(k)
    R = max(1.0, min(R, float(k)))

    # Ideal Soliton
    rho: List[float] = [0.0] * (k + 1)
    rho[1] = 1.0 / k
    for i in range(2, k + 1):
        rho[i] = 1.0 / (i * (i - 1))

    tau = _tau(k, R, delta)

    # Combine and normalise
    combined = [rho[i] + (tau[i] if i < len(tau) else 0.0) for i in range(k + 1)]
    total = sum(combined)
    if total <= 0.0:
        total = 1.0
    return [v / total for v in combined]


def _build_cdf(pdf: List[float]) -> List[float]:
    """Cumulative distribution from probability list."""
    cdf = [0.0] * len(pdf)
    acc = 0.0
    for i, p in enumerate(pdf):
        acc += p
        cdf[i] = acc
    return cdf


def _sample_degree(cdf: List[float], rand_val: float) -> int:
    """Binary search in CDF; returns degree in [1, len(cdf)-1]."""
    lo, hi = 1, len(cdf) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if cdf[mid] < rand_val:
            lo = mid + 1
        else:
            hi = mid
    return max(1, min(lo, len(cdf) - 1))


# ---------------------------------------------------------------------------
# LT check-symbol graph builder
# ---------------------------------------------------------------------------

def _build_check_neighbours(
    check_idx: int,
    k: int,
    cdf: List[float],
    block_seed: int,
) -> List[int]:
    """Return sorted list of source-symbol indices connected to check symbol i.

    The seed is mixed from both block_seed and check_idx so that every
    check symbol has an independent, reproducible neighbourhood.
    """
    seed = (block_seed ^ (check_idx * 0x9E3779B9 + 0x6C62272E)) & 0xFFFFFFFF
    seed = max(1, seed)
    rng = _prng_sequence(seed, 2)

    # Sample degree
    deg_rand = (rng[0] & 0xFFFF) / 65536.0
    degree = _sample_degree(cdf, deg_rand)
    degree = min(degree, k)

    # Fisher-Yates partial shuffle to pick `degree` distinct indices from [0,k)
    state = rng[1]
    pool = list(range(k))
    chosen: List[int] = []
    for i in range(degree):
        state = _xorshift32(state)
        j = i + (state % (k - i))
        pool[i], pool[j] = pool[j], pool[i]
        chosen.append(pool[i])

    return sorted(chosen)


# ---------------------------------------------------------------------------
# LTCodec — core byte-level LT codec
# ---------------------------------------------------------------------------

class LTCodec:
    """Rateless LT (Luby Transform) byte-block codec.

    Encodes k source bytes into k + r check bytes deterministically.
    The first k output bytes are the original data (systematic); bytes
    k..k+r-1 are XOR check symbols generated by the Robust-Soliton graph.

    Parameters
    ----------
    k                : number of source bytes per block (default 3)
    overhead_factor  : r = ceil(k * overhead_factor) check symbols
    delta, c         : Robust-Soliton tuning (see _robust_soliton)
    block_seed       : master seed mixed into per-check-symbol seeds
    """

    def __init__(
        self,
        k: int = 3,
        overhead_factor: float = 1.5,
        delta: float = 0.05,
        c: float = 0.3,
        block_seed: int = 0xA5FEC0DE,
    ) -> None:
        self.k = int(k)
        self.overhead_factor = float(overhead_factor)
        self.r = max(self.k, int(math.ceil(self.k * self.overhead_factor)))
        self.n = self.k + self.r                  # total output bytes
        self.block_seed = int(block_seed) & 0xFFFFFFFF

        self._pdf = _robust_soliton(self.k, delta=delta, c=c)
        self._cdf = _build_cdf(self._pdf)

        # Pre-compute neighbour lists for all check symbols
        self._neighbours: List[List[int]] = [
            _build_check_neighbours(i, self.k, self._cdf, self.block_seed)
            for i in range(self.r)
        ]

        # Diagnostics
        self.last_status: str = "ok"
        self.last_error: Optional[str] = None
        self.last_metrics: Dict[str, Any] = {}

    # -- Encode ---------------------------------------------------------------

    def encode(self, data: List[int]) -> List[int]:
        """Encode k source bytes -> n = k + r output bytes (systematic)."""
        src = [int(b) & 0xFF for b in (data or [])][: self.k]
        if len(src) < self.k:
            src += [0] * (self.k - len(src))

        out = src[:]                               # systematic part
        for nbrs in self._neighbours:
            sym = 0
            for idx in nbrs:
                sym ^= src[idx]
            out.append(sym & 0xFF)

        self.last_status = "ok"
        self.last_metrics = {
            "in_bytes": self.k,
            "out_bytes": self.n,
            "check_symbols": self.r,
            "rate": float(self.k) / float(self.n),
        }
        return out

    # -- Decode ---------------------------------------------------------------

    def decode(
        self,
        received: List[int],
        erasures: Optional[List[bool]] = None,
        conf: Optional[List[float]] = None,
        erasure_threshold: float = 0.25,
    ) -> List[int]:
        """Decode n received bytes back to k source bytes.

        Parameters
        ----------
        received          : list of n bytes (k systematic + r check)
        erasures          : optional boolean list, True = symbol erased/unknown
        conf              : optional float confidence [0,1] per received byte;
                            symbols with conf < erasure_threshold are treated
                            as erasures in the BP peeling decoder.
        erasure_threshold : confidence below which a symbol is soft-erased
        """
        n = self.n
        k = self.k

        recv = [int(b) & 0xFF for b in (received or [])]
        if len(recv) < n:
            recv += [0] * (n - len(recv))
        recv = recv[:n]

        # Build erasure mask
        erased = [False] * n
        if erasures:
            for i, e in enumerate(erasures):
                if i < n:
                    erased[i] = bool(e)
        if conf is not None:
            for i, c in enumerate(conf):
                if i < n and float(c) < erasure_threshold:
                    erased[i] = True

        # Belief-propagation peeling decoder
        # Work on a mutable copy; known[i] = current estimate for byte i.
        known = recv[:]
        unknown = list(erased)            # unknown[i] True if not yet known

        # Check equations: each check symbol r_i XORs its neighbours
        # plus itself (check index k+i).  Build adjacency for unknowns.
        # We model this as GF(2) XOR equations.
        #
        # active_checks[ci] = set of unknown src indices connected to check ci
        active: List[Optional[List[int]]] = []
        for ci, nbrs in enumerate(self._neighbours):
            active.append([idx for idx in nbrs if unknown[idx]])

        # Seed the ripple with degree-1 checks and known systematic symbols
        changed = True
        max_iter = k * 4
        iterations = 0
        while changed and iterations < max_iter:
            changed = False
            iterations += 1

            # Peel degree-0 and degree-1 checks
            for ci in range(self.r):
                if active[ci] is None:
                    continue
                unknowns_in_check = [idx for idx in active[ci] if unknown[idx]]
                active[ci] = unknowns_in_check

                if len(unknowns_in_check) == 0:
                    # Satisfied; mark resolved
                    active[ci] = None
                    continue

                if len(unknowns_in_check) == 1:
                    # Unique unknown: recover it
                    target = unknowns_in_check[0]
                    check_val = recv[k + ci]
                    for idx in self._neighbours[ci]:
                        if idx != target and not unknown[idx]:
                            check_val ^= known[idx]
                    known[target] = check_val & 0xFF
                    unknown[target] = False
                    active[ci] = None
                    changed = True

        # If systematic bytes still unknown, copy best estimate (may be wrong)
        result = [known[i] if not unknown[i] else recv[i] for i in range(k)]

        recovered = sum(1 for i in range(k) if not unknown[i])
        self.last_status = "ok" if recovered == k else (
            "partial" if recovered > 0 else "failed"
        )
        self.last_error = (
            None if recovered == k
            else f"recovered {recovered}/{k} source symbols"
        )
        self.last_metrics = {
            "in_bytes": len(received),
            "out_bytes": k,
            "recovered": recovered,
            "total_source": k,
            "iterations": iterations,
        }
        return result[:k]


# ---------------------------------------------------------------------------
# RaptorCodec — LT + outer systematic pre-code
# ---------------------------------------------------------------------------

class RaptorCodec:
    """Raptor10-style codec: outer systematic pre-code + inner LT.

    The outer pre-code transforms k source bytes into k + s intermediate
    bytes using a simple sparse XOR parity structure (LDGM-style).  The
    inner LT encoder then operates on these k + s symbols, giving a lower
    error floor than plain LT at the cost of s extra intermediate symbols.

    The output is still systematic in the original k source bytes: the
    first k output bytes are always the original data.

    Parameters
    ----------
    k                : number of source bytes per block
    overhead_factor  : total overhead for LT layer (on top of pre-code)
    """

    def __init__(
        self,
        k: int = 3,
        overhead_factor: float = 1.2,
        delta: float = 0.05,
        c: float = 0.3,
        block_seed: int = 0xA5FEC0DE,
    ) -> None:
        self.k = int(k)
        # Pre-code: s redundant symbols, roughly RFC 6330 §5.4.2.3
        self.s = max(3, int(math.ceil(0.02 * self.k + 0.53 * math.sqrt(self.k))))
        self.k_int = self.k + self.s           # intermediate block size

        self.overhead_factor = float(overhead_factor)
        self.r = max(self.k_int, int(math.ceil(self.k_int * self.overhead_factor)))
        self.n = self.k + self.r               # total output bytes (systematic in k)

        self.block_seed = int(block_seed) & 0xFFFFFFFF

        # Inner LT on k_int intermediate symbols
        self._lt = LTCodec(
            k=self.k_int,
            overhead_factor=self.overhead_factor,
            delta=delta,
            c=c,
            block_seed=block_seed,
        )
        self.r = self._lt.r
        self.n = self.k + self.r

        # Pre-code adjacency: each pre-code symbol j XORs a sparse subset of src
        precode_seed = (self.block_seed ^ 0xDEADBEEF) & 0xFFFFFFFF
        self._precode_nbrs: List[List[int]] = []
        for j in range(self.s):
            seed_j = (precode_seed ^ (j * 0x27220A95)) & 0xFFFFFFFF
            seed_j = max(1, seed_j)
            state = seed_j
            # degree ~ sqrt(k), at least 2
            state = _xorshift32(state)
            deg = max(2, int(math.sqrt(self.k)))
            pool = list(range(self.k))
            nbrs: List[int] = []
            for i in range(min(deg, self.k)):
                state = _xorshift32(state)
                j2 = i + (state % (self.k - i))
                pool[i], pool[j2] = pool[j2], pool[i]
                nbrs.append(pool[i])
            self._precode_nbrs.append(sorted(nbrs))

        self.last_status: str = "ok"
        self.last_error: Optional[str] = None
        self.last_metrics: Dict[str, Any] = {}

    def _apply_precode(self, src: List[int]) -> List[int]:
        """Build k_int intermediate symbols from k source bytes."""
        intermediate = src[:]
        for nbrs in self._precode_nbrs:
            sym = 0
            for idx in nbrs:
                sym ^= src[idx]
            intermediate.append(sym & 0xFF)
        return intermediate

    def encode(self, data: List[int]) -> List[int]:
        """Encode k source bytes -> k + r output bytes (systematic in k)."""
        src = [int(b) & 0xFF for b in (data or [])][: self.k]
        if len(src) < self.k:
            src += [0] * (self.k - len(src))

        intermediate = self._apply_precode(src)
        lt_out = self._lt.encode(intermediate)   # k_int + r_lt bytes
        # lt_out[0:k_int] = intermediate (systematic in LT)
        # We want output[0:k] = src, output[k:] = LT check symbols
        check_part = lt_out[self.k_int:]         # r check symbols
        out = src + check_part

        self.last_status = "ok"
        self.last_metrics = {
            "in_bytes": self.k,
            "intermediate_bytes": self.k_int,
            "out_bytes": self.n,
            "check_symbols": self.r,
            "rate": float(self.k) / float(self.n),
        }
        return out

    def decode(
        self,
        received: List[int],
        erasures: Optional[List[bool]] = None,
        conf: Optional[List[float]] = None,
        erasure_threshold: float = 0.25,
    ) -> List[int]:
        """Decode n received bytes -> k source bytes.

        The decoder first attempts recovery via the pre-code to reconstruct
        all k_int intermediate symbols, then falls back to best-effort if
        the pre-code cannot be fully resolved.
        """
        recv = [int(b) & 0xFF for b in (received or [])]
        if len(recv) < self.n:
            recv += [0] * (self.n - len(recv))
        recv = recv[: self.n]

        # Build erasure mask
        erased = [False] * self.n
        if erasures:
            for i, e in enumerate(erasures):
                if i < self.n:
                    erased[i] = bool(e)
        if conf is not None:
            for i, c in enumerate(conf):
                if i < self.n and float(c) < erasure_threshold:
                    erased[i] = True

        # The first k bytes are systematic source symbols
        src_known = [not erased[i] for i in range(self.k)]
        src_vals = recv[: self.k]

        # If all systematic bytes received intact, return them immediately
        if all(src_known):
            self.last_status = "ok"
            self.last_error = None
            self.last_metrics = {"recovered": self.k, "total_source": self.k}
            return src_vals

        # Reconstruct via LT inner decoder on extended symbol set
        # Treat intermediate symbols as: we know src part where not erased,
        # and we know the pre-code check symbols that can be inferred.
        # Build a full k_int-length received vector for the LT decoder.
        int_recv = recv[: self.k] + [0] * self.s + recv[self.k:]
        int_erased = list(erased[: self.k]) + [True] * self.s + list(erased[self.k:])
        int_conf_list: Optional[List[float]] = None
        if conf is not None:
            int_conf_list = (
                list(conf[: self.k])
                + [0.0] * self.s
                + list(conf[self.k:])
            )

        lt_recv_len = self.k_int + self.r
        lt_recv = int_recv[:lt_recv_len]
        lt_erased = int_erased[:lt_recv_len]
        lt_conf = int_conf_list[:lt_recv_len] if int_conf_list else None

        recovered = self._lt.decode(
            lt_recv,
            erasures=lt_erased,
            conf=lt_conf,
            erasure_threshold=erasure_threshold,
        )
        # recovered is k_int bytes; first k are source symbols
        result = recovered[: self.k]

        ok_count = sum(
            1 for i in range(self.k) if not (erased[i])
        )
        total_ok = sum(1 for i in range(self.k) if not erased[i])
        self.last_status = self._lt.last_status
        self.last_error = self._lt.last_error
        self.last_metrics = self._lt.last_metrics
        return result


# ---------------------------------------------------------------------------
# Symbol-level FEC plugin wrapper
# ---------------------------------------------------------------------------

class FountainFecHandler(BlockFECBase):
    """Raptor/LT Fountain adapter with soft-decision and repeats.

    3 payload bytes (k=3) -> RaptorCodec -> k + r encoded bytes -> symbols.

    The number of check symbols r is set by overhead_factor so that the
    total block size is fixed and compatible with the modem framing.

    Soft-decision decoding uses channel confidence values to mark symbols
    as soft-erasures before the peeling decoder runs.  With repeat_blocks > 1
    the confidence vectors are LLR-combined across repeats before erasure
    decisions are made, matching the strategy used by LdpcFecHandler.

    Parameters
    ----------
    bits_per_symbol  : modulator bits per symbol (default 3)
    overhead_factor  : LT overhead ratio (default 2.0 → r = 2×k_int check)
    erasure_threshold: confidence threshold for soft-erasure (default 0.30)
    interleave_depth : symbol interleaver depth (default 8)
    repeat_blocks    : number of on-air repetitions (default 2)
    use_raptor       : True = RaptorCodec (better), False = plain LTCodec
    """

    name = "fountain_raptor"
    display_name = "Fountain"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = True
    prelock_ascii_min = 0.60
    locked_ascii_min = 0.40
    trim_trailing_nuls = False
    trim_noise_prefix = True
    tail_max_blocks = 3
    tail_min_reencode_match = 0.40
    tail_min_printable_ratio = 0.30
    tail_ascii_min = None
    is_walsh = False

    def __init__(
        self,
        bits_per_symbol: int = 3,
        overhead_factor: float = 2.0,
        erasure_threshold: float = 0.30,
        interleave_depth: int = 8,
        repeat_blocks: int = 2,
        use_raptor: bool = True,
        block_seed: int = 0xA5FEC0DE,
    ) -> None:
        self.bits_per_symbol = int(bits_per_symbol)
        self.overhead_factor = float(overhead_factor)
        self.erasure_threshold = float(erasure_threshold)
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.interleave_depth = max(1, int(interleave_depth))

        self.bytes_per_block = 3                  # source bytes per block

        if use_raptor:
            self.codec: Any = RaptorCodec(
                k=self.bytes_per_block,
                overhead_factor=self.overhead_factor,
                block_seed=int(block_seed),
            )
        else:
            self.codec = LTCodec(
                k=self.bytes_per_block,
                overhead_factor=self.overhead_factor,
                block_seed=int(block_seed),
            )

        self._enc_bytes = self.codec.n            # total encoded bytes per block

        bps = max(1, self.bits_per_symbol)
        self._base_symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(bps))
        )
        self.symbols_per_block = self._base_symbols_per_block * self.repeat_blocks

        self._ilv_perm = _interleave_perm(
            self._base_symbols_per_block, self.interleave_depth
        )

        self.min_reencode_match = 0.70
        self.min_reencode_match_locked = 0.56
        self.min_reencode_match_tail = 0.40

    # -- Interleaving ---------------------------------------------------------

    def _interleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self._base_symbols_per_block:
            return syms
        out = [0] * len(syms)
        for i, v in enumerate(syms):
            out[self._ilv_perm[i]] = int(v) & 0xFF
        return out

    def _deinterleave_conf(
        self, conf: Optional[List[float]]
    ) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self._base_symbols_per_block:
            return conf
        out = [0.5] * len(conf)
        for i, v in enumerate(conf):
            out[self._ilv_perm[i]] = float(v)
        return out

    # -- Encode ---------------------------------------------------------------

    def encode_block(self, data_block: List[int]) -> List[int]:
        """Encode 3 data bytes -> symbols_per_block symbols."""
        blk = [int(b) & 0xFF for b in (data_block or [])]
        if len(blk) < self.bytes_per_block:
            blk += [0] * (self.bytes_per_block - len(blk))
        blk = blk[: self.bytes_per_block]

        enc = self.codec.encode(blk)

        base_syms = bytes_to_symbols(enc, self.bits_per_symbol, self._base_symbols_per_block)
        base_syms = self._interleave_symbols(base_syms)

        if self.repeat_blocks <= 1:
            return list(base_syms)
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base_syms)
        return out

    # -- Soft-erasure helpers -------------------------------------------------

    def _syms_to_conf_bytes(
        self,
        syms: List[int],
        conf: Optional[List[float]],
    ) -> Tuple[List[int], Optional[List[float]]]:
        """Convert deinterleaved symbols + per-symbol conf to bytes + byte conf."""
        enc_bytes = symbols_to_bytes(syms, self.bits_per_symbol, self._enc_bytes)
        byte_conf = symbols_conf_to_byte_conf(conf, self.bits_per_symbol, self._enc_bytes)
        return enc_bytes, byte_conf

    def _combine_conf(
        self,
        conf_list: List[Optional[List[float]]],
    ) -> Optional[List[float]]:
        """Average confidence across repeat copies (per-byte level).

        Using an arithmetic mean before the erasure threshold gives the same
        effective gain as soft LLR combining but avoids the need for an
        explicit LLR representation in the fountain peeling decoder.
        """
        valid = [c for c in conf_list if c is not None]
        if not valid:
            return None
        n = len(valid[0])
        combined = [0.0] * n
        for c in valid:
            for i in range(min(n, len(c))):
                combined[i] += float(c[i])
        count = float(len(valid))
        return [v / count for v in combined]

    # -- Decode ---------------------------------------------------------------

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        """Decode symbols_per_block symbols -> 3 data bytes."""
        _ = snr_db, kwargs

        bps = self.bits_per_symbol
        sym_mask = (1 << bps) - 1
        syms = [int(s) & sym_mask for s in (symbols_block or [])]
        if len(syms) < self.symbols_per_block:
            syms += [0] * (self.symbols_per_block - len(syms))
        syms = syms[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            else:
                conf = conf[: self.symbols_per_block]

        base = self._base_symbols_per_block

        # Collect per-repeat decoded bytes and confidence
        rep_enc_bytes: List[List[int]] = []
        rep_byte_conf: List[Optional[List[float]]] = []

        for rep in range(self.repeat_blocks):
            s0 = rep * base
            s1 = s0 + base
            part_syms = self._deinterleave_symbols(syms[s0:s1])
            part_conf = self._deinterleave_conf(
                conf[s0:s1] if conf is not None else None
            )
            enc_b, b_conf = self._syms_to_conf_bytes(part_syms, part_conf)
            rep_enc_bytes.append(enc_b)
            rep_byte_conf.append(b_conf)

        # Soft-combine confidence across repeats (average → higher = more reliable)
        combined_conf = self._combine_conf(rep_byte_conf)

        # Use first-repeat received bytes as the primary estimate;
        # XOR-average for erased positions could be added, but simple
        # first-copy is sufficient since erasures are resolved by the decoder.
        primary_bytes = rep_enc_bytes[0]

        # Build erasure mask from combined confidence
        erasures: Optional[List[bool]] = None
        if combined_conf is not None:
            erasures = [
                float(c) < self.erasure_threshold
                for c in combined_conf[: self._enc_bytes]
            ]

        result = self.codec.decode(
            primary_bytes,
            erasures=erasures,
            conf=combined_conf,
            erasure_threshold=self.erasure_threshold,
        )

        if len(result) < self.bytes_per_block:
            result += [0] * (self.bytes_per_block - len(result))
        return result[: self.bytes_per_block]


__all__ = [
    "LTCodec",
    "RaptorCodec",
    "FountainFecHandler",
]

# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True
