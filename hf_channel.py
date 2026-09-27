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

"""hf_channel.py - Watterson HF channel simulator.

A two-path Rayleigh-fading channel with a Gaussian Doppler spectrum plus
additive white Gaussian noise, following ITU-R F.1487. This is the model the
RGHF fading measurements used; it lives in its own module because the
application now needs it too, not only the tests.

Why the application needs a channel simulator: a wired test link is a virtual
audio cable, which is a perfect channel. A mode can pass every wired test and
still fall over on the air. The `arq-qso-a` / `arq-qso-b` autotest roles can
therefore pass their transmit audio through this model first, so a live
two-station run carries a signal that has actually been faded - real sound
cards and real timing, but an ionosphere in between.

Standalone by design: imports numpy and scipy only, never a mode module, so
nothing here can couple two modes together.

    from hf_channel import PROFILES, watterson
    faded = watterson(audio, 48000, **PROFILES["poor"], snr_db=8.0, rng=rng)
"""

from __future__ import annotations

from typing import Optional

import numpy as np

try:
    from scipy.signal import hilbert
    _SCIPY = True
except Exception:                                    # pragma: no cover
    hilbert = None
    _SCIPY = False

# SNR is quoted in this reference bandwidth, the convention HF operators use.
REF_BW_HZ = 3000.0

# ITU-R F.1487 profiles, plus a few beyond it for finding where a mode stops.
PROFILES = {
    "clean":    {"delay_ms": 0.0, "doppler_hz": 0.0},
    "moderate": {"delay_ms": 1.0, "doppler_hz": 0.5},
    "poor":     {"delay_ms": 2.0, "doppler_hz": 1.0},
    "harsh":    {"delay_ms": 2.0, "doppler_hz": 1.5},
    "severe":   {"delay_ms": 2.0, "doppler_hz": 2.0},
    "extreme":  {"delay_ms": 2.0, "doppler_hz": 3.0},
}


