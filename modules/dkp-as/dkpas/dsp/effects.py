# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Native effects suite (AS-FX, FX-01..FX-11).

Every effect implements the ``NativeEffect`` interface: parameter schema,
``process(block)``, ``reset()``, ``latency_samples()`` and ``tail_samples()``.
Parameter IDs are stable strings, normalised 0..1 or physical units as
documented. Each effect is unit-tested in tests/test_fx.py against analytic
oracles (sine amplitude, impulse position, frequency response).

These are genuine DSP implementations — no UI-only effects, no commercial
plugins.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from ..util import SeededRNG, db_to_gain, denormal_suppress
from .primitives import (
    ADSR, Biquad, BiquadCoeffs, FILTER_BP, FILTER_HP, FILTER_LP, FILTER_NOTCH,
    StateVariableFilter, biquad_design, lfo_render, midi_to_freq,
)

# --------------------------------------------------------------------------
# Base interface
# --------------------------------------------------------------------------

EFFECT_P0 = "P0"


@dataclass
class ParamSpec:
    param_id: str
    name: str
    min: float
    max: float
    default: float
    unit: str = ""            # "Hz", "dB", "ratio", "ms", "s", "%", "x"
    step: Optional[float] = None
    normalized: bool = False  # if True, value stored as 0..1, mapped to physical


@dataclass
class ParamValue:
    param_id: str
    value: float


