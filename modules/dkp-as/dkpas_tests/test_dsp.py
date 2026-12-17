# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DSP tests — numerical oracles for oscillators, ADSR, filters, effects.

Covers AT-13 (oscillator pitch), AT-16 (FX-01..11 expected-value tests),
AT-02 (mix two known signals).
"""
import os
import math
import numpy as np
import pytest

import dkpas.dsp as dsp
from dkpas.util import SeededRNG, db_to_gain

SR = 48000


def measured_freq(sig, sr=SR):
    """Peak FFT frequency of a signal."""
    sig = np.asarray(sig, dtype=np.float64)
    sp = np.abs(np.fft.rfft(sig))
    freqs = np.fft.rfftfreq(len(sig), 1 / sr)
    return float(freqs[np.argmax(sp)])


# --------------------------------------------------------------------------
# Oscillators
# --------------------------------------------------------------------------

class TestOscillators:
    def test_sine_440_exact(self):
        s = dsp.osc_sine(440.0, SR, SR)
        assert abs(measured_freq(s) - 440.0) < 0.5, f"got {measured_freq(s)}"
        assert abs(np.abs(s).max() - 1.0) < 1e-3
        assert np.all(np.isfinite(s))

    def test_sine_1000(self):
        s = dsp.osc_sine(1000.0, SR, SR)
        assert abs(measured_freq(s) - 1000.0) < 1.0

    def test_saw_bandlimited_no_strong_alias(self):
        # 220 Hz saw at 48k: harmonics at 220, 440, 660 ... up to ~22k
        s = dsp.osc_bl_saw(220.0, SR, SR)
        assert np.all(np.isfinite(s))
        # the strongest aliased component below 110 Hz should be >40 dB down
        sp = np.abs(np.fft.rfft(s.astype(np.float64)))
        freqs = np.fft.rfftfreq(SR, 1 / SR)
        peak = sp.max()
        sub = sp[freqs < 110].max() if np.any(freqs < 110) else 0
        assert sub < peak * 1e-2, "strong subharmonic alias present"

    def test_triangle_330(self):
        s = dsp.osc_bl_triangle(330.0, SR, SR)
        assert abs(measured_freq(s) - 330.0) < 1.0
        assert np.all(np.isfinite(s))

    def test_pulse(self):
        s = dsp.osc_pulse(220.0, SR, SR, 0.5)
        assert np.all(np.isfinite(s))
        assert s.std() > 0.1

    def test_noise_white(self):
        rng = SeededRNG(42)
        s = dsp.osc_noise(8192, rng)
        assert np.all(np.isfinite(s))
        # mean ~ 0, std ~ 0.577 (uniform -1..1)
        assert abs(s.mean()) < 0.05
        assert 0.4 < s.std() < 0.7


# --------------------------------------------------------------------------
# ADSR
# --------------------------------------------------------------------------

class TestADSR:
    def test_envelope_shape(self):
        env = dsp.ADSR(0.01, 0.05, 0.5, 0.1)
        # 0.5s gate, then release for the remaining 0.5s
        out = env.render(SR, SR, int(0.5 * SR), release_frames=int(0.5 * SR))
        assert out[0] == 0.0
        assert abs(out.max() - 1.0) < 1e-3       # reaches 1 at end of attack
        # sustain level
        mid = out[int(0.3 * SR)]
        assert abs(mid - 0.5) < 0.05
        # end (after release)
        assert abs(out[-1]) < 0.01


# --------------------------------------------------------------------------
# Filter
# --------------------------------------------------------------------------

class TestSVF:
    def test_lp_attenuates_high(self):
        f = dsp.StateVariableFilter(SR)
        f.set_cutoff(200.0, 0.707)
        # input: 5 kHz sine
        x = dsp.osc_sine(5000.0, 4096, SR)
        y = f.process(x, mode=dsp.FILTER_LP)
        assert np.abs(y).max() < np.abs(x).max() * 0.1, "LP did not attenuate 5k above 200Hz"

    def test_hp_attenuates_low(self):
        f = dsp.StateVariableFilter(SR)
        f.set_cutoff(2000.0, 0.707)
        x = dsp.osc_sine(100.0, 4096, SR)
        y = f.process(x, mode=dsp.FILTER_HP)
        assert np.abs(y).max() < np.abs(x).max() * 0.1


# --------------------------------------------------------------------------
# Effects — expected value / response tests (AT-16)
# --------------------------------------------------------------------------

class TestFX:
    def _stereo(self, x):
        return np.stack([x, x], axis=0).astype(np.float32)

    def test_fx01_gain_amplitude(self):
        fx = dsp.GainEffect(SR, 2)
        fx.set_param("gain_db", -6.0206)  # ~0.5 linear
        x = self._stereo(dsp.osc_sine(440, 8192, SR))
        y = fx.process(x)
        expected = 10 ** (-6.0206 / 20)
        assert abs(np.abs(y).max() - np.abs(x).max() * expected) / np.abs(x).max() < 0.01

    def test_fx01_polarity(self):
        fx = dsp.GainEffect(SR, 2)
        fx.set_param("polarity", 1.0)
        x = self._stereo(dsp.osc_sine(440, 1024, SR))
        y = fx.process(x)
        assert np.allclose(y, -x, atol=1e-5)

    def test_fx02_eq_band(self):
        fx = dsp.ParametricEQ(SR, 2)
        fx.set_param("band2_freq", 1000.0)
        fx.set_param("band2_gain", 12.0)
        fx.set_param("band2_q", 1.0)
        fx.prepare(8192)
        # boost 1 kHz by 12 dB
        x = self._stereo(dsp.osc_sine(1000.0, 16384, SR))
        y = fx.process(x)
        gain_db = 20 * math.log10(np.abs(y).max() / np.abs(x).max())
        assert abs(gain_db - 12.0) < 1.0, f"EQ boost got {gain_db:.2f} dB (target 12)"

    def test_fx02_eq_flat(self):
        fx = dsp.ParametricEQ(SR, 2)
        # all gains 0 -> approximately unity
        fx.prepare(8192)
        x = self._stereo(dsp.osc_sine(1000.0, 16384, SR))
        y = fx.process(x)
        gain_db = 20 * math.log10(np.abs(y).max() / np.abs(x).max())
        assert abs(gain_db) < 0.5, f"flat EQ got {gain_db:.2f} dB"

    def test_fx03_compressor_static_curve(self):
        fx = dsp.Compressor(SR, 2)
        fx.set_param("threshold", -20.0)
        fx.set_param("ratio", 4.0)
        fx.set_param("attack", 0.1)
        fx.set_param("release", 100.0)
        fx.set_param("makeup", 0.0)
        # input well above threshold: output should be reduced
        x = self._stereo(np.ones(8192, dtype=np.float32) * 0.5)  # ~-6 dB
        y = fx.process(x)
        # steady-state: input -6dB -> above -20 threshold -> gain reduction
        in_db = 20 * math.log10(0.5)
        expected_out_db = -20 + (in_db - (-20)) / 4.0
        actual_out_db = 20 * math.log10(np.abs(y[:, -1024:]).max())
        assert abs(actual_out_db - expected_out_db) < 1.5, \
            f"compressor: in {in_db:.2f} -> expected {expected_out_db:.2f}, got {actual_out_db:.2f}"

    def test_fx04_limiter_sample_peak(self):
        fx = dsp.Limiter(SR, 2)
        fx.set_param("ceiling", -1.0)
        fx.set_param("threshold", -3.0)
        fx.set_param("lookahead", 2.0)
        fx.prepare(8192)
        x = self._stereo(np.ones(8192, dtype=np.float32) * 0.9)
        y = fx.process(x)
        ceil = db_to_gain(-1.0)
        # no sample exceeds ceiling by more than 0.1 dB
        assert np.abs(y).max() <= ceil * 10 ** (0.1 / 20), \
            f"limiter exceeded ceiling: {np.abs(y).max()} > {ceil}"

    def test_fx05_gate_silence(self):
        fx = dsp.Gate(SR, 2)
        fx.set_param("threshold", -30.0)
        fx.set_param("range", 60.0)
        x = self._stereo(np.zeros(8192, dtype=np.float32) + 0.001)
        y = fx.process(x)
        assert np.abs(y).max() < 0.01, "gate did not close on silence"

    def test_fx06_delay_impulse_position(self):
        fx = dsp.Delay(SR, 2, bpm=120.0)
        fx.set_param("time_ms", 100.0)
        fx.set_param("sync", 0.0)
        fx.set_param("feedback", 0.0)
        fx.set_param("mix", 1.0)
        x = np.zeros((2, 8192), dtype=np.float32)
        x[:, 0] = 1.0
        y = fx.process(x)
        # impulse should appear at sample ~ 0.1s = 4800
        delay_samples = int(0.1 * SR)
        peak_idx = int(np.argmax(np.abs(y[0])))
        # allow ±3 samples
        assert abs(peak_idx - delay_samples) <= 3, \
            f"delay impulse at {peak_idx}, expected {delay_samples}"

    def test_fx07_reverb_tail_finite(self):
        fx = dsp.Reverb(SR, 2)
        fx.set_param("decay", 0.5)
        fx.set_param("mix", 1.0)
        x = np.zeros((2, SR), dtype=np.float32)
        x[:, 0] = 1.0
        y = fx.process(x)
        assert np.all(np.isfinite(y))
        # after decay + tail samples, output should be near zero
        tail = fx.tail_samples()
        assert tail > 0
        # render longer than tail and check it decays
        long = np.zeros((2, int(SR * 2)), dtype=np.float32)
        long[:, 0] = 1.0
        y2 = fx.process(long)
        end_energy = np.abs(y2[:, -1024:]).max()
        start_energy = np.abs(y2[:, :1024]).max()
        assert end_energy < start_energy * 0.1, "reverb did not decay"

    def test_fx08_saturator_transfer(self):
        fx = dsp.Saturator(SR, 2)
        fx.set_param("drive", 0.0)   # unity
        fx.set_param("output", 0.0)
        x = self._stereo(dsp.osc_sine(440, 4096, SR) * 0.3)
        y = fx.process(x)
        # tanh(0.3*x) ~ 0.3*x for small x
        assert abs(np.abs(y).max() - np.abs(x).max()) / np.abs(x).max() < 0.05

    def test_fx09_chorus_modulation(self):
        fx = dsp.ModulationDelay(SR, 2)
        fx.set_param("rate", 2.0)
        fx.set_param("depth", 0.5)
        fx.set_param("delay", 15.0)
        fx.set_param("mix", 0.5)
        x = self._stereo(dsp.osc_sine(440, SR, SR))
        y = fx.process(x)
        assert np.all(np.isfinite(y))
        assert y.std() > 0.01

    def test_fx10_filter_sweep(self):
        fx = dsp.FilterEffect(SR, 2)
        fx.set_param("cutoff", 200.0)
        fx.set_param("mode", 0)  # LP
        x = self._stereo(dsp.osc_sine(5000, 4096, SR))
        y = fx.process(x)
        assert np.abs(y).max() < np.abs(x).max() * 0.5

    def test_fx11_meter_metrics(self):
        fx = dsp.MeterAnalyzer(SR, 2)
        x = self._stereo(dsp.osc_sine(1000, 8192, SR) * 0.5)
        fx.process(x)
        m = fx.metrics()
        assert "fft_magnitude" in m
        assert abs(m["peak_dbfs"] - (-6.0206)) < 0.5, f"peak {m['peak_dbfs']}"
