# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Mastering tests — LUFS sanity, true-peak, dither (AT-22)."""
import math
import numpy as np
import pytest

from dkpas.mastering import (
    measure_loudness, sample_peak_dbfs, true_peak_dbtp, apply_dither,
    quantize_to_int, normalize_to_lufs,
)
from dkpas.dsp import osc_sine

SR = 48000


class TestLoudness:
    def test_full_scale_sine_lufs(self):
        # -18 LUFS anchor: 0 dBFS sine @ 997 Hz is NOT a LUFS reference;
        # we check that a 0 dBFS sine is loud (well above -18 LUFS)
        x = osc_sine(997.0, SR * 2, SR)  # 0 dBFS
        m = measure_loudness(np.stack([x, x]), SR)
        assert m.integrated_lufs > -10, f"0 dBFS sine got {m.integrated_lufs} LUFS"
        assert m.sample_peak_dbfs > -0.01

    def test_quiet_signal_lower_lufs(self):
        loud = osc_sine(440.0, SR, SR)
        quiet = loud * 0.1
        m_loud = measure_loudness(np.stack([loud, loud]), SR)
        m_quiet = measure_loudness(np.stack([quiet, quiet]), SR)
        # 20 dB difference in amplitude -> 20 LU difference (rough)
        assert m_loud.integrated_lufs - m_quiet.integrated_lufs > 15

    def test_stereo_vs_mono(self):
        x = osc_sine(440.0, SR, SR) * 0.5
        m_stereo = measure_loudness(np.stack([x, x]), SR)
        m_mono = measure_loudness(x[np.newaxis, :], SR)
        # stereo (two channels each weighted 1.0) ~ +3 LU louder than mono
        assert m_stereo.integrated_lufs - m_mono.integrated_lufs > 1.5


class TestTruePeak:
    def test_true_peak_geq_sample_peak(self):
        x = osc_sine(440.0, SR, SR)
        sp = sample_peak_dbfs(np.stack([x, x]))
        tp = true_peak_dbtp(np.stack([x, x]), SR)
        # true peak is always >= sample peak (within measurement noise)
        assert tp >= sp - 0.5

    def test_clipped_signal_high_tp(self):
        x = np.clip(osc_sine(440.0, SR, SR) * 1.5, -1, 1)
        tp = true_peak_dbtp(np.stack([x, x]), SR)
        assert tp > -0.5


class TestDither:
    def test_dither_adds_noise(self):
        x = np.zeros(4096, dtype=np.float32)
        d = apply_dither(x, 16, "triangular", seed=1)
        assert d.std() > 0
        assert d.std() < 1e-4  # half an LSB at 16-bit

    def test_quantize_to_int(self):
        x = np.array([0.0, 0.5, 1.0, -1.0], dtype=np.float32)
        q = quantize_to_int(x, 16)
        # 16-bit has 32767 levels; 0.5 -> 0.5 exactly representable
        assert np.allclose(q, x, atol=1e-4)

    def test_normalize_to_lufs(self):
        x = osc_sine(440.0, SR * 2, SR) * 0.1
        out = normalize_to_lufs(np.stack([x, x]), SR, -18.0, ceiling_db=-1.0)
        m = measure_loudness(out, SR)
        assert abs(m.integrated_lufs - (-18.0)) < 1.5
        assert m.sample_peak_dbfs <= -0.9