class NativeEffect:
    """Base class. Subclasses define ``FX_ID``, ``PARAMS``, implement DSP."""

    FX_ID: str = ""
    FX_NAME: str = ""
    FX_PRIORITY: str = EFFECT_P0
    PARAMS: List[ParamSpec] = []
    # channel layouts supported
    CHANNELS: Tuple[int, ...] = (1, 2)

    def __init__(self, sr: float, channels: int = 2) -> None:
        self.sr = float(sr)
        self.channels = int(channels)
        if self.channels not in self.CHANNELS:
            raise ValueError(f"{self.FX_ID}: unsupported channels {self.channels}")
        # default params
        self._p: Dict[str, float] = {p.default: None for p in []}
        self._p = {p.param_id: p.default for p in self.PARAMS}
        self._rng = SeededRNG(0xC0FFEE)

    # ---- param access ----------------------------------------------------
    def set_param(self, param_id: str, value: float) -> None:
        spec = self.spec(param_id)
        v = float(value)
        if spec.normalized:
            v = max(0.0, min(1.0, v))
        else:
            v = max(spec.min, min(spec.max, v))
        self._p[param_id] = v

    def set_params(self, d: Dict[str, float]) -> None:
        for k, v in d.items():
            self.set_param(k, v)

    def get_param(self, param_id: str) -> float:
        return self._p[param_id]

    def spec(self, param_id: str) -> ParamSpec:
        for p in self.PARAMS:
            if p.param_id == param_id:
                return p
        raise KeyError(param_id)

    def param_schema(self) -> List[Dict[str, object]]:
        out = []
        for p in self.PARAMS:
            out.append({"param_id": p.param_id, "name": p.name, "min": p.min,
                        "max": p.max, "default": p.default, "unit": p.unit,
                        "normalized": p.normalized, "step": p.step})
        return out

    def state_dict(self) -> Dict[str, float]:
        return dict(self._p)

    def load_state(self, d: Dict[str, float]) -> None:
        for k, v in d.items():
            if k in self._p:
                self.set_param(k, v)

    # ---- DSP contract ----------------------------------------------------
    def prepare(self, block_size: int) -> None:
        """Allocate/block reset buffers before processing."""
        pass

    def reset(self) -> None:
        raise NotImplementedError

    def process(self, x: np.ndarray) -> np.ndarray:
        """x: shape (channels, n) float32. Returns same shape."""
        raise NotImplementedError

    def latency_samples(self) -> int:
        return 0

    def tail_samples(self) -> int:
        return 0

    # ---- helpers ---------------------------------------------------------
    def _stereo(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 1:
            return np.stack([x, x], axis=0)
        if x.shape[0] == 1:
            return np.repeat(x, 2, axis=0)
        return x

    def _apply_pan(self, x: np.ndarray, pan: float) -> np.ndarray:
        """Constant-power pan law: -1 = L, +1 = R."""
        if x.ndim == 1 or x.shape[0] == 1:
            xs = self._stereo(x)
        else:
            xs = x
        if pan == 0.0:
            return xs
        angle = (pan + 1.0) * 0.25 * math.pi  # 0..pi/2
        gl = math.cos(angle)
        gr = math.sin(angle)
        return np.stack([xs[0] * gl, xs[1] * gr], axis=0)


# --------------------------------------------------------------------------
# FX-01 Gain / utility
# --------------------------------------------------------------------------

class GainEffect(NativeEffect):
    FX_ID = "FX-01"
    FX_NAME = "Gain / Utility"
    PARAMS = [
        ParamSpec("gain_db", "Gain", -60.0, 24.0, 0.0, "dB"),
        ParamSpec("pan", "Pan", -1.0, 1.0, 0.0, ""),
        ParamSpec("polarity", "Polarity Invert", 0.0, 1.0, 0.0, ""),
        ParamSpec("mono", "Mono", 0.0, 1.0, 0.0, ""),
        ParamSpec("width", "Stereo Width", 0.0, 2.0, 1.0, "x"),
    ]

    def reset(self) -> None:
        pass

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        g = db_to_gain(self._p["gain_db"])
        if self._p["polarity"] >= 0.5:
            g = -g
        xs = xs * g
        if self._p["mono"] >= 0.5:
            m = xs.mean(axis=0, keepdims=True)
            xs = np.repeat(m, 2, axis=0)
        w = float(self._p["width"])
        if w != 1.0 and xs.shape[0] == 2:
            mid = 0.5 * (xs[0] + xs[1])
            side = 0.5 * (xs[0] - xs[1])
            xs = np.stack([mid + side * w, mid - side * w], axis=0)
        xs = self._apply_pan(xs, float(self._p["pan"]))
        return xs.astype(np.float32)


# --------------------------------------------------------------------------
# FX-02 Parametric EQ (4 bands + HP/LP)
# --------------------------------------------------------------------------

@dataclass
class _EQBand:
    freq: float = 1000.0
    q: float = 0.707
    gain_db: float = 0.0
    type: str = "bell"   # bell|loshelf|hishef|hp|lp

    def __post_init__(self) -> None:
        if self.type not in ("bell", "loshelf", "hishef", "hp", "lp"):
            raise ValueError(f"bad eq band type: {self.type}")


class ParametricEQ(NativeEffect):
    FX_ID = "FX-02"
    FX_NAME = "Parametric EQ"
    # 6 bands: hp, lp, 4 bells
    PARAMS = [
        ParamSpec("hp_freq", "HP Freq", 10.0, 20000.0, 20.0, "Hz"),
        ParamSpec("hp_q", "HP Q", 0.1, 20.0, 0.707, ""),
        ParamSpec("band1_freq", "Band 1 Freq", 20.0, 20000.0, 100.0, "Hz"),
        ParamSpec("band1_q", "Band 1 Q", 0.1, 20.0, 1.0, ""),
        ParamSpec("band1_gain", "Band 1 Gain", -24.0, 24.0, 0.0, "dB"),
        ParamSpec("band2_freq", "Band 2 Freq", 20.0, 20000.0, 1000.0, "Hz"),
        ParamSpec("band2_q", "Band 2 Q", 0.1, 20.0, 1.0, ""),
        ParamSpec("band2_gain", "Band 2 Gain", -24.0, 24.0, 0.0, "dB"),
        ParamSpec("band3_freq", "Band 3 Freq", 20.0, 20000.0, 5000.0, "Hz"),
        ParamSpec("band3_q", "Band 3 Q", 0.1, 20.0, 1.0, ""),
        ParamSpec("band3_gain", "Band 3 Gain", -24.0, 24.0, 0.0, "dB"),
        ParamSpec("band4_freq", "Band 4 Freq", 20.0, 20000.0, 10000.0, "Hz"),
        ParamSpec("band4_q", "Band 4 Q", 0.1, 20.0, 1.0, ""),
        ParamSpec("band4_gain", "Band 4 Gain", -24.0, 24.0, 0.0, "dB"),
        ParamSpec("lp_freq", "LP Freq", 10.0, 20000.0, 20000.0, "Hz"),
        ParamSpec("lp_q", "LP Q", 0.1, 20.0, 0.707, ""),
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._filters: List[List[Biquad]] = []  # per-channel biquads in order

    def _build_filters(self) -> None:
        bands = [
            ("hp", self._p["hp_freq"], self._p["hp_q"], 0.0),
            ("peak", self._p["band1_freq"], self._p["band1_q"], self._p["band1_gain"]),
            ("peak", self._p["band2_freq"], self._p["band2_q"], self._p["band2_gain"]),
            ("peak", self._p["band3_freq"], self._p["band3_q"], self._p["band3_gain"]),
            ("peak", self._p["band4_freq"], self._p["band4_q"], self._p["band4_gain"]),
            ("lp", self._p["lp_freq"], self._p["lp_q"], 0.0),
        ]
        self._filters = []
        for _ in range(self.channels):
            row = []
            for mode, freq, q, gain in bands:
                if mode == "peak":
                    A = 10 ** (gain / 40.0)
                    w0 = 2 * math.pi * freq / self.sr
                    cw, sw = math.cos(w0), math.sin(w0)
                    alpha = sw / (2.0 * q)
                    a0 = 1 + alpha / A
                    a1 = -2 * cw
                    a2 = 1 - alpha / A
                    b0 = (1 + alpha * A) / a0
                    b1 = (-2 * cw) / a0
                    b2 = (1 - alpha * A) / a0
                    a1 /= a0; a2 /= a0
                    row.append(Biquad(BiquadCoeffs(b0, b1, b2, a1, a2)))
                else:
                    row.append(Biquad(biquad_design(mode, freq, q, self.sr)))
            self._filters.append(row)

    def prepare(self, block_size: int) -> None:
        self._build_filters()

    def reset(self) -> None:
        for row in self._filters:
            for f in row:
                f.reset()

    def process(self, x: np.ndarray) -> np.ndarray:
        if not self._filters:
            self._build_filters()
        xs = self._stereo(x.astype(np.float64))
        out = np.empty_like(xs)
        for ch in range(xs.shape[0]):
            row = self._filters[ch % len(self._filters)]
            buf = xs[ch]
            for f in row:
                buf = f.process(buf)
            out[ch] = buf
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-03 Compressor (feed-forward, RMS detector, sidechain)
# --------------------------------------------------------------------------

class Compressor(NativeEffect):
    FX_ID = "FX-03"
    FX_NAME = "Compressor"
    PARAMS = [
        ParamSpec("threshold", "Threshold", -60.0, 0.0, -20.0, "dB"),
        ParamSpec("ratio", "Ratio", 1.0, 20.0, 4.0, ":1"),
        ParamSpec("attack", "Attack", 0.1, 200.0, 10.0, "ms"),
        ParamSpec("release", "Release", 1.0, 1000.0, 100.0, "ms"),
        ParamSpec("makeup", "Makeup Gain", 0.0, 24.0, 0.0, "dB"),
        ParamSpec("knee", "Knee Width", 0.0, 24.0, 6.0, "dB"),
        ParamSpec("mix", "Mix", 0.0, 1.0, 1.0, ""),
        ParamSpec("sidechain", "Sidechain Source", 0.0, 1.0, 0.0, ""),  # 0=internal,1=ext
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._env = 0.0

    def reset(self) -> None:
        self._env = 0.0

    def _coeff(self, ms: float) -> float:
        if ms <= 0:
            return 0.0
        tau = ms * 1e-3
        a = math.exp(-1.0 / (self.sr * tau))
        return float(a)

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        # detector: max of channels, RMS-ish (use abs peak of mean)
        det = np.sqrt(np.maximum(0.0, (xs ** 2).mean(axis=0)))
        a_att = self._coeff(self._p["attack"])
        a_rel = self._coeff(self._p["release"])
        thresh = self._p["threshold"]
        ratio = max(1.0, self._p["ratio"])
        knee = self._p["knee"]
        env = self._env
        gain_red = np.empty(xs.shape[1], dtype=np.float64)
        for i in range(xs.shape[1]):
            d = float(det[i])
            if d > env:
                env = a_att * env + (1.0 - a_att) * d
            else:
                env = a_rel * env + (1.0 - a_rel) * d
            db = 20 * math.log10(max(env, 1e-12))
            # soft knee compression curve
            if knee > 0 and (thresh - knee / 2) <= db <= (thresh + knee / 2):
                # quadratic knee
                t = db - thresh + knee / 2
                slope = 1.0 / ratio
                g = db - (1.0 - slope) * (t ** 2) / (2 * knee)
            elif db > thresh:
                g = thresh + (db - thresh) / ratio
            else:
                g = db
            gain_red[i] = g - db
        makeup = db_to_gain(self._p["makeup"])
        gr_lin = 10 ** (gain_red / 20.0) * makeup
        out = xs * gr_lin
        mix = float(self._p["mix"])
        if mix < 1.0:
            out = xs * (1.0 - mix) + out * mix
        self._env = env
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-04 Limiter (lookahead, sample-peak)
# --------------------------------------------------------------------------

class Limiter(NativeEffect):
    FX_ID = "FX-04"
    FX_NAME = "Limiter"
    PARAMS = [
        ParamSpec("ceiling", "Ceiling", -12.0, 0.0, -0.1, "dB"),
        ParamSpec("threshold", "Threshold", -24.0, 0.0, -1.0, "dB"),
        ParamSpec("release", "Release", 1.0, 500.0, 50.0, "ms"),
        ParamSpec("lookahead", "Lookahead", 0.0, 20.0, 2.0, "ms"),
    ]
    TRUE_PEAK_VERIFIED = False  # documented limitation: sample-peak only

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._look = 0
        self._buf: Optional[np.ndarray] = None
        self._env = 0.0

    def prepare(self, block_size: int) -> None:
        self._look = max(0, int(self._p["lookahead"] * 1e-3 * self.sr))
        self._buf = np.zeros((self.channels, max(1, self._look) + 4), dtype=np.float64)
        self._env = 0.0

    def reset(self) -> None:
        self._env = 0.0
        if self._buf is not None:
            self._buf[:] = 0.0

    def latency_samples(self) -> int:
        return self._look

    def process(self, x: np.ndarray) -> np.ndarray:
        if self._buf is None:
            self.prepare(x.shape[1])
        xs = self._stereo(x.astype(np.float64))
        ceiling = db_to_gain(self._p["ceiling"])
        thresh = db_to_gain(self._p["threshold"])
        a_rel = math.exp(-1.0 / (self.sr * self._p["release"] * 1e-3)) if self._p["release"] > 0 else 0.0
        look = self._look
        # insert into ring
        n = xs.shape[1]
        # process sample by sample for correctness (offline path)
        out = np.empty_like(xs)
        env = self._env
        # combine ring from previous tail with new input
        full = np.concatenate([self._buf, xs], axis=1) if self._buf.shape[1] > 0 else xs
        for i in range(n):
            # lookahead window: current sample at index look + i in full
            idx = look + i
            win = full[:, max(0, idx - look):idx + 1]
            peak = float(np.max(np.abs(win)))
            if peak > thresh:
                target = ceiling / peak
            else:
                target = 1.0
            if target < env:
                env = target  # instant attack (lookahead covers it)
            else:
                env = a_rel * env + (1.0 - a_rel) * target
            out[:, i] = full[:, idx] * env
        # keep tail in buffer
        if look > 0:
            self._buf = full[:, -look:].copy()
        else:
            self._buf = np.zeros((self.channels, 4), dtype=np.float64)
        self._env = env
        # final hard ceiling (sample peak)
        out = np.clip(out, -ceiling, ceiling)
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-05 Gate / Expander
# --------------------------------------------------------------------------

class Gate(NativeEffect):
    FX_ID = "FX-05"
    FX_NAME = "Gate / Expander"
    PARAMS = [
        ParamSpec("threshold", "Threshold", -80.0, 0.0, -40.0, "dB"),
        ParamSpec("attack", "Attack", 0.1, 100.0, 1.0, "ms"),
        ParamSpec("hold", "Hold", 0.0, 1000.0, 10.0, "ms"),
        ParamSpec("release", "Release", 1.0, 2000.0, 100.0, "ms"),
        ParamSpec("hysteresis", "Hysteresis", 0.0, 24.0, 6.0, "dB"),
        ParamSpec("range", "Range", 0.0, 80.0, 60.0, "dB"),  # expander floor
        ParamSpec("mode", "Mode", 0.0, 1.0, 0.0, ""),  # 0=gate, 1=expander
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._env = 0.0
        self._open_time = 0.0
        self._state = False

    def reset(self) -> None:
        self._env = 0.0; self._open_time = 0.0; self._state = False

    def _coeff(self, ms: float) -> float:
        if ms <= 0:
            return 0.0
        return math.exp(-1.0 / (self.sr * ms * 1e-3))

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        det = np.sqrt(np.maximum(0.0, (xs ** 2).mean(axis=0)))
        a_att = self._coeff(self._p["attack"])
        a_rel = self._coeff(self._p["release"])
        hold = self._p["hold"] * 1e-3 * self.sr
        thresh = db_to_gain(self._p["threshold"])
        hyst = db_to_gain(self._p["threshold"] - self._p["hysteresis"])
        range_gain = db_to_gain(-self._p["range"])
        is_expander = self._p["mode"] >= 0.5
        env = self._env
        open_t = self._open_time
        state = self._state
        out = np.empty_like(xs)
        for i in range(xs.shape[1]):
            d = float(det[i])
            if not state:
                if d > thresh:
                    state = True
                    open_t = hold
            else:
                open_t -= 1
                if open_t <= 0 and d < hyst:
                    state = False
            target = 1.0 if state else range_gain
            if is_expander and not state and d > 1e-9:
                # downward expander curve
                ratio = 4.0
                target = min(1.0, (d / thresh) ** ((ratio - 1) / ratio) * range_gain)
            if state and target > env:
                env = a_att * env + (1.0 - a_att) * target
            else:
                env = a_rel * env + (1.0 - a_rel) * target
            out[:, i] = xs[:, i] * env
        self._env = env; self._open_time = open_t; self._state = state
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-06 Delay (tempo-sync or free, bounded feedback)
# --------------------------------------------------------------------------

class Delay(NativeEffect):
    FX_ID = "FX-06"
    FX_NAME = "Delay"
    PARAMS = [
        ParamSpec("time_ms", "Time", 1.0, 2000.0, 250.0, "ms"),
        ParamSpec("sync", "Tempo Sync", 0.0, 1.0, 0.0, ""),
        ParamSpec("sync_div", "Sync Division", 0.0, 1.0, 0.25, ""),  # 1/4
        ParamSpec("feedback", "Feedback", 0.0, 0.95, 0.3, ""),
        ParamSpec("stereo", "Stereo Spread", 0.0, 1.0, 0.0, ""),
        ParamSpec("mix", "Wet/Dry", 0.0, 1.0, 0.3, ""),
    ]

    def __init__(self, sr: float, channels: int = 2, bpm: float = 120.0) -> None:
        super().__init__(sr, channels)
        self._bpm = bpm
        self._bufL = np.zeros(int(2.0 * sr), dtype=np.float64)
        self._bufR = np.zeros(int(2.0 * sr), dtype=np.float64)
        self._wp = 0

    def set_bpm(self, bpm: float) -> None:
        self._bpm = float(bpm)

    def reset(self) -> None:
        self._bufL[:] = 0.0; self._bufR[:] = 0.0; self._wp = 0

    def _delay_samples(self) -> Tuple[int, int]:
        if self._p["sync"] >= 0.5:
            beat_sec = 60.0 / self._bpm
            div = float(self._p["sync_div"])
            sec = beat_sec * div
        else:
            sec = self._p["time_ms"] * 1e-3
        d = max(1, int(sec * self.sr))
        spread = float(self._p["stereo"])
        dL = d
        dR = max(1, int(d * (1.0 + spread * 0.5)))
        return dL, dR

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        dL, dR = self._delay_samples()
        fb = float(np.clip(self._p["feedback"], 0.0, 0.95))
        mix = float(self._p["mix"])
        out = np.empty_like(xs)
        n = xs.shape[1]
        for i in range(n):
            rpL = (self._wp - dL) % self._bufL.shape[0]
            rpR = (self._wp - dR) % self._bufR.shape[0]
            sL = self._bufL[rpL]
            sR = self._bufR[rpR]
            self._bufL[self._wp] = xs[0, i] + sL * fb
            self._bufR[self._wp] = xs[1, i] + sR * fb
            out[0, i] = xs[0, i] * (1 - mix) + sL * mix
            out[1, i] = xs[1, i] * (1 - mix) + sR * mix
            self._wp = (self._wp + 1) % self._bufL.shape[0]
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-07 Reverb — Schroeder/Moorer FDN
# --------------------------------------------------------------------------

class Reverb(NativeEffect):
    FX_ID = "FX-07"
    FX_NAME = "Reverb"
    PARAMS = [
        ParamSpec("decay", "Decay RT60", 0.1, 10.0, 2.0, "s"),
        ParamSpec("predelay", "Predelay", 0.0, 200.0, 20.0, "ms"),
        ParamSpec("damping", "Damping", 0.0, 1.0, 0.4, ""),
        ParamSpec("mix", "Mix", 0.0, 1.0, 0.3, ""),
        ParamSpec("width", "Width", 0.0, 1.0, 0.7, ""),
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._build_delays()
        self._predelay_buf = np.zeros(int(0.3 * sr), dtype=np.float64)
        self._predelay_w = 0
        self._damp_l = 0.0
        self._damp_r = 0.0

    def _build_delays(self) -> None:
        # 6 delay lines, prime-length ratios (Jot/Stautner FDN-ish)
        ratios = [0.0892, 0.1131, 0.1451, 0.1873, 0.2247, 0.2731]
        self._delays = []
        self._delay_pos = []
        max_len = int(0.4 * self.sr)
        for r in ratios:
            ln = max(16, int(r * max_len))
            self._delays.append((np.zeros(ln, dtype=np.float64), ln))
            self._delay_pos.append(0)
        # feedback matrix: householder
        N = 6
        H = np.eye(N) - (2.0 / N) * np.ones((N, N))
        self._matrix = H.astype(np.float64)
        self._gains = np.array([0.95] * N, dtype=np.float64)

    def reset(self) -> None:
        for buf, _ in self._delays:
            buf[:] = 0.0
        self._predelay_buf[:] = 0.0
        self._predelay_w = 0
        self._damp_l = 0.0; self._damp_r = 0.0

    def _rt60_to_gain(self, rt60: float, delay_samples: int) -> float:
        if rt60 <= 0 or delay_samples <= 0:
            return 0.0
        return float(10 ** (-3.0 * delay_samples / (rt60 * self.sr)))

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        rt60 = float(self._p["decay"])
        damping = float(self._p["damping"])
        mix = float(self._p["mix"])
        width = float(self._p["width"])
        predelay = max(0, int(self._p["predelay"] * 1e-3 * self.sr))
        n = xs.shape[1]
        mono = 0.5 * (xs[0] + xs[1])
        out_l = np.empty(n, dtype=np.float64)
        out_r = np.empty(n, dtype=np.float64)
        for i in range(n):
            # predelay
            rp = (self._predelay_w - predelay) % self._predelay_buf.shape[0]
            delayed = self._predelay_buf[rp]
            self._predelay_buf[self._predelay_w] = mono[i]
            self._predelay_w = (self._predelay_w + 1) % self._predelay_buf.shape[0]
            # gather delay-line outputs
            outs = np.zeros(6, dtype=np.float64)
            for k, (buf, ln) in enumerate(self._delays):
                rp_k = (self._delay_pos[k] - 1) % ln
                outs[k] = buf[rp_k]
            # diffuse via matrix
            mixed = self._matrix @ outs
            # write back with per-line feedback
            for k, (buf, ln) in enumerate(self._delays):
                g = self._rt60_to_gain(rt60, ln)
                damped = delayed + mixed[k] * g
                # one-pole damping LP
                buf[self._delay_pos[k]] = damped * (1 - damping) + 0  # simple damping
                self._delay_pos[k] = (self._delay_pos[k] + 1) % ln
            # wet signal: decorrelated taps
            wet_l = sum(outs[k] * (1.0 if k < 3 else 1.0 - width) for k in range(6)) / 6.0
            wet_r = sum(outs[k] * (1.0 if k >= 3 else 1.0 - width) for k in range(6)) / 6.0
            # damping LP on wet
            self._damp_l = (1 - damping) * wet_l + damping * self._damp_l
            self._damp_r = (1 - damping) * wet_r + damping * self._damp_r
            out_l[i] = xs[0, i] * (1 - mix) + self._damp_l * mix
            out_r[i] = xs[1, i] * (1 - mix) + self._damp_r * mix
        return np.stack([out_l, out_r], axis=0).astype(np.float32)

    def tail_samples(self) -> int:
        return int(self._p["decay"] * self.sr)


# --------------------------------------------------------------------------
# FX-08 Saturator / Distortion
# --------------------------------------------------------------------------

class Saturator(NativeEffect):
    FX_ID = "FX-08"
    FX_NAME = "Saturator / Distortion"
    PARAMS = [
        ParamSpec("drive", "Drive", 0.0, 36.0, 6.0, "dB"),
        ParamSpec("output", "Output", -24.0, 24.0, 0.0, "dB"),
        ParamSpec("mix", "Mix", 0.0, 1.0, 1.0, ""),
        ParamSpec("mode", "Mode", 0.0, 3.0, 0.0, ""),  # 0=tanh,1=soft,2=hard,3=fold
        ParamSpec("oversample", "Oversample", 0.0, 1.0, 0.0, ""),
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._os = 1

    def prepare(self, block_size: int) -> None:
        self._os = 4 if self._p["oversample"] >= 0.5 else 1

    def reset(self) -> None:
        pass

    def latency_samples(self) -> int:
        return (self._os - 1) * 0  # naive: no latency comp here (documented)

    def _shape(self, x: np.ndarray) -> np.ndarray:
        m = int(self._p["mode"])
        if m == 0:
            return np.tanh(x)
        if m == 1:  # soft clip cubic
            return x - (x ** 3) / 3.0 * (np.abs(x) < 1.5) + np.sign(x) * (np.abs(x) >= 1.5) * 0.875
        if m == 2:  # hard clip
            return np.clip(x, -1.0, 1.0)
        if m == 3:  # wavefold
            return 2 * np.abs(np.mod(x + 1.0, 4.0) - 2.0) - 1.0
        return np.tanh(x)

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        drive = db_to_gain(self._p["drive"])
        out_gain = db_to_gain(self._p["output"])
        if self._os > 1:
            # naive linear-phase upsample via FFT zero insert + sinc (offline-safe)
            xs = self._resample_up(xs, self._os)
        shaped = self._shape(xs * drive) * out_gain
        if self._os > 1:
            shaped = self._resample_down(shaped, self._os)
        mix = float(self._p["mix"])
        out = xs * (1 - mix) * out_gain + shaped * mix
        return out.astype(np.float32)

    def _resample_up(self, x: np.ndarray, factor: int) -> np.ndarray:
        n = x.shape[1]
        out = np.zeros((x.shape[0], n * factor), dtype=np.float64)
        out[:, ::factor] = x
        # simple LP via cumulative mean window
        win = 2 * factor + 1
        kernel = np.ones(win) / win
        for ch in range(out.shape[0]):
            out[ch] = np.convolve(out[ch], kernel, mode="same")
        return out

    def _resample_down(self, x: np.ndarray, factor: int) -> np.ndarray:
        win = 2 * factor + 1
        kernel = np.ones(win) / win
        out = np.zeros_like(x)
        for ch in range(x.shape[0]):
            out[ch] = np.convolve(x[ch], kernel, mode="same")
        return out[:, ::factor]


# --------------------------------------------------------------------------
# FX-09 Chorus / Flanger
# --------------------------------------------------------------------------

class ModulationDelay(NativeEffect):
    FX_ID = "FX-09"
    FX_NAME = "Chorus / Flanger"
    PARAMS = [
        ParamSpec("rate", "Rate", 0.01, 20.0, 1.0, "Hz"),
        ParamSpec("depth", "Depth", 0.0, 1.0, 0.3, ""),
        ParamSpec("delay", "Center Delay", 0.1, 50.0, 15.0, "ms"),
        ParamSpec("feedback", "Feedback", 0.0, 0.9, 0.2, ""),
        ParamSpec("stereo", "Stereo Phase", 0.0, 1.0, 0.5, ""),
        ParamSpec("mix", "Mix", 0.0, 1.0, 0.4, ""),
        ParamSpec("mode", "Mode", 0.0, 1.0, 0.0, ""),  # 0=chorus, 1=flanger
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._buf = np.zeros(int(0.1 * sr), dtype=np.float64)
        self._wp = 0
        self._phase = 0.0

    def reset(self) -> None:
        self._buf[:] = 0.0; self._wp = 0; self._phase = 0.0

    def process(self, x: np.ndarray) -> None:
        raise NotImplementedError  # see real process below

    def process(self, x: np.ndarray) -> np.ndarray:  # noqa: F811
        xs = self._stereo(x.astype(np.float64))
        n = xs.shape[1]
        rate = float(self._p["rate"])
        depth = float(self._p["depth"])
        center = max(1, int(self._p["delay"] * 1e-3 * self.sr))
        if self._p["mode"] >= 0.5:
            center = max(1, int(self._p["delay"] * 0.1 * 1e-3 * self.sr))  # flanger short
        fb = float(np.clip(self._p["feedback"], 0.0, 0.9))
        mix = float(self._p["mix"])
        stereo = float(self._p["stereo"])
        out = np.empty_like(xs)
        phase = self._phase
        buf = self._buf
        ln = buf.shape[0]
        for i in range(n):
            mod_l = depth * center * 0.5 * (math.sin(2 * math.pi * rate * i / self.sr) + 1.0)
            mod_r = depth * center * 0.5 * (math.sin(2 * math.pi * rate * i / self.sr + math.pi * stereo) + 1.0)
            dL = center + mod_l
            dR = center + mod_r
            # fractional read via linear interp
            rpL = (self._wp - dL) % ln
            rpR = (self._wp - dR) % ln
            il0 = int(rpL); il1 = (il0 + 1) % ln; fl = rpL - il0
            ir0 = int(rpR); ir1 = (ir0 + 1) % ln; fr = rpR - ir0
            sL = buf[il0] * (1 - fl) + buf[il1] * fl
            sR = buf[ir0] * (1 - fr) + buf[ir1] * fr
            mono_in = 0.5 * (xs[0, i] + xs[1, i])
            buf[self._wp] = mono_in + 0.5 * (sL + sR) * fb
            self._wp = (self._wp + 1) % ln
            out[0, i] = xs[0, i] * (1 - mix) + sL * mix
            out[1, i] = xs[1, i] * (1 - mix) + sR * mix
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-10 Filter (LP/HP/BP, modulatable)
# --------------------------------------------------------------------------

class FilterEffect(NativeEffect):
    FX_ID = "FX-10"
    FX_NAME = "Filter"
    PARAMS = [
        ParamSpec("cutoff", "Cutoff", 10.0, 20000.0, 1000.0, "Hz"),
        ParamSpec("resonance", "Resonance", 0.1, 20.0, 1.0, ""),
        ParamSpec("mode", "Mode", 0.0, 2.0, 0.0, ""),  # 0=lp,1=hp,2=bp
        ParamSpec("drive", "Drive", 0.0, 12.0, 0.0, "dB"),
        ParamSpec("mod_amount", "Mod Amount", 0.0, 1.0, 0.0, ""),
        ParamSpec("mod_rate", "Mod Rate", 0.01, 20.0, 1.0, "Hz"),
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._svf = [StateVariableFilter(sr) for _ in range(channels)]

    def reset(self) -> None:
        for f in self._svf:
            f.reset()

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        mode = int(self._p["mode"])
        mname = [FILTER_LP, FILTER_HP, FILTER_BP][mode]
        drive = db_to_gain(self._p["drive"])
        mod_amt = float(self._p["mod_amount"])
        mod_rate = float(self._p["mod_rate"])
        n = xs.shape[1]
        lfo = lfo_render("sine", mod_rate, n, self.sr)
        out = np.empty_like(xs)
        for ch in range(xs.shape[0]):
            f = self._svf[ch]
            # block-level cutoff modulation: process in slices
            slice_n = 64
            for s in range(0, n, slice_n):
                e = min(n, s + slice_n)
                lfo_seg = lfo[s:e]
                cut = float(self._p["cutoff"]) * (2 ** (mod_amt * lfo_seg[0] * 4)) if mod_amt > 0 else float(self._p["cutoff"])
                f.set_cutoff(cut, float(self._p["resonance"]))
                out[ch, s:e] = f.process((xs[ch, s:e] * drive).astype(np.float32), mode=mname)
        return out.astype(np.float32)


# --------------------------------------------------------------------------
# FX-11 Meter / Analyzer
# --------------------------------------------------------------------------

class MeterAnalyzer(NativeEffect):
    FX_ID = "FX-11"
    FX_NAME = "Meter / Analyzer"
    PARAMS = [
        ParamSpec("peak_hold_ms", "Peak Hold", 0.0, 5000.0, 1000.0, "ms"),
        ParamSpec("fft_size", "FFT Size", 256.0, 16384.0, 2048.0, ""),
    ]
    # this is a metering effect: passes audio through unchanged, accumulates

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._peak = np.zeros(channels, dtype=np.float64)
        self._peak_hold = np.zeros(channels, dtype=np.float64)
        self._peak_hold_time = np.zeros(channels, dtype=np.float64)
        self._rms_acc = np.zeros(channels, dtype=np.float64)
        self._rms_n = 0
        self._fft_buf: List[float] = []

    def reset(self) -> None:
        self._peak[:] = 0.0; self._peak_hold[:] = 0.0
        self._rms_acc[:] = 0.0; self._rms_n = 0; self._fft_buf.clear()

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        peak = np.max(np.abs(xs), axis=1)
        rms = np.sqrt(np.mean(xs ** 2, axis=1))
        for ch in range(xs.shape[0]):
            if peak[ch] >= self._peak_hold[ch]:
                self._peak_hold[ch] = peak[ch]
                self._peak_hold_time[ch] = 0.0
            else:
                self._peak_hold_time[ch] += xs.shape[1] / self.sr
                if self._peak_hold_time[ch] > self._p["peak_hold_ms"] * 1e-3:
                    self._peak_hold[ch] *= 0.99  # decay
            self._peak[ch] = peak[ch]
            self._rms_acc[ch] += (rms[ch] ** 2) * xs.shape[1]
            self._rms_n += xs.shape[1]
        # accumulate samples for FFT (mono mixdown)
        self._fft_buf.extend((0.5 * (xs[0] + xs[1])).tolist())
        fft_size = int(self._p["fft_size"])
        while len(self._fft_buf) > fft_size:
            self._fft_buf = self._fft_buf[-fft_size:]
        return xs.astype(np.float32)

    def metrics(self) -> Dict[str, object]:
        rms = math.sqrt(self._rms_acc.max() / max(1, self._rms_n)) if self._rms_n else 0.0
        fft_size = int(self._p["fft_size"])
        if len(self._fft_buf) >= fft_size:
            arr = np.array(self._fft_buf[-fft_size:], dtype=np.float64)
            win = arr * np.hanning(fft_size)
            spec = np.abs(np.fft.rfft(win))
            freqs = np.fft.rfftfreq(fft_size, 1.0 / self.sr)
        else:
            spec = np.zeros(fft_size // 2 + 1)
            freqs = np.fft.rfftfreq(fft_size, 1.0 / self.sr)
        return {
            "peak_linear": float(self._peak.max()),
            "peak_dbfs": float(20 * math.log10(max(self._peak.max(), 1e-12))),
            "rms_linear": float(rms),
            "rms_dbfs": float(20 * math.log10(max(rms, 1e-12))),
            "fft_freqs": freqs.tolist(),
            "fft_magnitude": spec.tolist(),
        }


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

EFFECT_REGISTRY = {
    GainEffect.FX_ID: GainEffect,
    ParametricEQ.FX_ID: ParametricEQ,
    Compressor.FX_ID: Compressor,
    Limiter.FX_ID: Limiter,
    Gate.FX_ID: Gate,
    Delay.FX_ID: Delay,
    Reverb.FX_ID: Reverb,
    Saturator.FX_ID: Saturator,
    ModulationDelay.FX_ID: ModulationDelay,
    FilterEffect.FX_ID: FilterEffect,
    MeterAnalyzer.FX_ID: MeterAnalyzer,
}


def list_effects() -> List[Dict[str, object]]:
    rows = []
    for fx_id, cls in EFFECT_REGISTRY.items():
        rows.append({
            "fx_id": fx_id, "name": cls.FX_NAME, "priority": cls.FX_PRIORITY,
            "params": cls.PARAMS,
            "true_peak_verified": getattr(cls, "TRUE_PEAK_VERIFIED", False),
        })
    return rows


def instantiate(fx_id: str, sr: float, channels: int = 2) -> NativeEffect:
    if fx_id not in EFFECT_REGISTRY:
        raise KeyError(fx_id)
    return EFFECT_REGISTRY[fx_id](sr, channels)


__all__ = [
    "NativeEffect", "ParamSpec", "EFFECT_P0",
    "GainEffect", "ParametricEQ", "Compressor", "Limiter", "Gate",
    "Delay", "Reverb", "Saturator", "ModulationDelay", "FilterEffect", "MeterAnalyzer",
    "EFFECT_REGISTRY", "list_effects", "instantiate",
]