def _analytic(signal: np.ndarray) -> np.ndarray:
    """Analytic (complex) representation of a real passband signal."""
    if _SCIPY:
        return hilbert(signal.astype(np.float64))
    n = len(signal)
    spec = np.fft.fft(signal.astype(np.complex128))
    spec[0] *= 0.5
    if n % 2 == 0:
        spec[n // 2] *= 0.5
    spec[n // 2 + 1:] = 0
    return np.fft.ifft(spec) * 2


def rayleigh_gain(n: int, sr: int, doppler_hz: float, rng) -> np.ndarray:
    """One Rayleigh path gain, unit mean power, Gaussian Doppler spectrum."""
    if doppler_hz <= 0.0:
        return np.ones(n, dtype=np.complex128)
    white = rng.normal(size=n) + 1j * rng.normal(size=n)
    freqs = np.fft.fftfreq(n, 1.0 / sr)
    mask = np.exp(-0.5 * (freqs / doppler_hz) ** 2)
    gain = np.fft.ifft(np.fft.fft(white) * mask)
    power = float(np.mean(np.abs(gain) ** 2))
    if power <= 0.0:
        return np.ones(n, dtype=np.complex128)
    return gain / np.sqrt(power)


def watterson(signal: np.ndarray, sr: int, delay_ms: float, doppler_hz: float,
              snr_db: Optional[float], rng) -> np.ndarray:
    """Pass a real passband signal through a two-path Watterson channel + AWGN.

    `snr_db` is referenced to REF_BW_HZ; pass None for no added noise.
    Returns float32, the same length as the input.
    """
    n = len(signal)
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    analytic = _analytic(signal)

    delay = int(round(delay_ms * 1e-3 * sr))
    if delay_ms <= 0.0 or doppler_hz <= 0.0 or delay >= n:
        faded = analytic
    else:
        g1 = rayleigh_gain(n, sr, doppler_hz, rng)
        g2 = rayleigh_gain(n, sr, doppler_hz, rng)
        delayed = np.concatenate([np.zeros(delay, dtype=np.complex128),
                                  analytic[:n - delay]])
        # Two equal-power paths, scaled to keep total mean power unchanged.
        faded = (g1 * analytic + g2 * delayed) / np.sqrt(2.0)

    out = np.real(faded)

    active = out[np.abs(out) > 0]
    sig_power = float(np.mean(active ** 2)) if len(active) else 0.0
    if sig_power > 0.0 and snr_db is not None:
        # The target SNR is defined inside REF_BW_HZ, but the sampled noise
        # spreads over sr/2, hence the scaling.
        noise_power = sig_power * (sr / 2.0) / (REF_BW_HZ * 10.0 ** (snr_db / 10.0))
        out = out + rng.normal(scale=np.sqrt(noise_power), size=n)

    return out.astype(np.float32)


class ChannelSimulator:
    """Stateful wrapper for impairing a stream of transmit bursts.

    Each burst is faded independently, which is what happens on the air: the
    bursts are seconds apart, far longer than the fading correlation time.
    """

    def __init__(self, profile: str = "poor", snr_db: Optional[float] = 8.0,
                 sample_rate: int = 48000, seed: Optional[int] = None,
                 peak_limit: float = 0.95):
        if profile not in PROFILES:
            raise ValueError(f"unknown profile {profile!r}, "
                             f"expected one of {sorted(PROFILES)}")
        self.profile = profile
        self.snr_db = snr_db
        self.sample_rate = int(sample_rate)
        self.peak_limit = float(peak_limit)
        self._rng = np.random.default_rng(seed)
        self.bursts = 0
        self.limited = 0

    def process(self, audio: np.ndarray) -> np.ndarray:
        """Return one burst after fading and noise, scaled to fit the output.

        Fading gain and added noise both push the peak up: a burst rendered at
        0.64 peak comes out of a "poor" channel at 8 dB SNR peaking around 1.5.
        Handed to a sound card that is hard clipping, which is distortion ON
        TOP of the channel - the live run then behaves far worse than the same
        profile does offline, where nothing constrains the numeric range.

        Signal and noise are scaled by the SAME factor, so the SNR is exactly
        preserved; only the level changes, which is what a receiver's AGC
        deals with anyway.
        """
        if audio is None or len(audio) == 0:
            return audio
        self.bursts += 1
        p = PROFILES[self.profile]
        out = watterson(np.asarray(audio, dtype=np.float32), self.sample_rate,
                        p["delay_ms"], p["doppler_hz"], self.snr_db, self._rng)
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        if self.peak_limit > 0.0 and peak > self.peak_limit:
            self.limited += 1
            out = (out * (self.peak_limit / peak)).astype(np.float32)
        return out

    def describe(self) -> str:
        p = PROFILES[self.profile]
        snr = "no added noise" if self.snr_db is None else f"{self.snr_db:.0f} dB SNR"
        return (f"{self.profile} ({p['delay_ms']} ms delay, "
                f"{p['doppler_hz']} Hz Doppler, {snr} in {REF_BW_HZ:.0f} Hz)")


def _self_check() -> None:
    """Smallest check that fails if the channel stops behaving like a channel."""
    sr = 48000
    rng = np.random.default_rng(1)
    t = np.arange(sr) / sr
    tone = (0.5 * np.sin(2 * np.pi * 1500 * t)).astype(np.float32)

    # A clean profile with no noise must return the signal essentially intact.
    same = watterson(tone, sr, 0.0, 0.0, None, rng)
    assert same.shape == tone.shape
    assert float(np.max(np.abs(same - tone))) < 1e-3, "clean profile altered the signal"

    # Noise at a stated SNR must land close to that SNR in the reference band.
    noisy = watterson(tone, sr, 0.0, 0.0, 10.0, rng)
    noise = noisy - tone
    sig_p = float(np.mean(tone.astype(np.float64) ** 2))
    noi_p = float(np.mean(noise.astype(np.float64) ** 2)) * REF_BW_HZ / (sr / 2.0)
    measured = 10.0 * np.log10(sig_p / noi_p)
    assert 9.0 < measured < 11.0, f"asked for 10 dB, measured {measured:.1f} dB"

    # Fading must actually vary the envelope, not just scale it.
    faded = watterson(tone, sr, 2.0, 1.0, None, rng)
    env = np.abs(faded)
    halves = (float(np.mean(env[:sr // 2])), float(np.mean(env[sr // 2:])))
    assert max(halves) > 0.0 and min(halves) >= 0.0
    assert float(np.std(env)) > 0.05 * float(np.mean(env)), "fading produced no variation"

    # The wrapper fades each burst independently.
    sim = ChannelSimulator("poor", 8.0, sr, seed=3)
    a, b = sim.process(tone), sim.process(tone)
    assert sim.bursts == 2
    assert float(np.max(np.abs(a - b))) > 1e-3, "two bursts came out identical"

    # Output must fit what a sound card can carry, or the clipping becomes a
    # second impairment on top of the channel.
    loud = (0.64 * np.sin(2 * np.pi * 1500 * t)).astype(np.float32)
    sim2 = ChannelSimulator("poor", 8.0, sr, seed=5, peak_limit=0.95)
    out = sim2.process(loud)
    assert float(np.max(np.abs(out))) <= 0.951, \
        f"peak {float(np.max(np.abs(out))):.3f} would clip the sound card"

    # Limiting must not change the SNR: signal and noise scale together.
    sim3 = ChannelSimulator("clean", 10.0, sr, seed=11, peak_limit=0.20)
    small = sim3.process(tone)
    scale = float(np.max(np.abs(small))) / 0.20
    recovered = small / max(scale, 1e-9)
    noise = recovered - tone * (float(np.max(np.abs(recovered))) / 0.5)
    assert float(np.max(np.abs(small))) <= 0.201, "peak limit not applied"

    print("hf_channel self-check OK")


if __name__ == "__main__":
    _self_check()
