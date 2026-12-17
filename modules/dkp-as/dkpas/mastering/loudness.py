# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loudness, true peak, dither and normalisation — ITU-R BS.1770 / EBU R 128 ('EBU Mode', Tech 3341 / Tech 3342).

DKP-DEV-011-R1 (stage F) rewrite. The supplier's version averaged block loudness in the log domain, measured LRA
on 400 ms blocks without the -20 LU relative gate, weighted surround channels 0.707 instead of 1.41, did not
re-derive the K-weighting for other sample rates and "normalised" with a tanh soft clipper. Now:

* K-weighting: the BS.1770 two-stage filter designed for any sample rate (the design reproduces the published 48 kHz
  coefficients); channel weights L/R/C 1.0, Ls/Rs 1.41, LFE excluded (layouts 1, 2, 3, 5 = L R C Ls Rs,
  6 = L R C LFE Ls Rs).
* Energy is kept per 10 ms sub-block, so every window is exact on a 10 ms grid: Momentary 400 ms and Short-term
  3 s sliding rectangular windows (max M / max S), Integrated over 400 ms gating blocks with 75 % overlap, absolute
  gate -70 LUFS and relative gate -10 LU (BS.1770), Loudness Range from 3 s windows every 100 ms with -70 LUFS /
  -20 LU gates and the 10th-95th percentiles exactly as the MATLAB reference of Tech 3342.
* True peak: 4x oversampling (2x at 96 kHz, none from 192 kHz) with a 192-tap Kaiser-windowed sinc interpolator,
  streamed with history so chunk borders are exact; the signal is zero before and after.
* Streaming meter (``LoudnessMeter``): bounded memory for any length (sub-block energies only).
* Dither: TPDF (+-1 LSB), seeded, only for integer formats, applied once at the final stage.
* Normalisation never clips: the gain is limited so the true peak stays at or below the ceiling, and the result
  says whether the target was reached.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

ABS_GATE = -70.0
REL_GATE_I = -10.0
REL_GATE_LRA = -20.0
SURROUND_GAIN = 1.41


def k_weighting(sr: float) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """(b1, a1, b2, a2) of the BS.1770 pre-filter (high shelf) and RLB high-pass for sample rate ``sr``."""
    f0, gain_db, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = math.tan(math.pi * f0 / sr)
    vh = 10.0 ** (gain_db / 20.0)
    vb = vh ** 0.4996667741545416
    a0 = 1.0 + k / q + k * k
    b1 = np.array([(vh + vb * k / q + k * k) / a0, 2.0 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0])
    a1 = np.array([1.0, 2.0 * (k * k - 1.0) / a0, (1.0 - k / q + k * k) / a0])
    f0, q = 38.13547087602444, 0.5003270373238773
    k = math.tan(math.pi * f0 / sr)
    d = 1.0 + k / q + k * k
    b2 = np.array([1.0, -2.0, 1.0])
    a2 = np.array([1.0, 2.0 * (k * k - 1.0) / d, (1.0 - k / q + k * k) / d])
    return b1, a1, b2, a2


def channel_weights(channels: int) -> np.ndarray:
    if channels == 5:
        return np.array([1.0, 1.0, 1.0, SURROUND_GAIN, SURROUND_GAIN])
    if channels == 6:
        return np.array([1.0, 1.0, 1.0, 0.0, SURROUND_GAIN, SURROUND_GAIN])
    return np.ones(channels)


def _lufs(mean_sq: float) -> float:
    return -0.691 + 10.0 * math.log10(mean_sq) if mean_sq > 0 else -math.inf


def _tp_filter(up: int, taps_per_phase: int = 48) -> np.ndarray:
    from scipy.signal import firwin
    n = up * taps_per_phase
    return firwin(n, 1.0 / up, window=("kaiser", 10.0)) * up


