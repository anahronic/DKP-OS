# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restoration tests — de-hum, de-click, denoise, DC, bypass (AT-23)."""
import os
import math
import numpy as np
import pytest

from dkpas.restoration import (
    STFTConfig, stft, istft, spectrogram, RestorationChain, restore_audio,
)
from dkpas.formats import AudioData, read_audio

FIX = os.path.join(os.path.dirname(__file__), "..", "fixtures")


def _load(name):
    return read_audio(os.path.join(FIX, name))


class TestSTFTRoundtrip:
    def test_reconstruction_low_error(self):
        # AT-23: bypass reconstruction RMS error <= -90 dBFS for normalized finite signal
        # away from documented edges (the first/last fft/2 samples have partial overlap).
        sr = 48000
        x = (np.sin(2 * np.pi * 440 * np.arange(sr) / sr) * 0.5).astype(np.float32)
        cfg = STFTConfig(fft_size=2048, hop=512, sample_rate=sr)
        mag, phase = stft(x, cfg)
        y = istft(mag, phase, cfg, len(x))
        # trim edges where overlap is incomplete
        trim = cfg.fft_size
        n = min(len(x) - trim, len(y) - trim)
        rms_err = float(np.sqrt(np.mean((x[trim:trim + n] - y[trim:trim + n]) ** 2)))
        db_err = 20 * math.log10(max(rms_err, 1e-12))
        assert db_err < -90, f"STFT bypass reconstruction error {db_err:.1f} dBFS"


class TestDeHum:
    def test_hum_attenuation(self):
        ad = _load("hum_50hz_48k_2s.wav")
        cfg = STFTConfig(fft_size=8192, hop=2048, sample_rate=ad.sample_rate)
        chain = RestorationChain(ad.samples[0], ad.sample_rate, cfg)
        before_50 = _bin_energy(chain.source, ad.sample_rate, 50.0)
        chain.de_hum(fundamental_hz=50.0, harmonics=10, attenuation_db=-24.0)
        after_50 = _bin_energy(chain.source, ad.sample_rate, 50.0)
        reduction_db = 20 * math.log10(before_50 / max(after_50, 1e-12))
        assert reduction_db >= 15, f"hum reduction only {reduction_db:.1f} dB"

    def test_adjacent_band_preserved(self):
        ad = _load("hum_50hz_48k_2s.wav")
        cfg = STFTConfig(fft_size=8192, hop=2048, sample_rate=ad.sample_rate)
        chain = RestorationChain(ad.samples[0], ad.sample_rate, cfg)
        # 875 Hz is above the highest fixture harmonic (500 Hz) -> no notch there
        before = _bin_energy(chain.source, ad.sample_rate, 875.0)
        chain.de_hum(fundamental_hz=50.0, harmonics=10, attenuation_db=-24.0)
        after = _bin_energy(chain.source, ad.sample_rate, 875.0)
        ratio_db = 20 * math.log10(after / max(before, 1e-12))
        assert abs(ratio_db) < 3.0


class TestDeClick:
    def test_click_reduction(self):
        ad = _load("clicks_48k_2s.wav")
        chain = RestorationChain(ad.samples[0], ad.sample_rate)
        before_peak = float(np.abs(chain.source).max())
        chain.de_click(threshold_db=-12.0, interpolation_window=64)
        after_peak = float(np.abs(chain.source).max())
        reduction_db = 20 * math.log10(before_peak / max(after_peak, 1e-9))
        assert reduction_db >= 6, f"de-click reduction only {reduction_db:.1f} dB"


class TestDenoise:
    def test_snr_improvement(self):
        sr = 48000
        n = sr * 2
        rng = np.random.default_rng(123)
        signal = np.sin(2 * np.pi * 440 * np.arange(n) / sr) * 0.3
        noise = rng.uniform(-1, 1, n) * 0.1
        # noise-only intro (first 0.3s) for clean profile capture
        x = noise.copy()
        x[int(0.3 * sr):] += signal[int(0.3 * sr):]
        x = x.astype(np.float32)
        cfg = STFTConfig(fft_size=8192, hop=2048, sample_rate=sr)
        chain = RestorationChain(x, sr, cfg)
        prof = chain.capture_noise_profile(0, int(0.3 * sr))
        chain.denoise(prof, attenuation_db=-18.0)
        def band_db(sig, f_lo, f_hi):
            sp = np.abs(np.fft.rfft(sig))
            freqs = np.fft.rfftfreq(len(sig), 1 / sr)
            sel = (freqs >= f_lo) & (freqs <= f_hi)
            return 20 * math.log10(max(float(np.sqrt(np.sum(sp[sel] ** 2))), 1e-12))
        sig_before = band_db(x, 430, 450)
        sig_after = band_db(chain.source, 430, 450)
        noise_before = band_db(x, 1000, 3000)
        noise_after = band_db(chain.source, 1000, 3000)
        snr_before = sig_before - noise_before
        snr_after = sig_after - noise_after
        assert snr_after - snr_before >= 3, f"SNR improvement only {snr_after - snr_before:.1f} dB"


class TestDC:
    def test_dc_removed(self):
        sr = 48000
        x = np.ones(sr, dtype=np.float32) * 0.3 + np.sin(2 * np.pi * 440 * np.arange(sr) / sr) * 0.2
        chain = RestorationChain(x, sr)
        assert abs(chain.source.mean()) > 0.2
        chain.remove_dc()
        assert abs(chain.source.mean()) < 1e-3


class TestNonDestructive:
    def test_source_unchanged(self):
        ad = _load("white_noise_48k_2s.wav")
        original = ad.samples[0].copy()
        chain = RestorationChain(ad.samples[0], ad.sample_rate)
        chain.de_hum(fundamental_hz=50.0)
        chain.de_click()
        # the AudioData we read from is unaffected by the chain (chain works on its own copy)
        assert np.array_equal(ad.samples[0], original)


class TestSpectralSelection:
    def test_attenuate_region(self):
        sr = 48000
        n = sr
        x = np.sin(2 * np.pi * 1000 * np.arange(n) / sr).astype(np.float32)
        chain = RestorationChain(x, sr)
        before_1k = _bin_energy(chain.source, sr, 1000.0)
        chain.attenuate_selection(t0=0.1, t1=0.5, f0=800, f1=1200, attenuation_db=-24.0)
        after_1k = _bin_energy(chain.source, sr, 1000.0)
        # within the selected time range, 1k should be attenuated
        # but we measure whole-signal energy so the reduction is partial
        assert after_1k < before_1k


def _bin_energy(x, sr, freq, halfwidth=20.0):
    sp = np.abs(np.fft.rfft(x))
    freqs = np.fft.rfftfreq(len(x), 1 / sr)
    sel = (freqs >= freq - halfwidth) & (freqs <= freq + halfwidth)
    return float(np.sqrt(np.sum(sp[sel] ** 2)))
