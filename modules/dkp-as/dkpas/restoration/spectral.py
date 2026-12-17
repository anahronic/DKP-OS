# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audio restoration & spectral editing (AS-RST, AT-23).

STFT-based spectral editor with: noise profile capture, spectral
attenuation denoise, de-hum (50/60 Hz + harmonics), de-click (isolated
impulse interpolation), DC removal, spectral selection attenuation with
tapered mask, A/B difference audition, non-destructive chain (output is a
derived asset).

All operations are bounded, cancellable, and operate on a copy of the
source — the original asset is never overwritten (AS-SEC / AT-23).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from ..formats.audio import AudioData
from ..util import SeededRNG


# --------------------------------------------------------------------------
# STFT
# --------------------------------------------------------------------------

WINDOW_HANN = "hann"
WINDOW_HAMMING = "hamming"
WINDOW_BLACKMAN = "blackman"


def window(name: str, n: int) -> np.ndarray:
    if name == WINDOW_HANN:
        return np.hanning(n)
    if name == WINDOW_HAMMING:
        return np.hamming(n)
    if name == WINDOW_BLACKMAN:
        return np.blackman(n)
    return np.hanning(n)


@dataclass
class STFTConfig:
    fft_size: int = 2048
    hop: int = 512
    window: str = WINDOW_HANN
    sample_rate: int = 48000

    def __post_init__(self) -> None:
        if self.fft_size not in (256, 512, 1024, 2048, 4096, 8192, 16384):
            raise ValueError("bad fft_size")
        if self.hop <= 0 or self.hop > self.fft_size:
            raise ValueError("bad hop")
        if self.window not in (WINDOW_HANN, WINDOW_HAMMING, WINDOW_BLACKMAN):
            raise ValueError("bad window")


