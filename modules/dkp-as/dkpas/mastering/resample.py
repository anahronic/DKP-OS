# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sample-rate conversion for export (DKP-DEV-011-R1, stage F; AS-FMT "resample import/export via licensed quality
library, specify passband/stopband/latency and test").

Rational polyphase resampler (L/M = target/source reduced) with a Kaiser-windowed sinc prototype designed by SciPy
(BSD-3-Clause), streamed with history so the result does not depend on the block size. Specification (verified by
dkpas_tests/test_r1_export.py):

* passband 0 ... 0.45 x min(source, target) rate, ripple <= 0.001 dB;
* stopband from 0.5 x min(source, target) rate, attenuation >= 100 dB (images and aliases);
* linear phase; the output is aligned to the input (no latency: the filter delay is compensated, the output has
  round(n x target / source) frames).

Sample-rate conversion is not pitch or time processing: the signal keeps its duration and pitch.
"""
from __future__ import annotations

import math
from typing import Dict

import numpy as np

ATTENUATION_DB = 110.0        # design target (the specification promises >= 100 dB)


def ratio(src: int, dst: int):
    g = math.gcd(int(src), int(dst))
    return int(dst) // g, int(src) // g          # L (up), M (down)


def design(src: int, dst: int) -> np.ndarray:
    """Kaiser-windowed sinc at the up rate L x src: order and beta from the 0.45 ... 0.5 x min-rate transition band
    and the attenuation target (scipy.signal.kaiserord)."""
    from scipy.signal import firwin, kaiserord
    L, M = ratio(src, dst)
    lo = min(src, dst)
    nyq = L * src / 2.0
    n, beta = kaiserord(ATTENUATION_DB, 0.05 * lo / nyq)
    n = n | 1                                    # odd: integer group delay
    cutoff = 0.475 * lo / nyq                    # centre of the transition band
    return firwin(n, cutoff, window=("kaiser", beta)) * L


def spec(src: int, dst: int) -> Dict[str, float]:
    """Measured passband ripple and stopband attenuation of the designed filter (for the export report)."""
    from scipy.signal import freqz
    L, M = ratio(src, dst)
    h = design(src, dst)
    fs_up = L * src
    lo = min(src, dst)
    f_pass = np.linspace(0, 0.45 * lo, 2048)
    f_stop = np.linspace(0.5 * lo, fs_up / 2.0, 8192)
    _, hp = freqz(h / L, worN=f_pass, fs=fs_up)
    _, hs = freqz(h / L, worN=f_stop, fs=fs_up)
    ripple = float(np.max(np.abs(20 * np.log10(np.abs(hp)))))
    stop = float(-20 * np.log10(np.max(np.abs(hs))))
    return {"source_rate": src, "target_rate": dst, "up": L, "down": M, "taps": len(h),
            "passband_hz": 0.45 * lo, "passband_ripple_db": round(ripple, 6),
            "stopband_hz": 0.5 * lo, "stopband_attenuation_db": round(stop, 1), "latency_frames": 0}


class StreamResampler:
    """process(block (n, ch) float) -> (m, ch); flush() returns the remaining frames. Total output frames:
    round(total input x L / M)."""

    def __init__(self, src: int, dst: int, channels: int):
        self.L, self.M = ratio(src, dst)
        self.ch = int(channels)
        h = design(src, dst)
        self.N = len(h)
        self.D = (self.N - 1) // 2                     # filter delay at the up rate (compensated)
        K = -(-self.N // self.L)                       # taps per phase (ceil)
        hp = np.zeros((self.L, K))
        for p in range(self.L):
            taps = h[p::self.L]
            hp[p, :len(taps)] = taps
        self.hp = hp
        self.K = K
        self.lead = K                                  # zero history before the signal
        self.buf = np.zeros((K, self.ch))
        self.base0 = -K                                # global input index of buf[0]
        self.n_in = 0
        self.m_next = 0

    def _produce(self, until_input: int, final: bool) -> np.ndarray:
        """Outputs whose newest needed input index < until_input."""
        L, M, D = self.L, self.M, self.D
        # newest input needed by output m: floor((m*M + D)/L)
        if final:
            total = int(round(self.n_in * L / M))
            m_end = total
        else:
            # largest m with floor((m*M + D)/L) <= until_input - 1
            m_end = ((until_input - 1) * L + (L - 1) - D) // M + 1 if until_input > 0 else 0
            m_end = max(m_end, self.m_next)
        if m_end <= self.m_next:
            return np.zeros((0, self.ch))
        outs = []
        for a in range(self.m_next, m_end, 8192):
            m = np.arange(a, min(m_end, a + 8192), dtype=np.int64)
            t = m * M + D
            phase = (t % L).astype(np.int64)
            base = (t // L) - self.base0                 # index into buf
            idx = base[:, None] - np.arange(self.K)[None, :]
            idx = np.clip(idx, 0, self.buf.shape[0] - 1)
            w = self.hp[phase]                          # (n, K)
            y = np.einsum("nk,nkc->nc", w, self.buf[idx])
            outs.append(y)
        self.m_next = m_end
        return np.concatenate(outs) if outs else np.zeros((0, self.ch))

    def process(self, block: np.ndarray) -> np.ndarray:
        x = np.asarray(block, dtype=np.float64).reshape(-1, self.ch)
        self.buf = np.concatenate([self.buf, x])
        self.n_in += x.shape[0]
        y = self._produce(self.n_in, False)
        # keep only the history still needed: inputs >= floor((m_next*M + D)/L) - K
        need_from = (self.m_next * self.M + self.D) // self.L - self.K
        drop = max(0, need_from - self.base0 - 1)
        if drop:
            self.buf = self.buf[drop:]
            self.base0 += drop
        return y

    def flush(self) -> np.ndarray:
        self.buf = np.concatenate([self.buf, np.zeros((self.K + 2, self.ch))])
        return self._produce(self.n_in + self.K + 2, True)
