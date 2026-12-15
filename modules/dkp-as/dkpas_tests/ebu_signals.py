# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Test signals synthesised from the PUBLISHED DEFINITIONS of EBU Tech 3341 (2023, Table 1, 'minimum requirements'
cases 1-6 and 9-23) and EBU Tech 3342 (2023, Table 1, cases 1-4), at 48 kHz.

These are NOT the EBU test files: the official set (tech.ebu.ch, 'EBU Loudness test set v5.0') is licensed for
internal R&D only, not for business use, and may not be redistributed; using it needs the owner's acceptance of the
EBU terms (tools/ebu_testset.py runs it on request). The cases built from real programme material (Tech 3341 #7, #8;
Tech 3342 #5, #6) exist only in the official set and are therefore not reproduced here.

Every function returns (signal (channels, n) float64, expected) with the document's expected value and tolerance."""
from __future__ import annotations

import math
from typing import Dict, List, Tuple

import numpy as np

SR = 48000


def tone(level_dbfs: float, seconds: float, channels: int = 2, freq: float = 1000.0, sr: int = SR,
         t0: float = 0.0) -> np.ndarray:
    n = int(round(seconds * sr))
    t = t0 + np.arange(n) / sr
    a = 10.0 ** (level_dbfs / 20.0)
    return np.tile(a * np.sin(2 * np.pi * freq * t), (channels, 1))


def silence(seconds: float, channels: int = 2, sr: int = SR) -> np.ndarray:
    return np.zeros((channels, int(round(seconds * sr))))


def seq(parts: List[Tuple[float, float]], channels: int = 2) -> np.ndarray:
    """(level dBFS or None for silence, seconds) pieces of one continuous 1 kHz tone (phase continuous)."""
    out, t = [], 0.0
    for level, sec in parts:
        out.append(silence(sec, channels) if level is None else tone(level, sec, channels, t0=t))
        t += sec
    return np.concatenate(out, axis=1)


# ---------------- Tech 3341 ----------------
def t3341_1():
    return tone(-23.0, 20.0), {"M": -23.0, "S": -23.0, "I": -23.0, "tol": 0.1}


def t3341_2():
    return tone(-33.0, 20.0), {"M": -33.0, "S": -33.0, "I": -33.0, "tol": 0.1}


def t3341_3():
    return seq([(-36.0, 10), (-23.0, 60), (-36.0, 10)]), {"I": -23.0, "tol": 0.1}


def t3341_4():
    return seq([(-72.0, 10), (-36.0, 10), (-23.0, 60), (-36.0, 10), (-72.0, 10)]), {"I": -23.0, "tol": 0.1}


def t3341_5():
    return seq([(-26.0, 20), (-20.0, 20.1), (-26.0, 20)]), {"I": -23.0, "tol": 0.1}


def t3341_6():
    """5.0: L, R -28 dBFS; C -24 dBFS; Ls, Rs -30 dBFS (channel order L R C Ls Rs)."""
    levels = [-28.0, -28.0, -24.0, -30.0, -30.0]
    x = np.vstack([tone(l, 20.0, 1)[0] for l in levels])
    return x, {"I": -23.0, "tol": 0.1}


def t3341_9():
    return seq([(-20.0, 1.34), (-30.0, 1.66)] * 5), {"S": -23.0, "after_s": 3.0, "tol": 0.1}


def t3341_10():
    """File-based: 20 separate signals; each must give max S = -23.0."""
    return [seq([(None, i * 0.15), (-23.0, 3.0), (None, 1.0)]) if i else seq([(-23.0, 3.0), (None, 1.0)])
            for i in range(20)], {"maxS": -23.0, "tol": 0.1}


def t3341_11():
    """Live: one signal, 20 successive max S values -38 ... -19 (one per segment)."""
    parts, bounds, t = [], [], 0.0
    for i in range(20):
        seg = [(None, i * 0.15), (-38.0 + i, 3.0), (None, 3.0 - i * 0.15)]
        seg = [p for p in seg if p[1] > 0]
        parts += seg
        d = sum(p[1] for p in seg)
        bounds.append((t, t + d))
        t += d
    return seq(parts), {"maxS_successive": [-38.0 + i for i in range(20)], "bounds": bounds, "tol": 0.1}


def t3341_12():
    return seq([(-20.0, 0.18), (-30.0, 0.22)] * 25), {"M": -23.0, "after_s": 1.0, "tol": 0.1}


def t3341_13():
    return [seq([(None, i * 0.02), (-23.0, 0.4), (None, 1.0)]) if i else seq([(-23.0, 0.4), (None, 1.0)])
            for i in range(20)], {"maxM": -23.0, "tol": 0.1}


def t3341_14():
    parts, bounds, t = [], [], 0.0
    for i in range(20):
        seg = [(None, i * 0.02), (-38.0 + i, 0.4), (None, 0.4 - i * 0.02)]
        seg = [p for p in seg if p[1] > 0]
        parts += seg
        d = sum(p[1] for p in seg)
        bounds.append((t, t + d))
        t += d
    return seq(parts), {"maxM_successive": [-38.0 + i for i in range(20)], "bounds": bounds, "tol": 0.1}


def _tapered(freq: float, amp: float, phase_deg: float, seconds: float = 1.0) -> np.ndarray:
    n = int(seconds * SR)
    t = np.arange(n) / SR
    x = amp * np.sin(2 * np.pi * freq * t + math.radians(phase_deg))
    f = int(0.010 * SR)
    ramp = np.ones(n)
    ramp[:f] = np.linspace(0.0, 1.0, f)
    ramp[-f:] = np.linspace(1.0, 0.0, f)
    return np.tile(x * ramp, (2, 1))


def t3341_tp(case: int):
    """Cases 15-19: tapered stereo sines (10 ms fades)."""
    spec = {15: (SR / 4, 0.50, 0.0, -6.0), 16: (SR / 4, 0.50, 45.0, -6.0), 17: (SR / 6, 0.50, 60.0, -6.0),
            18: (SR / 8, 0.50, 67.5, -6.0), 19: (SR / 4, 1.41, 45.0, 3.0)}[case]
    return _tapered(*spec[:3]), {"TP": spec[3], "tol_hi": 0.2, "tol_lo": 0.4}


def t3341_burst(case: int):
    """Cases 20-23: fs/6 sine at 0.5 FFS containing one period of fs/4 at 1.00, synthesised at 4 fs (phase continuous),
    anti-alias low-passed and downsampled with an offset of 0, 1, 2 or 3 samples at 4 fs; short tapers."""
    from scipy.signal import firwin, lfilter
    up = 4
    fs4 = SR * up
    n4 = fs4 // 2                                                   # 0.5 s at 4 fs
    f = np.full(n4, SR / 6.0)
    a = np.full(n4, 0.5)
    # one period of fs/4 starting at a zero crossing (phase multiple of 2 pi) near the middle
    phase = np.cumsum(f) / fs4 * 2 * np.pi
    k = int(np.searchsorted(phase, 2 * np.pi * math.ceil(phase[n4 // 2] / (2 * np.pi))))
    per = int(round(fs4 / (SR / 4.0)))                              # 16 samples at 4 fs
    f[k:k + per] = SR / 4.0
    a[k:k + per] = 1.0
    ph = np.concatenate([[0.0], np.cumsum(f[:-1])]) / fs4 * 2 * np.pi
    x = a * np.sin(ph)
    taper = int(0.005 * fs4)
    x[:taper] *= np.linspace(0, 1, taper)
    x[-taper:] *= np.linspace(1, 0, taper)
    h = firwin(511, 1.0 / up * 0.98, window=("kaiser", 12.0))
    y = lfilter(h, [1.0], np.concatenate([x, np.zeros(len(h))]))[(len(h) - 1) // 2:][:n4]
    off = case - 20
    d = y[off::up]
    return np.tile(d, (2, 1)), {"TP": 0.0, "tol_hi": 0.2, "tol_lo": 0.4}


# ---------------- Tech 3342 ----------------
def t3342(case: int):
    spec = {1: ([-20.0, -30.0], 10.0), 2: ([-20.0, -15.0], 5.0), 3: ([-40.0, -20.0], 20.0),
            4: ([-50.0, -35.0, -20.0, -35.0, -50.0], 15.0)}[case]
    return seq([(l, 20.0) for l in spec[0]]), {"LRA": spec[1], "tol": 1.0}


CASES_3341 = [1, 2, 3, 4, 5, 6, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23]
CASES_3342 = [1, 2, 3, 4]
NOT_REPRODUCIBLE = {"3341": [7, 8], "3342": [5, 6]}     # authentic programme material: official EBU files only


def signal_3341(case: int):
    if 15 <= case <= 19:
        return t3341_tp(case)
    if 20 <= case <= 23:
        return t3341_burst(case)
    return globals()[f"t3341_{case}"]()
