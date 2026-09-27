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

"""css_sync.py - LoRa-style encoding chain for the HFCSS modem.

Encoding pipeline (TX):
  Bytes -> nibbles -> Hamming(4,8) -> diagonal interleave -> Gray code
  -> outer block interleave -> chirp symbols

Decoding pipeline (RX):
  Chirp symbols -> outer block deinterleave -> Gray decode -> diagonal
  deinterleave -> Hamming decode -> nibbles -> bytes

Two-layer interleaving:
  Inner (diagonal): spreads bit errors across separate FEC codewords
  Outer (block):    spreads burst errors across separate inner blocks

Armored header:
  Length field is Hamming-encoded + diagonal interleaved + 3x repeated
  with block interleaving across copies + majority voting on decode.
"""

from __future__ import annotations

from typing import List, Optional

_SYNDROME_TO_BIT = [
    -1,  # 0: no error
     1,  # 1: p2
     2,  # 2: p1
     5,  # 3: d2
     3,  # 4: p0
     6,  # 5: d1
     7,  # 6: d0
     4,  # 7: d3
]

_HAMMING_CODEBOOK: List[int] = []


def _build_hamming_codebook() -> List[int]:
    """Precompute the 16 valid Hamming(4,8) codewords."""
    if _HAMMING_CODEBOOK:
        return _HAMMING_CODEBOOK
    for nibble in range(16):
        d0 = (nibble >> 3) & 1
        d1 = (nibble >> 2) & 1
        d2 = (nibble >> 1) & 1
        d3 = nibble & 1
        p0 = d0 ^ d1 ^ d3
        p1 = d0 ^ d2 ^ d3
        p2 = d1 ^ d2 ^ d3
        p3 = d0 ^ d1 ^ d2 ^ d3 ^ p0 ^ p1 ^ p2
        cw = (d0 << 7) | (d1 << 6) | (d2 << 5) | (d3 << 4) | (p0 << 3) | (p1 << 2) | (p2 << 1) | p3
        _HAMMING_CODEBOOK.append(cw)
    return _HAMMING_CODEBOOK