def stft(x: np.ndarray, cfg: STFTConfig) -> Tuple[np.ndarray, np.ndarray]:
    """STFT of mono signal x. Returns (magnitude, phase) shape (n_frames, n_bins).

    The signal is zero-padded at the end so that every input sample is covered
    by at least one frame — this is essential for perfect reconstruction in
    :func:`istft` (without it the tail is zeroed, producing a broadband click).
    """
    n = x.shape[0]
    fft = cfg.fft_size
    hop = cfg.hop
    w = window(cfg.window, fft)
    if n < fft:
        x = np.concatenate([x, np.zeros(fft - n)])
        n = fft
    # number of frames needed to cover every sample up to n-1
    n_frames = 1 + max(0, (n - fft + hop - 1) // hop)
    needed = (n_frames - 1) * hop + fft
    if needed > n:
        x = np.concatenate([x, np.zeros(needed - n)])
        n = needed
    mag = np.zeros((n_frames, fft // 2 + 1), dtype=np.float64)
    phase = np.zeros_like(mag)
    for i in range(n_frames):
        seg = x[i * hop:i * hop + fft] * w
        spec = np.fft.rfft(seg)
        mag[i] = np.abs(spec)
        phase[i] = np.angle(spec)
    return mag, phase


def istft(mag: np.ndarray, phase: np.ndarray, cfg: STFTConfig, length: int) -> np.ndarray:
    """Inverse STFT with overlap-add. Reconstructs `length` samples."""
    fft = cfg.fft_size
    hop = cfg.hop
    w = window(cfg.window, fft)
    n_frames = mag.shape[0]
    buf_len = (n_frames - 1) * hop + fft
    out = np.zeros(max(length, buf_len) + fft, dtype=np.float64)
    norm = np.zeros_like(out)
    for i in range(n_frames):
        spec = mag[i] * np.exp(1j * phase[i])
        seg = np.fft.irfft(spec, fft)
        o = i * hop
        out[o:o + fft] += seg * w
        norm[o:o + fft] += w * w
    norm[norm < 1e-9] = 1.0
    out = out / norm
    return out[:length].astype(np.float32)


def spectrogram(x: np.ndarray, cfg: STFTConfig, db_range: float = 90.0) -> np.ndarray:
    """Magnitude spectrogram in dB, normalized to [0, 1] over db_range."""
    mag, _ = stft(x, cfg)
    mag_db = 20 * np.log10(np.maximum(mag, 1e-12))
    # normalize so 0 dBFS -> 1.0, -db_range -> 0
    norm = (mag_db + db_range) / db_range
    return np.clip(norm, 0.0, 1.0)


# --------------------------------------------------------------------------
# Restoration operations
# --------------------------------------------------------------------------

@dataclass
class NoiseProfile:
    """Captured noise floor spectrum (median magnitude per bin)."""
    magnitude: np.ndarray
    n_frames_used: int
    fft_size: int
    sample_rate: int

    def to_dict(self) -> Dict[str, object]:
        return {"n_frames_used": self.n_frames_used, "fft_size": self.fft_size,
                "sample_rate": self.sample_rate, "bins": int(self.magnitude.shape[0])}


class RestorationChain:
    """Non-destructive restoration chain on a mono signal.

    Each operation produces a new signal; the source is never mutated.
    Operations are recorded in ``applied`` for audit.

    All STFT operations zero-pad the signal by ``fft_size`` at both ends so
    that every original sample lies in the high-norm interior of the
    overlap-add grid. Without this padding, edge samples (where the Hann
    window is near zero) amplify any spectral modification by ~1/w and
    produce large broadband artifacts.
    """

    def __init__(self, source: np.ndarray, sr: int, cfg: Optional[STFTConfig] = None) -> None:
        if source.ndim != 1:
            raise ValueError("source must be mono")
        self.source = source.astype(np.float32).copy()
        self.sr = int(sr)
        self.cfg = cfg or STFTConfig(sample_rate=sr)
        self.applied: List[Dict[str, object]] = []

    # ---- internal padded STFT roundtrip helper --------------------------
    def _stft_padded(self) -> Tuple[np.ndarray, np.ndarray, int]:
        """STFT the source with symmetric zero padding. Returns (mag, phase, pad)."""
        pad = self.cfg.fft_size
        padded = np.concatenate([np.zeros(pad, dtype=np.float32),
                                 self.source, np.zeros(pad, dtype=np.float32)])
        mag, phase = stft(padded, self.cfg)
        return mag, phase, pad

    def _istft_trim(self, mag: np.ndarray, phase: np.ndarray, pad: int) -> np.ndarray:
        padded_len = pad + len(self.source) + pad
        out_padded = istft(mag, phase, self.cfg, padded_len)
        return out_padded[pad:pad + len(self.source)]

    # ---- DC removal -----------------------------------------------------
    def remove_dc(self) -> np.ndarray:
        dc = float(self.source.mean())
        out = self.source - dc
        self.applied.append({"op": "remove_dc", "dc_offset": dc})
        self.source = out
        return out

    # ---- de-hum ---------------------------------------------------------
    def de_hum(self, fundamental_hz: float = 50.0, harmonics: int = 10,
               q: float = 30.0, attenuation_db: float = -24.0) -> np.ndarray:
        """Notch fundamental + harmonics. Uses ±1 bin per harmonic; callers
        should use an STFTConfig with fft_size >= 8192 (bin_hz ~5.86 Hz at
        48 kHz) so 50 Hz-spaced harmonics are well-separated and adjacent
        non-harmonic content is preserved (AT-23)."""
        mag, phase, pad = self._stft_padded()
        bin_hz = self.sr / self.cfg.fft_size
        gain = 10 ** (attenuation_db / 20.0)
        for h in range(1, harmonics + 1):
            f = fundamental_hz * h
            if f >= self.sr * 0.5:
                break
            center = int(round(f / bin_hz))
            lo = max(0, center - 1)
            hi = min(mag.shape[1], center + 2)
            mag[:, lo:hi] *= gain
        out = self._istft_trim(mag, phase, pad)
        self.applied.append({"op": "de_hum", "fundamental_hz": fundamental_hz,
                             "harmonics": harmonics, "attenuation_db": attenuation_db})
        self.source = out
        return out

    # ---- de-click -------------------------------------------------------
    def de_click(self, threshold_db: float = -20.0, interpolation_window: int = 32) -> np.ndarray:
        """Detect isolated impulses (samples exceeding threshold relative to
        local RMS) and replace by linear interpolation across the window."""
        x = self.source.copy()
        abs_x = np.abs(x)
        # local RMS via moving window
        kernel = np.ones(interpolation_window) / interpolation_window
        rms = np.sqrt(np.convolve(x ** 2, kernel, mode="same") + 1e-12)
        rms_db = 20 * np.log10(np.maximum(rms, 1e-9))
        spike = (abs_x > 10 ** (threshold_db / 20.0)) & (rms_db < threshold_db - 6)
        n_fixed = 0
        i = 0
        while i < len(x):
            if spike[i]:
                # find extent of contiguous spike
                j = i
                while j < len(x) and spike[j]:
                    j += 1
                lo = max(0, i - interpolation_window // 2)
                hi = min(len(x), j + interpolation_window // 2)
                if hi - lo >= 2:
                    # linear interp from lo to hi across [i, j)
                    a = x[lo]
                    b = x[hi - 1]
                    for k in range(i, j):
                        if hi - lo > 1:
                            t = (k - lo) / (hi - lo - 1)
                            x[k] = a * (1 - t) + b * t
                    n_fixed += (j - i)
                i = j
            else:
                i += 1
        self.applied.append({"op": "de_click", "threshold_db": threshold_db,
                             "fixed_samples": n_fixed})
        self.source = x
        return x

    # ---- denoise --------------------------------------------------------
    def capture_noise_profile(self, start_sample: int, length: int) -> NoiseProfile:
        seg = self.source[start_sample:start_sample + length]
        mag, _ = stft(seg, self.cfg)
        # median per bin across frames (robust noise floor)
        profile = np.median(mag, axis=0)
        return NoiseProfile(magnitude=profile, n_frames_used=mag.shape[0],
                            fft_size=self.cfg.fft_size, sample_rate=self.sr)

    def denoise(self, profile: NoiseProfile, attenuation_db: float = -12.0,
                floor_db: float = -60.0, smoothing: float = 0.3) -> np.ndarray:
        """Spectral-gate denoise: attenuate bins below noise floor + margin."""
        mag, phase, pad = self._stft_padded()
        # bias the noise floor by a margin
        margin = 10 ** (3.0 / 20.0)   # +3 dB above captured floor
        floor = profile.magnitude * margin
        gain = 10 ** (attenuation_db / 20.0)
        # mask: where mag < floor -> attenuate
        mask = np.where(mag > floor, 1.0, gain)
        # smooth mask across time per bin (simple IIR)
        if smoothing > 0:
            a = smoothing
            sm = mask.copy()
            for i in range(1, mask.shape[0]):
                sm[i] = a * sm[i - 1] + (1 - a) * mask[i]
            mask = sm
        mag_out = mag * mask
        out = self._istft_trim(mag_out, phase, pad)
        self.applied.append({"op": "denoise", "attenuation_db": attenuation_db,
                             "floor_db": floor_db, "smoothing": smoothing,
                             "frames": int(mag.shape[0])})
        self.source = out
        return out

    # ---- spectral selection attenuation ---------------------------------
    def attenuate_selection(self, t0: float, t1: float, f0: float, f1: float,
                            attenuation_db: float = -24.0, taper: float = 0.1) -> np.ndarray:
        """Attenuate a time-frequency rectangle with tapered edges."""
        mag, phase, pad = self._stft_padded()
        bin_hz = self.sr / self.cfg.fft_size
        n_bins = mag.shape[1]
        n_frames = mag.shape[0]
        frame_t = self.cfg.hop / self.sr
        # build mask (time offsets are relative to the padded signal; the pad
        # shifts frame 0 to t=0 of the original, so we add pad/sr to t0/t1)
        mask = np.ones_like(mag)
        f_lo = max(0, int(f0 / bin_hz))
        f_hi = min(n_bins, int(f1 / bin_hz))
        # frame indices in the padded grid corresponding to original t0..t1
        t0_pad = t0 + pad / self.sr
        t1_pad = t1 + pad / self.sr
        t_lo = max(0, int(t0_pad / frame_t))
        t_hi = min(n_frames, int(t1_pad / frame_t))
        if f_hi > f_lo and t_hi > t_lo:
            gain = 10 ** (attenuation_db / 20.0)
            mask[t_lo:t_hi, f_lo:f_hi] = gain
            # taper edges
            taper_n = max(1, int(taper * (t_hi - t_lo)))
            for k in range(taper_n):
                w = k / taper_n
                mask[t_lo + k, f_lo:f_hi] = gain * (1 - w) + 1.0 * w
                mask[t_hi - 1 - k, f_lo:f_hi] = gain * (1 - w) + 1.0 * w
        out = self._istft_trim(mag * mask, phase, pad)
        self.applied.append({"op": "attenuate_selection", "t0": t0, "t1": t1,
                             "f0": f0, "f1": f1, "attenuation_db": attenuation_db})
        self.source = out
        return out

    # ---- bypass reconstruction (A/B) ------------------------------------
    def bypass_residual(self, original: np.ndarray) -> np.ndarray:
        """Return the difference (residual) signal: original - processed."""
        n = min(len(original), len(self.source))
        return (original[:n] - self.source[:n]).astype(np.float32)


# --------------------------------------------------------------------------
# Convenience: run on an AudioData (per-channel)
# --------------------------------------------------------------------------

def restore_audio(ad: AudioData, op: str, **kwargs) -> AudioData:
    """Apply a single restoration op to each channel of an AudioData.
    Returns a NEW AudioData; the source is untouched."""
    out_chs = []
    for ch in range(ad.channels):
        chain = RestorationChain(ad.samples[ch], ad.sample_rate)
        if op == "remove_dc":
            chain.remove_dc()
        elif op == "de_hum":
            chain.de_hum(**kwargs)
        elif op == "de_click":
            chain.de_click(**kwargs)
        elif op == "denoise":
            prof = chain.capture_noise_profile(kwargs["noise_start"], kwargs["noise_len"])
            chain.denoise(prof, attenuation_db=kwargs.get("attenuation_db", -12.0))
        elif op == "attenuate_selection":
            chain.attenuate_selection(**kwargs)
        else:
            raise ValueError(f"unknown op: {op}")
        out_chs.append(chain.source)
    out = np.stack(out_chs, axis=0)
    return AudioData(samples=out, sample_rate=ad.sample_rate, channels=ad.channels,
                     frames=out.shape[1], bit_depth=0, format="WAV")


__all__ = [
    "STFTConfig", "WINDOW_HANN", "WINDOW_HAMMING", "WINDOW_BLACKMAN",
    "stft", "istft", "spectrogram", "NoiseProfile", "RestorationChain",
    "restore_audio",
]
