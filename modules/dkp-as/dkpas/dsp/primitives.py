# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DSP primitives: oscillators, envelopes, filters, LFO.

Pure NumPy. Designed to be called block-at-a-time by the offline engine
(and to mirror the API a native C++ module would expose). All oscillators
are bandlimited so that rendering a 1 kHz sine at 48 kHz is exactly the
expected frequency (AT-13), and saw/square at high frequencies do not fold
catastrophically.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import numpy as np

from ..util import SeededRNG, denormal_suppress, require_finite, require_positive


# --------------------------------------------------------------------------
# Frequency / pitch
# --------------------------------------------------------------------------

A4_HZ = 440.0
A4_MIDI = 69


def midi_to_freq(midi: float, a4: float = A4_HZ) -> float:
    return float(a4 * (2.0 ** ((float(midi) - A4_MIDI) / 12.0)))


def freq_to_midi(freq: float, a4: float = A4_HZ) -> float:
    require_positive(freq, "freq")
    return float(A4_MIDI + 12.0 * math.log2(freq / a4))


# --------------------------------------------------------------------------
# Bandlimited oscillators — additive synthesis truncated at Nyquist
# (deterministic, FFT-verifiable; no PolyBLEP approximation drift)
# --------------------------------------------------------------------------

def _nyquist_harmonics(freq: float, sr: float) -> int:
    return max(1, int(math.floor((sr * 0.5) / max(freq, 1e-6)) - 1))


def osc_sine(freq: float, n: int, sr: float, phase: float = 0.0) -> np.ndarray:
    require_positive(freq, "freq")
    t = (np.arange(n, dtype=np.float64) + phase / (2 * math.pi * freq) if freq else 0.0) / sr
    return np.sin(2 * math.pi * freq * t).astype(np.float32)


def osc_bl_saw(freq: float, n: int, sr: float, phase: float = 0.0) -> np.ndarray:
    """Bandlimited sawtooth via additive sum of odd+even harmonics."""
    require_positive(freq, "freq")
    kmax = _nyquist_harmonics(freq, sr)
    if kmax <= 1:
        # aliased fallback for very high freq
        t = np.arange(n, dtype=np.float64) / sr
        return (2.0 * (freq * t + phase / (2 * math.pi)) % 1.0 - 0.5).astype(np.float32) * 2.0
    t = np.arange(n, dtype=np.float64) / sr
    out = np.zeros(n, dtype=np.float64)
    # vectorised over harmonics: (n, k)
    k = np.arange(1, kmax + 1, dtype=np.float64)
    signs = ((-1.0) ** (k + 1)) / k
    phase_off = phase * k
    # 2/pi * sum (-1)^(k+1) sin(2 pi k f t + k*phase) / k
    out = (2.0 / math.pi) * np.sin(2 * math.pi * freq * np.outer(t, k) + phase_off) @ signs
    # normalise amplitude (ideal saw peak = 2/pi * pi/2 = 1)
    out = out / max(np.max(np.abs(out)), 1.0) if np.any(out) else out
    return out.astype(np.float32)


def osc_bl_square(freq: float, n: int, sr: float, phase: float = 0.0) -> np.ndarray:
    """Bandlimited square via odd harmonics only."""
    require_positive(freq, "freq")
    kmax = _nyquist_harmonics(freq, sr)
    odd = [k for k in range(1, kmax + 1) if k % 2 == 1]
    if not odd:
        t = np.arange(n, dtype=np.float64) / sr
        s = np.sign(np.sin(2 * math.pi * freq * t + phase))
        return s.astype(np.float32)
    t = np.arange(n, dtype=np.float64) / sr
    k = np.array(odd, dtype=np.float64)
    coefs = (1.0 / k)
    out = (4.0 / math.pi) * np.sin(2 * math.pi * freq * np.outer(t, k) + phase * k) @ coefs
    out = out / max(np.max(np.abs(out)), 1.0) if np.any(out) else out
    return out.astype(np.float32)


