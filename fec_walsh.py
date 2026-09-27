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

"""fec_walsh.py  –  fldigi-compatible Olivia Walsh/FHT FEC

Direct integer-arithmetic port of fldigi's ``pj_mfsk.h``
(classes MFSK_Encoder + MFSK_SoftDecoder, Pawel Jalocha).

Olivia 8 / 250 parameters
--------------------------
BitsPerSymbol      = 3        (log2(8 tones))
BitsPerCharacter   = 7        (7-bit ASCII)
SymbolsPerBlock    = 64       (2^(7-1))
ScramblingCode     = 0xE257E6D0291574EC
nShift             = 13

Sign-convention (fldigi-compatible)
------------------------------------
fldigi's encoder maps ``FHT_Buffer[t] < 0  →  set bit`` (pj_mfsk.h
line 1195).  This code uses the same convention so that signals
produced by this encoder can be decoded by fldigi and vice-versa.

In the hard decoder the mapping ``bit_set → −1`` preserves the
original FHT sign through the scramble/descramble round-trip, so the
peak-to-character rule matches fldigi's soft decoder::

    if (Peak < 0) Char += SymbolsPerBlock

API
---
``WalshFecHandler`` implements the ``BlockFECBase`` interface expected
by ``fec_api.SymbolFEC``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, List, Optional

import numpy as np

from fec_api import BlockFECBase


# ── constants ──────────────────────────────────────────────────────────
SCRAMBLING_CODE_OLIVIA    = 0xE257E6D0291574EC
SCRAMBLING_CODE_CONTESTIA = 0xEDB88320
NSHIFT_OLIVIA    = 13
NSHIFT_CONTESTIA = 5


# ── Fast Hadamard Transform  (exact port of fldigi pj_fht.h) ──────────
def _fht_inplace(buf: list[int], n: int) -> None:
    """Forward FHT – butterfly ``(a,b)→(a+b, b-a)``, stages small→large."""
    step = 1
    while step < n:
        i = 0
        while i < n:
            for j in range(step):
                a = buf[i + j]
                b = buf[i + j + step]
                buf[i + j]        = a + b
                buf[i + j + step] = b - a
            i += step << 1
        step <<= 1


def _ifht_inplace(buf: list[int], n: int) -> None:
    """Inverse FHT – butterfly ``(a,b)→(a-b, a+b)``, stages large→small."""
    step = n >> 1
    while step >= 1:
        i = 0
        while i < n:
            for j in range(step):
                a = buf[i + j]
                b = buf[i + j + step]
                buf[i + j]        = a - b
                buf[i + j + step] = a + b
            i += step << 1
        step >>= 1


# ── Vectorized FHT (numpy) ────────────────────────────────────────────
def _fht_np(buf: np.ndarray) -> None:
    """Forward FHT on numpy array, in-place. Butterfly ``(a,b)→(a+b, b-a)``."""
    n = buf.shape[0]
    step = 1
    while step < n:
        v = buf.reshape(-1, 2 * step)
        left = v[:, :step].copy()
        right = v[:, step:].copy()
        v[:, :step] = left + right
        v[:, step:] = right - left
        step <<= 1


def _ifht_np(buf: np.ndarray) -> None:
    """Inverse FHT on numpy array, in-place. Butterfly ``(a,b)→(a-b, a+b)``."""
    n = buf.shape[0]
    step = n >> 1
    while step >= 1:
        v = buf.reshape(-1, 2 * step)
        left = v[:, :step].copy()
        right = v[:, step:].copy()
        v[:, :step] = left - right
        v[:, step:] = left + right
        step >>= 1


# ── parameters ─────────────────────────────────────────────────────────
@dataclass(frozen=True)
class WalshFecParams:
    bits_per_symbol: int    = 3
    bits_per_character: int = 7
    scramble_code: int      = SCRAMBLING_CODE_OLIVIA
    scramble_shift: int     = NSHIFT_OLIVIA

    @property
    def symbols_per_block(self) -> int:          # 64 for Olivia
        return 1 << (self.bits_per_character - 1)

    @property
    def mask_char(self) -> int:                  # 127 for Olivia
        return (self.symbols_per_block << 1) - 1


# ── encoder / decoder ─────────────────────────────────────────────────
class WalshFecHandler(BlockFECBase):
    """fldigi-compatible Olivia Walsh/FHT FEC handler (integer FHT)."""

    display_name = "WALSH"
    tx_pad_blocks = 0
    sync_lock_blocks = 1
    ascii_guard = False
    prelock_ascii_min = 0.0
    locked_ascii_min = 0.0
    trim_trailing_nuls = True
    trim_noise_prefix = False
    tail_max_blocks = 2
    tail_min_reencode_match = 0.35
    tail_min_printable_ratio = 0.80
    tail_ascii_min = None
    is_walsh = True

    def __init__(
        self,
        params: WalshFecParams | None = None,
        bits_per_symbol: Optional[int] = None,
        **_kw: Any,
    ):
        if params is None:
            if bits_per_symbol is not None:
                self.params = WalshFecParams(bits_per_symbol=int(bits_per_symbol))
            else:
                self.params = WalshFecParams()
        else:
            self.params = params

        bps = self.params.bits_per_symbol
        spb = self.params.symbols_per_block
        if not (1 <= bps <= 8):
            raise ValueError("bits_per_symbol must be 1..8")
        if spb != 64:
            raise ValueError("Olivia requires 64 symbols per block")

        self.name             = "walsh"
        self.bytes_per_block  = bps
        self.symbols_per_block = spb

        code  = self.params.scramble_code
        shift = self.params.scramble_shift
        code_wrap = spb - 1

        self._scramble_signs: List[np.ndarray] = []
        self._scramble_bits_i32: List[np.ndarray] = []
        for fb in range(bps):
            signs = np.ones(spb, dtype=np.int32)
            bits_i = np.zeros(spb, dtype=np.int32)
            cb = (fb * shift) & code_wrap
            for t in range(spb):
                if (code >> cb) & 1:
                    signs[t] = -1
                    bits_i[t] = 1
                cb = (cb + 1) & code_wrap
            self._scramble_signs.append(signs)
            self._scramble_bits_i32.append(bits_i)

        t_arr = np.arange(spb, dtype=np.int32)
        self._rotate_pos = np.empty((bps, spb), dtype=np.int32)
        self._encode_bit_masks = []
        for fb in range(bps):
            pos = (fb + t_arr) % bps
            self._rotate_pos[fb] = pos
            self._encode_bit_masks.append(np.int32(1) << pos)

    # ── high-level API (BlockFECBase plumbing) ─────────────────────────

    def encode(self, data: List[int]) -> List[int]:
        return self.encode_bytes(data)

    def encode_bytes(self, data_bytes: Iterable[int]) -> List[int]:
        return super().encode_bytes([int(b) & 0xFF for b in (data_bytes or [])])

    def decode(self, symbols: List[int], conf=None, snr_db=None, **kw) -> List[int]:
        return self.decode_symbols(symbols, conf=conf, snr_db=snr_db)

    def decode_symbols(self, symbols: Iterable[int], conf=None, snr_db=None, **kw) -> List[int]:
        return super().decode_symbols(
            [int(s) for s in (symbols or [])], conf=conf, snr_db=snr_db, **kw,
        )

    # ── block-level encode  (port of MFSK_Encoder::EncodeBlock) ────────

    def encode_block(self, data_block: List[int]) -> List[int]:
        bps  = self.params.bits_per_symbol
        spb  = self.params.symbols_per_block
        mask = self.params.mask_char

        chars = [int(b) & 0xFF for b in (data_block or [])]
        while len(chars) < bps:
            chars.append(0)
        chars = chars[:bps]

        out = np.zeros(spb, dtype=np.int32)

        for freq_bit in range(bps):
            ch = chars[freq_bit] & mask

            buf = np.zeros(spb, dtype=np.int32)
            if ch < spb:
                buf[ch] = 1
            else:
                buf[ch - spb] = -1
            _ifht_np(buf)

            buf *= self._scramble_signs[freq_bit]

            neg = buf < 0
            out[neg] |= self._encode_bit_masks[freq_bit][neg]

        return out.tolist()

    # ── block-level decode  (port of MFSK_SoftDecoder::DecodeCharacter)

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **_kw: Any,
    ) -> List[int]:
        bps      = self.params.bits_per_symbol
        spb      = self.params.symbols_per_block
        mask     = self.params.mask_char
        sym_mask = (1 << bps) - 1

        blk_list = [int(s) & sym_mask for s in (symbols_block or [])]
        if len(blk_list) < spb:
            return []
        blk = np.array(blk_list[:spb], dtype=np.int32)

        result: List[int] = []

        for freq_bit in range(bps):
            bit_vals = (blk >> self._rotate_pos[freq_bit]) & 1
            bit_vals = bit_vals ^ self._scramble_bits_i32[freq_bit]
            buf = np.where(bit_vals, np.int32(-1), np.int32(1))

            _fht_np(buf)

            abs_buf = np.abs(buf)
            peak_pos = int(np.argmax(abs_buf))
            peak = int(buf[peak_pos])

            ch = (peak_pos + spb) if peak < 0 else peak_pos
            ch &= mask
            result.append(ch)

        return result


# ── aliases ────────────────────────────────────────────────────────────
WalshHadamardCodec  = WalshFecHandler

__all__ = ["WalshFecHandler", "WalshHadamardCodec"]

FEC_SYNC_TONES_INDEPENDENT = True


# ── diagnostics ────────────────────────────────────────────────────────
def _popcount(n: int) -> int:
    c = 0
    while n:
        c += n & 1
        n >>= 1
    return c


def analyze_decode_errors(expected: List[int], actual: List[int]) -> str:
    """Compare expected vs actual decoded bytes, report XOR / parity pattern."""
    lines: list[str] = []
    xor40 = 0
    correct = 0
    other_err = 0
    n = min(len(expected), len(actual))
    for i in range(n):
        e, a = expected[i] & 0x7F, actual[i] & 0x7F
        if e == a:
            correct += 1
        elif (e ^ a) == 0x40:
            xor40 += 1
            pos = e & 0x3F
            pc = _popcount(pos)
            ec = chr(e) if 32 <= e < 127 else f"0x{e:02X}"
            ac = chr(a) if 32 <= a < 127 else f"0x{a:02X}"
            lines.append(
                f"  [{i:3d}] {ec!s:>4s} -> {ac!s:>4s}  "
                f"(pos={pos:2d} popcount={pc} {'even' if pc % 2 == 0 else 'odd '})"
            )
        else:
            other_err += 1
            lines.append(
                f"  [{i:3d}] 0x{e:02X} -> 0x{a:02X}  XOR=0x{e ^ a:02X} (other)"
            )
    header = (
        f"Characters: {n}  correct={correct}  "
        f"XOR-0x40={xor40}  other={other_err}"
    )
    if xor40 and not other_err:
        header += "  ** pure XOR-0x40 pattern (sign-convention / modem issue)"
    return "\n".join([header] + lines)


# ───────────────────────────────────────────────────────────────────────
# Self-test & Walsh.wav generator   (run:  python fec_walsh.py)
# ───────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys
    import os
    import wave
    import struct
    import random
    import numpy as np

    TEST_MESSAGE = "CQ CQ CQ DE LA1ABC LA1ABC PSE K"

    # ── 1. Pure FEC roundtrip ──────────────────────────────────────────
    def _fec_roundtrip_test() -> bool:
        print("=" * 60)
        print("Walsh FEC encode/decode roundtrip test")
        print("=" * 60)
        handler = WalshFecHandler()
        ok = True
        for text in [TEST_MESSAGE, "Hello World", "ABCDEFGHIJKLMNOP",
                     "abc 123 !@#", "The quick brown fox jumps over the lazy dog"]:
            data = [ord(c) & 0x7F for c in text]
            symbols = handler.encode_bytes(data)
            decoded = handler.decode_symbols(symbols)
            decoded_trimmed = decoded[: len(data)]
            if decoded_trimmed == data:
                print(f"  PASS  \"{text}\"")
            else:
                got = "".join(chr(b) if 32 <= b < 127 else "?" for b in decoded_trimmed)
                print(f"  FAIL  \"{text}\"  ->  \"{got}\"")
                print(analyze_decode_errors(data, decoded_trimmed))
                ok = False
        print("All roundtrip tests PASSED.\n" if ok else "Some roundtrip tests FAILED!\n")
        return ok

    # ── 2. Per-character coverage ──────────────────────────────────────
    def _char_coverage_test() -> bool:
        print("Walsh FEC per-character coverage test (0-127)")
        handler = WalshFecHandler()
        bpb = handler.bytes_per_block
        failures = []
        for ch in range(128):
            block = [ch] + [0] * (bpb - 1)
            syms = handler.encode_block(block)
            dec = handler.decode_block(syms)
            if dec[0] != ch:
                failures.append((ch, dec[0]))
        if failures:
            print(f"  FAIL  {len(failures)} characters decoded wrong:")
            for orig, got in failures[:10]:
                oc = chr(orig) if 32 <= orig < 127 else "?"
                gc = chr(got)  if 32 <= got < 127  else "?"
                print(f"    char {orig} ('{oc}') -> {got} ('{gc}')  XOR=0x{orig ^ got:02X}")
            print()
            return False
        print("  PASS  All 128 characters roundtrip OK.\n")
        return True

    # ── 3. Generate Walsh.wav ──────────────────────────────────────────
    def _generate_walsh_wav(filepath: str) -> bool:
        print("=" * 60)
        print(f"Generating {os.path.basename(filepath)}")
        print(f"  Message: \"{TEST_MESSAGE}\"")
        print("=" * 60)
        try:
            import config as cfg
            from olivia_modem import OliviaModem

            saved = (cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS,
                     dict(cfg.OLIVIA_FEC_KWARGS or {}), cfg.OLIVIA_FEC_NAME)
            try:
                cfg.OLIVIA_FEC_MODULE = "fec_walsh"
                cfg.OLIVIA_FEC_CLASS  = "WalshFecHandler"
                cfg.OLIVIA_FEC_KWARGS = {}
                cfg.OLIVIA_FEC_NAME   = "WALSH"

                random.seed(42); np.random.seed(42)
                modem = OliviaModem(config_obj=cfg, debug=False)
                audio = modem.modulate(TEST_MESSAGE)
                if audio.size == 0:
                    print("  ERROR: modulate returned empty audio"); return False

                peak = float(np.max(np.abs(audio)))
                if peak > 0:
                    audio = audio / peak * 0.9

                sr = int(cfg.SAMPLE_RATE)
                with wave.open(filepath, "wb") as wf:
                    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)
                    wf.writeframes((audio * 32767.0).astype(np.int16).tobytes())
                dur = len(audio) / float(sr)
                print(f"  Written: {filepath}  ({sr} Hz, {dur:.2f}s)")
                print()
            finally:
                cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS, \
                    cfg.OLIVIA_FEC_KWARGS, cfg.OLIVIA_FEC_NAME = saved
            return True
        except Exception as e:
            import traceback; print(f"  ERROR: {e}"); traceback.print_exc()
            return False

    # ── 4. Full modem loopback ─────────────────────────────────────────
    def _loopback_test() -> bool:
        print("=" * 60)
        print("Walsh FEC full modem loopback test")
        print("=" * 60)
        try:
            import config as cfg
            from olivia_modem import OliviaModem

            saved = (cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS,
                     dict(cfg.OLIVIA_FEC_KWARGS or {}), cfg.OLIVIA_FEC_NAME)
            try:
                cfg.OLIVIA_FEC_MODULE = "fec_walsh"
                cfg.OLIVIA_FEC_CLASS  = "WalshFecHandler"
                cfg.OLIVIA_FEC_KWARGS = {}
                cfg.OLIVIA_FEC_NAME   = "WALSH"

                random.seed(42); np.random.seed(42)
                modem = OliviaModem(config_obj=cfg, debug=False)
                audio = modem.modulate(TEST_MESSAGE)
                if audio.size == 0:
                    print("  ERROR: modulate returned empty audio"); return False

                block_size = max(128, int(cfg.SAMPLE_RATE / cfg.OLIVIA_BAUD_RATE
                                          * cfg.AUDIO_BLOCK_SYMBOLS))
                parts: list[str] = []
                for off in range(0, len(audio), block_size):
                    s = modem.process_buffer(audio[off: off + block_size])
                    if s: parts.append(s)
                for _ in range(24):
                    s = modem.process_buffer(np.zeros(block_size, dtype=np.float32))
                    if s: parts.append(s)

                decoded = "".join(parts)
                decoded_clean = "".join(c if ord(c) >= 32 else " " for c in decoded).strip()
                msg_clean = TEST_MESSAGE.strip()
                match = msg_clean in decoded_clean
                print(f"  TX: \"{TEST_MESSAGE}\"")
                print(f"  RX: \"{decoded_clean}\"")
                print("  PASS\n" if match else "  FAIL\n")
                return match
            finally:
                cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS, \
                    cfg.OLIVIA_FEC_KWARGS, cfg.OLIVIA_FEC_NAME = saved
        except Exception as e:
            import traceback; print(f"  ERROR: {e}"); traceback.print_exc()
            return False

    # ── 5. Decode Walsh.wav ────────────────────────────────────────────
    def _wav_decode_test(filepath: str) -> bool:
        print("=" * 60)
        print(f"Decoding {os.path.basename(filepath)}")
        print("=" * 60)
        if not os.path.isfile(filepath):
            print(f"  SKIP  {filepath} not found\n"); return True
        try:
            import config as cfg
            from olivia_modem import OliviaModem

            saved = (cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS,
                     dict(cfg.OLIVIA_FEC_KWARGS or {}), cfg.OLIVIA_FEC_NAME)
            try:
                cfg.OLIVIA_FEC_MODULE = "fec_walsh"
                cfg.OLIVIA_FEC_CLASS  = "WalshFecHandler"
                cfg.OLIVIA_FEC_KWARGS = {}
                cfg.OLIVIA_FEC_NAME   = "WALSH"

                with wave.open(filepath, "rb") as wf:
                    n_ch, sw, sr, n_frames = (wf.getnchannels(), wf.getsampwidth(),
                                              wf.getframerate(), wf.getnframes())
                    raw = wf.readframes(n_frames)
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if n_ch > 1: pcm = pcm[::n_ch]
                if sr != int(cfg.SAMPLE_RATE):
                    from scipy.signal import resample
                    pcm = resample(pcm, int(len(pcm) * cfg.SAMPLE_RATE / sr)).astype(np.float32)

                random.seed(42); np.random.seed(42)
                modem = OliviaModem(config_obj=cfg, debug=False)
                block_size = max(128, int(cfg.SAMPLE_RATE / cfg.OLIVIA_BAUD_RATE
                                          * cfg.AUDIO_BLOCK_SYMBOLS))
                parts: list[str] = []
                for off in range(0, len(pcm), block_size):
                    s = modem.process_buffer(pcm[off: off + block_size])
                    if s: parts.append(s)
                for _ in range(24):
                    s = modem.process_buffer(np.zeros(block_size, dtype=np.float32))
                    if s: parts.append(s)

                decoded = "".join(parts)
                decoded_clean = "".join(c if ord(c) >= 32 else " " for c in decoded).strip()
                match = TEST_MESSAGE.strip() in decoded_clean
                print(f"  Expected: \"{TEST_MESSAGE}\"")
                print(f"  Decoded:  \"{decoded_clean}\"")
                print("  PASS\n" if match else "  FAIL\n")
                return match
            finally:
                cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS, \
                    cfg.OLIVIA_FEC_KWARGS, cfg.OLIVIA_FEC_NAME = saved
        except Exception as e:
            import traceback; print(f"  ERROR: {e}"); traceback.print_exc()
            return False

    # ── 6. Virtual audio loopback ──────────────────────────────────────
    def _virtual_audio_test(in_dev: int = 1, out_dev: int = 10) -> bool:
        print("=" * 60)
        print(f"Virtual audio loopback (out={out_dev} -> in={in_dev})")
        print("=" * 60)
        try:
            import sounddevice as sd
            import config as cfg
            from olivia_modem import OliviaModem
            from scipy.signal import resample as scipy_resample

            devs = sd.query_devices()
            if in_dev >= len(devs) or out_dev >= len(devs):
                print(f"  SKIP  Device index out of range"); return True
            in_info, out_info = devs[in_dev], devs[out_dev]
            print(f"  Out: [{out_dev}] {out_info['name']}")
            print(f"  In:  [{in_dev}] {in_info['name']}")
            if in_info["max_input_channels"] < 1 or out_info["max_output_channels"] < 1:
                print("  SKIP  Missing channels"); return True

            saved = (cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS,
                     dict(cfg.OLIVIA_FEC_KWARGS or {}), cfg.OLIVIA_FEC_NAME)
            try:
                cfg.OLIVIA_FEC_MODULE = "fec_walsh"
                cfg.OLIVIA_FEC_CLASS  = "WalshFecHandler"
                cfg.OLIVIA_FEC_KWARGS = {}
                cfg.OLIVIA_FEC_NAME   = "WALSH"

                modem_sr = int(cfg.SAMPLE_RATE)
                dev_sr   = int(in_info["default_samplerate"])
                print(f"  Modem SR: {modem_sr} Hz, Device SR: {dev_sr} Hz")

                random.seed(42); np.random.seed(42)
                modem_tx = OliviaModem(config_obj=cfg, debug=False)
                audio = modem_tx.modulate(TEST_MESSAGE)
                peak = float(np.max(np.abs(audio)))
                if peak > 0: audio = audio / peak * 0.7

                if dev_sr != modem_sr:
                    play_audio = scipy_resample(audio, int(len(audio) * dev_sr / modem_sr)).astype(np.float32)
                else:
                    play_audio = audio
                pad = np.zeros(int(dev_sr * 0.5), dtype=np.float32)
                play_buf = np.concatenate([pad, play_audio, pad])
                rec_dur  = len(play_buf) / dev_sr + 1.0

                print(f"  Playing {len(play_buf) / dev_sr:.1f}s, recording {rec_dur:.1f}s ...")
                rec = sd.playrec(play_buf.reshape(-1, 1), samplerate=dev_sr,
                                 input_mapping=[1], output_mapping=[1],
                                 device=(in_dev, out_dev), dtype="float32")
                sd.wait()
                recorded = rec.flatten()
                print(f"  Recorded {len(recorded)} samples, peak={np.max(np.abs(recorded)):.4f}")
                if np.max(np.abs(recorded)) < 0.001:
                    print("  FAIL  No audio captured\n"); return False

                if dev_sr != modem_sr:
                    recorded = scipy_resample(recorded, int(len(recorded) * modem_sr / dev_sr)).astype(np.float32)

                modem_rx = OliviaModem(config_obj=cfg, debug=False)
                block_size = max(128, int(modem_sr / cfg.OLIVIA_BAUD_RATE * cfg.AUDIO_BLOCK_SYMBOLS))
                parts: list[str] = []
                for off in range(0, len(recorded), block_size):
                    s = modem_rx.process_buffer(recorded[off: off + block_size])
                    if s: parts.append(s)
                for _ in range(24):
                    s = modem_rx.process_buffer(np.zeros(block_size, dtype=np.float32))
                    if s: parts.append(s)

                decoded = "".join(parts)
                decoded_clean = "".join(c if ord(c) >= 32 else " " for c in decoded).strip()
                match = TEST_MESSAGE.strip() in decoded_clean
                print(f"  TX: \"{TEST_MESSAGE}\"")
                print(f"  RX: \"{decoded_clean}\"")
                print("  PASS\n" if match else "  FAIL\n")
                return match
            finally:
                cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS, \
                    cfg.OLIVIA_FEC_KWARGS, cfg.OLIVIA_FEC_NAME = saved
        except ImportError:
            print("  SKIP  sounddevice or scipy not available\n"); return True
        except Exception as e:
            import traceback; print(f"  ERROR: {e}"); traceback.print_exc()
            return False

    # ── 7. Decode Olivia_250_8.wav ───────────────────────────────────
    def _olivia_wav_decode_test(filepath: str) -> bool:
        print("=" * 60)
        print(f"Decoding {os.path.basename(filepath)}")
        print("=" * 60)
        if not os.path.isfile(filepath):
            print(f"  SKIP  {filepath} not found\n"); return True
        try:
            import config as cfg
            from olivia_modem import OliviaModem

            saved = (cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS,
                     dict(cfg.OLIVIA_FEC_KWARGS or {}), cfg.OLIVIA_FEC_NAME)
            try:
                cfg.OLIVIA_FEC_MODULE = "fec_walsh"
                cfg.OLIVIA_FEC_CLASS  = "WalshFecHandler"
                cfg.OLIVIA_FEC_KWARGS = {}
                cfg.OLIVIA_FEC_NAME   = "WALSH"

                with wave.open(filepath, "rb") as wf:
                    n_ch, sw, sr, n_frames = (wf.getnchannels(), wf.getsampwidth(),
                                              wf.getframerate(), wf.getnframes())
                    raw = wf.readframes(n_frames)
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                if n_ch > 1: pcm = pcm[::n_ch]
                if sr != int(cfg.SAMPLE_RATE):
                    from scipy.signal import resample
                    pcm = resample(pcm, int(len(pcm) * cfg.SAMPLE_RATE / sr)).astype(np.float32)

                random.seed(42); np.random.seed(42)
                modem = OliviaModem(config_obj=cfg, debug=False)
                block_size = max(128, int(cfg.SAMPLE_RATE / cfg.OLIVIA_BAUD_RATE
                                          * cfg.AUDIO_BLOCK_SYMBOLS))
                parts: list[str] = []
                for off in range(0, len(pcm), block_size):
                    s = modem.process_buffer(pcm[off: off + block_size])
                    if s: parts.append(s)
                for _ in range(24):
                    s = modem.process_buffer(np.zeros(block_size, dtype=np.float32))
                    if s: parts.append(s)

                decoded = "".join(parts)
                decoded_clean = "".join(c if ord(c) >= 32 else " " for c in decoded).strip()
                print(f"  Decoded:  \"{decoded_clean}\"")
                has_text = len(decoded_clean) > 0
                print(f"  {'PASS' if has_text else 'FAIL'}  ({'text found' if has_text else 'no text decoded'})\n")
                return has_text
            finally:
                cfg.OLIVIA_FEC_MODULE, cfg.OLIVIA_FEC_CLASS, \
                    cfg.OLIVIA_FEC_KWARGS, cfg.OLIVIA_FEC_NAME = saved
        except Exception as e:
            import traceback; print(f"  ERROR: {e}"); traceback.print_exc()
            return False

    # ── 8. Benchmark: vectorized vs original ──────────────────────────
    def _benchmark_test() -> bool:
        print("=" * 60)
        print("Walsh FEC encode/decode benchmark")
        print("=" * 60)
        import time as _time
        handler = WalshFecHandler()
        data = [ord(c) & 0x7F for c in TEST_MESSAGE]
        N = 200

        t0 = _time.perf_counter()
        for _ in range(N):
            syms = handler.encode_bytes(data)
            handler.decode_symbols(syms)
        t1 = _time.perf_counter()
        avg_ms = (t1 - t0) / N * 1000.0
        blocks = max(1, len(data) // handler.bytes_per_block + 1)
        print(f"  {N} roundtrips, {blocks} blocks/roundtrip")
        print(f"  Average: {avg_ms:.2f} ms/roundtrip")
        print(f"  Per-block: {avg_ms / blocks:.3f} ms\n")
        return True

    # ── run ────────────────────────────────────────────────────────────
    all_ok = True
    all_ok &= _fec_roundtrip_test()
    all_ok &= _char_coverage_test()

    wav_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Walsh.wav")
    all_ok &= _generate_walsh_wav(wav_path)
    all_ok &= _loopback_test()
    all_ok &= _wav_decode_test(wav_path)

    olivia_wav = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Olivia_250_8.wav")
    all_ok &= _olivia_wav_decode_test(olivia_wav)

    _benchmark_test()

    if "--virtual-audio" in sys.argv:
        in_dev, out_dev = 1, 10
        for arg in sys.argv[1:]:
            if arg.startswith("--in="):  in_dev  = int(arg.split("=")[1])
            if arg.startswith("--out="): out_dev = int(arg.split("=")[1])
        all_ok &= _virtual_audio_test(in_dev, out_dev)

    print("=" * 60)
    print("ALL TESTS PASSED" if all_ok else "SOME TESTS FAILED")
    print("=" * 60)
    sys.exit(0 if all_ok else 1)
