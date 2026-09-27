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

"""rt_config_defaults.py - configuration-derivation helpers split out of
RadioTerminal.py as part of the staged decomposition.

These are pure, self-contained functions: they take a base config object and
return a derived view. They import nothing from RadioTerminal and hold no GUI
state, so they can be changed or tested in complete isolation.

Designed and developed by Steinar Aanesland (LA5VNA) in collaboration with
Claude (Anthropic). Ported from open-source DSP principles.
"""
from __future__ import annotations


def _build_fhss8_config(base_cfg):
    """Build config wrapper with FHSS8 (8-FSK turbo) overrides."""
    class _Fhss8Cfg:
        pass
    for attr in dir(base_cfg):
        if not attr.startswith('_'):
            setattr(_Fhss8Cfg, attr, getattr(base_cfg, attr))
    _Fhss8Cfg.FHSS_NUM_CHANNELS = getattr(base_cfg, 'FHSS8_NUM_CHANNELS', 13)
    _Fhss8Cfg.FHSS_CHANNEL_SPACING = getattr(base_cfg, 'FHSS8_CHANNEL_SPACING', 160.0)
    _Fhss8Cfg.FHSS_FIRST_CHANNEL_FREQ = getattr(base_cfg, 'FHSS8_FIRST_CHANNEL_FREQ', 640.0)
    _Fhss8Cfg.FHSS_NUM_TONES = getattr(base_cfg, 'FHSS8_NUM_TONES', 8)
    _Fhss8Cfg.FHSS_SYMBOL_LEN = getattr(base_cfg, 'FHSS8_SYMBOL_LEN', 512)
    _Fhss8Cfg.FHSS_BEACON_MIN_RUN = getattr(base_cfg, 'FHSS8_BEACON_MIN_RUN', 4)
    _Fhss8Cfg.FHSS_HEADER_REPEAT = getattr(base_cfg, 'FHSS8_HEADER_REPEAT', 2)
    _Fhss8Cfg.FHSS_MIN_DECODE_CONFIDENCE = getattr(base_cfg, 'FHSS8_MIN_DECODE_CONFIDENCE', 0.25)
    return _Fhss8Cfg