class CssSyncSystem:
    """LoRa-like CSS sync abstraction with integrated Hamming + interleave + Gray chain.

    All modem-facing behaviour is controlled by the attributes below.
    The modem reads these via getattr() — no SF-specific if/elif needed.
    """

    _OUTER_INTERLEAVE_DEPTH = 4
    _HEADER_REPEATS = 3

    # --- Modem-facing attributes (SF=7 defaults) ---
    fec_label: str = "Hamming"
    display_name: str = "CSS/SF7/Hamming"
    rx_bpf_enable_default: bool = False
    acq_min_peak_ratio: float = 2.0
    acq_min_preamble_coherence: float = 0.7   # v158: config CSS_ACQ_MIN_PREAMBLE_COHERENCE wins
    acq_keep_symbols: int = 48
    acq_max_candidates: int = 24
    acq_multi_chirp_k: int = 6
    acq_freq_offsets_hz: tuple = (0.0, -4.0, 4.0, -8.0, 8.0, -13.0, 13.0)
    acq_refine_span_div: int = 8
    acq_sync_search_range: int = 3
    cfo_max_hz: float = 25.0
    cfo_track_enable: bool = True
    cfo_track_interval: int = 2
    cfo_track_alpha: float = 0.20
    rx_bpf_margin_hz: float = 80.0
    rx_bpf_order: int = 4
    rx_lpf_taps: int = 97
    rx_retry_timing_steps: int = 8
    rx_retry_freq_steps: int = 5
    preamble_len: int = 12
    sync_word: tuple = (32, 96)
    sync_symbol_tol: int = 1
    rx_sync_hold_s: float = 10.0
    rx_agc_enable: bool = True
    rx_agc_target_rms: float = 0.12
    rx_agc_max_gain: float = 40.0
    max_payload_symbols: int = 4096

    def __init__(self, config_obj):
        self.config = config_obj
        self.name = "CSS"
        self.spreading_factor = int(getattr(config_obj, "CSS_SPREADING_FACTOR", 7) or 7)
        self.spreading_factor = max(4, min(12, self.spreading_factor))
        self.symbol_count = 1 << self.spreading_factor
        self._cw_len = 8
        self._load_config_overrides(config_obj)
        _build_hamming_codebook()

    def _load_config_overrides(self, cfg) -> None:
        """Load config.py CSS_* overrides for the attributes in _map.

        Precedence: SF-profile subclass class attribute (e.g. on
        CssViterbiSyncSystem) > config.py global > base class default.
        Previously the config global always won, so every SF6
        profile value in _map was a dead letter (sync_symbol_tol=2,
        acq_min_preamble_coherence=0.25, acq_keep_symbols=384 were
        never in effect, live or replay).
        """
        _map = {
            "acq_min_peak_ratio": "CSS_ACQ_MIN_PEAK_RATIO",
            "acq_min_preamble_coherence": "CSS_ACQ_MIN_PREAMBLE_COHERENCE",
            "acq_keep_symbols": "CSS_RX_ACQ_KEEP_SYMBOLS",
            "acq_max_candidates": "CSS_ACQ_MAX_CANDIDATES",
            "acq_multi_chirp_k": "CSS_ACQ_MULTI_CHIRP_K",
            "acq_refine_span_div": "CSS_ACQ_REFINE_SPAN_DIV",
            "acq_sync_search_range": "CSS_ACQ_SYNC_SEARCH_RANGE",
            "cfo_max_hz": "CSS_CFO_MAX_HZ",
            "cfo_track_enable": "CSS_CFO_TRACK_ENABLE",
            "cfo_track_interval": "CSS_CFO_TRACK_INTERVAL",
            "cfo_track_alpha": "CSS_CFO_TRACK_ALPHA",
            "rx_bpf_margin_hz": "CSS_RX_BPF_MARGIN_HZ",
            "rx_bpf_order": "CSS_RX_BPF_ORDER",
            "rx_lpf_taps": "CSS_RX_LPF_TAPS",
            "rx_retry_timing_steps": "CSS_RX_RETRY_TIMING_STEPS",
            "rx_retry_freq_steps": "CSS_RX_RETRY_FREQ_STEPS",
            "preamble_len": "CSS_PREAMBLE_LEN",
            "sync_word": "CSS_SYNC_WORD",
            "sync_symbol_tol": "CSS_SYNC_SYMBOL_TOL",
            "rx_sync_hold_s": "CSS_RX_SYNC_HOLD_S",
            "rx_agc_enable": "CSS_RX_AGC_ENABLE",
            "rx_agc_target_rms": "CSS_RX_AGC_TARGET_RMS",
            "rx_agc_max_gain": "CSS_RX_AGC_MAX_GAIN",
            "max_payload_symbols": "CSS_MAX_PAYLOAD_SYMBOLS",
        }
        for attr, cfg_key in _map.items():
            declared_by_profile = any(
                attr in klass.__dict__
                for klass in type(self).__mro__
                if klass is not CssSyncSystem and klass is not object
            )
            if declared_by_profile:
                continue
            val = getattr(cfg, cfg_key, None)
            if val is not None:
                setattr(self, attr, type(getattr(self.__class__, attr, val))(val))

    def get_name(self) -> str:
        return self.name

    # ---- length-header helpers (nibble mapping, kept for backward compat) ----

    def symbols_per_byte(self) -> int:
        return 2

    def encode_byte(self, b: int) -> List[int]:
        bb = int(b) & 0xFF
        return [(bb >> 4) & 0x0F, bb & 0x0F]

    def decode_symbols(self, s: List[int]) -> int:
        if s is None or len(s) < 2:
            return 0
        hi = int(s[0]) & 0x0F
        lo = int(s[1]) & 0x0F
        return ((hi << 4) | lo) & 0xFF

    # ---- Hamming(4,8) ----

    @staticmethod
    def _hamming_encode(nibble: int) -> int:
        """4-bit nibble -> 8-bit codeword  [d0 d1 d2 d3 p0 p1 p2 p3]."""
        d0 = (nibble >> 3) & 1
        d1 = (nibble >> 2) & 1
        d2 = (nibble >> 1) & 1
        d3 = nibble & 1
        p0 = d0 ^ d1 ^ d3
        p1 = d0 ^ d2 ^ d3
        p2 = d1 ^ d2 ^ d3
        p3 = d0 ^ d1 ^ d2 ^ d3 ^ p0 ^ p1 ^ p2
        return (d0 << 7) | (d1 << 6) | (d2 << 5) | (d3 << 4) | (p0 << 3) | (p1 << 2) | (p2 << 1) | p3

    @staticmethod
    def _hamming_decode(codeword: int) -> int:
        """8-bit codeword -> 4-bit nibble.  Corrects any single-bit error."""
        cw = codeword & 0xFF
        d0 = (cw >> 7) & 1
        d1 = (cw >> 6) & 1
        d2 = (cw >> 5) & 1
        d3 = (cw >> 4) & 1
        p0 = (cw >> 3) & 1
        p1 = (cw >> 2) & 1
        p2 = (cw >> 1) & 1
        p3 = cw & 1

        s0 = d0 ^ d1 ^ d3 ^ p0
        s1 = d0 ^ d2 ^ d3 ^ p1
        s2 = d1 ^ d2 ^ d3 ^ p2
        syndrome = (s0 << 2) | (s1 << 1) | s2

        parity = d0 ^ d1 ^ d2 ^ d3 ^ p0 ^ p1 ^ p2 ^ p3

        if syndrome != 0 and parity == 1:
            cw ^= (1 << _SYNDROME_TO_BIT[syndrome])
        return (cw >> 4) & 0xF

    @staticmethod
    def _hamming_decode_soft(cw_hard: int, bit_confs: List[float]) -> int:
        """Soft ML Hamming(4,8) decode.

        For each of the 16 valid codewords, compute a confidence-weighted
        agreement metric.  Pick the nibble whose codeword best matches.
        """
        codebook = _HAMMING_CODEBOOK
        best_nib = 0
        best_metric = -1e30
        for nib in range(16):
            valid = codebook[nib]
            metric = 0.0
            for k in range(8):
                rx_bit = (cw_hard >> k) & 1
                vb = (valid >> k) & 1
                c = bit_confs[k] if k < len(bit_confs) else 0.5
                metric += c if (rx_bit == vb) else -c
            if metric > best_metric:
                best_metric = metric
                best_nib = nib
        return best_nib

    # ---- Gray code ----

    @staticmethod
    def _gray_encode(n: int) -> int:
        return n ^ (n >> 1)

    @staticmethod
    def _gray_decode(g: int) -> int:
        n = g
        mask = g >> 1
        while mask:
            n ^= mask
            mask >>= 1
        return n

    # ---- inner block size ----

    def _inner_block_size(self) -> int:
        """Symbols per inner (diagonal) interleave block."""
        return self._cw_len

    # ---- diagonal interleaving (inner layer) ----

    def _interleave_block(self, codewords: List[int]) -> List[int]:
        """SF codewords (8 bits each) -> CW_LEN symbols (SF bits each).

        SYM[i] bit j  =  CW[j] bit ((i+j) % 8)

        A single corrupted symbol affects exactly 1 bit in each of the SF
        codewords, each at a different bit position.
        """
        sf = self.spreading_factor
        cw_len = self._cw_len
        symbols = []
        for i in range(cw_len):
            sym = 0
            for j in range(sf):
                bit = (codewords[j] >> ((i + j) % cw_len)) & 1
                sym |= (bit << j)
            symbols.append(sym)
        return symbols

    def _deinterleave_block(self, symbols: List[int]) -> List[int]:
        """CW_LEN symbols (SF bits each) -> SF codewords (8 bits each).

        CW[j] bit k  =  SYM[(k-j) % 8] bit j
        """
        sf = self.spreading_factor
        cw_len = self._cw_len
        codewords = []
        for j in range(sf):
            cw = 0
            for k in range(cw_len):
                sym_idx = (k - j) % cw_len
                bit = (symbols[sym_idx] >> j) & 1
                cw |= (bit << k)
            codewords.append(cw)
        return codewords

    # ---- outer block interleaving ----

    def _outer_interleave(self, symbols: List[int]) -> List[int]:
        """Block-interleave across DEPTH groups of inner_block_size symbols.

        Reorders symbols so that a burst of consecutive errors is spread
        across multiple inner (diagonal) blocks after deinterleaving.
        """
        D = self._OUTER_INTERLEAVE_DEPTH
        W = self._inner_block_size()
        group = D * W
        pad = (-len(symbols)) % group
        if pad:
            symbols = list(symbols) + [0] * pad
        out: List[int] = []
        for g in range(0, len(symbols), group):
            chunk = symbols[g:g + group]
            for col in range(W):
                for row in range(D):
                    out.append(chunk[row * W + col])
        return out

    def _outer_deinterleave(self, items, fill=0):
        """Reverse of _outer_interleave.  Works for any element type."""
        D = self._OUTER_INTERLEAVE_DEPTH
        W = self._inner_block_size()
        group = D * W
        pad = (-len(items)) % group
        if pad:
            items = list(items) + [fill] * pad
        out = []
        for g in range(0, len(items), group):
            chunk = items[g:g + group]
            flat = [fill] * group
            idx = 0
            for col in range(W):
                for row in range(D):
                    flat[row * W + col] = chunk[idx]
                    idx += 1
            out.extend(flat)
        return out

    # ---- live preview (v160) ----

    def preview_group_symbols(self) -> int:
        """Payload symbols per self-contained decode unit: once this many
        (or a multiple) have arrived, decode_payload() on that prefix alone
        deinterleaves exactly as it will on the whole frame."""
        return self._OUTER_INTERLEAVE_DEPTH * self._inner_block_size()

    def preview_byte_count(self, n_syms: int) -> int:
        """How many leading payload bytes decode_payload() gets right from
        the FIRST n_syms symbols alone (n_syms a multiple of
        preview_group_symbols()); the bytes after them are padding.
        Hamming: every CW_LEN symbols hold SF whole nibbles."""
        return ((int(n_syms) // self._cw_len) * self.spreading_factor) // 2

    # ---- armored header ----

    def header_symbol_count(self) -> int:
        """Number of symbols used for the armored length header."""
        return self._cw_len * self._HEADER_REPEATS

    def encode_header(self, payload_symbol_count: int) -> List[int]:
        """Encode payload symbol count into armored header symbols.

        Pipeline: 2 length bytes -> 4 nibbles -> Hamming(4,8) -> pad to SF
        codewords -> diagonal interleave -> Gray -> repeat 3x -> block
        interleave across copies.
        """
        plen = int(payload_symbol_count) & 0xFFFF
        hi = (plen >> 8) & 0xFF
        lo = plen & 0xFF
        nibbles = [(hi >> 4) & 0xF, hi & 0xF, (lo >> 4) & 0xF, lo & 0xF]
        codewords = [self._hamming_encode(n) for n in nibbles]
        sf = self.spreading_factor
        while len(codewords) < sf:
            codewords.append(self._hamming_encode(0))
        codewords = codewords[:sf]
        ilv = self._interleave_block(codewords)
        grayed = [self._gray_decode(s) for s in ilv]
        repeated = grayed * self._HEADER_REPEATS
        return self._header_block_interleave(repeated)

    def decode_header(self, symbols: List[int],
                      confs: Optional[List[float]] = None) -> int:
        """Decode armored header -> payload symbol count, or -1 on failure.

        Deinterleaves 3 copies, Hamming-decodes each, then uses
        confidence-weighted majority voting per nibble.
        """
        n = self.header_symbol_count()
        if len(symbols) < n:
            return -1
        syms = list(symbols[:n])
        deint = self._header_block_deinterleave(syms)

        conf_deint = None
        if confs is not None and len(confs) >= n:
            conf_deint = self._header_block_deinterleave(list(confs[:n]))

        copy_len = self._cw_len
        copies_nibbles: List[List[int]] = []
        copies_weight: List[float] = []

        for rep in range(self._HEADER_REPEATS):
            start = rep * copy_len
            copy = deint[start:start + copy_len]
            grayed = [self._gray_encode(s) for s in copy]
            codewords = self._deinterleave_block(grayed)

            copy_conf = None
            if conf_deint is not None:
                copy_conf = conf_deint[start:start + copy_len]
                while len(copy_conf) < copy_len:
                    copy_conf.append(0.5)

            if copy_conf is not None:
                nibs = []
                for j in range(min(4, self.spreading_factor)):
                    bit_confs = [0.5] * self._cw_len
                    for k in range(self._cw_len):
                        src_sym = (k - j) % self._cw_len
                        bit_confs[k] = copy_conf[src_sym]
                    nibs.append(self._hamming_decode_soft(codewords[j], bit_confs))
            else:
                nibs = [self._hamming_decode(cw) for cw in codewords[:4]]
            copies_nibbles.append(nibs)
            if conf_deint is not None:
                w = sum(float(c) for c in conf_deint[start:start + copy_len])
            else:
                w = 1.0
            copies_weight.append(max(0.01, w))

        result_nibbles = []
        for pos in range(4):
            votes: dict[int, float] = {}
            for rep in range(self._HEADER_REPEATS):
                nib = copies_nibbles[rep][pos]
                votes[nib] = votes.get(nib, 0.0) + copies_weight[rep]
            best = max(votes, key=lambda k: votes[k])
            result_nibbles.append(best)

        hi = ((result_nibbles[0] & 0xF) << 4) | (result_nibbles[1] & 0xF)
        lo = ((result_nibbles[2] & 0xF) << 4) | (result_nibbles[3] & 0xF)
        return ((hi << 8) | lo) & 0xFFFF

    def _header_block_interleave(self, symbols: List[int]) -> List[int]:
        """Column-major read of REPEATS x cw_len matrix for header copies."""
        R = self._HEADER_REPEATS
        C = self._cw_len
        total = R * C
        syms = list(symbols[:total])
        while len(syms) < total:
            syms.append(0)
        out: List[int] = []
        for c in range(C):
            for r in range(R):
                out.append(syms[r * C + c])
        return out

    def _header_block_deinterleave(self, items) -> list:
        """Reverse of _header_block_interleave."""
        R = self._HEADER_REPEATS
        C = self._cw_len
        total = R * C
        src = list(items[:total])
        while len(src) < total:
            src.append(0)
        out = list(src)
        idx = 0
        for c in range(C):
            for r in range(R):
                out[r * C + c] = src[idx]
                idx += 1
        return out

    # ---- full payload encode / decode ----

    def encode_payload(self, data_bytes: List[int]) -> List[int]:
        """Encode payload bytes -> chirp symbols.

        Hamming + diagonal interleave + Gray + outer block interleave.
        """
        sf = self.spreading_factor

        nibbles = []
        for b in data_bytes:
            nibbles.append((int(b) >> 4) & 0xF)
            nibbles.append(int(b) & 0xF)

        codewords = [self._hamming_encode(n) for n in nibbles]

        pad = (-len(codewords)) % sf
        for _ in range(pad):
            codewords.append(self._hamming_encode(0))

        symbols: List[int] = []
        for i in range(0, len(codewords), sf):
            block = codewords[i:i + sf]
            ilv = self._interleave_block(block)
            symbols.extend(self._gray_decode(s) for s in ilv)

        return self._outer_interleave(symbols)

    def decode_payload(self, symbols: List[int],
                       conf: Optional[List[float]] = None,
                       spectra=None) -> List[int]:
        """Decode chirp symbols -> payload bytes.

        Outer block deinterleave + Gray + diagonal deinterleave + Hamming.
        Uses soft-decision Hamming when symbol confidence is available.
        """
        cw_len = self._cw_len
        sf = self.spreading_factor
        mask = self.symbol_count - 1

        syms = [int(s) & mask for s in symbols]
        syms = self._outer_deinterleave(syms)

        sym_conf: Optional[List[float]] = None
        if conf is not None:
            conf_list = [max(0.05, min(1.0, float(c))) for c in conf]
            while len(conf_list) < len(syms):
                conf_list.append(0.5)
            sym_conf = self._outer_deinterleave(conf_list, fill=0.5)

        pad = (-len(syms)) % cw_len
        for _ in range(pad):
            syms.append(0)
        if sym_conf is not None:
            while len(sym_conf) < len(syms):
                sym_conf.append(0.5)

        nibbles: List[int] = []
        for i in range(0, len(syms), cw_len):
            block = [self._gray_encode(s) for s in syms[i:i + cw_len]]
            codewords = self._deinterleave_block(block)

            if sym_conf is not None:
                block_conf = sym_conf[i:i + cw_len]
                while len(block_conf) < cw_len:
                    block_conf.append(0.5)
                for j in range(sf):
                    bit_confs = [0.5] * cw_len
                    for k in range(cw_len):
                        src_sym = (k - j) % cw_len
                        bit_confs[k] = block_conf[src_sym]
                    nibbles.append(self._hamming_decode_soft(codewords[j], bit_confs))
            else:
                for cw in codewords:
                    nibbles.append(self._hamming_decode(cw))

        data_bytes: List[int] = []
        for i in range(0, len(nibbles) - 1, 2):
            b = ((nibbles[i] & 0xF) << 4) | (nibbles[i + 1] & 0xF)
            data_bytes.append(b)

        return data_bytes

    def reset_tx(self):
        pass

    def reset_rx(self):
        pass


class CssViterbiSyncSystem(CssSyncSystem):
    """SF=6 + Viterbi K=7 R=1/2 FEC chain.

    Encoding:
      data -> Viterbi encode -> pack 6-bit symbols -> diagonal interleave
      -> Gray -> outer block interleave

    Decoding:
      outer block deinterleave -> Gray -> diagonal deinterleave (per-bit
      confidence) -> Viterbi decode

    Two-layer interleaving (same structure as SF=7):
      Inner: diagonal interleave on groups of SF symbols
      Outer: block interleave across DEPTH diagonal groups
    """

    _VITERBI_DATA_BYTES = 3
    _VITERBI_CODED_BITS = 60
    _SYMS_PER_BLOCK = 10

    # --- SF=6 overrides ---
    fec_label = "Viterbi"
    display_name = "CSS/SF6/Viterbi"
    rx_bpf_enable_default = True
    sync_symbol_tol = 2
    # v158: no SF6 coherence override any more - config.py
    # CSS_ACQ_MIN_PREAMBLE_COHERENCE (0.7, measured) governs both
    # SF6 and SF7.  (Previously the value here was 0.25 = below the
    # noise floor 1/sqrt(12); then 0.4, which hid config from SF6.)
    acq_keep_symbols = 384

    def __init__(self, config_obj):
        super().__init__(config_obj)
        from fec_viterbi import ViterbiK7R12
        self._viterbi = ViterbiK7R12()
        self._viterbi.min_reencode_match = 0.50

    def _inner_block_size(self) -> int:
        return self.spreading_factor

    def preview_byte_count(self, n_syms: int) -> int:
        """v160 live preview: the coded bits of a prefix are contiguous, so
        only the Viterbi blocks that lie whole inside it are trustworthy -
        the last one is zero-padded by decode_payload() and comes out wrong.
        A block occupies ceil(60/SF) symbols: 60 bit positions at SF6, 63 at
        SF7 (3 pad bits, see CssSf7ViterbiSyncSystem - counting 60 there
        showed 'FORT?SIGBART @' for 'FORUTSIGBART OG' in a replay)."""
        sf = self.spreading_factor
        cb = self._VITERBI_CODED_BITS
        stride = ((cb + sf - 1) // sf) * sf
        return ((int(n_syms) * sf) // stride) * self._VITERBI_DATA_BYTES

    # ---- SF=6 diagonal interleaving ----

    def _diag_interleave(self, symbols: List[int]) -> List[int]:
        """Diagonal interleave groups of SF symbols (SF bits each).

        OUT[i] bit j = IN[j] bit ((i+j) % SF)

        Same principle as the SF=7 Hamming diagonal but operating on
        SF x SF bit matrices instead of SF x 8.
        """
        sf = self.spreading_factor
        out: List[int] = []
        for g in range(0, len(symbols), sf):
            block = list(symbols[g:g + sf])
            while len(block) < sf:
                block.append(0)
            for i in range(sf):
                sym = 0
                for j in range(sf):
                    bit = (block[j] >> ((i + j) % sf)) & 1
                    sym |= (bit << j)
                out.append(sym)
        return out

    def _diag_deinterleave_to_bits(
        self, symbols: List[int], conf: Optional[List[float]]
    ) -> tuple[List[int], Optional[List[float]]]:
        """Diagonal deinterleave -> coded bits + per-bit confidence.

        Returns bits in the original packing order (MSB-first per symbol).
        Each bit's confidence is that of the received chirp symbol it came
        from, giving the Viterbi decoder accurate per-bit soft information.
        """
        sf = self.spreading_factor
        all_bits: List[int] = []
        all_confs: Optional[List[float]] = [] if conf is not None else None

        for g in range(0, len(symbols), sf):
            block = list(symbols[g:g + sf])
            while len(block) < sf:
                block.append(0)
            block_conf: Optional[List[float]] = None
            if conf is not None:
                block_conf = list(conf[g:g + sf])
                while len(block_conf) < sf:
                    block_conf.append(0.5)

            for j in range(sf):
                for m in range(sf):
                    k = sf - 1 - m
                    src = (k - j + sf) % sf
                    bit = (block[src] >> j) & 1
                    all_bits.append(bit)
                    if all_confs is not None and block_conf is not None:
                        all_confs.append(block_conf[src])

        return all_bits, all_confs

    # ---- payload encode / decode ----

    def encode_payload(self, data_bytes: List[int]) -> List[int]:
        """Encode: Viterbi -> pack 6-bit -> diagonal interleave -> Gray -> outer block."""
        sf = self.spreading_factor
        data = [int(b) & 0xFF for b in (data_bytes or [])]
        bpb = self._VITERBI_DATA_BYTES
        pad = (-len(data)) % bpb
        if pad:
            data += [0] * pad

        all_symbols: List[int] = []
        for i in range(0, len(data), bpb):
            block = data[i:i + bpb]
            bits: List[int] = []
            for b in block:
                for j in range(7, -1, -1):
                    bits.append((b >> j) & 1)
            coded = self._viterbi._encode_bits(bits, terminate=True)
            for k in range(0, len(coded), sf):
                chunk = coded[k:k + sf]
                if len(chunk) < sf:
                    chunk = chunk + [0] * (sf - len(chunk))
                val = 0
                for b in chunk:
                    val = (val << 1) | (b & 1)
                all_symbols.append(val)

        diag_pad = (-len(all_symbols)) % sf
        if diag_pad:
            all_symbols += [0] * diag_pad

        diag = self._diag_interleave(all_symbols)
        grayed = [self._gray_decode(s) for s in diag]
        return self._outer_interleave(grayed)

    def _compute_perbit_llr_from_spectra(
        self, gray_syms: List[int], spectra_deint: list,
        sf: int,
    ) -> List[float]:
        """Compute per-coded-bit LLR from FFT magnitude spectra.

        Uses the max-log-MAP approach: for each bit position in the
        diagonal-interleaved symbol, sum the squared magnitudes of all
        symbol hypotheses where that bit is 0 vs 1, then take the log ratio.
        """
        import math as _math
        M = 1 << sf
        eps = 1e-30

        bit0_mask: List[List[int]] = []
        bit1_mask: List[List[int]] = []
        for j in range(sf):
            b0 = [v for v in range(M) if ((v >> j) & 1) == 0]
            b1 = [v for v in range(M) if ((v >> j) & 1) == 1]
            bit0_mask.append(b0)
            bit1_mask.append(b1)

        all_llr: List[float] = []
        for g in range(0, len(gray_syms), sf):
            block = list(gray_syms[g:g + sf])
            while len(block) < sf:
                block.append(0)
            block_spectra = []
            for i in range(sf):
                idx = g + i
                if idx < len(spectra_deint) and spectra_deint[idx] is not None:
                    spec = spectra_deint[idx]
                    gray_spec = [0.0] * M
                    for v in range(M):
                        gray_spec[self._gray_encode(v)] = float(spec[v]) ** 2
                    block_spectra.append(gray_spec)
                else:
                    block_spectra.append(None)

            for j in range(sf):
                for m in range(sf):
                    k = sf - 1 - m
                    src = (k - j + sf) % sf
                    bit_hard = (block[src] >> j) & 1

                    if block_spectra[src] is not None:
                        energy = block_spectra[src]
                        e0 = sum(energy[v] for v in bit0_mask[j]) + eps
                        e1 = sum(energy[v] for v in bit1_mask[j]) + eps
                        llr = _math.log(e0 / e1)
                        llr = max(-10.0, min(10.0, llr))
                    else:
                        llr = 2.0 if bit_hard == 0 else -2.0
                    all_llr.append(llr)

        return all_llr

    def decode_payload(self, symbols: List[int],
                       conf: Optional[List[float]] = None,
                       spectra=None) -> List[int]:
        """Decode: outer deinterleave -> Gray -> diagonal deinterleave -> Viterbi.

        When *spectra* (list of per-symbol FFT magnitude arrays) is provided,
        per-bit LLR is computed directly from the spectra for significantly
        better soft-decision performance.
        """
        sf = self.spreading_factor
        mask = self.symbol_count - 1
        raw_syms = [int(s) & mask for s in (symbols or [])]

        syms = self._outer_deinterleave(raw_syms)

        sym_conf: Optional[List[float]] = None
        if conf is not None:
            raw_conf = [max(0.05, min(1.0, float(c))) for c in conf]
            while len(raw_conf) < len(raw_syms):
                raw_conf.append(0.5)
            sym_conf = self._outer_deinterleave(raw_conf, fill=0.5)

        spectra_deint = None
        if spectra is not None and len(spectra) >= len(raw_syms):
            spectra_deint = self._outer_deinterleave(list(spectra), fill=None)

        gray_syms = [self._gray_encode(s) for s in syms]

        diag_pad = (-len(gray_syms)) % sf
        if diag_pad:
            gray_syms += [0] * diag_pad
            if sym_conf is not None:
                sym_conf += [0.5] * diag_pad
            if spectra_deint is not None:
                spectra_deint += [None] * diag_pad

        use_spectra_llr = (spectra_deint is not None and
                           any(s is not None for s in spectra_deint))

        if use_spectra_llr:
            all_llr = self._compute_perbit_llr_from_spectra(
                gray_syms, spectra_deint, sf)
        else:
            all_llr = None

        if all_llr is None:
            all_coded_bits, all_conf_bits = self._diag_deinterleave_to_bits(
                gray_syms, sym_conf)

        viterbi_coded_bits = self._VITERBI_CODED_BITS
        out: List[int] = []

        if all_llr is not None:
            for i in range(0, len(all_llr), viterbi_coded_bits):
                block_llr = all_llr[i:i + viterbi_coded_bits]
                if len(block_llr) < viterbi_coded_bits:
                    block_llr += [0.0] * (viterbi_coded_bits - len(block_llr))
                info_bits, _pm = self._viterbi._decode_from_llr(
                    block_llr, terminated=True)
                if len(info_bits) < self._VITERBI_DATA_BYTES * 8:
                    info_bits = [0] * (self._VITERBI_DATA_BYTES * 8)
                info_bits = info_bits[:self._VITERBI_DATA_BYTES * 8]
                for k in range(0, len(info_bits), 8):
                    byte_bits = info_bits[k:k + 8]
                    if len(byte_bits) < 8:
                        break
                    val = 0
                    for b in byte_bits:
                        val = (val << 1) | (b & 1)
                    out.append(val & 0xFF)
        else:
            for i in range(0, len(all_coded_bits), viterbi_coded_bits):
                coded = all_coded_bits[i:i + viterbi_coded_bits]
                if len(coded) < viterbi_coded_bits:
                    coded += [0] * (viterbi_coded_bits - len(coded))

                conf_bits_block: Optional[List[float]] = None
                if all_conf_bits is not None:
                    conf_bits_block = all_conf_bits[i:i + viterbi_coded_bits]
                    if len(conf_bits_block) < viterbi_coded_bits:
                        conf_bits_block += [0.5] * (viterbi_coded_bits - len(conf_bits_block))

                info_bits, _pm = self._viterbi._decode_bits(
                    coded, conf_bits=conf_bits_block, terminated=True)
                if len(info_bits) < self._VITERBI_DATA_BYTES * 8:
                    info_bits = [0] * (self._VITERBI_DATA_BYTES * 8)
                info_bits = info_bits[:self._VITERBI_DATA_BYTES * 8]
                for k in range(0, len(info_bits), 8):
                    byte_bits = info_bits[k:k + 8]
                    if len(byte_bits) < 8:
                        break
                    val = 0
                    for b in byte_bits:
                        val = (val << 1) | (b & 1)
                    out.append(val & 0xFF)

        return out


class CssSf7ViterbiSyncSystem(CssViterbiSyncSystem):
    """SF=7 + the Viterbi K=7 R=1/2 chain (the SF6 codec at SF7).

    The base encode is SF-generic: 60 coded bits per 3-byte block pack into
    ceil(60/7)=9 seven-bit symbols = 63 bit positions, so encode emits 3 pad
    bits per block. The base decode slices the recovered bitstream flat in
    60-bit blocks, which would shift everything after the first block at
    SF7; strip the pad positions (index % 63 >= 60) before that slicing.
    At SF6 the stride equals 60 and the strip is a no-op.

    Measured (offline, Watterson poor/8, BPF on, 20-char frame,
    seeds 1-15): SF7/Hamming 0/5, SF6/Viterbi 10/15, this variant 14/15
    (one-sided Fisher p=0.084 vs SF6V - trend, not proof; +81 % airtime).
    """

    # --- SF=7 profile (do NOT inherit the SF6 acquisition overrides) ---
    fec_label = "Viterbi"
    display_name = "CSS/SF7/Viterbi"
    sync_symbol_tol = 1
    acq_keep_symbols = 48

    def _pad_stride(self) -> int:
        sf = self.spreading_factor
        cb = self._VITERBI_CODED_BITS
        return ((cb + sf - 1) // sf) * sf

    def _strip_pad(self, seq):
        if seq is None:
            return None
        cb = self._VITERBI_CODED_BITS
        stride = self._pad_stride()
        if stride == cb:
            return seq
        return [v for i, v in enumerate(seq) if (i % stride) < cb]

    def _diag_deinterleave_to_bits(
        self, symbols: List[int], conf: Optional[List[float]]
    ) -> tuple[List[int], Optional[List[float]]]:
        bits, confs = super()._diag_deinterleave_to_bits(symbols, conf)
        return self._strip_pad(bits), self._strip_pad(confs)

    def _compute_perbit_llr_from_spectra(
        self, gray_syms: List[int], spectra_deint: list,
        sf: int,
    ) -> List[float]:
        llr = super()._compute_perbit_llr_from_spectra(
            gray_syms, spectra_deint, sf)
        return self._strip_pad(llr)


def get_css_sync_system(_name: str, config_obj):
    sf = int(getattr(config_obj, "CSS_SPREADING_FACTOR", 7) or 7)
    if sf == 6:
        return CssViterbiSyncSystem(config_obj)
    variant = str(getattr(config_obj, "CSS_FEC_VARIANT", "RS") or "RS").upper().strip()
    if sf == 7 and variant == "VITERBI":
        return CssSf7ViterbiSyncSystem(config_obj)
    return CssSyncSystem(config_obj)
