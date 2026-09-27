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
fec_api.py - Symbol-level FEC plugin API (TX/RX).

Shared by every mode that uses pluggable FEC (e.g. Olivia, IFKP, LightFHSS).

Goal:
- Make a modem's protocol independent of a specific FEC implementation.
- Allow swapping FEC by injecting an object, or by loading a module+class at runtime.

A FEC handler is expected to work at the *symbol* level:
- encode_bytes([...]) -> list[int]   (symbols 0..(2^bits_per_symbol-1))
- decode_symbols([...]) -> list[int] (decoded bytes 0..255)

Optional (recommended) attributes/methods:
- name: str
- bytes_per_block: int
- symbols_per_block: int
- block_metric(symbols_block, bits_per_symbol) -> float
- min_block_metric: float

If your codec is naturally block-oriented, subclass BlockFECBase.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Protocol, runtime_checkable, Any
import importlib


@runtime_checkable
class SymbolFEC(Protocol):
    """Symbol-level FEC codec (mode-neutral; shared by all modes)."""

    # Optional metadata (used for streaming + RX framing)
    name: str
    bytes_per_block: int
    symbols_per_block: int

    def encode_bytes(self, data_bytes: List[int]) -> List[int]:
        """Encode arbitrary length bytes -> symbol stream."""

    def decode_symbols(
        self,
        symbols: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        """Decode symbol stream -> bytes."""


class BlockFECBase:
    """Helper base for block-oriented symbol-level FEC implementations.

    Subclasses MUST set: name, bytes_per_block, symbols_per_block.
    All modem-facing behaviour is controlled by the attributes below.
    The modem reads these via getattr() — no if/elif chains needed.
    """

    name: str = "block"
    bytes_per_block: int = 0
    symbols_per_block: int = 0

    # --- Display ---
    display_name: str = "FEC"

    # --- TX padding ---
    tx_pad_blocks: int = 0

    # --- Sync lock ---
    sync_lock_blocks: int = 2

    # --- ASCII guard thresholds (None = disabled) ---
    ascii_guard: bool = True
    prelock_ascii_min: float = 0.65
    locked_ascii_min: float = 0.45

    # --- Trailing NUL trim ---
    trim_trailing_nuls: bool = False

    # --- Noise prefix trim ---
    trim_noise_prefix: bool = True

    # --- Tail flush ---
    tail_max_blocks: int = 3
    tail_min_reencode_match: float = 0.40
    tail_min_printable_ratio: float = 0.30
    tail_ascii_min: Optional[float] = None

    # --- Null-padblock detection ---
    null_padblock_reenc_min: float = 0.85

    # --- Walsh-specific (disabled by default) ---
    is_walsh: bool = False

    def encode_block(self, data_block: List[int]) -> List[int]:
        raise NotImplementedError

    def decode_block(
        self,
        symbols_block: List[int],
        conf_block: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        raise NotImplementedError

    def encode_bytes(self, data_bytes: List[int]) -> List[int]:
        bpb = int(getattr(self, "bytes_per_block", 0) or 0)
        if bpb <= 0:
            raise ValueError("bytes_per_block must be set on BlockFECBase codecs")
        data = [int(b) & 0xFF for b in (data_bytes or [])]
        pad = (-len(data)) % bpb
        if pad:
            data += [0] * pad
        out: List[int] = []
        for i in range(0, len(data), bpb):
            out.extend(self.encode_block(data[i : i + bpb]))
        return out

    def decode_symbols(
        self,
        symbols: List[int],
        conf: Optional[List[float]] = None,
        snr_db: Optional[float] = None,
        **kwargs: Any,
    ) -> List[int]:
        spb = int(getattr(self, "symbols_per_block", 0) or 0)
        if spb <= 0:
            raise ValueError("symbols_per_block must be set on BlockFECBase codecs")
        sym = [int(s) & 0xFF for s in (symbols or [])]
        out: List[int] = []
        n = len(sym) - (len(sym) % spb)
        for off in range(0, n, spb):
            blk = sym[off : off + spb]
            blk_conf = None
            if conf is not None:
                blk_conf = list(conf[off : off + spb])
            out.extend(self.decode_block(blk, conf_block=blk_conf, snr_db=snr_db, **kwargs))
        return out


def load_fec_handler(module_name: str, class_name: str, **kwargs: Any) -> SymbolFEC:
    """Load a FEC handler by module + class name.

    Uses the static _FEC_MODULE_REGISTRY (populated at end of file) so that
    PyInstaller can trace all FEC modules without ``hiddenimports``.  Falls
    back to importlib for unknown/third-party modules.
    """
    mod = ensure_fec_registry().get(module_name)
    if mod is None:
        mod = importlib.import_module(module_name)
    cls = getattr(mod, class_name)
    obj = cls(**kwargs) if callable(cls) else cls
    return obj  # type: ignore[return-value]


def safe_decode_symbols(
    fec: SymbolFEC,
    symbols: List[int],
    conf: Optional[List[float]] = None,
    snr_db: Optional[float] = None,
    **kwargs: Any,
) -> List[int]:
    """Call decode_symbols with optional args without requiring every codec to accept them."""
    try:
        return fec.decode_symbols(symbols, conf=conf, snr_db=snr_db, **kwargs)
    except TypeError:
        # Legacy codecs (e.g. an older FEC handler) may not accept conf/snr/kwargs.
        return fec.decode_symbols(symbols)  # type: ignore[misc]



# ---------------------------------------------------------------------------
# Bit/byte/symbol packing helpers (shared by FEC plugins)
# ---------------------------------------------------------------------------

def bytes_to_symbols(
    data_bytes: List[int],
    bits_per_symbol: int,
    symbols_per_block: Optional[int] = None,
) -> List[int]:
    """Pack bytes -> symbols (MSB-first bits). Optionally pad/truncate to symbols_per_block."""
    bps = int(bits_per_symbol)
    if bps <= 0 or bps > 8:
        raise ValueError("bits_per_symbol must be 1..8")

    # bytes -> bits (MSB first)
    bits: List[int] = []
    for b in (data_bytes or []):
        v = int(b) & 0xFF
        for i in range(7, -1, -1):
            bits.append((v >> i) & 1)

    # Pad bits to symbol boundary (or exact block length if requested)
    if symbols_per_block is not None:
        target_bits = int(symbols_per_block) * bps
        if len(bits) < target_bits:
            bits.extend([0] * (target_bits - len(bits)))
        else:
            bits = bits[:target_bits]
    else:
        pad = (-len(bits)) % bps
        if pad:
            bits.extend([0] * pad)

    # bits -> symbols (MSB first within symbol)
    out: List[int] = []
    for i in range(0, len(bits), bps):
        sym = 0
        for j in range(bps):
            sym = (sym << 1) | (bits[i + j] & 1)
        out.append(int(sym))
    return out


def symbols_to_bytes(
    symbols: List[int],
    bits_per_symbol: int,
    n_bytes: Optional[int] = None,
) -> List[int]:
    """Unpack symbols -> bytes (MSB-first bits). Optionally crop/pad to n_bytes."""
    bps = int(bits_per_symbol)
    if bps <= 0 or bps > 8:
        raise ValueError("bits_per_symbol must be 1..8")

    bits: List[int] = []
    mask = (1 << bps) - 1
    for s in (symbols or []):
        v = int(s) & mask
        for i in range(bps - 1, -1, -1):
            bits.append((v >> i) & 1)

    if n_bytes is not None:
        target_bits = int(n_bytes) * 8
        if len(bits) < target_bits:
            bits.extend([0] * (target_bits - len(bits)))
        else:
            bits = bits[:target_bits]
    else:
        pad = (-len(bits)) % 8
        if pad:
            bits.extend([0] * pad)

    out: List[int] = []
    for i in range(0, len(bits), 8):
        b = 0
        for j in range(8):
            b = (b << 1) | (bits[i + j] & 1)
        out.append(int(b) & 0xFF)
    return out


def symbols_conf_to_byte_conf(
    conf_symbols: Optional[List[float]],
    bits_per_symbol: int,
    n_bytes: int,
) -> Optional[List[float]]:
    """Approximate per-byte confidence from per-symbol confidence by expanding to bits."""
    if conf_symbols is None:
        return None
    bps = int(bits_per_symbol)
    if bps <= 0:
        return None
    # Expand symbol conf to bit conf
    bit_conf: List[float] = []
    for c in conf_symbols:
        try:
            cf = float(c)
        except Exception:
            cf = 0.5
        bit_conf.extend([cf] * bps)

    target_bits = int(n_bytes) * 8
    if len(bit_conf) < target_bits:
        bit_conf.extend([0.5] * (target_bits - len(bit_conf)))
    else:
        bit_conf = bit_conf[:target_bits]

    out: List[float] = []
    for i in range(0, target_bits, 8):
        seg = bit_conf[i : i + 8]
        out.append(float(sum(seg)) / 8.0 if seg else 0.5)
    return out

# Sync tones are handled globally (FEC-independent) by olivia_sync_tones.py.
FEC_SYNC_TONES_INDEPENDENT = True

# ---------------------------------------------------------------------------
# Static FEC module registry (replaces hidden imports for PyInstaller)
# ---------------------------------------------------------------------------
# Placed at end-of-file so all classes above are defined before FEC modules
# (which import from fec_api) are loaded.  Each import is wrapped in
# try/except so a missing optional codec doesn't break the whole app.
_FEC_MODULE_REGISTRY: dict = {}
_FEC_MODULE_NAMES = (
    "fec_walsh", "fec_rs", "fec_golay", "fec_viterbi", "fec_turbo",
    "fec_ldpc", "fec_polar", "fec_bch", "fec_deep", "fec_fountain", "fec_harq",
)
_FEC_REGISTRY_PENDING: list = []
_FEC_REGISTRY_WARNED: set = set()

def _register_fec_modules(verbose: bool = False) -> None:
    # Safe to call repeatedly: only missing modules are (re)tried.
    # When fec_api itself is being imported FROM a fec_* module (e.g.
    # fec_rs -> fec_api -> fec_deep -> fec_rs), the dependent codec fails
    # with a circular-import error here; it is kept in _FEC_REGISTRY_PENDING
    # and retried via ensure_fec_registry() at first use, by which time all
    # modules are fully initialized.
    _failed = []
    for _name in _FEC_MODULE_NAMES:
        if _name in _FEC_MODULE_REGISTRY:
            continue
        try:
            _FEC_MODULE_REGISTRY[_name] = __import__(_name)
        except Exception as _e:
            _failed.append((_name, _e))
    # Keep the original explicit imports so PyInstaller's static analysis
    # can still trace them (lambdas above use __import__ which the analyzer
    # may not follow).
    try:
        import fec_walsh  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_walsh", fec_walsh)
    except Exception:
        pass
    try:
        import fec_rs  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_rs", fec_rs)
    except Exception:
        pass
    try:
        import fec_golay  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_golay", fec_golay)
    except Exception:
        pass
    try:
        import fec_viterbi  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_viterbi", fec_viterbi)
    except Exception:
        pass
    try:
        import fec_turbo  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_turbo", fec_turbo)
    except Exception:
        pass
    try:
        import fec_ldpc  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_ldpc", fec_ldpc)
    except Exception:
        pass
    try:
        import fec_polar  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_polar", fec_polar)
    except Exception:
        pass
    try:
        import fec_bch  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_bch", fec_bch)
    except Exception:
        pass
    try:
        import fec_deep  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_deep", fec_deep)
    except Exception:
        pass
    try:
        import fec_fountain  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_fountain", fec_fountain)
    except Exception:
        pass
    try:
        import fec_harq  # noqa: F811
        _FEC_MODULE_REGISTRY.setdefault("fec_harq", fec_harq)
    except Exception:
        pass
    _FEC_REGISTRY_PENDING[:] = [n for n in _FEC_MODULE_NAMES
                                if n not in _FEC_MODULE_REGISTRY]
    if verbose:
        for _n, _e in _failed:
            if _n in _FEC_REGISTRY_PENDING and _n not in _FEC_REGISTRY_WARNED:
                _FEC_REGISTRY_WARNED.add(_n)
                print(f"[FEC] Could not register {_n}: {_e}")


def ensure_fec_registry() -> dict:
    """Return the FEC module registry, retrying modules that failed at
    import time (circular import) now that everything is initialized."""
    if _FEC_REGISTRY_PENDING:
        _register_fec_modules(verbose=True)
    return _FEC_MODULE_REGISTRY


_register_fec_modules()

