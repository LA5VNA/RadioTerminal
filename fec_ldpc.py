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
fec_ldpc.py - Lightweight LDPC FEC codec for RadioTerminal.

Provides:
- LDPCCodec: byte-oriented codec used by fec_arq.py (variable length)
- LdpcFecHandler: BlockFECBase adapter (symbol in/out, fixed blocks)

Code design
-----------
* Systematic binary LDPC block code with N=48, K=24 (rate 1/2).
* Parity-check matrix H = [A | I] built via Progressive Edge Growth (PEG)
  to maximize girth and minimize short cycles in the Tanner graph.
* Decoder uses layered (serial) normalized min-sum belief propagation
  with edge-indexed message arrays (no dict overhead).
* Repeat-block soft-combining via LLR summation before BP decoding.
* Pure Python, no external dependencies.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from fec_api import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf

try:
    import config  # type: ignore
except Exception:  # pragma: no cover
    config = None  # type: ignore


def _bytes_to_bits(data: List[int]) -> List[int]:
    out: List[int] = []
    for b in (data or []):
        v = int(b) & 0xFF
        for i in range(7, -1, -1):
            out.append((v >> i) & 1)
    return out


def _bits_to_bytes(bits: List[int]) -> List[int]:
    out: List[int] = []
    cur = 0
    cnt = 0
    for b in (bits or []):
        cur = (cur << 1) | (int(b) & 1)
        cnt += 1
        if cnt == 8:
            out.append(cur & 0xFF)
            cur = 0
            cnt = 0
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


def _peg_build_a(k: int, m: int, col_weight: int = 4) -> List[List[int]]:
    """Build sparse A matrix (m rows x k cols) via Progressive Edge Growth.

    Greedily places each edge to maximize the local girth in the Tanner
    graph, producing far fewer short cycles than ad-hoc constructions.
    Returns row_data_cols[r] = list of column indices for check row r.
    """
    adj_col: List[List[int]] = [[] for _ in range(k)]
    adj_row: List[List[int]] = [[] for _ in range(m)]

    for j in range(k):
        for _e in range(col_weight):
            check_dist = [999999] * m
            visited_var: set = {j}

            current_checks: List[int] = []
            for ci in adj_col[j]:
                check_dist[ci] = 1
                current_checks.append(ci)

            dist = 1
            while current_checks:
                new_vars: List[int] = []
                for ci in current_checks:
                    for vi in adj_row[ci]:
                        if vi not in visited_var:
                            visited_var.add(vi)
                            new_vars.append(vi)

                dist += 2
                next_checks: List[int] = []
                for vi in new_vars:
                    for ci2 in adj_col[vi]:
                        if check_dist[ci2] == 999999:
                            check_dist[ci2] = dist
                            next_checks.append(ci2)

                current_checks = next_checks

            best_ci = -1
            best_d = -1
            best_deg = 999999

            for ci in range(m):
                if ci in adj_col[j]:
                    continue
                d = check_dist[ci]
                deg = len(adj_row[ci])
                if d > best_d or (d == best_d and deg < best_deg):
                    best_d = d
                    best_deg = deg
                    best_ci = ci

            if best_ci >= 0:
                adj_col[j].append(best_ci)
                adj_row[best_ci].append(j)

    return adj_row


