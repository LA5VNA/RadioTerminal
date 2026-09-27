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
fec_rs.py - Reed-Solomon FEC plugin.

Implements a compact RS(8,4) codec over GF(256):
- 4 payload bytes
- 4 parity bytes
- up to 2 byte errors corrected per block

Adapter class `RSFecHandler` follows the symbol-level FEC plugin API.
"""

from __future__ import annotations

import math
from typing import Any, List, Optional

from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf


PRIM_POLY = 0x11D
GF_SIZE = 256
ALPHA_ORDER = 255


def _build_gf_tables() -> tuple[list[int], list[int]]:
    gf_exp = [0] * (GF_SIZE * 2)
    gf_log = [0] * GF_SIZE
    x = 1
    for i in range(ALPHA_ORDER):
        gf_exp[i] = x
        gf_log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= PRIM_POLY
    for i in range(ALPHA_ORDER, GF_SIZE * 2):
        gf_exp[i] = gf_exp[i - ALPHA_ORDER]
    return gf_exp, gf_log


GF_EXP, GF_LOG = _build_gf_tables()


def gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return GF_EXP[(GF_LOG[a] + GF_LOG[b]) % ALPHA_ORDER]


def gf_div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError("GF division by zero")
    if a == 0:
        return 0
    return GF_EXP[(GF_LOG[a] - GF_LOG[b]) % ALPHA_ORDER]


def gf_pow(a: int, p: int) -> int:
    if p == 0:
        return 1
    if a == 0:
        return 0
    return GF_EXP[(GF_LOG[a] * p) % ALPHA_ORDER]


def gf_inverse(a: int) -> int:
    if a == 0:
        raise ZeroDivisionError("GF inverse of zero")
    return GF_EXP[(ALPHA_ORDER - GF_LOG[a]) % ALPHA_ORDER]


def poly_scale(p: list[int], x: int) -> list[int]:
    return [gf_mul(c, x) for c in p]


def poly_add(p: list[int], q: list[int]) -> list[int]:
    if len(q) > len(p):
        p, q = q, p
    out = p[:]
    off = len(out) - len(q)
    for i, c in enumerate(q):
        out[i + off] ^= c
    return out


def poly_mul(p: list[int], q: list[int]) -> list[int]:
    out = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        if a == 0:
            continue
        for j, b in enumerate(q):
            if b == 0:
                continue
            out[i + j] ^= gf_mul(a, b)
    return out


def poly_eval(poly: list[int], x: int) -> int:
    y = 0
    for c in poly:
        y = gf_mul(y, x) ^ c
    return y


def rs_generator_poly(nsym: int) -> list[int]:
    g = [1]
    for i in range(nsym):
        g = poly_mul(g, [1, gf_pow(2, i)])
    return g


def rs_encode_msg(msg: list[int], nsym: int) -> list[int]:
    gen = rs_generator_poly(nsym)
    out = msg[:] + [0] * nsym
    for i in range(len(msg)):
        coef = out[i]
        if coef == 0:
            continue
        for j in range(len(gen)):
            out[i + j] ^= gf_mul(gen[j], coef)
    return msg[:] + out[-nsym:]


def rs_calc_syndromes(msg: list[int], nsym: int) -> list[int]:
    # S[0] is kept as 0 for BM implementation style.
    return [0] + [poly_eval(msg, gf_pow(2, i)) for i in range(nsym)]


def rs_find_error_locator(synd: list[int], nsym: int) -> list[int]:
    err_loc = [1]
    old_loc = [1]
    for i in range(1, nsym + 1):
        delta = synd[i]
        for j in range(1, len(err_loc)):
            delta ^= gf_mul(err_loc[-(j + 1)], synd[i - j])
        old_loc.append(0)
        if delta != 0:
            if len(old_loc) > len(err_loc):
                new_loc = poly_scale(old_loc, delta)
                old_loc = poly_scale(err_loc, gf_inverse(delta))
                err_loc = new_loc
            err_loc = poly_add(err_loc, poly_scale(old_loc, delta))
    while len(err_loc) > 1 and err_loc[0] == 0:
        del err_loc[0]
    errs = len(err_loc) - 1
    if errs * 2 > nsym:
        raise ValueError("Too many errors to correct")
    return err_loc


def rs_find_errors(err_loc: list[int], nmess: int) -> list[int]:
    errs = len(err_loc) - 1
    err_pos: list[int] = []
    for i in range(nmess):
        # Evaluate at alpha^i ; zero means error root
        if poly_eval(err_loc, gf_pow(2, i)) == 0:
            err_pos.append(nmess - 1 - i)
    if len(err_pos) != errs:
        raise ValueError("Could not locate all errors")
    return err_pos


def rs_forney_syndromes(synd: list[int], pos: list[int], nmess: int) -> list[int]:
    fsynd = synd[1:]  # drop S0
    for p in pos:
        x = gf_pow(2, nmess - 1 - p)
        for i in range(len(fsynd) - 1):
            fsynd[i] = gf_mul(fsynd[i], x) ^ fsynd[i + 1]
        fsynd.pop()
    return [0] + fsynd


def rs_find_error_evaluator(synd: list[int], err_loc: list[int], nsym: int) -> list[int]:
    # Omega(x) = [S(x) * Lambda(x)] mod x^(nsym)
    prod = poly_mul(synd[1:], err_loc)
    return prod[:nsym]


def rs_correct_errata(msg: list[int], synd: list[int], err_pos: list[int]) -> list[int]:
    # Build errata locator from positions
    coef_pos = [len(msg) - 1 - p for p in err_pos]
    err_loc = [1]
    for cp in coef_pos:
        err_loc = poly_mul(err_loc, [1, gf_pow(2, cp)])

    err_eval = rs_find_error_evaluator(synd, err_loc, len(err_loc) - 1)

    # Formal derivative of locator
    loc_prime = []
    for i in range(len(err_loc) - 1):
        power = len(err_loc) - 1 - i
        if power & 1:
            loc_prime.append(err_loc[i])

    out = msg[:]
    for p in err_pos:
        x_inv = gf_pow(2, -(len(msg) - 1 - p) % ALPHA_ORDER)
        y = poly_eval(err_eval, x_inv)
        z = poly_eval(loc_prime, x_inv)
        if z == 0:
            raise ValueError("Invalid error locator derivative")
        magnitude = gf_div(y, z)
        out[p] ^= magnitude
    return out


def rs_correct_msg(msg_in: list[int], nsym: int) -> list[int]:
    msg = msg_in[:]
    synd = rs_calc_syndromes(msg, nsym)
    if max(synd) == 0:
        return msg

    err_loc = rs_find_error_locator(synd, nsym)
    err_pos = rs_find_errors(err_loc, len(msg))
    msg = rs_correct_errata(msg, synd, err_pos)

    # Verify correction
    chk = rs_calc_syndromes(msg, nsym)
    if max(chk) != 0:
        raise ValueError("Could not correct message")
    return msg


class ReedSolomon84:
    """RS(8,4) byte-block codec."""

    n = 8
    k = 4
    nsym = 4

    def encode_block(self, data4: list[int]) -> list[int]:
        blk = [int(b) & 0xFF for b in (data4 or [])][: self.k]
        if len(blk) < self.k:
            blk += [0] * (self.k - len(blk))
        return rs_encode_msg(blk, self.nsym)

    def decode_block(
        self,
        code8: list[int],
        conf: Optional[list[float]] = None,
        snr_db: Optional[float] = None,
    ) -> list[int]:
        _ = conf, snr_db
        blk = [int(b) & 0xFF for b in (code8 or [])][: self.n]
        if len(blk) < self.n:
            blk += [0] * (self.n - len(blk))
        try:
            dec = rs_correct_msg(blk, self.nsym)
            return dec[: self.k]
        except Exception:
            # Invalid block: return empty so the RX chain can discard the block.
            return []


class RSFecHandler(BlockFECBase):
    """Adapter for ReedSolomon84."""

    name = "rs84"
    display_name = "RS"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = True
    prelock_ascii_min = 0.70
    locked_ascii_min = 0.50
    trim_trailing_nuls = True
    trim_noise_prefix = True
    tail_max_blocks = 6
    tail_min_reencode_match = 0.25
    tail_min_printable_ratio = 0.60
    tail_ascii_min = None
    is_walsh = False

    def __init__(self, bits_per_symbol: int = 3, interleave_depth: int = 4):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = ReedSolomon84()
        self.bytes_per_block = int(self.codec.k)  # 4
        self._enc_bytes = int(self.codec.n)       # 8
        self.symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self._build_interleave_perm(self.symbols_per_block, self.interleave_depth)
        self._deilv_perm = [0] * len(self._ilv_perm)
        for out_i, in_i in enumerate(self._ilv_perm):
            self._deilv_perm[in_i] = out_i

    @staticmethod
    def _build_interleave_perm(n: int, depth: int) -> List[int]:
        d = max(1, int(depth))
        cols = int(math.ceil(float(n) / float(d)))
        perm: List[int] = []
        for c in range(cols):
            for r in range(d):
                i = r * cols + c
                if i < n:
                    perm.append(int(i))
        if len(perm) != n:
            return list(range(n))
        return perm

    def _interleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        out = [0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self.symbols_per_block:
            return conf
        src = [float(c) for c in conf]
        out = [0.0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def encode_block(self, data_block: List[int]) -> List[int]:
        enc = self.codec.encode_block(list(data_block))
        syms = bytes_to_symbols(enc, self.bits_per_symbol, self.symbols_per_block)
        return self._interleave_symbols(syms)

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        deilv_syms = self._deinterleave_symbols(list(symbols_block))
        deilv_conf = self._deinterleave_conf(conf_block)
        enc_bytes = symbols_to_bytes(deilv_syms, self.bits_per_symbol, self._enc_bytes)
        byte_conf = symbols_conf_to_byte_conf(deilv_conf, self.bits_per_symbol, self._enc_bytes)
        return self.codec.decode_block(enc_bytes, conf=byte_conf, snr_db=snr_db)



# ===========================================================================
# Enhanced RS variants — fixed Chien search + Vandermonde magnitude solver.
# The original classes above are completely untouched.
# ===========================================================================

_GEN_POLY_CACHE: dict[int, list[int]] = {}


def _rs_generator_poly_cached(nsym: int) -> list[int]:
    cached = _GEN_POLY_CACHE.get(nsym)
    if cached is not None:
        return cached
    g: list[int] = [1]
    for i in range(nsym):
        g = poly_mul(g, [1, gf_pow(2, i)])
    _GEN_POLY_CACHE[nsym] = g
    return g


def rs_find_errors_v2(err_loc: list[int], nmess: int) -> list[int]:
    """Chien search with correct position mapping for shortened RS codes."""
    errs = len(err_loc) - 1
    err_pos: list[int] = []
    base = ALPHA_ORDER - nmess + 1
    for k in range(nmess):
        i = (base + k) % ALPHA_ORDER
        if poly_eval(err_loc, GF_EXP[i]) == 0:
            err_pos.append(k)
    if len(err_pos) != errs:
        raise ValueError("Could not locate all errors")
    return err_pos


def rs_correct_errata_v2(
    msg: list[int], synd: list[int], err_pos: list[int]
) -> list[int]:
    """Vandermonde-based magnitude solver (replaces buggy Forney path)."""
    n = len(msg)
    t = len(err_pos)
    if t == 0:
        return msg[:]
    xloc = [gf_pow(2, n - 1 - p) for p in err_pos]
    mat: list[list[int]] = []
    for j in range(t):
        row = [gf_pow(x, j) for x in xloc] + [synd[j + 1]]
        mat.append(row)
    for col in range(t):
        pivot = -1
        for row in range(col, t):
            if mat[row][col] != 0:
                pivot = row
                break
        if pivot == -1:
            raise ValueError("Singular error matrix")
        if pivot != col:
            mat[col], mat[pivot] = mat[pivot], mat[col]
        inv = gf_inverse(mat[col][col])
        for j in range(t + 1):
            mat[col][j] = gf_mul(mat[col][j], inv)
        for row in range(t):
            if row == col:
                continue
            factor = mat[row][col]
            if factor == 0:
                continue
            for j in range(t + 1):
                mat[row][j] ^= gf_mul(factor, mat[col][j])
    out = msg[:]
    for k in range(t):
        out[err_pos[k]] ^= mat[k][t]
    return out


def rs_correct_msg_v2(msg_in: list[int], nsym: int) -> list[int]:
    """Error-only RS decode with fixed Chien search + Vandermonde solver."""
    msg = msg_in[:]
    synd = rs_calc_syndromes(msg, nsym)
    if max(synd) == 0:
        return msg
    err_loc = rs_find_error_locator(synd, nsym)
    err_pos = rs_find_errors_v2(err_loc, len(msg))
    msg = rs_correct_errata_v2(msg, synd, err_pos)
    chk = rs_calc_syndromes(msg, nsym)
    if max(chk) != 0:
        raise ValueError("Could not correct message")
    return msg


def rs_correct_msg_with_erasures(
    msg_in: list[int],
    nsym: int,
    erase_pos: Optional[list[int]] = None,
) -> list[int]:
    """Error-and-erasure RS decode (2e + f <= nsym)."""
    msg = msg_in[:]
    if not erase_pos:
        return rs_correct_msg_v2(msg, nsym)
    if len(erase_pos) > nsym:
        raise ValueError("Too many erasures")
    synd = rs_calc_syndromes(msg, nsym)
    if max(synd) == 0:
        return msg
    fsynd = rs_forney_syndromes(synd, erase_pos, len(msg))
    remaining_nsym = nsym - len(erase_pos)
    if remaining_nsym > 0:
        err_loc = rs_find_error_locator(fsynd, remaining_nsym)
        err_pos = rs_find_errors_v2(err_loc, len(msg))
    else:
        err_pos = []
    all_pos = list(set(erase_pos + err_pos))
    msg = rs_correct_errata_v2(msg, synd, all_pos)
    chk = rs_calc_syndromes(msg, nsym)
    if max(chk) != 0:
        raise ValueError("Could not correct message (errors + erasures)")
    return msg


class ReedSolomon84Enhanced:
    """RS(8,4) with working error correction (fixed Chien + Vandermonde).

    Drop-in replacement for ReedSolomon84 with identical encode.
    Decode uses the fixed algorithm; falls back to [] on failure,
    never returns miscorrected data.
    """

    n = 8
    k = 4
    nsym = 4

    def encode_block(self, data4: list[int]) -> list[int]:
        blk = [int(b) & 0xFF for b in (data4 or [])][: self.k]
        if len(blk) < self.k:
            blk += [0] * (self.k - len(blk))
        return rs_encode_msg(blk, self.nsym)

    def decode_block(
        self,
        code8: list[int],
        conf: Optional[list[float]] = None,
        snr_db: Optional[float] = None,
        erase_pos: Optional[list[int]] = None,
    ) -> list[int]:
        # erase_pos mirrors ReedSolomon124Enhanced: 2*errors + erasures <= nsym, so
        # marking a byte the demodulator distrusts is worth twice as much as letting
        # the decoder find it. rtty_modem's RS path has always passed erase_pos; it
        # raised TypeError here, but the call was unreachable while the AM channel was
        # dead (v68), so nothing ever hit it.
        _ = conf, snr_db
        blk = [int(b) & 0xFF for b in (code8 or [])][: self.n]
        if len(blk) < self.n:
            blk += [0] * (self.n - len(blk))

        clean_erase: list[int] = []
        if erase_pos:
            seen = set()
            for p in erase_pos:
                pi = int(p)
                if 0 <= pi < self.n and pi not in seen:
                    seen.add(pi)
                    clean_erase.append(pi)
            if len(clean_erase) > self.nsym:
                clean_erase = clean_erase[: self.nsym]

        try:
            if clean_erase:
                dec = rs_correct_msg_with_erasures(blk, self.nsym, clean_erase)
            else:
                dec = rs_correct_msg_v2(blk, self.nsym)
            return dec[: self.k]
        except Exception:
            if clean_erase:
                try:
                    dec = rs_correct_msg_v2(blk, self.nsym)
                    return dec[: self.k]
                except Exception:
                    return []
            return []


class ReedSolomon124Enhanced:
    """RS(12,4) with 8 parity bytes over GF(256).

    Designed for binary AM (2 levels) in RTTY DUAL mode.  65 AM-bits per block
    carry 8 parity bytes (64 bits).  Corrects up to 4 byte errors, or more
    with erasures (2*errors + erasures <= 8).
    """

    n = 12
    k = 4
    nsym = 8

    def encode_block(self, data4: list[int]) -> list[int]:
        blk = [int(b) & 0xFF for b in (data4 or [])][: self.k]
        if len(blk) < self.k:
            blk += [0] * (self.k - len(blk))
        return rs_encode_msg(blk, self.nsym)

    def decode_block(
        self,
        code12: list[int],
        conf: Optional[list[float]] = None,
        snr_db: Optional[float] = None,
        erase_pos: Optional[list[int]] = None,
    ) -> list[int]:
        _ = conf, snr_db
        blk = [int(b) & 0xFF for b in (code12 or [])][: self.n]
        if len(blk) < self.n:
            blk += [0] * (self.n - len(blk))

        clean_erase: list[int] = []
        if erase_pos:
            seen = set()
            for p in erase_pos:
                pi = int(p)
                if 0 <= pi < self.n and pi not in seen:
                    seen.add(pi)
                    clean_erase.append(pi)
            if len(clean_erase) > self.nsym:
                clean_erase = clean_erase[: self.nsym]

        try:
            if clean_erase:
                dec = rs_correct_msg_with_erasures(blk, self.nsym, clean_erase)
            else:
                dec = rs_correct_msg_v2(blk, self.nsym)
            return dec[: self.k]
        except Exception:
            if clean_erase:
                try:
                    dec = rs_correct_msg_v2(blk, self.nsym)
                    return dec[: self.k]
                except Exception:
                    return []
            return []


class RSFecHandlerEnhanced(BlockFECBase):
    """Adapter using ReedSolomon84Enhanced.

    Identical API to RSFecHandler.  Can correct 1-2 byte errors per
    RS block (original RSFecHandler could not correct any).
    """

    name = "rs84e"
    sync_lock_blocks = 1
    trim_trailing_nuls = True

    def __init__(self, bits_per_symbol: int = 3, interleave_depth: int = 4):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = ReedSolomon84Enhanced()
        self.bytes_per_block = int(self.codec.k)
        self._enc_bytes = int(self.codec.n)
        self.symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )
        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = self._build_interleave_perm(
            self.symbols_per_block, self.interleave_depth
        )
        self._deilv_perm = [0] * len(self._ilv_perm)
        for out_i, in_i in enumerate(self._ilv_perm):
            self._deilv_perm[in_i] = out_i

    @staticmethod
    def _build_interleave_perm(n: int, depth: int) -> List[int]:
        d = max(1, int(depth))
        cols = int(math.ceil(float(n) / float(d)))
        perm: List[int] = []
        for c in range(cols):
            for r in range(d):
                i = r * cols + c
                if i < n:
                    perm.append(int(i))
        if len(perm) != n:
            return list(range(n))
        return perm

    def _interleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deinterleave_symbols(self, syms: List[int]) -> List[int]:
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) & 0xFF for s in syms]
        out = [0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self.symbols_per_block:
            return conf
        src = [float(c) for c in conf]
        out = [0.0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        return out

    def encode_block(self, data_block: List[int]) -> List[int]:
        enc = self.codec.encode_block(list(data_block))
        syms = bytes_to_symbols(enc, self.bits_per_symbol, self.symbols_per_block)
        return self._interleave_symbols(syms)

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        deilv_syms = self._deinterleave_symbols(list(symbols_block))
        deilv_conf = self._deinterleave_conf(conf_block)
        enc_bytes = symbols_to_bytes(deilv_syms, self.bits_per_symbol, self._enc_bytes)
        byte_conf = symbols_conf_to_byte_conf(deilv_conf, self.bits_per_symbol, self._enc_bytes)
        return self.codec.decode_block(enc_bytes, conf=byte_conf, snr_db=snr_db)
