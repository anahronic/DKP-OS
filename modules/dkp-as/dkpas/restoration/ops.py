# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restoration operations v2 (DKP-DEV-011-R1, stage F; AS-RST P0 + de-clip P1).

Every operation takes planar float64 audio (channels, n) and returns a new array of the same shape; the source is
never modified. Operations that need context are run in chunks with margins (``chunked``), so memory is bounded and
the result does not depend on the chunk size. A ``Selection`` limits an operation to a time range (and, for the
spectral attenuation, a frequency band): samples outside the range plus a documented transition region (``fade``
samples on each side, raised-cosine crossfade) are bit-identical to the source.

* de-hum: cascade of IIR notches (scipy.signal.iirnotch, quality factor Q) at the fundamental (50/60 Hz or any) and
  the chosen harmonics, run forward and backward (zero phase).
* de-click: detection on the residual of a 32nd-order linear predictor (Burg-free autocorrelation LPC per 4096-sample
  block) against a robust threshold (k x median absolute deviation), linked across channels; each click (up to
  ``max_len`` samples) is replaced by the least-squares AR interpolation of the missing samples (the prediction error
  of the model is minimised over the gap and its surroundings).
* de-clip (P1): runs at or above the clip level are re-estimated by the same AR interpolation, constrained to keep at
  least the clip level with the original sign (bounded clipping only; long runs are reported, not invented).
* denoise: STFT (Hann, 75 % overlap, perfect reconstruction) with a Wiener gain from a noise profile captured on a
  selection, over-subtraction, a gain floor (maximum reduction), smoothing over time (decision-directed) and
  frequency.
* spectral attenuation: a time-frequency rectangle attenuated through a mask with raised-cosine edges in time and
  frequency.
* DC removal (mean of the selection) and silence trimming (threshold on a 10 ms envelope).

Nothing here claims to recover a signal lost irreversibly: clicks and clipping are re-estimated from their context.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np


class Cancelled(Exception):
    pass


@dataclass
class Selection:
    start: int = 0                 # first sample
    end: Optional[int] = None      # exclusive (None: to the end)
    f_lo: float = 0.0              # spectral attenuation only
    f_hi: Optional[float] = None
    fade: int = 480                # transition region at each edge (samples), raised cosine

    def bounds(self, n: int) -> Tuple[int, int]:
        a = max(0, min(int(self.start), n))
        b = n if self.end is None else max(a, min(int(self.end), n))
        return a, b