class LDPCCodec:
    """
    Byte-oriented LDPC codec.

    Block:
    - data_bytes_per_block = 3 (24 bits)
    - encoded_bits_per_block = 48 (24 info + 24 parity)
    - encoded_bytes_per_block = 6

    Variable-length format:
    - encode() prepends 2-byte original-length header before block coding.
    - decode() restores and trims back to original length.
    """

    data_bytes_per_block = 3
    info_bits_per_block = 24
    parity_bits_per_block = 24
    encoded_bits_per_block = 48
    encoded_bytes_per_block = 6

    def __init__(
        self,
        iterations: int = 20,
        llr_scale: float = 4.0,
        min_sum_scale: float = 0.85,
    ):
        self.iterations = max(1, int(iterations))
        self.llr_scale = max(0.2, float(llr_scale))
        self.min_sum_scale = max(0.1, min(1.0, float(min_sum_scale)))

        self.min_reencode_match = 0.70
        self.min_reencode_match_locked = 0.56
        self.min_reencode_match_tail = 0.40

        self.k = int(self.info_bits_per_block)
        self.m = int(self.parity_bits_per_block)
        self.n = int(self.encoded_bits_per_block)

        self._check_to_var, self._var_to_check = self._build_graph()

        self.last_status = "ok"
        self.last_error: Optional[str] = None
        self.last_metrics: Dict[str, Any] = {}

    def _pick_iterations(self, snr_db: Optional[float]) -> int:
        base = int(self.iterations)
        if config is None or snr_db is None:
            return base
        try:
            weak_th = float(config.FEC_SNR_THRESHOLD_WEAK)
            strong_th = float(config.FEC_SNR_THRESHOLD_STRONG)
            weak_iter = int(config.FEC_LDPC_ITERATIONS_WEAK)
            strong_cfg = config.FEC_LDPC_ITERATIONS_STRONG
            strong_iter = int(strong_cfg) if strong_cfg is not None else base
        except Exception:
            return base
        if snr_db < weak_th:
            return max(1, weak_iter)
        if snr_db > strong_th:
            return max(1, strong_iter)
        return base

    def _pick_llr_scale(self, snr_db: Optional[float]) -> float:
        base = float(self.llr_scale)
        if config is None or snr_db is None:
            return base
        try:
            weak_th = float(config.FEC_SNR_THRESHOLD_WEAK)
            strong_th = float(config.FEC_SNR_THRESHOLD_STRONG)
            weak_scale = float(config.FEC_LDPC_LLR_SCALE_WEAK)
            strong_cfg = config.FEC_LDPC_LLR_SCALE_STRONG
            strong_scale = float(strong_cfg) if strong_cfg is not None else base
        except Exception:
            return base
        if snr_db < weak_th:
            return weak_scale
        if snr_db > strong_th:
            return strong_scale
        return base

    def _build_graph(self) -> Tuple[List[List[int]], List[List[int]]]:
        """Build parity-check graph H=[A|I] using PEG for the A part.

        Also populates edge-indexed arrays used by the layered BP decoder:
        _edge_vi, _check_edges, _var_edges, _n_edges.
        """
        k = int(self.k)
        m = int(self.m)

        row_data_cols = _peg_build_a(k, m, col_weight=4)

        check_to_var: List[List[int]] = []
        for r in range(m):
            row = list(row_data_cols[r])
            row.append(k + r)
            check_to_var.append(row)

        var_to_check: List[List[int]] = [[] for _ in range(self.n)]
        for ci, row in enumerate(check_to_var):
            for v in row:
                var_to_check[v].append(ci)

        edge_vi: List[int] = []
        check_edges: List[List[int]] = [[] for _ in range(m)]
        var_edges: List[List[int]] = [[] for _ in range(self.n)]

        for ci, row in enumerate(check_to_var):
            for v in row:
                eidx = len(edge_vi)
                edge_vi.append(v)
                check_edges[ci].append(eidx)
                var_edges[v].append(eidx)

        self._edge_vi = edge_vi
        self._check_edges = check_edges
        self._var_edges = var_edges
        self._n_edges = len(edge_vi)

        return check_to_var, var_to_check

    def _encode_block_bits(self, info_bits: List[int]) -> List[int]:
        d = [int(b) & 1 for b in info_bits[: self.k]]
        if len(d) < self.k:
            d += [0] * (self.k - len(d))

        p = [0] * self.m
        for r in range(self.m):
            acc = 0
            for c in self._check_to_var[r][:-1]:
                acc ^= d[c]
            p[r] = acc & 1

        return d + p

    def _syndrome(self, bits_n: List[int]) -> Tuple[List[int], int]:
        syn = [0] * self.m
        unsat = 0
        for ci, row in enumerate(self._check_to_var):
            acc = 0
            for v in row:
                acc ^= (int(bits_n[v]) & 1)
            syn[ci] = acc & 1
            unsat += syn[ci]
        return syn, int(unsat)

    # -- Decoder --------------------------------------------------------------

    def _bits_conf_to_llr(
        self,
        coded_bits: List[int],
        conf_bits: Optional[List[float]],
        snr_db: Optional[float],
    ) -> List[float]:
        """Convert hard bits + per-bit confidence to channel LLR vector."""
        n = self.n
        r = [int(b) & 1 for b in coded_bits[:n]]
        if len(r) < n:
            r += [0] * (n - len(r))

        if conf_bits is None:
            conf = [0.6] * n
        else:
            conf = [max(0.05, min(1.0, float(c))) for c in conf_bits[:n]]
            if len(conf) < n:
                conf += [0.6] * (n - len(conf))

        llr_scale = self._pick_llr_scale(snr_db)
        llr_ch: List[float] = [0.0] * n
        for i in range(n):
            mag = llr_scale * (0.5 + conf[i])
            llr_ch[i] = mag if r[i] == 0 else -mag
        return llr_ch

    def _decode_from_llr(
        self,
        llr_ch: List[float],
        snr_db: Optional[float] = None,
    ) -> Tuple[List[int], bool, int]:
        """Layered normalized min-sum BP decoder operating on channel LLRs.

        Processes one check row at a time, immediately propagating updated
        beliefs to subsequent rows.  Converges ~2x faster than flooding BP.
        """
        n = int(self.n)
        k = int(self.k)
        m = int(self.m)
        ne = int(self._n_edges)
        alpha = float(self.min_sum_scale)

        lr = [0.0] * ne
        beliefs = [float(llr_ch[i]) if i < len(llr_ch) else 0.0 for i in range(n)]

        best_hard = [0 if beliefs[v] >= 0.0 else 1 for v in range(n)]
        _, best_unsat = self._syndrome(best_hard)
        if best_unsat == 0:
            return best_hard[:k], True, 0

        iters = self._pick_iterations(snr_db)

        for _it in range(iters):
            for ci in range(m):
                edges = self._check_edges[ci]
                ne_row = len(edges)

                ex = [0.0] * ne_row
                for idx in range(ne_row):
                    eidx = edges[idx]
                    vi = self._edge_vi[eidx]
                    ex[idx] = beliefs[vi] - lr[eidx]

                sign_prod = 1.0
                min1 = 1e30
                min2 = 1e30
                min1_idx = 0
                for idx in range(ne_row):
                    val = ex[idx]
                    if val < 0.0:
                        sign_prod = -sign_prod
                    a = -val if val < 0.0 else val
                    if a < min1:
                        min2 = min1
                        min1 = a
                        min1_idx = idx
                    elif a < min2:
                        min2 = a

                if min2 > 1e29:
                    min2 = min1

                for idx in range(ne_row):
                    eidx = edges[idx]
                    vi = self._edge_vi[eidx]
                    s = sign_prod * (-1.0 if ex[idx] < 0.0 else 1.0)
                    mag = min2 if idx == min1_idx else min1
                    new_lr = alpha * s * mag
                    beliefs[vi] = ex[idx] + new_lr
                    lr[eidx] = new_lr

            hard = [0 if beliefs[v] >= 0.0 else 1 for v in range(n)]
            _, unsat = self._syndrome(hard)
            if unsat < best_unsat:
                best_unsat = unsat
                best_hard = hard[:]
            if unsat == 0:
                return hard[:k], True, 0

        return best_hard[:k], (best_unsat == 0), int(best_unsat)

    def _decode_block_bits(
        self,
        coded_bits: List[int],
        conf_bits: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> Tuple[List[int], bool, int]:
        llr_ch = self._bits_conf_to_llr(coded_bits, conf_bits, snr_db)
        return self._decode_from_llr(llr_ch, snr_db=snr_db)

    # -- Public encode / decode -----------------------------------------------

    def encode(self, data_bytes: List[int]) -> List[int]:
        self.last_status = "error"
        self.last_error = None
        self.last_metrics = {}

        raw = [int(b) & 0xFF for b in (data_bytes or [])]
        if not raw:
            self.last_status = "ok"
            return []

        if len(raw) > 0xFFFF:
            raw = raw[:0xFFFF]

        payload = list(len(raw).to_bytes(2, "big")) + raw

        pad = (-len(payload)) % self.data_bytes_per_block
        if pad:
            payload += [0] * pad

        out: List[int] = []
        for i in range(0, len(payload), self.data_bytes_per_block):
            blk = payload[i : i + self.data_bytes_per_block]
            bits = _bytes_to_bits(blk)
            cbits = self._encode_block_bits(bits)
            out.extend(_bits_to_bytes(cbits))

        self.last_status = "ok"
        self.last_metrics = {
            "in_bytes": len(raw),
            "payload_bytes": len(payload),
            "out_bytes": len(out),
            "blocks": len(out) // self.encoded_bytes_per_block,
            "k_bits": self.k,
            "n_bits": self.n,
            "rate": float(self.k) / float(self.n),
        }
        return out

    def decode(
        self,
        enc_bytes: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
    ) -> List[int]:
        self.last_status = "error"
        self.last_error = None
        self.last_metrics = {}

        fec = [int(b) & 0xFF for b in (enc_bytes or [])]
        if not fec:
            self.last_status = "ok"
            return []

        cbpb = int(self.encoded_bytes_per_block)
        n_blocks = len(fec) // cbpb
        if n_blocks <= 0:
            self.last_error = "insufficient bytes for LDPC block"
            return []

        fec = fec[: n_blocks * cbpb]
        out: List[int] = []
        ok_blocks = 0

        for bi in range(n_blocks):
            off = bi * cbpb
            blk = fec[off : off + cbpb]
            bits = _bytes_to_bits(blk)[: self.encoded_bits_per_block]

            conf_bits: Optional[List[float]] = None
            if conf is not None and len(conf) >= (off + cbpb):
                cblk = [max(0.05, min(1.0, float(c))) for c in conf[off : off + cbpb]]
                conf_bits = []
                for c in cblk:
                    conf_bits.extend([c] * 8)
                conf_bits = conf_bits[: self.encoded_bits_per_block]

            info_bits, success, _unsat = self._decode_block_bits(bits, conf_bits=conf_bits, snr_db=snr_db)
            if success:
                ok_blocks += 1
            out.extend(_bits_to_bytes(info_bits[: self.info_bits_per_block]))

        if len(out) < 2:
            self.last_error = "missing length header"
            return []

        orig_len = ((int(out[0]) & 0xFF) << 8) | (int(out[1]) & 0xFF)
        payload = out[2:]
        if orig_len > len(payload):
            orig_len = len(payload)

        failed = n_blocks - ok_blocks
        if failed <= 0:
            self.last_status = "ok"
        elif ok_blocks > 0:
            self.last_status = "partial"
            self.last_error = f"{failed}/{n_blocks} blocks not fully converged"
        else:
            self.last_status = "degraded"
            self.last_error = "no block converged; returning best-effort output"

        self.last_metrics = {
            "in_bytes": len(enc_bytes),
            "out_bytes": int(orig_len),
            "blocks": n_blocks,
            "ok_blocks": ok_blocks,
            "failed_blocks": failed,
            "k_bits": self.k,
            "n_bits": self.n,
            "rate": float(self.k) / float(self.n),
        }
        return payload[:orig_len]


class LdpcFecHandler(BlockFECBase):
    """Adapter: 3 payload bytes -> LDPC(48,24) -> symbols.

    When repeat_blocks > 1, decode_block performs LLR-level soft-combining
    across all repeats before a single BP decode pass.  This is optimal for
    AWGN and near-optimal for fading, giving ~3 dB gain per doubling of
    repeats compared to hard-decision pick-best.
    """

    name = "ldpc_48_24"
    display_name = "LDPC"
    tx_pad_blocks = 4
    tx_pad_byte = 0x55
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
        iterations: int = 20,
        llr_scale: float = 4.0,
        min_sum_scale: float = 0.85,
        interleave_depth: int = 8,
        repeat_blocks: int = 2,
    ):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec = LDPCCodec(
            iterations=int(iterations),
            llr_scale=float(llr_scale),
            min_sum_scale=float(min_sum_scale),
        )

        self.bytes_per_block = int(self.codec.data_bytes_per_block)
        self._enc_bytes = int(self.codec.encoded_bytes_per_block)

        self._base_symbols_per_block = int(
            math.ceil((self._enc_bytes * 8) / float(max(1, self.bits_per_symbol)))
        )
        self.repeat_blocks = max(1, int(repeat_blocks))
        self.symbols_per_block = int(self._base_symbols_per_block * self.repeat_blocks)

        self.interleave_depth = max(1, int(interleave_depth))
        self._ilv_perm = _interleave_perm(self._base_symbols_per_block, self.interleave_depth)

        self.min_reencode_match = 0.70
        self.min_reencode_match_locked = 0.56
        self.min_reencode_match_tail = 0.40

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

    def _deinterleave_conf(self, conf: Optional[List[float]]) -> Optional[List[float]]:
        if conf is None:
            return None
        if self.interleave_depth <= 1 or len(conf) != self._base_symbols_per_block:
            return conf
        out = [0.5] * len(conf)
        for i, v in enumerate(conf):
            out[self._ilv_perm[i]] = float(v)
        return out

    def _encode_base_block(self, data_block: List[int]) -> List[int]:
        blk = [int(b) & 0xFF for b in (data_block or [])][: self.bytes_per_block]
        if len(blk) < self.bytes_per_block:
            blk += [0] * (self.bytes_per_block - len(blk))

        bits = _bytes_to_bits(blk)
        cbits = self.codec._encode_block_bits(bits)
        enc = _bits_to_bytes(cbits)[: self._enc_bytes]

        syms = bytes_to_symbols(enc, self.bits_per_symbol, self._base_symbols_per_block)
        return self._interleave_symbols(syms)

    def encode_block(self, data_block: List[int]) -> List[int]:
        base = self._encode_base_block(data_block)
        if self.repeat_blocks <= 1:
            return base
        out: List[int] = []
        for _ in range(self.repeat_blocks):
            out.extend(base)
        return out

    def _extract_rep_llr(
        self,
        syms: List[int],
        conf: Optional[List[float]],
        rep: int,
        snr_db: Optional[float],
    ) -> List[float]:
        """Extract channel LLR for one repeat copy."""
        s0 = rep * self._base_symbols_per_block
        s1 = s0 + self._base_symbols_per_block

        part_syms = self._deinterleave_symbols(syms[s0:s1])
        part_conf = self._deinterleave_conf(
            conf[s0:s1] if conf is not None else None
        )

        enc_bytes = symbols_to_bytes(
            part_syms, self.bits_per_symbol, self._enc_bytes
        )
        byte_conf = symbols_conf_to_byte_conf(
            part_conf, self.bits_per_symbol, self._enc_bytes
        )

        nb = self.codec.n
        bits = _bytes_to_bits(enc_bytes)[:nb]
        if len(bits) < nb:
            bits += [0] * (nb - len(bits))

        if byte_conf is not None:
            conf_bits: List[float] = []
            for c in byte_conf:
                cc = max(0.05, min(1.0, float(c)))
                conf_bits.extend([cc] * 8)
            conf_bits = conf_bits[:nb]
        else:
            conf_bits = None  # type: ignore[assignment]

        return self.codec._bits_conf_to_llr(bits, conf_bits, snr_db)

    def _score_decode(
        self,
        dec: List[int],
        ref_syms: List[int],
    ) -> float:
        """Re-encode and compare to received symbols for validation."""
        rec = self._encode_base_block(dec)
        n = min(len(rec), len(ref_syms))
        if n == 0:
            return 0.0
        eq = sum(
            1 for i in range(n)
            if (int(rec[i]) & 0xFF) == (int(ref_syms[i]) & 0xFF)
        )
        return float(eq) / float(n)

    # Max unsatisfied parity checks to still accept a decode.
    # The code has m=24 checks; allowing up to 3 unsatisfied (87.5% pass rate)
    # lets the modem's re-encode match filter reject actual garbage while
    # accepting near-converged decodes that occur in noisy HF channels.
    _max_unsat_accept = 3

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        _ = kwargs
        syms = [int(s) & 0xFF for s in (symbols_block or [])]
        if len(syms) < self.symbols_per_block:
            syms += [0] * (self.symbols_per_block - len(syms))
        syms = syms[: self.symbols_per_block]

        conf = list(conf_block) if conf_block is not None else None
        if conf is not None:
            if len(conf) < self.symbols_per_block:
                conf += [0.5] * (self.symbols_per_block - len(conf))
            else:
                conf = conf[: self.symbols_per_block]

        nb = self.codec.n

        rep_llrs: List[List[float]] = []
        for rep in range(self.repeat_blocks):
            rep_llrs.append(self._extract_rep_llr(syms, conf, rep, snr_db))

        best_dec: Optional[List[int]] = None
        best_unsat = nb + 1

        # --- Strategy 1: LLR soft-combine across all repeats ----------------
        if self.repeat_blocks > 1 and len(rep_llrs) >= 2:
            combined = [0.0] * nb
            for rl in rep_llrs:
                for i in range(nb):
                    combined[i] += rl[i]

            info_bits, _ok, unsat = self.codec._decode_from_llr(
                combined, snr_db=snr_db
            )
            if unsat < best_unsat:
                best_unsat = unsat
                dec = _bits_to_bytes(info_bits)[: self.bytes_per_block]
                if len(dec) >= self.bytes_per_block:
                    best_dec = dec[: self.bytes_per_block]
            if best_unsat == 0 and best_dec is not None:
                return best_dec

        # --- Strategy 2: individual repeat decoding -------------------------
        for rep in range(self.repeat_blocks):
            info_bits, _ok, unsat = self.codec._decode_from_llr(
                rep_llrs[rep], snr_db=snr_db
            )
            if unsat < best_unsat:
                best_unsat = unsat
                dec = _bits_to_bytes(info_bits)[: self.bytes_per_block]
                if len(dec) >= self.bytes_per_block:
                    best_dec = dec[: self.bytes_per_block]
            if best_unsat == 0 and best_dec is not None:
                return best_dec

        if best_dec is not None and best_unsat <= self._max_unsat_accept:
            return best_dec

        return []


__all__ = ["LDPCCodec", "LdpcFecHandler"]

# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True
