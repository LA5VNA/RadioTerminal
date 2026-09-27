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
LightFHSS protocol layer: FEC codecs, CRC, tone synthesis, TX frame
builder, cross-block de-interleaving, timing erasure insertion, and
FEC decode with automatic RS/Turbo fallback.

Self-contained: no imports from other lightfhss_* modules.
"""

import time
import random
import math as _math
import numpy as np

from fec_rs    import ReedSolomon124Enhanced
from fec_api   import BlockFECBase, bytes_to_symbols, symbols_to_bytes, symbols_conf_to_byte_conf
from fec_turbo import TurboFecHandlerEnhanced

# ── Signal geometry ────────────────────────────────────────────────────────────
_FEC_BITS  = 5
_FEC_SYMS  = 1 << _FEC_BITS                       # 32
_BANDWIDTH = 350.0
_FREQ_STEP = _BANDWIDTH / (_FEC_SYMS - 1)          # ≈ 11.29 Hz
_MID_OFFSET = (_FEC_SYMS // 2) * _FREQ_STEP        # ≈ 181 Hz

# Relative offsets from center_freq (same layout as lightfhss_sync.py)
_PILOT_OFFSET = -550.0
_START_OFFSET = -650.0
_END_OFFSET   = -500.0
_EOM_OFFSET   = -750.0
_BSEP_OFFSET  = -450.0
_BAND_OFFSETS = [-400.0, 0.0, 400.0]

# Timing
_TONE_DURATION   = 0.35    # seconds
_GAP_DURATION    = 0.20    # seconds
_CAL_DURATION    = 0.50    # seconds
# Pilot length (the FIRST of the audible preamble tones). The original 1.0 s pilot is too
# short to lock reliably when an RSID precedes the burst: the receiver spends ~3-5 s
# detecting the RSID (and withholds audio from the modem meanwhile), so a 1 s pilot is
# already gone by the time the modem resumes its pilot search and never accumulates the
# 30 frames it needs (observed: pilot frames reset at 1-2/30, no lock). A 6 s pilot is
# still playing when the modem resumes, so it locks reliably. Only the pilot length
# changes; the preamble structure (pilot -> START -> per-band calibration, the three
# distinct audible tones) and the rest of the original code are unchanged.
_PILOT_DURATION  = 6.00    # seconds (was 1.0; lengthened for reliable lock after RSID)
_FADE_MS         = 20      # ms fade envelope for all tones except pilot

# Adaptive FEC threshold
_LONG_MSG_THRESHOLD = 4    # characters: use Turbo for messages longer than this

# Erasure threshold
_SNR_MIN = 6.0


# ── FEC codecs ─────────────────────────────────────────────────────────────────

class RS124Handler(BlockFECBase):
    """
    RS(12,4) with symbol interleaving.
    4 data bytes + 8 parity bytes, corrects up to 4 byte errors per block.
    20 symbols per block at 5 bits/symbol.
    """
    name = "rs124e"
    trim_trailing_nuls = True

    def __init__(self, bits_per_symbol=5, interleave_depth=8):
        self.bits_per_symbol = int(bits_per_symbol)
        self.codec           = ReedSolomon124Enhanced()
        self.bytes_per_block = self.codec.k          # 4
        self._enc_bytes      = self.codec.n           # 12
        self.symbols_per_block = _math.ceil(
            self._enc_bytes * 8 / max(1, self.bits_per_symbol))  # 20
        self.interleave_depth  = max(1, int(interleave_depth))
        n, d  = self.symbols_per_block, self.interleave_depth
        cols  = _math.ceil(n / d)
        perm  = [r * cols + c for c in range(cols) for r in range(d)
                 if r * cols + c < n]
        self._ilv_perm = perm if len(perm) == n else list(range(n))

    def _ilv(self, syms):
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms
        src = [int(s) for s in syms]
        return [src[i] for i in self._ilv_perm]

    def _deilv(self, syms, conf=None):
        if self.interleave_depth <= 1 or len(syms) != self.symbols_per_block:
            return syms, conf
        src = [int(s) for s in syms]
        out = [0] * len(src)
        for i, v in enumerate(src):
            out[self._ilv_perm[i]] = v
        c_out = None
        if conf is not None and len(conf) == self.symbols_per_block:
            c_out = [0.0] * len(conf)
            for i, v in enumerate(conf):
                c_out[self._ilv_perm[i]] = float(v)
        return out, c_out

    def encode_block(self, data_block):
        enc = self.codec.encode_block(list(data_block))
        return self._ilv(bytes_to_symbols(enc, self.bits_per_symbol,
                                          self.symbols_per_block))

    def decode_block(self, symbols_block, conf_block=None, snr_db=None, **kw):
        ds, dc    = self._deilv(list(symbols_block), conf_block)
        eb        = symbols_to_bytes(ds, self.bits_per_symbol, self._enc_bytes)
        bc        = symbols_conf_to_byte_conf(dc, self.bits_per_symbol, self._enc_bytes)
        erase_pos = None
        if bc is not None:
            erase_thr = (max(0.25, 0.55 - 0.15 * min(snr_db / (_SNR_MIN * 2), 1.0))
                         if (snr_db is not None and snr_db > 0) else 0.40)
            ep = [i for i, c in enumerate(bc) if c < erase_thr]
            if 0 < len(ep) <= self.codec.nsym:
                erase_pos = ep
        return self.codec.decode_block(eb, conf=bc, snr_db=snr_db,
                                       erase_pos=erase_pos)


class Turbo4Handler(TurboFecHandlerEnhanced):
    """
    Turbo(4 data bytes, R=1/3) – identical block structure to RS(12,4):
    20 symbols per block at 5 bits/symbol.
    """
    name = "turbo4"
    trim_trailing_nuls = True

    def __init__(self, bits_per_symbol=5, interleave_depth=8):
        super().__init__(
            bits_per_symbol      = bits_per_symbol,
            data_bytes_per_block = 4,
            iterations           = 8,
            rate_half            = False,
            interleave_depth     = interleave_depth,
            repeat_blocks        = 1,
        )


# ── CRC-16 ─────────────────────────────────────────────────────────────────────

def _crc16(data: bytes) -> int:
    """CRC-16/IBM – false positive rate 1/65536."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if (crc & 1) else (crc >> 1)
    return crc & 0xFFFF


