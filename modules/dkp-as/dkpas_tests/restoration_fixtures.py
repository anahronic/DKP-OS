# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Seeded synthetic fixtures for the restoration tests (AS-RST): a speech-like signal (glottal pulse train with a
gliding pitch through formant resonators, syllable envelope and pauses) and a music-like signal (decaying harmonic
notes and chords), and the degradations of the specification (white/pink noise, 50/60 Hz hum with harmonics,
isolated clicks, clipping). Everything is generated here; no recordings are used."""
from __future__ import annotations

import numpy as np

SR = 48000


def speech_like(seconds: float = 6.0, seed: int = 1, sr: int = SR) -> np.ndarray:
    from scipy.signal import lfilter
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    t = np.arange(n) / sr
    f0 = 120 + 40 * np.sin(2 * np.pi * 0.7 * t) + 20 * np.sin(2 * np.pi * 2.3 * t)
    phase = np.cumsum(f0 / sr)
    pulses = np.diff(np.floor(phase), prepend=0.0)              # one impulse per glottal period
    src = lfilter([1.0], [1.0, -0.95], pulses) + 0.02 * rng.standard_normal(n)
    out = np.zeros(n)
    for fc, bw, g in ((700, 110, 1.0), (1220, 120, 0.6), (2600, 160, 0.3)):   # formants
        r = np.exp(-np.pi * bw / sr)
        th = 2 * np.pi * fc / sr
        out += g * lfilter([1 - r], [1, -2 * r * np.cos(th), r * r], src)
    env = np.clip(np.sin(2 * np.pi * 2.0 * t) * 1.5, 0, 1)        # syllables (4 per second) with pauses
    x = out * env
    x = 0.3 * x / np.max(np.abs(x))
    return np.vstack([x, x])


def music_like(seconds: float = 6.0, seed: int = 2, sr: int = SR) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    x = np.zeros((2, n))
    notes = [220.0, 277.18, 329.63, 440.0, 246.94, 311.13, 369.99, 493.88]
    step = int(0.5 * sr)
    for k, s in enumerate(range(0, n, step)):
        chord = [notes[(k + j) % len(notes)] for j in (0, 2, 4)]
        length = min(n - s, int(1.5 * sr))
        tt = np.arange(length) / sr
        for j, f in enumerate(chord):
            tone = sum((0.6 ** h) * np.sin(2 * np.pi * f * (h + 1) * tt + rng.uniform(0, 6.28)) for h in range(6))
            tone *= np.exp(-tt * 2.5) * np.minimum(1.0, tt / 0.005)   # 5 ms attack (no step)
            pan = 0.3 + 0.2 * j
            x[0, s:s + length] += (1 - pan) * tone
            x[1, s:s + length] += pan * tone
    return 0.3 * x / np.max(np.abs(x))


def white(n: int, level: float, seed: int = 3, channels: int = 2) -> np.ndarray:
    return level * np.random.default_rng(seed).standard_normal((channels, n))


def pink(n: int, level: float, seed: int = 4, channels: int = 2) -> np.ndarray:
    rng = np.random.default_rng(seed)
    out = np.empty((channels, n))
    for c in range(channels):
        w = rng.standard_normal(n)
        spec = np.fft.rfft(w)
        f = np.arange(len(spec))
        f[0] = 1
        y = np.fft.irfft(spec / np.sqrt(f), n)
        out[c] = level * y / np.std(y)
    return out


def hum(n: int, f0: float = 50.0, level: float = 0.05, harmonics=(1, 2, 3, 5), sr: int = SR,
        channels: int = 2) -> np.ndarray:
    t = np.arange(n) / sr
    h = sum(level / k * np.sin(2 * np.pi * f0 * k * t + 0.3 * k) for k in harmonics)
    return np.tile(h, (channels, 1))


def add_clicks(x: np.ndarray, count: int = 20, amp: float = 0.6, seed: int = 5):
    rng = np.random.default_rng(seed)
    y = x.copy()
    pos = np.sort(rng.choice(np.arange(4800, x.shape[1] - 4800), count, replace=False))
    for p in pos:
        width = int(rng.integers(1, 4))
        sign = 1 if rng.random() < 0.5 else -1
        y[:, p:p + width] += sign * amp * np.linspace(1.0, 0.4, width)
    return y, pos


def clip(x: np.ndarray, level: float):
    return np.clip(x, -level, level)


def snr_db(clean: np.ndarray, test: np.ndarray) -> float:
    err = test - clean
    return float(10 * np.log10(np.sum(clean ** 2) / max(np.sum(err ** 2), 1e-30)))


def tone_level(x1: np.ndarray, f: float, sr: int = SR) -> float:
    n = len(x1)
    k = np.arange(n)
    w = np.hanning(n)
    c = np.sum(x1 * w * np.cos(2 * np.pi * f * k / sr))
    s = np.sum(x1 * w * np.sin(2 * np.pi * f * k / sr))
    return float(2 * np.hypot(c, s) / np.sum(w))