def _ensure_runtime_config_defaults(config) -> None:
    """
    Fill in missing config attributes with safe runtime defaults.

    This prevents start/receive failures if a custom/older external config.py
    is loaded with missing keys.
    """
    defaults = {
        "TIMING_COARSE_ENABLE": True,
        "TIMING_COARSE_STEP": 6,
        "TIMING_COARSE_MIN_RMS": 0.00005,
        "TIMING_COARSE_COOLDOWN_SYMBOLS": 6,
        "TIMING_COARSE_TRIGGER_PEAK_RATIO": 2.5,
        "TIMING_COARSE_TRIGGER_CONF": 0.20,
        "TX_PILOT_2TONE_ENABLE": True,
        "TX_PILOT_2TONE_SYMBOLS": 3,
        "TX_PILOT_2TONE_GAP_S": 0.01,
        "TX_PILOT_2TONE_RAMP_S": 0.005,
        "OLIVIA_BANDWIDTH_HZ": 250.0,
        "OLIVIA_INTERNAL_SR": 8000.0,
        "OLIVIA_REVERSE": False,
        "OLIVIA_TX_PILOT_TONE_S": 0.25,
        "OLIVIA_TX_PILOT_GAP_S": 0.02,
        "OLIVIA_TX_PILOT_RAMP_S": 0.01,
        "OLIVIA_TX_FADE_S": 0.01,
        "OLIVIA_TX_STREAM_BLOCK_SAMPLES_8K": 4096,
        "OLIVIA_WALSH_SYNC_LOCK_BLOCKS": 1,
        "OLIVIA_RX_CFO_ENABLE": True,
        "OLIVIA_RX_CFO_MAX_HZ": 20.0,
        "OLIVIA_RX_CFO_STEP_HZ": 0.25,
        "OLIVIA_RX_CFO_MIN_RATIO": 1.05,
        "OLIVIA_RX_CFO_HISTORY": 10,
        "OLIVIA_RX_CFO_UPDATE_EVERY": 2,
        "OLIVIA_RX_TIMING_ENABLE": True,
        "OLIVIA_RX_TIMING_SEARCH_SAMPLES": 12,
        "OLIVIA_RX_MIN_BLOCK_AVG_CONF": 0.22,
        "OLIVIA_RX_MIN_BLOCK_PRINTABLE_RATIO": 0.67,
        "OLIVIA_RX_MIN_SYMBOL_PEAK_RATIO": 1.08,
        "OLIVIA_VITERBI_PRELOCK_PRINTABLE_MIN": 0.50,
        "OLIVIA_VITERBI_LOCKED_PRINTABLE_MIN": 0.35,
        "OLIVIA_RX_MIN_WALSH_METRIC": 8.0,
        "OLIVIA_RX_FFT_SIZE": 2048,
        "OLIVIA_RX_SYNC_HOLD_S": 5.0,
        "OLIVIA_RX_SYNC_CB_MIN_INTERVAL_S": 0.5,
        "OLIVIA_RX_SYNC_CB_MODE": "edge",
        "OLIVIA_RX_SYNC_LOCK_BLOCKS": 2,
        "OLIVIA_RX_QUEUE_KEEP": 256,
        "OLIVIA_RX_TREAT_NUL_AS_SPACE": True,
        "OLIVIA_RX_REPLACE_CONTROL_WITH_SPACE": True,
        "OLIVIA_RESAMPLER": "polyphase",
        "OLIVIA_RESAMPLER_TAPS_PER_PHASE": 24,
        "FEC_DEEP_INTERLEAVE_DEPTH": 8,
        "WF_ID_CENTER_FREQ": None,
        "CSS_MODE_ENABLED": True,
        "CSS_SAMPLE_RATE": 48000,
        "CSS_CENTER_FREQ": 1500.0,
        "CSS_BANDWIDTH_HZ": 500.0,
        "CSS_SPREADING_FACTOR": 7,
        "CSS_TX_VOLUME": 0.8,
        "CSS_PREAMBLE_LEN": 12,
        "CSS_SYNC_WORD": (32, 96),
        "CSS_SYNC_SYMBOL_TOL": 1,
        "CSS_CFO_MAX_HZ": 25.0,
        "CSS_RX_LPF_TAPS": 97,
        "CSS_RX_WHILE_TX": True,
        "CSS_RELEASE_RX_STREAM_DURING_TX": True,
        "CSS_RX_STREAM_RELEASE_SETTLE_S": 0.12,
        "CSS_TX_REPEAT": 1,
        "CSS_TX_REPEAT_GAP_S": 0.35,
        "CSS_RX_DEDUP_WINDOW_S": 4.0,
        "CSS_RX_SYNC_HOLD_S": 10.0,
        "CSS_RX_AGC_ENABLE": True,
        "CSS_RX_AGC_TARGET_RMS": 0.12,
        "CSS_RX_AGC_MAX_GAIN": 40.0,
        "CSS_RX_ACQ_KEEP_SYMBOLS": 48,
        "CSS_MAX_SYMBOLS_PER_CALL": 16,
        "CSS_RX_ACQ_MIN_RMS": 0.001,
        "CSS_RX_ACQ_HANG_S": 15.0,
        "CSS_ACQ_MAX_CANDIDATES": 24,
        "CSS_ACQ_FREQ_OFFSETS_HZ": (0.0, -4.0, 4.0, -8.0, 8.0, -13.0, 13.0),
        "CSS_ACQ_REFINE_SPAN_DIV": 8,
        "CSS_PREAMBLE_SYMBOLS": [0, 127, 0, 127],
        "CSS_MAX_PAYLOAD_SYMBOLS": 4096,
        "OLIVIA_DEBUG": False,
        "CSS_DEBUG": False,
        "OLIVIA_TIMESTAMP_ENABLE": False,
        "CSS_TIMESTAMP_ENABLE": False,

        "IFKP_MODE_ENABLED": True,
        "IFKP_SAMPLE_RATE": 48000,
        "IFKP_CENTER_FREQ": 1500.0,
        "IFKP_BANDWIDTH_HZ": 250.0,
        "IFKP_NUM_TONES": 17,
        "IFKP_PREAMBLE_LEN": 12,
        "IFKP_ACQ_STEP_DIV": 8,
        "IFKP_ACQ_MIN_MATCH": 0.75,
        "IFKP_MAX_SYMBOLS_PER_CALL": 64,
        "IFKP_MAX_FEC_SYMBOLS": 8192,
        "IFKP_TX_VOLUME": 0.8,
        "IFKP_RX_WHILE_TX": False,
        "IFKP_RX_DEDUP_WINDOW_S": 4.0,
        "IFKP_DEBUG": False,
        "IFKP_TIMESTAMP_ENABLE": False,
        "IFKP_FEC_NAME": "VITERBI",
        "IFKP_FEC_MODULE": "fec_viterbi",
        "IFKP_FEC_CLASS": "ViterbiFecHandler",
        "IFKP_FEC_KWARGS": {"interleave_depth": 8, "repeat_blocks": 2},
        # Optional DBPSK redundancy overlay (see config.py for details).
        # Default TX=False keeps the waveform bit-identical with older builds.
        # Default RX FEC = punctured K=7 R=1/2 Viterbi at rate 3/4, which
        # works well under realistic timing jitter and CRC-validates at very
        # high rates in both wired-link and synthetic impulse tests.
        "IFKP_PSK_OVERLAY_TX": False,
        "IFKP_PSK_OVERLAY_RX": True,
        "IFKP_PSK_FEC_MODULE": "fec_viterbi_punctured",
        "IFKP_PSK_FEC_CLASS": None,
        "IFKP_PSK_FEC_KWARGS": {"rate_num": 3, "rate_den": 4},
        "IFKP_PSK_INTERLEAVE_DEPTH": 16,
        "IFKP_PSK_PHASE_TAPER_MS": 2.0,
        "IFKP_PSK_MIN_TONE_CONF": 0.40,
        "IFKP_ACQ_SECONDARY_MIN_SCORE_FRAC": 0.55,
        "IFKP_ACQ_SECONDARY_MIN_E_RATIO": 1.5,
        "IFKP_RX_EARLY_ABORT_SYMBOLS": 32,
        "IFKP_RX_EARLY_ABORT_MIN_CONF": 0.13,
        "IFKP_RX_EARLY_ABORT_CHECKPOINTS": ((32, 0.13), (96, 0.18), (256, 0.22)),
        "IFKP_RX_HEADER_AGREE_TOL": 0.10,
        "IFKP_RX_HEADER_TRUSTED_MAX": 2000,
        "IFKP_RX_TIMING_TRACK_INTERVAL": 8,
        "IFKP_RX_TIMING_TRACK_MAX_SHIFT": 4,
        "IFKP_ACQ_SEARCH_WINDOW_SAMPLES": 48000,
        "IFKP_PSK_MIN_TONE_CONF_FALLBACK": 0.15,
        "IFKP_PSK_BADGE_HOLD_S": 10.0,
        "IFKP_RELAXED_BADGE_HOLD_S": 10.0,

        "BS_MODE_ENABLED": True,
        "BS_SAMPLE_RATE": 48000,
        "BS_CENTER_FREQ": 1500.0,
        "BS_PIXEL_MS": 5.0,
        "BS_BANDWIDTH_HZ": 200.0,
        "BS_TX_VOLUME": 0.8,
        "BS_THRESHOLD": 0.08,
        "BS_PREAMBLE_MAX_ERRORS": 22,
        "BS_END_MAX_ERRORS": 10,
        "BS_TIMING_OVERSAMPLE": 8,
        "BS_RX_WHILE_TX": False,
        "BS_RELEASE_RX_STREAM_DURING_TX": False,
        "BS_TX_REPEAT": 1,
        "BS_TX_REPEAT_GAP_S": 0.5,
        "BS_RX_DEDUP_WINDOW_S": 2.0,
        "BS_RX_SYNC_HOLD_S": 5.0,
        "BS_DEBUG": False,
        "BS_TIMESTAMP_ENABLE": False,
    }
    for key, value in defaults.items():
        if not hasattr(config, key):
            setattr(config, key, value)

    if not hasattr(config, "OLIVIA_FEC_PRESETS"):
        setattr(
            config,
            "OLIVIA_FEC_PRESETS",
            {
                "WALSH": ("fec_walsh", "WalshFecHandler", {}),
                "RS": ("fec_rs", "RSFecHandlerEnhanced", {"interleave_depth": 8}),
                "GOLAY": ("fec_golay", "GolayFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}),
                "VITERBI": ("fec_viterbi", "ViterbiFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}),
                "TURBO": ("fec_turbo", "TurboFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}),
                "LDPC": ("fec_ldpc", "LdpcFecHandler", {}),
                "POLAR": ("fec_polar", "PolarFecHandler", {}),
                "BCH": ("fec_bch", "BCHFecHandler", {}),
                "DEEP_FAST": ("fec_deep", "DeepSpaceFastFecHandler", {"interleave_depth": 4}),
            },
        )
    if not hasattr(config, "IFKP_FEC_PRESETS"):
        setattr(
            config,
            "IFKP_FEC_PRESETS",
            {
                "VITERBI": ("fec_viterbi", "ViterbiFecHandler", {"interleave_depth": 8, "repeat_blocks": 2}),
            },
        )


def _set_mode_centres(cf: float, config) -> None:
    """Set every settable mode operating centre to `cf` Hz (used by the rsid-msg
    end-to-end test so RSID and data are co-located and A/B agree). Modes that
    derive their frequency differently (RTTY mark/space; FHSS fixed channels)
    are handled where possible; FHSS keeps its native plan (retune disabled)."""
    for nm in ("CENTER_FREQ", "OLIVIA_CENTER_FREQ", "CSS_CENTER_FREQ", "IFKP_CENTER_FREQ",
               "BS_CENTER_FREQ", "RATTLEGRAM_CENTER_FREQ", "RGHF_CENTER_FREQ",
               "VGR4FSK_CENTER_FREQ",
               "LIGHTFHSS_CENTER_FREQ", "SCAMP_CENTER_FREQ", "WINTOR_CENTER_FREQ"):
        try:
            setattr(config, nm, cf)
        except Exception:
            pass
    # RTTY is parameterised by mark/space; recentre on cf keeping the shift.
    try:
        mark = float(getattr(config, "RTTY_MARK_FREQ", 1585.0))
        space = float(getattr(config, "RTTY_SPACE_FREQ", 1415.0))
        shift = mark - space
        config.RTTY_MARK_FREQ = cf + shift / 2.0
        config.RTTY_SPACE_FREQ = cf - shift / 2.0
    except Exception:
        pass