# ── Protocol class ─────────────────────────────────────────────────────────────

class LightFHSSProtocol:
    """
    LightFHSS protocol:
      - TX: encode_text(text) → (audio_f32, n_syms, n_blocks, fec_name)
      - RX: decode(syms, conf, avg_snr, debug_cb) → (text, crc_ok, fec_mode)
      - Helpers: apply_timing_erasures(), make_tone()

    Self-contained: no imports from other lightfhss_* modules.
    """

    def __init__(self, center_freq=1500.0, sample_rate=44100):
        self.center_freq  = float(center_freq)
        self.sample_rate  = int(sample_rate)

        # Derived absolute frequencies
        self._pilot_freq  = center_freq + _PILOT_OFFSET
        self._start_freq  = center_freq + _START_OFFSET
        self._end_freq    = center_freq + _END_OFFSET
        self._eom_freq    = center_freq + _EOM_OFFSET
        self._bsep_freq   = center_freq + _BSEP_OFFSET
        self._hop_bands   = [center_freq + off for off in _BAND_OFFSETS]

        # FEC codec instances
        self._fec       = RS124Handler(bits_per_symbol=_FEC_BITS, interleave_depth=8)
        self._fec_turbo = Turbo4Handler(bits_per_symbol=_FEC_BITS, interleave_depth=8)

    # ── Public TX interface ────────────────────────────────────────────────────

    def encode_text(self, text):
        """
        Build complete LightFHSS TX audio frame.
        Returns (audio_f32, n_syms, n_blocks, fec_name).
        """
        raw_bytes  = [b & 0x7F for b in text.upper().encode("ascii", errors="replace")]
        crc        = _crc16(bytes(raw_bytes))
        payload    = [crc & 0xFF, (crc >> 8) & 0xFF] + raw_bytes
        active_fec = self._fec_turbo if len(raw_bytes) > _LONG_MSG_THRESHOLD else self._fec
        fec_syms   = active_fec.encode_bytes(payload)
        spb        = active_fec.symbols_per_block
        n_blocks   = len(fec_syms) // spb

        # Cross-block interleaving: spread burst errors across all blocks
        if n_blocks > 1:
            fec_syms = [fec_syms[b * spb + s]
                        for s in range(spb)
                        for b in range(n_blocks)]

        fs    = self.sample_rate
        parts = []

        # 1. Pilot (no fade – steady reference)
        parts.append(self.make_tone(self._pilot_freq, _PILOT_DURATION, fade=False))
        parts.append(np.zeros(int(fs * 0.1)))

        # 2. START marker
        parts.append(self.make_tone(self._start_freq, 0.2))
        parts.append(np.zeros(int(fs * 0.1)))

        # 3. Calibration tones: band center + mid point, per band
        for band in self._hop_bands:
            parts.append(self.make_tone(band, _CAL_DURATION))
            parts.append(np.zeros(int(fs * 0.1)))
            parts.append(self.make_tone(band + _MID_OFFSET, _CAL_DURATION))
            parts.append(np.zeros(int(fs * 0.1)))

        # 4. END marker + 1 s silence (ALC stabilisation)
        parts.append(self.make_tone(self._end_freq, 0.2))
        parts.append(np.zeros(int(fs * 1.0)))

        # 5. FEC symbols
        silence  = np.zeros(int(fs * _GAP_DURATION))
        bsep_gap = np.zeros(int(fs * 0.05))
        for i, sym in enumerate(fec_syms):
            # One leading BLOCK_SEP per message; for single-block: one per block
            if i == 0 or (n_blocks == 1 and i % spb == 0):
                parts.append(self.make_tone(self._bsep_freq, 0.15))
                parts.append(bsep_gap)
            freq = random.choice(self._hop_bands) + sym * _FREQ_STEP
            parts.append(self.make_tone(freq, _TONE_DURATION))
            parts.append(silence)

        # 6. EOM marker
        parts.append(self.make_tone(self._eom_freq, 0.2))

        audio = np.concatenate(parts).astype(np.float32)
        return audio, len(fec_syms), n_blocks, active_fec.name

    def make_tone(self, freq, duration, fade=True):
        """Synthesise a single tone with optional Hanning fade envelope."""
        n   = int(self.sample_rate * duration)
        t   = np.linspace(0, duration, n, endpoint=False)
        sig = np.sin(2 * np.pi * freq * t)
        if fade and n > 0:
            fl = min(int(_FADE_MS * self.sample_rate / 1000), n // 4)
            if fl > 0:
                env        = np.ones(n, dtype=np.float32)
                ramp       = np.arange(fl)
                env[:fl]   = 0.5 * (1 - np.cos(np.pi * ramp / fl))
                env[-fl:]  = 0.5 * (1 + np.cos(np.pi * ramp / fl))
                sig       *= env
        return sig.astype(np.float32)

    # ── Public RX interface ────────────────────────────────────────────────────

    def apply_timing_erasures(self, syms, conf, times):
        """
        Scan inter-symbol timestamps. Insert erasure symbols where timestamp
        gaps indicate dropped symbols. Remove padding zeros (dt ≈ 0).

        Returns (syms_out, conf_out, n_inserted, n_skipped).
        """
        n = min(len(syms), len(times))
        if n < 2:
            return list(syms), list(conf), 0, 0

        period    = _TONE_DURATION + _GAP_DURATION   # ≈ 0.55 s per symbol
        threshold = period * 1.5                     # > 0.825 s → at least one drop
        out_s, out_c = [syms[0]], [conf[0]]
        inserted = 0
        skipped  = 0

        for i in range(1, n):
            dt = times[i] - times[i - 1]
            if dt < 0.001:              # padding timestamp from BLOCK_SEP handler
                skipped += 1
                continue
            if dt > threshold:
                n_drop = round(dt / period) - 1
                for _ in range(n_drop):
                    out_s.append(0)
                    out_c.append(0.0)   # conf = 0 → erasure in RS decoder
                    inserted += 1
            out_s.append(syms[i])
            out_c.append(conf[i])

        return out_s, out_c, inserted, skipped

    def decode(self, syms, conf, avg_snr=0.0, debug_cb=None):
        """
        FEC decode with automatic RS → Turbo fallback.
        Returns (text, crc_ok, fec_mode_name).

        debug_cb: optional callable(str) receiving detailed decode log lines.
        """
        def _dbg(msg):
            if debug_cb:
                debug_cb(f"[LightFHSS PROTO] {msg}")

        spb        = self._fec.symbols_per_block
        rest       = len(syms) % spb
        pad        = (spb - rest) if rest > 0 else 0
        if pad:
            syms = list(syms) + [0]   * pad
            conf = list(conf) + [0.0] * pad
        n_complete = len(syms) // spb

        # Cross-block de-interleaving (inverse of TX)
        if n_complete > 1:
            deilv_s = [0]   * (n_complete * spb)
            deilv_c = [0.0] * (n_complete * spb)
            for pos in range(n_complete * spb):
                s    = pos // n_complete
                b    = pos  % n_complete
                orig = b * spb + s
                deilv_s[orig] = syms[pos]
                deilv_c[orig] = conf[pos]
            syms = deilv_s
            conf = deilv_c

        n_sym  = len(conf)
        _dbg(f"Decode start: {n_complete} block(s)  {n_sym} syms  pad={pad}  avg_snr={avg_snr:.2f}")

        # Diagnostic stats
        snr_list  = [c for c in conf if c > 0]
        low_conf  = sum(1 for c in conf if 0 < c < 0.50)
        _dbg(f"Conf stats: low_conf={low_conf}/{n_sym}")

        fec_mode = "rs"
        text     = ""
        crc_ok   = False

        # ── RS(12,4) attempt ────────────────────────────────────────────────
        try:
            decoded = self._fec.decode_symbols(syms, conf=conf, snr_db=avg_snr)
            text, crc_ok = self._verify_and_extract(decoded)
            _dbg(f"RS decode: result={repr(text)}  crc_ok={crc_ok}")
        except Exception as e:
            _dbg(f"RS decode EXCEPTION: {type(e).__name__}: {e}")

        # ── Turbo fallback ───────────────────────────────────────────────────
        if not crc_ok:
            _dbg("RS CRC failed – trying Turbo decoder")
            try:
                decoded_t = self._fec_turbo.decode_symbols(syms, conf=conf, snr_db=avg_snr)
                text_t, crc_ok_t = self._verify_and_extract(decoded_t)
                _dbg(f"Turbo decode: result={repr(text_t)}  crc_ok={crc_ok_t}")
                if crc_ok_t:
                    text, crc_ok, fec_mode = text_t, True, "turbo"
            except Exception as e:
                _dbg(f"Turbo decode EXCEPTION: {type(e).__name__}: {e}")

        if text and not crc_ok:
            _dbg(f"CRC failed (old format / partial?): {repr(text)}")
        if not text:
            _dbg(f"Decode result empty.  n_complete={n_complete}  pad={pad}  low_conf={low_conf}")

        return text, crc_ok, fec_mode

    # ── Private helpers ────────────────────────────────────────────────────────

    def _verify_and_extract(self, decoded):
        """Verify CRC-16 prepended by encoder, return (text, crc_ok)."""
        if len(decoded) < 2:
            raw = bytes(b for b in decoded if 0 < b < 128)
            return raw.decode("ascii", errors="replace").strip(), False
        crc_stored = decoded[0] | (decoded[1] << 8)
        data       = [b for b in decoded[2:] if b > 0]
        if data and _crc16(bytes(data)) == crc_stored:
            return (bytes(b for b in data if 0 < b < 128)
                    .decode("ascii", errors="replace").strip(), True)
        raw = bytes(b for b in decoded if 0 < b < 128)
        return raw.decode("ascii", errors="replace").strip(), False