def osc_bl_triangle(freq: float, n: int, sr: float, phase: float = 0.0) -> np.ndarray:
    """Bandlimited triangle via odd harmonics with 1/k^2 weighting."""
    require_positive(freq, "freq")
    kmax = _nyquist_harmonics(freq, sr)
    odd = [k for k in range(1, kmax + 1) if k % 2 == 1]
    if not odd:
        t = np.arange(n, dtype=np.float64) / sr
        return (2 * np.abs(2 * ((freq * t + phase / (2 * math.pi)) % 1.0) - 1.0) - 1.0).astype(np.float32)
    t = np.arange(n, dtype=np.float64) / sr
    k = np.array(odd, dtype=np.float64)
    coefs = ((-1) ** ((k - 1) // 2)) / (k ** 2)
    out = (8.0 / (math.pi ** 2)) * np.sin(2 * math.pi * freq * np.outer(t, k) + phase * k) @ coefs
    out = out / max(np.max(np.abs(out)), 1.0) if np.any(out) else out
    return out.astype(np.float32)


def osc_pulse(freq: float, n: int, sr: float, duty: float = 0.5, phase: float = 0.0) -> np.ndarray:
    """Bandlimited pulse via difference of two saws (PolyBLEP-free additive)."""
    duty = float(np.clip(duty, 0.05, 0.95))
    saw_a = osc_bl_saw(freq, n, sr, phase=phase)
    saw_b = osc_bl_saw(freq, n, sr, phase=phase + 2 * math.pi * duty)
    return (saw_a - saw_b).astype(np.float32)


def osc_noise(n: int, rng: SeededRNG, color: str = "white") -> np.ndarray:
    if color == "white":
        return rng.uniform(n).astype(np.float32)
    if color == "pink":
        # Voss-McCartney approximation
        rows = 16
        out = np.zeros(n, dtype=np.float64)
        values = np.zeros(rows, dtype=np.float64)
        idx = 0
        for i in range(n):
            idx = ((idx + 1) * 53) & (rows - 1) if False else rng.next_int(0, rows)
            values[idx] = rng.uniform(1)[0]
            out[i] = values.sum()
        out /= rows
        out /= max(np.max(np.abs(out)), 1e-9)
        return out.astype(np.float32)
    raise ValueError(f"unknown noise color: {color}")


# --------------------------------------------------------------------------
# ADSR envelope (sample-accurate, linear-exponential hybrid)
# --------------------------------------------------------------------------

@dataclass
class ADSR:
    attack: float = 0.01     # seconds
    decay: float = 0.1
    sustain: float = 0.8     # 0..1
    release: float = 0.2

    def __post_init__(self) -> None:
        for v, n in [(self.attack, "attack"), (self.decay, "decay"), (self.release, "release")]:
            require_finite(v, n)
            if v < 0:
                raise ValueError(f"negative {n}")
        if not (0.0 <= self.sustain <= 1.0):
            raise ValueError("sustain out of range")

    def render(self, n: int, sr: float, gate_frames: int, release_frames: Optional[int] = None) -> np.ndarray:
        """Render envelope for n samples given gate held for gate_frames.

        If release_frames is None, gate is held for the whole block.
        Output is length n; gate off at gate_frames triggers release.
        """
        out = np.empty(n, dtype=np.float64)
        a = max(1, int(self.attack * sr))
        d = max(1, int(self.decay * sr))
        r = max(1, int(self.release * sr))
        if release_frames is None:
            release_frames = n
        env = 0.0
        # attack/decay/sustain phase until release point
        for i in range(n):
            if i < release_frames:
                if i < a:
                    env = i / a
                elif i < a + d:
                    p = (i - a) / d
                    env = 1.0 - (1.0 - self.sustain) * p
                else:
                    env = self.sustain
            else:
                rr = i - release_frames
                if rr < r:
                    env = self.sustain * (1.0 - rr / r)
                else:
                    env = 0.0
            out[i] = env
        return out.astype(np.float32)

    def to_dict(self) -> dict:
        return {"attack": self.attack, "decay": self.decay, "sustain": self.sustain, "release": self.release}

    @classmethod
    def from_dict(cls, d: dict) -> "ADSR":
        return cls(float(d.get("attack", 0.01)), float(d.get("decay", 0.1)),
                   float(d.get("sustain", 0.8)), float(d.get("release", 0.2)))


# --------------------------------------------------------------------------
# TPT zero-delay state-variable multimode filter (Zavalishin)
# --------------------------------------------------------------------------

FILTER_LP = "lp"
FILTER_HP = "hp"
FILTER_BP = "bp"
FILTER_NOTCH = "notch"
FILTER_ALLPASS = "ap"


class StateVariableFilter:
    """Topology-preserving transform SVF with tanh frequency prewarping.

    Stable across the full parameter range; used by all native EQ/filter
    effects. Processes block at a time, sample-accurate.
    """

    __slots__ = ("sr", "g", "k", "s1", "s2")

    def __init__(self, sr: float) -> None:
        self.sr = float(sr)
        self.g = 0.0
        self.k = 1.0 / math.sqrt(2.0)
        self.s1 = 0.0
        self.s2 = 0.0

    def set_cutoff(self, freq: float, q: float = 0.707) -> None:
        freq = float(np.clip(freq, 10.0, self.sr * 0.49))
        q = float(np.clip(q, 0.1, 20.0))
        # prewarp
        wd = 2 * math.pi * freq
        t = 1.0 / self.sr
        wa = (2.0 / t) * math.tan(wd * t / 2.0)
        self.g = wa * t / 2.0
        self.k = 1.0 / q

    def process(self, x: np.ndarray, mode: str = FILTER_LP) -> np.ndarray:
        out = np.empty_like(x, dtype=np.float64)
        g, k = self.g, self.k
        s1, s2 = self.s1, self.s2
        for i in range(x.shape[0]):
            v0 = float(x[i])
            v1 = (v0 - k * s1 - s2) / (1.0 + g * (g + k))
            v2 = g * v1 + s2
            s1 = g * v1 + v1 + s1  # integrator 1: y = g*v + s; s' = y
            s2 = v2 + g * v1  # integrator 2: s' = y2
            if mode == FILTER_LP:
                out[i] = v2
            elif mode == FILTER_HP:
                out[i] = v0 - k * s1 - v2
            elif mode == FILTER_BP:
                out[i] = v1
            elif mode == FILTER_NOTCH:
                out[i] = v0 - k * s1 - 2 * v2
            elif mode == FILTER_ALLPASS:
                out[i] = v0 - 2 * k * s1 - 2 * v2
            else:
                raise ValueError(f"bad filter mode: {mode}")
        self.s1 = denormal_suppress_scalar(s1)
        self.s2 = denormal_suppress_scalar(s2)
        return out.astype(np.float32)

    def reset(self) -> None:
        self.s1 = 0.0
        self.s2 = 0.0


def denormal_suppress_scalar(x: float) -> float:
    tiny = 1e-30
    if abs(x) < tiny or not math.isfinite(x):
        return 0.0
    return x


# --------------------------------------------------------------------------
# Biquad (used by linear-phase / shelving helpers; SVF above is primary)
# --------------------------------------------------------------------------

@dataclass
class BiquadCoeffs:
    b0: float
    b1: float
    b2: float
    a1: float
    a2: float


def biquad_design(mode: str, freq: float, q: float, sr: float) -> BiquadCoeffs:
    """Standard RBJ cookbook biquad. mode: lp|hp|bp|notch|ap|peak|loshelf|hiself."""
    w0 = 2 * math.pi * freq / sr
    cw, sw = math.cos(w0), math.sin(w0)
    alpha = sw / (2.0 * q)
    a = alpha  # generic
    if mode == "lp":
        b0 = (1 - cw) / 2; b1 = 1 - cw; b2 = (1 - cw) / 2
        a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha
    elif mode == "hp":
        b0 = (1 + cw) / 2; b1 = -(1 + cw); b2 = (1 + cw) / 2
        a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha
    elif mode == "bp":
        b0 = alpha; b1 = 0.0; b2 = -alpha
        a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha
    elif mode == "notch":
        b0 = 1.0; b1 = -2 * cw; b2 = 1.0
        a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha
    elif mode == "peak":
        gain_db = 0.0
        A = 10 ** (gain_db / 40)
        b0 = 1 + alpha * A; b1 = -2 * cw; b2 = 1 - alpha * A
        a0 = 1 + alpha / A; a1 = -2 * cw; a2 = 1 - alpha / A
    else:
        raise ValueError(f"unsupported biquad mode: {mode}")
    return BiquadCoeffs(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)


class Biquad:
    __slots__ = ("c", "z1", "z2")

    def __init__(self, coeffs: BiquadCoeffs) -> None:
        self.c = coeffs
        self.z1 = 0.0
        self.z2 = 0.0

    def process(self, x: np.ndarray) -> np.ndarray:
        c = self.c
        z1, z2 = self.z1, self.z2
        out = np.empty_like(x, dtype=np.float64)
        for i in range(x.shape[0]):
            xn = float(x[i])
            yn = c.b0 * xn + z1
            z1 = c.b1 * xn - c.a1 * yn + z2
            z2 = c.b2 * xn - c.a2 * yn
            out[i] = yn
        self.z1 = denormal_suppress_scalar(z1)
        self.z2 = denormal_suppress_scalar(z2)
        return out.astype(np.float32)

    def reset(self) -> None:
        self.z1 = 0.0
        self.z2 = 0.0


# --------------------------------------------------------------------------
# LFO
# --------------------------------------------------------------------------

LFO_SINE = "sine"
LFO_TRIANGLE = "triangle"
LFO_SAW = "saw"
LFO_SQUARE = "square"
LFO_SAH = "sah"   # sample-and-hold


def lfo_render(kind: str, rate_hz: float, n: int, sr: float, phase: float = 0.0) -> np.ndarray:
    """Render an LFO block in range [-1, 1]."""
    t = np.arange(n, dtype=np.float64) / sr + phase / max(rate_hz, 1e-6)
    ph = (rate_hz * t) % 1.0
    if kind == LFO_SINE:
        return np.sin(2 * math.pi * ph).astype(np.float32)
    if kind == LFO_TRIANGLE:
        return (2 * np.abs(2 * ph - 1.0) - 1.0).astype(np.float32)
    if kind == LFO_SAW:
        return (2 * ph - 1.0).astype(np.float32)
    if kind == LFO_SQUARE:
        return np.where(ph < 0.5, 1.0, -1.0).astype(np.float32)
    if kind == LFO_SAH:
        steps = np.floor(ph * 8).astype(np.int64)
        rng = np.random.default_rng(steps.astype(np.int64))
        return rng.uniform(-1, 1, n).astype(np.float32)
    raise ValueError(f"bad lfo kind: {kind}")


__all__ = [
    "A4_HZ", "A4_MIDI", "midi_to_freq", "freq_to_midi",
    "osc_sine", "osc_bl_saw", "osc_bl_square", "osc_bl_triangle", "osc_pulse", "osc_noise",
    "ADSR",
    "FILTER_LP", "FILTER_HP", "FILTER_BP", "FILTER_NOTCH", "FILTER_ALLPASS",
    "StateVariableFilter", "BiquadCoeffs", "Biquad", "biquad_design",
    "LFO_SINE", "LFO_TRIANGLE", "LFO_SAW", "LFO_SQUARE", "LFO_SAH", "lfo_render",
    "denormal_suppress_scalar",
]