class TruePeakMeter:
    """Streaming true-peak (max of the oversampled signal). ``feed`` planar (ch, n) blocks, ``flush`` at the end."""

    def __init__(self, sr: float, channels: int):
        self.up = 4 if sr < 96000 else (2 if sr < 192000 else 1)
        self.channels = channels
        self.h = _tp_filter(self.up) if self.up > 1 else None
        self.keep = (len(self.h) // self.up + 2) if self.h is not None else 0
        self.hist = np.zeros((channels, self.keep))
        self.peak = 0.0

    def feed(self, x: np.ndarray) -> None:
        x = np.asarray(x, dtype=np.float64)
        if x.ndim == 1:
            x = x[np.newaxis, :]
        if x.shape[1] == 0:
            return
        if self.h is None:
            self.peak = max(self.peak, float(np.max(np.abs(x))))
            return
        from scipy.signal import upfirdn
        buf = np.concatenate([self.hist, x], axis=1)
        L = len(self.h)
        for c in range(self.channels):
            y = upfirdn(self.h, buf[c], up=self.up)
            # outputs fed only by samples inside the buffer
            lo, hi = L - 1, self.up * (buf.shape[1] - 1) + 1
            if hi > lo:
                self.peak = max(self.peak, float(np.max(np.abs(y[lo:hi]))))
        self.peak = max(self.peak, float(np.max(np.abs(x))))
        self.hist = buf[:, -self.keep:]

    def flush(self) -> None:
        if self.h is not None:
            self.feed(np.zeros((self.channels, self.keep)))          # the signal ends in silence

    def dbtp(self) -> float:
        return 20.0 * math.log10(self.peak) if self.peak > 0 else -math.inf


@dataclass
class LoudnessMeasurement:
    integrated_lufs: float
    momentary_lufs: float
    short_term_lufs: float
    loudness_range_lra: float
    true_peak_dbtp: float
    sample_peak_dbfs: float
    rms_dbfs: float
    block_count: int
    max_momentary_lufs: float = -math.inf
    max_short_term_lufs: float = -math.inf
    duration_s: float = 0.0
    standard: str = "ITU-R BS.1770 / EBU Tech 3341 (EBU Mode), Tech 3342 (LRA)"

    def to_dict(self) -> Dict[str, float]:
        def r(v):
            return None if v is None or not math.isfinite(v) else round(float(v), 3)
        return {"integrated_lufs": r(self.integrated_lufs), "momentary_lufs": r(self.momentary_lufs),
                "short_term_lufs": r(self.short_term_lufs), "loudness_range_lu": r(self.loudness_range_lra),
                "true_peak_dbtp": r(self.true_peak_dbtp), "sample_peak_dbfs": r(self.sample_peak_dbfs),
                "rms_dbfs": r(self.rms_dbfs), "max_momentary_lufs": r(self.max_momentary_lufs),
                "max_short_term_lufs": r(self.max_short_term_lufs), "duration_s": r(self.duration_s),
                "gating_blocks": int(self.block_count), "standard": self.standard}


class LoudnessMeter:
    """File-based EBU Mode meter with bounded memory: feed planar float blocks of any size, then ``result()``."""

    def __init__(self, sr: float, channels: int, true_peak: bool = True):
        from scipy.signal import lfilter_zi
        self.sr = float(sr)
        self.channels = int(channels)
        self.b1, self.a1, self.b2, self.a2 = k_weighting(self.sr)
        self.z1 = [lfilter_zi(self.b1, self.a1) * 0.0 for _ in range(self.channels)]
        self.z2 = [lfilter_zi(self.b2, self.a2) * 0.0 for _ in range(self.channels)]
        self.w = channel_weights(self.channels)
        self.sub = max(1, int(round(self.sr / 100.0)))               # 10 ms sub-blocks
        self.pending = np.zeros(0)
        self.energy: List[np.ndarray] = []                          # sub-block sums of weighted squares
        self.frames = 0
        self.sum_sq = 0.0
        self.sample_peak = 0.0
        self.tp = TruePeakMeter(self.sr, self.channels) if true_peak else None

    def feed(self, x: np.ndarray) -> None:
        from scipy.signal import lfilter
        x = np.asarray(x, dtype=np.float64)
        if x.ndim == 1:
            x = x[np.newaxis, :]
        if x.shape[0] != self.channels:
            raise ValueError(f"meter has {self.channels} channels, block has {x.shape[0]}")
        n = x.shape[1]
        if n == 0:
            return
        acc = np.zeros(n)
        for c in range(self.channels):
            y, self.z1[c] = lfilter(self.b1, self.a1, x[c], zi=self.z1[c])
            y, self.z2[c] = lfilter(self.b2, self.a2, y, zi=self.z2[c])
            if self.w[c] != 0.0:
                acc += self.w[c] * y * y
        self.frames += n
        self.sum_sq += float(np.sum(x * x))
        self.sample_peak = max(self.sample_peak, float(np.max(np.abs(x))))
        if self.tp is not None:
            self.tp.feed(x)
        buf = np.concatenate([self.pending, acc])
        whole = (len(buf) // self.sub) * self.sub
        if whole:
            self.energy.append(buf[:whole].reshape(-1, self.sub).sum(axis=1))
        self.pending = buf[whole:]

    def sub_energies(self) -> np.ndarray:
        return np.concatenate(self.energy) if self.energy else np.zeros(0)

    def _window_means(self, e: np.ndarray, length: int, step: int = 1) -> np.ndarray:
        """Mean square of complete windows of ``length`` sub-blocks starting every ``step`` sub-blocks."""
        if len(e) < length:
            return np.zeros(0)
        c = np.concatenate([[0.0], np.cumsum(e)])
        starts = np.arange(0, len(e) - length + 1, step)
        return (c[starts + length] - c[starts]) / float(length * self.sub)

    def momentary(self) -> np.ndarray:
        """Momentary loudness (400 ms) every 10 ms, LUFS (-inf for silence)."""
        with np.errstate(divide="ignore"):
            return -0.691 + 10.0 * np.log10(self._window_means(self.sub_energies(), 40))

    def short_term(self, step: int = 1) -> np.ndarray:
        """Short-term loudness (3 s) every ``step`` x 10 ms, LUFS."""
        with np.errstate(divide="ignore"):
            return -0.691 + 10.0 * np.log10(self._window_means(self.sub_energies(), 300, step))

    def integrated(self) -> Tuple[float, int]:
        blocks = self._window_means(self.sub_energies(), 40, 10)    # 400 ms, 75 % overlap
        if len(blocks) == 0:
            return -math.inf, 0
        with np.errstate(divide="ignore"):
            lk = -0.691 + 10.0 * np.log10(blocks)
        above = blocks[lk >= ABS_GATE]
        if len(above) == 0:
            return -math.inf, 0
        rel = _lufs(float(np.mean(above))) + REL_GATE_I
        gated = blocks[(lk >= ABS_GATE) & (lk >= rel)]
        return _lufs(float(np.mean(gated))), int(len(gated))

    def loudness_range(self) -> float:
        st = self.short_term(10)                                    # 3 s windows every 100 ms
        st = st[st >= ABS_GATE]
        if len(st) == 0:
            return 0.0
        integ = 10.0 * math.log10(float(np.mean(10.0 ** (st / 10.0))))
        st = np.sort(st[st >= integ + REL_GATE_LRA])
        n = len(st)
        if n == 0:
            return 0.0
        lo = st[int(round((n - 1) * 10 / 100.0 + 1)) - 1]          # Tech 3342 MATLAB reference (1-based)
        hi = st[int(round((n - 1) * 95 / 100.0 + 1)) - 1]
        return float(hi - lo)

    def result(self) -> LoudnessMeasurement:
        if self.tp is not None:
            self.tp.flush()
        m, s = self.momentary(), self.short_term()
        integ, nblk = self.integrated()
        rms = math.sqrt(self.sum_sq / (self.frames * self.channels)) if self.frames else 0.0
        return LoudnessMeasurement(
            integrated_lufs=integ, momentary_lufs=float(m[-1]) if len(m) else -math.inf,
            short_term_lufs=float(s[-1]) if len(s) else -math.inf, loudness_range_lra=self.loudness_range(),
            true_peak_dbtp=self.tp.dbtp() if self.tp is not None else -math.inf,
            sample_peak_dbfs=20.0 * math.log10(self.sample_peak) if self.sample_peak > 0 else -math.inf,
            rms_dbfs=20.0 * math.log10(rms) if rms > 0 else -math.inf, block_count=nblk,
            max_momentary_lufs=float(np.max(m)) if len(m) else -math.inf,
            max_short_term_lufs=float(np.max(s)) if len(s) else -math.inf,
            duration_s=self.frames / self.sr)


def measure_loudness(samples: np.ndarray, sr: float, chunk: int = 1 << 18) -> LoudnessMeasurement:
    """Measure a planar (channels, n) signal (streamed in chunks)."""
    x = np.asarray(samples)
    if x.ndim == 1:
        x = x[np.newaxis, :]
    meter = LoudnessMeter(sr, x.shape[0])
    for i in range(0, x.shape[1], chunk):
        meter.feed(x[:, i:i + chunk])
    return meter.result()


def sample_peak_dbfs(samples: np.ndarray) -> float:
    p = float(np.max(np.abs(samples))) if np.size(samples) else 0.0
    return 20.0 * math.log10(p) if p > 0 else -math.inf


def rms_dbfs(samples: np.ndarray) -> float:
    r = float(np.sqrt(np.mean(np.asarray(samples, dtype=np.float64) ** 2))) if np.size(samples) else 0.0
    return 20.0 * math.log10(r) if r > 0 else -math.inf


def true_peak_dbtp(samples: np.ndarray, sr: float, oversample: int = 4) -> float:
    x = np.asarray(samples)
    if x.ndim == 1:
        x = x[np.newaxis, :]
    tp = TruePeakMeter(sr, x.shape[0])
    for i in range(0, x.shape[1], 1 << 18):
        tp.feed(x[:, i:i + (1 << 18)])
    tp.flush()
    return tp.dbtp()


# ---------------- dither and integer conversion ----------------
def apply_dither(samples: np.ndarray, target_bits: int, mode: str = "triangular", seed: int = 0) -> np.ndarray:
    """TPDF (+-1 LSB) or RPDF dither before integer bit-depth reduction; float exports get none."""
    if target_bits in (0, 32) or mode == "off":
        return samples
    rng = np.random.default_rng(seed)
    lsb = 1.0 / float(1 << (target_bits - 1))
    if mode == "triangular":
        noise = (rng.uniform(-0.5, 0.5, samples.shape) + rng.uniform(-0.5, 0.5, samples.shape)) * lsb
    elif mode == "rectangular":
        noise = rng.uniform(-0.5, 0.5, samples.shape) * lsb
    else:
        raise ValueError(f"unknown dither mode {mode!r}")
    return samples + noise


def to_int(samples: np.ndarray, target_bits: int) -> np.ndarray:
    """Round to signed integers of ``target_bits`` (scale 2^(bits-1), clipped to the code range)."""
    scale = float(1 << (target_bits - 1))
    q = np.rint(np.asarray(samples, dtype=np.float64) * scale)
    return np.clip(q, -scale, scale - 1).astype(np.int32)


def quantize_to_int(samples: np.ndarray, target_bits: int) -> np.ndarray:
    """Quantised values as float (the integer codes divided by 2^(bits-1))."""
    if target_bits in (0, 32):
        return samples
    return to_int(samples, target_bits).astype(np.float64) / float(1 << (target_bits - 1))


# ---------------- normalisation ----------------
@dataclass
class NormalizationPlan:
    target_lufs: float
    measured_lufs: float
    measured_true_peak_dbtp: float
    ceiling_dbtp: float
    gain_db: float
    reached_lufs: float
    limited_by_ceiling: bool
    warning: Optional[str] = None

    def to_dict(self):
        return {k: (round(v, 3) if isinstance(v, float) and math.isfinite(v) else v) for k, v in self.__dict__.items()}


def normalization_gain(m: LoudnessMeasurement, target_lufs: float, ceiling_dbtp: float = -1.0) -> NormalizationPlan:
    """Gain proposal to reach ``target_lufs``; never above what keeps the true peak at or below the ceiling."""
    if not math.isfinite(m.integrated_lufs):
        return NormalizationPlan(target_lufs, m.integrated_lufs, m.true_peak_dbtp, ceiling_dbtp, 0.0,
                                 m.integrated_lufs, False, "silence: no loudness to normalise")
    want = target_lufs - m.integrated_lufs
    room = ceiling_dbtp - m.true_peak_dbtp if math.isfinite(m.true_peak_dbtp) else want
    gain = min(want, room)
    limited = gain < want - 1e-9
    warn = (f"target {target_lufs:.1f} LUFS would put the true peak at {m.true_peak_dbtp + want:.1f} dBTP above the "
            f"ceiling {ceiling_dbtp:.1f} dBTP: gain limited to {gain:+.2f} dB ({m.integrated_lufs + gain:.1f} LUFS)"
            if limited else None)
    return NormalizationPlan(target_lufs, m.integrated_lufs, m.true_peak_dbtp, ceiling_dbtp, gain,
                             m.integrated_lufs + gain, limited, warn)


def normalize_to_lufs(samples: np.ndarray, sr: float, target_lufs: float, ceiling_db: float = -1.0) -> np.ndarray:
    """Apply the normalisation gain (no clipping, no soft clipper: the ceiling limits the gain)."""
    plan = normalization_gain(measure_loudness(samples, sr), target_lufs, ceiling_db)
    return (np.asarray(samples, dtype=np.float64) * 10.0 ** (plan.gain_db / 20.0)).astype(np.asarray(samples).dtype)


__all__ = [
    "LoudnessMeasurement", "LoudnessMeter", "TruePeakMeter", "measure_loudness", "sample_peak_dbfs", "rms_dbfs",
    "true_peak_dbtp", "apply_dither", "quantize_to_int", "to_int", "normalize_to_lufs", "normalization_gain",
    "NormalizationPlan", "k_weighting", "channel_weights",
]