def blend_selection(src: np.ndarray, proc: np.ndarray, sel: Optional[Selection]) -> np.ndarray:
    """Processed inside the selection, source outside, raised-cosine crossfades of ``fade`` samples inside the edges."""
    if sel is None:
        return proc
    n = src.shape[1]
    a, b = sel.bounds(n)
    out = src.copy()
    if b <= a:
        return out
    w = np.zeros(n)
    w[a:b] = 1.0
    f = min(int(sel.fade), (b - a) // 2)
    if f > 0:
        ramp = 0.5 - 0.5 * np.cos(np.pi * (np.arange(f) + 0.5) / f)
        w[a:a + f] = ramp
        w[b - f:b] = ramp[::-1]
    out[:, a:b] = src[:, a:b] * (1.0 - w[a:b]) + proc[:, a:b] * w[a:b]
    return out


def chunked(x: np.ndarray, fn: Callable[[np.ndarray], np.ndarray], chunk: int, margin: int,
            cancel=None, progress=None) -> np.ndarray:
    """Apply ``fn`` to overlapping chunks (``margin`` samples of context on each side, discarded)."""
    n = x.shape[1]
    out = np.empty_like(x)
    for a in range(0, n, chunk):
        if cancel is not None and cancel.is_set():
            raise Cancelled("cancelled")
        b = min(n, a + chunk)
        lo, hi = max(0, a - margin), min(n, b + margin)
        y = fn(x[:, lo:hi])
        out[:, a:b] = y[:, a - lo:a - lo + (b - a)]
        if progress:
            progress(b / n)
    return out


# ---------------- DC, trim ----------------
def remove_dc(x: np.ndarray, sel: Optional[Selection] = None) -> Tuple[np.ndarray, Dict]:
    a, b = (sel.bounds(x.shape[1]) if sel else (0, x.shape[1]))
    dc = x[:, a:b].mean(axis=1, keepdims=True) if b > a else np.zeros((x.shape[0], 1))
    return blend_selection(x, x - dc, sel), {"dc_removed": [round(float(v), 9) for v in dc[:, 0]]}


def silence_bounds(x: np.ndarray, sr: int, threshold_db: float = -60.0) -> Tuple[int, int]:
    """First and last sample of the non-silent part (10 ms RMS envelope above the threshold), for trimming."""
    hop = max(1, sr // 100)
    n = x.shape[1] // hop
    if n == 0:
        return 0, x.shape[1]
    env = np.sqrt(np.mean(x[:, :n * hop].reshape(x.shape[0], n, hop) ** 2, axis=(0, 2)))
    loud = np.flatnonzero(env > 10 ** (threshold_db / 20.0))
    if len(loud) == 0:
        return 0, 0
    return int(loud[0] * hop), int(min(x.shape[1], (loud[-1] + 1) * hop))


# ---------------- de-hum ----------------
def dehum(x: np.ndarray, sr: int, fundamental: float = 50.0, harmonics: int = 8, q: float = 30.0,
          sel: Optional[Selection] = None, cancel=None) -> Tuple[np.ndarray, Dict]:
    from scipy.signal import iirnotch, sosfiltfilt, tf2sos
    sos = []
    used = []
    for h in range(1, int(harmonics) + 1):
        f = fundamental * h
        if f >= 0.45 * sr:
            break
        b, a = iirnotch(f, q, fs=sr)
        sos.append(tf2sos(b, a))
        used.append(f)
    if not sos:
        return x.copy(), {"notches_hz": []}
    sos = np.vstack(sos)
    margin = int(sr * 3.0 * 30.0 / max(1.0, q) + sr // 2)      # transient of the narrowest notch, both directions

    def fn(seg):
        return sosfiltfilt(sos, seg, axis=1)
    y = chunked(x, fn, max(sr * 20, margin), margin, cancel)
    return blend_selection(x, y, sel), {"notches_hz": used, "q": q}


# ---------------- AR interpolation (de-click, de-clip) ----------------
def _lpc(seg: np.ndarray, p: int) -> np.ndarray:
    """Autocorrelation LPC: a[0] = 1, prediction error e[n] = sum_k a[k] x[n-k]."""
    from scipy.linalg import solve_toeplitz
    w = seg * np.hanning(len(seg))
    r = np.correlate(w, w, mode="full")[len(w) - 1:len(w) + p]
    if r[0] <= 1e-20:
        return np.concatenate([[1.0], np.zeros(p)])
    r = r.copy()
    r[0] *= 1.0 + 1e-6                                         # white-noise correction (stable, well conditioned)
    coef = solve_toeplitz(r[:p], -r[1:p + 1])
    return np.concatenate([[1.0], coef])


def _lpc_masked(seg: np.ndarray, valid: np.ndarray, p: int) -> np.ndarray:
    """LPC from the autocorrelation over pairs of VALID samples only (gaps, clicks or clipped samples excluded
    without splicing the signal)."""
    from scipy.linalg import solve_toeplitz
    v = valid.astype(np.float64)
    xv = seg * v
    n = len(seg)
    r = np.empty(p + 1)
    for k in range(p + 1):
        cnt = float(np.dot(v[:n - k], v[k:]))
        r[k] = float(np.dot(xv[:n - k], xv[k:])) / cnt if cnt > 0 else 0.0
    if r[0] <= 1e-20:
        return np.concatenate([[1.0], np.zeros(p)])
    r[0] *= 1.0 + 1e-6
    try:
        coef = solve_toeplitz(r[:p], -r[1:p + 1])
    except np.linalg.LinAlgError:
        return np.concatenate([[1.0], np.zeros(p)])
    return np.concatenate([[1.0], coef])


def ar_interpolate(x: np.ndarray, gap: np.ndarray, a: np.ndarray) -> np.ndarray:
    """Least-squares AR interpolation of the samples marked in ``gap`` (boolean) of the 1-D signal ``x``: minimise
    the prediction error sum_n (sum_k a_k x[n-k])^2 over the unknown samples."""
    p = len(a) - 1
    n = len(x)
    unk = np.flatnonzero(gap)
    if len(unk) == 0:
        return x.copy()
    lo, hi = max(0, unk[0] - p), min(n, unk[-1] + p + 1)
    seg = x[lo:hi]
    m = len(seg)
    rows = m - p
    if rows <= 0:
        return x.copy()
    A = np.zeros((rows, m))
    for k in range(p + 1):                                     # e[r] = sum_k a_k seg[r + p - k]
        A[np.arange(rows), np.arange(rows) + p - k] = a[k]
    g = gap[lo:hi]
    Au, Ak = A[:, g], A[:, ~g]
    sol, *_ = np.linalg.lstsq(Au, -Ak @ seg[~g], rcond=None)
    out = x.copy()
    out[lo:hi][g] = sol
    return out


def detect_clicks(x: np.ndarray, sr: int, sensitivity: float = 6.0, order: int = 32, block: int = 4096,
                  max_len: int = 64, isolation: float = 3.0) -> np.ndarray:
    """Boolean mask (n,) of click samples, linked across channels (a click in any channel marks all). A candidate is
    a run of prediction-error samples above ``sensitivity`` x MAD; it is rejected when the residual around it
    (+-25 ms, the candidate's own filter tail excluded) has peaks of comparable size (at least 1/``isolation`` of it)
    at regular distances — the same period on both sides, or d and 2d on one side: the periodic excitation of voiced
    speech down to 40 Hz or of plucked notes, not clicks. Isolated or irregularly spaced clicks are kept. A
    candidate after which the signal is more than 3 dB louder than before it is the attack of a sound (transient
    preservation), not a click."""
    n = x.shape[1]
    mask = np.zeros(n, dtype=bool)
    for c in range(x.shape[0]):
        for a in range(0, n, block):
            b = min(n, a + block)
            lo = max(0, a - order)
            seg = x[c, lo:b]
            if len(seg) <= 2 * order:
                continue
            coef = _lpc(seg, order)
            e = np.convolve(seg, coef)[:len(seg)]
            e = e[a - lo:]
            mad = np.median(np.abs(e - np.median(e))) * 1.4826 + 1e-12
            cand = np.abs(e) > sensitivity * mad
            if not cand.any():
                continue
            win = int(0.025 * sr)
            lo2, hi2 = max(0, a - win - order), min(n, b + win)
            full = np.abs(np.convolve(x[c, lo2:hi2], coef)[:hi2 - lo2])
            full[:min(order, len(full))] = 0.0                     # filter start-up
            from scipy.signal import find_peaks
            gap2 = max(1, int(0.002 * sr))
            for s0, e0 in _runs(cand):
                g0, g1 = a + s0, a + e0
                pk = float(np.max(np.abs(e[s0:e0])))
                l, h = max(lo2, g0 - win), min(hi2, g1 + win)
                left = full[l - lo2:max(l, g0 - 4) - lo2]
                r0 = min(h, g1 + order + 4)
                right = full[r0 - lo2:h - lo2]
                dl, dr = [], []
                if len(left) > 2:
                    pks, _ = find_peaks(left, height=pk / isolation, distance=gap2)
                    dl = sorted((g0 - (l + p)) for p in pks)
                if len(right) > 2:
                    pks, _ = find_peaks(right, height=pk / isolation, distance=gap2)
                    dr = sorted((r0 + p) - g0 for p in pks)

                def close(u, v):
                    return abs(u - v) <= 0.15 * max(u, v)
                periodic = any(close(u, v) for u in dl for v in dr) or \
                    any(close(2 * u, v) for side in (dl, dr) for u in side for v in side if v > u)
                ten = max(1, int(0.010 * sr))
                pre = x[:, max(0, g0 - 8 - ten):max(0, g0 - 8)]
                post = x[:, min(n, g1 + 8):min(n, g1 + 8 + ten)]
                onset = pre.size > 0 and post.size > 0 and \
                    float(np.mean(post ** 2)) > 2.0 * float(np.mean(pre ** 2)) + 1e-12
                if not periodic and not onset:
                    mask[g0:g1] = True
    # dilate by 2 samples and drop runs longer than max_len (not an impulse)
    if mask.any():
        idx = np.flatnonzero(mask)
        d = np.zeros(n, dtype=bool)
        for s in (-2, -1, 0, 1, 2):
            j = idx + s
            d[j[(j >= 0) & (j < n)]] = True
        mask = d
        runs = _runs(mask)
        for s, e in runs:
            if e - s > max_len:
                mask[s:e] = False
    return mask


def _runs(mask: np.ndarray) -> List[Tuple[int, int]]:
    if not mask.any():
        return []
    d = np.diff(np.concatenate([[0], mask.astype(np.int8), [0]]))
    return list(zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)))


def declick(x: np.ndarray, sr: int, sensitivity: float = 6.0, max_len: int = 64, order: int = 32,
            sel: Optional[Selection] = None, cancel=None) -> Tuple[np.ndarray, Dict]:
    mask = detect_clicks(x, sr, sensitivity, order, max_len=max_len)
    if sel is not None:
        a, b = sel.bounds(x.shape[1])
        mask[:a] = False
        mask[b:] = False
    y = x.copy()
    runs = _runs(mask)
    for i, (s, e) in enumerate(runs):
        if cancel is not None and cancel.is_set():
            raise Cancelled("cancelled")
        lo, hi = max(0, s - 1024), min(x.shape[1], e + 1024)
        for c in range(x.shape[0]):
            seg = y[c, lo:hi].copy()
            gap = np.zeros(hi - lo, dtype=bool)
            gap[s - lo:e - lo] = True
            coef = _lpc_masked(seg, ~mask[lo:hi], order)
            y[c, lo:hi] = ar_interpolate(seg, gap, coef)
    return blend_selection(x, y, sel) if sel is not None and sel.fade else y, \
        {"clicks": len(runs), "samples": int(mask.sum())}


def _declip_frame(z0: np.ndarray, lvl: float, iters: int = 200) -> np.ndarray:
    """Consistent iterative hard thresholding in the DCT domain (SPADE-like): the signal is approximated by a growing
    number of DCT coefficients; reliable samples keep their values, clipped samples keep at least the clip level
    with their sign (consistency with the observation)."""
    from scipy.fft import dct, idct
    rel = np.abs(z0) < lvl
    pos = z0 >= lvl
    neg = z0 <= -lvl
    z = z0.copy()
    k = 1
    for i in range(iters):
        c = dct(z, norm="ortho")
        if k < len(c):
            thr = np.partition(np.abs(c), len(c) - k)[len(c) - k]
            c[np.abs(c) < thr] = 0.0
        zs = idct(c, norm="ortho")
        z = zs.copy()
        z[rel] = z0[rel]
        z[pos] = np.maximum(zs[pos], lvl)
        z[neg] = np.minimum(zs[neg], -lvl)
        if np.linalg.norm(zs - z) <= 1e-4 * np.linalg.norm(z0):
            break
        if i % 2 == 1:
            k += 1
    return z


def declip(x: np.ndarray, sr: int, level: Optional[float] = None, max_len: int = 256, order: int = 32,
           sel: Optional[Selection] = None, cancel=None, frame: int = 2048) -> Tuple[np.ndarray, Dict]:
    """Re-estimate clipped runs (|x| >= level for at least 2 samples, at most ``max_len``) by consistent sparse
    approximation on overlapping DCT frames around them (P1 de-clip; bounded clipping only)."""
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    lvl = (level if level is not None else 0.999 * peak)
    y = x.copy()
    fixed, skipped = 0, 0
    n = x.shape[1]
    hop = frame // 2
    win = np.sin(np.pi * (np.arange(frame) + 0.5) / frame) ** 2          # Hann, overlap-add to one at 50 %
    for c in range(x.shape[0]):
        m = np.abs(x[c]) >= lvl
        if sel is not None:
            a, b = sel.bounds(n)
            m[:a] = False
            m[b:] = False
        target = np.zeros(n, dtype=bool)
        for s, e in _runs(m):
            if e - s < 2:
                continue
            if e - s > max_len:
                skipped += 1
                continue
            target[s:e] = True
            fixed += 1
        if not target.any():
            continue
        acc = np.zeros(n)
        wsum = np.zeros(n)
        idx = np.flatnonzero(target)
        starts = sorted({max(0, min(n - frame, (i // hop) * hop - hop)) for i in idx} |
                        {max(0, min(n - frame, (i // hop) * hop)) for i in idx})
        for f0 in starts:
            if cancel is not None and cancel.is_set():
                raise Cancelled("cancelled")
            seg = x[c, f0:f0 + frame]
            z = _declip_frame(seg, lvl)
            acc[f0:f0 + frame] += z * win[:len(seg)]
            wsum[f0:f0 + frame] += win[:len(seg)]
        ok = target & (wsum > 1e-6)
        est = acc[ok] / wsum[ok]
        sign = np.sign(x[c, ok])
        y[c, ok] = sign * np.maximum(np.abs(est), lvl)                  # consistent with the clipped observation
    return blend_selection(x, y, sel) if sel is not None and sel.fade else y, \
        {"clip_level": round(lvl, 6), "runs_repaired": fixed, "runs_too_long": skipped}


# ---------------- STFT denoise and spectral attenuation ----------------
NFFT = 2048
HOP = 512


def _stft(x1: np.ndarray):
    from scipy.signal import stft
    return stft(x1, nperseg=NFFT, noverlap=NFFT - HOP, window="hann", boundary="even", padded=True)[2]


def _istft(Z: np.ndarray, n: int) -> np.ndarray:
    from scipy.signal import istft
    y = istft(Z, nperseg=NFFT, noverlap=NFFT - HOP, window="hann", boundary=True)[1]
    if len(y) < n:
        y = np.concatenate([y, np.zeros(n - len(y))])
    return y[:n]


@dataclass
class NoiseProfile:
    power: np.ndarray                 # mean noise power per bin (NFFT // 2 + 1)
    frames: int
    sample_rate: int

    def to_dict(self):
        return {"frames": self.frames, "fft": NFFT, "hop": HOP, "sample_rate": self.sample_rate,
                "level_db": round(float(10 * np.log10(np.mean(self.power) + 1e-30)), 2)}


def noise_profile(x: np.ndarray, sr: int, sel: Selection) -> NoiseProfile:
    a, b = sel.bounds(x.shape[1])
    if b - a < NFFT * 2:
        raise ValueError("the noise selection is too short (at least 2 FFT frames, 4096 samples)")
    pw = []
    for c in range(x.shape[0]):
        Z = _stft(x[c, a:b])
        pw.append(np.mean(np.abs(Z[:, 2:-2]) ** 2, axis=1))
    P = np.mean(pw, axis=0)
    return NoiseProfile(P, int(Z.shape[1]), sr)


def denoise(x: np.ndarray, sr: int, profile: NoiseProfile, reduction_db: float = 18.0, oversubtraction: float = 1.5,
            time_smoothing: float = 0.9, freq_smoothing: int = 0, sel: Optional[Selection] = None,
            cancel=None) -> Tuple[np.ndarray, Dict]:
    floor = 10.0 ** (-abs(reduction_db) / 20.0)
    N = profile.power[:, None]

    def one(seg1: np.ndarray) -> np.ndarray:
        Z = _stft(seg1)
        P = np.abs(Z) ** 2
        g = np.empty_like(P)
        prev = np.ones(P.shape[0])
        snr_prev = np.zeros(P.shape[0])
        for t in range(P.shape[1]):                       # decision-directed a-priori SNR
            post = P[:, t] / (N[:, 0] + 1e-30)
            prio = time_smoothing * snr_prev + (1 - time_smoothing) * np.maximum(post - oversubtraction, 0.0)
            gt = prio / (1.0 + prio)
            g[:, t] = gt
            snr_prev = (gt ** 2) * post
            prev = gt
        if freq_smoothing > 0:
            k = np.ones(2 * freq_smoothing + 1) / (2 * freq_smoothing + 1)
            g = np.apply_along_axis(lambda col: np.convolve(col, k, mode="same"), 0, g)
        g = np.maximum(g, floor)
        return _istft(Z * g, len(seg1))

    def fn(seg):
        return np.vstack([one(seg[c]) for c in range(seg.shape[0])])
    y = chunked(x, fn, sr * 30, NFFT * 8, cancel)
    return blend_selection(x, y, sel), {"reduction_db": reduction_db, "oversubtraction": oversubtraction,
                                        "profile": profile.to_dict()}


def spectral_attenuate(x: np.ndarray, sr: int, sel: Selection, attenuation_db: float = -24.0,
                       taper_hz: float = 100.0, cancel=None) -> Tuple[np.ndarray, Dict]:
    """Attenuate the time-frequency rectangle of ``sel`` (time edges: ``sel.fade``; frequency edges: ``taper_hz``,
    raised cosine). Outside the rectangle's time range (plus one FFT frame of context) the signal is untouched."""
    n = x.shape[1]
    a, b = sel.bounds(n)
    lo, hi = max(0, a - 2 * NFFT), min(n, b + 2 * NFFT)
    f = np.fft.rfftfreq(NFFT, 1.0 / sr)
    f_hi = sel.f_hi if sel.f_hi is not None else sr / 2.0
    fm = np.zeros_like(f)
    inside = (f >= sel.f_lo) & (f <= f_hi)
    fm[inside] = 1.0
    if taper_hz > 0:
        for edge, sgn in ((sel.f_lo, -1), (f_hi, 1)):
            d = (f - edge) * sgn
            band = (d > 0) & (d < taper_hz)
            fm[band] = np.maximum(fm[band], 0.5 + 0.5 * np.cos(np.pi * d[band] / taper_hz))
    gain = 10.0 ** (-abs(attenuation_db) / 20.0)
    mask_f = 1.0 - (1.0 - gain) * fm
    y = x.copy()
    for c in range(x.shape[0]):
        if cancel is not None and cancel.is_set():
            raise Cancelled("cancelled")
        Z = _stft(x[c, lo:hi])
        y[c, lo:hi] = _istft(Z * mask_f[:, None], hi - lo)
    inner = Selection(a, b, fade=sel.fade)
    return blend_selection(x, y, inner), {"band_hz": [sel.f_lo, f_hi], "attenuation_db": -abs(attenuation_db)}


# ---------------- analysis (detect and mark) ----------------
def analyze(x: np.ndarray, sr: int) -> Dict:
    """Detected problems with a confidence: clipping runs, clicks, hum (50/60 Hz), DC, noise floor."""
    out = {}
    peak = float(np.max(np.abs(x))) if x.size else 0.0
    clip_runs = 0
    for c in range(x.shape[0]):
        clip_runs += sum(1 for s, e in _runs(np.abs(x[c]) >= 0.999 * peak) if e - s >= 3) if peak > 0 else 0
    out["clipping"] = {"runs": clip_runs, "peak_dbfs": round(20 * math.log10(peak), 2) if peak > 0 else None,
                       "confidence": "high" if clip_runs >= 3 and peak >= 0.5 else ("low" if clip_runs else "none")}
    m = detect_clicks(x, sr)
    out["clicks"] = {"count": len(_runs(m)), "samples": int(m.sum())}
    mono = x.mean(axis=0)
    spec = np.abs(np.fft.rfft(mono[:min(len(mono), sr * 20)] * np.hanning(min(len(mono), sr * 20)))) ** 2
    freqs = np.fft.rfftfreq(min(len(mono), sr * 20), 1.0 / sr)
    hum = {}
    for f0 in (50.0, 60.0):
        tones = [spec[np.argmin(np.abs(freqs - f0 * h))] for h in (1, 2, 3)]
        around = np.median(spec[(freqs > f0 * 0.5) & (freqs < f0 * 3.5)]) + 1e-30
        hum[f"{int(f0)}hz_db_above_floor"] = round(float(10 * np.log10(max(tones) / around)), 1)
    best = max(hum, key=hum.get)
    out["hum"] = dict(hum, likely=(best[:2] + " Hz") if hum[best] > 20 else None)
    out["dc_offset"] = [round(float(v), 7) for v in x.mean(axis=1)]
    hop = max(1, sr // 100)
    k = x.shape[1] // hop
    if k:
        env = np.sqrt(np.mean(x[:, :k * hop].reshape(x.shape[0], k, hop) ** 2, axis=(0, 2)))
        nz = env[env > 0]
        out["noise_floor_db"] = round(float(20 * np.log10(np.percentile(nz, 5))), 1) if len(nz) else None
    return out
