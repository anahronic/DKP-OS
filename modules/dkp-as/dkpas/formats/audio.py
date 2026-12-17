# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audio file I/O — WAV/AIFF/FLAC/OGG/MP3/RF64 via libsndfile (soundfile),
plus a small owned WAV writer for raw-PCM control and a defensive sniff
helper that detects format by header (never by extension).

All reads validate size/channels/sample-rate against bounds (THREAT_MODEL:
malformed/oversized audio). Output is float32, planar (channels, frames).
"""

from __future__ import annotations

import io
import os
import struct
import wave
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
import soundfile as sf

from ..util import require_sample_rate, sha256_file

MAX_CHANNELS = 8
MAX_FRAMES = 1 << 32     # ~ 24 hours mono at 192 kHz
MAX_FILE_BYTES = 1 << 34  # 16 GiB


@dataclass
class AudioData:
    """Planar float32 audio: shape (channels, frames), sample_rate."""
    samples: np.ndarray
    sample_rate: int
    channels: int
    frames: int
    bit_depth: int = 0     # 0 = float32 source; 16/24/32 = integer source depth
    format: str = ""
    source_path: Optional[str] = None

    def __post_init__(self) -> None:
        if self.samples.ndim != 2:
            raise ValueError("samples must be 2D (channels, frames)")
        if self.samples.dtype != np.float32:
            self.samples = self.samples.astype(np.float32)
        if self.channels < 1 or self.channels > MAX_CHANNELS:
            raise ValueError(f"bad channels: {self.channels}")
        if self.frames < 0 or self.frames > MAX_FRAMES:
            raise ValueError(f"bad frames: {self.frames}")
        if self.samples.shape != (self.channels, self.frames):
            # allow mismatch to surface as error
            raise ValueError(f"shape mismatch: {self.samples.shape} vs ({self.channels},{self.frames})")
        require_sample_rate(self.sample_rate)

    @property
    def duration_seconds(self) -> float:
        return self.frames / self.sample_rate

    def to_mono(self) -> np.ndarray:
        return self.samples.mean(axis=0)


def sniff_format(path: str) -> str:
    """Detect format by header magic, not extension."""
    with open(path, "rb") as f:
        head = f.read(64)
    if len(head) < 4:
        raise ValueError("file too small")
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "WAV"
    if head[:4] == b"RF64" and head[8:12] == b"WAVE":
        return "RF64"
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return "AIFF"
    if head[:4] == b"fLaC":
        return "FLAC"
    if head[:4] == b"OggS":
        return "OGG"
    if head[:3] == b"ID3" or (head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xfa")):
        return "MP3"
    raise ValueError(f"unknown audio format (magic={head[:8]!r})")


def supported_formats() -> dict:
    return dict(sf.available_formats())


def read_audio(path: str, max_frames: int = MAX_FRAMES) -> AudioData:
    """Read an audio file into planar float32. Bounded and validated."""
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    size = os.path.getsize(path)
    if size > MAX_FILE_BYTES:
        raise ValueError(f"file too large: {size} bytes")
    fmt = sniff_format(path)
    info = sf.info(path)
    if info.frames > max_frames:
        raise ValueError(f"file too long: {info.frames} > {max_frames}")
    if info.channels < 1 or info.channels > MAX_CHANNELS:
        raise ValueError(f"bad channels: {info.channels}")
    # soundfile reads interleaved float64; convert to planar float32
    data, sr = sf.read(path, always_2d=True, dtype="float32", frames=info.frames,
                       fill_value=0.0)
    # data shape (frames, channels)
    planar = np.ascontiguousarray(data.T)  # (channels, frames)
    channels = planar.shape[0]
    frames = planar.shape[1]
    bd = {"PCM_16": 16, "PCM_24": 24, "PCM_32": 32, "PCM_U8": 8,
          "FLOAT": 0, "DOUBLE": 0, "ALAC_16": 16, "ALAC_20": 20,
          "ALAC_24": 24, "ALAC_32": 32, "MPEG_LAYER_III": 0,
          "VORBIS": 0, "OPUS": 0, "FLAC": 0}.get(str(info.subtype), 0)
    return AudioData(samples=planar, sample_rate=int(sr), channels=int(channels),
                     frames=int(frames), bit_depth=bd, format=fmt, source_path=path)


def write_audio(path: str, data: AudioData, bit_depth: int = 24,
                format: Optional[str] = None, overwrite: bool = False) -> None:
    """Write planar float32 to an audio file. Atomic via temp+rename."""
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(f"refuse to overwrite without confirmation: {path}")
    if data.samples.ndim != 2:
        raise ValueError("samples must be planar 2D")
    fmt = format or os.path.splitext(path)[1].lstrip(".").upper() or "WAV"
    fmt = {"WAV": "WAV", "WAVE": "WAV", "AIFF": "AIFF", "AIF": "AIFF",
           "FLAC": "FLAC", "OGG": "OGG", "MP3": "MP3", "RF64": "RF64"}.get(fmt, "WAV")
    if fmt not in supported_formats():
        raise ValueError(f"unsupported format: {fmt}")
    # subtype
    if bit_depth == 0:
        subtype = "FLOAT"
    elif bit_depth == 16:
        subtype = "PCM_16"
    elif bit_depth == 24:
        subtype = "PCM_24"
    elif bit_depth == 32:
        subtype = "FLOAT" if fmt in ("WAV", "RF64", "WAVEX") else "PCM_32"
    else:
        raise ValueError(f"bad bit_depth: {bit_depth}")
    if fmt == "FLAC" and subtype == "FLOAT":
        subtype = "PCM_24"
    # interleaved
    inter = np.ascontiguousarray(data.samples.T)
    tmp = path + ".tmp"
    with sf.SoundFile(tmp, mode="w", samplerate=data.sample_rate,
                      channels=data.channels, subtype=subtype, format=fmt) as f:
        f.write(inter)
        f.flush()
    os.replace(tmp, path)


def read_audio_bytes(data: bytes, fmt_hint: Optional[str] = None) -> AudioData:
    """Read audio from an in-memory byte blob (libsndfile virtual IO)."""
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"audio too large: {len(data)} bytes")
    bio = io.BytesIO(data)
    info = sf.info(bio)
    # DKP OS (D2): the same bounds as read_audio — the header is checked before decoding
    if info.frames > MAX_FRAMES:
        raise ValueError(f"audio too long: {info.frames} > {MAX_FRAMES}")
    if info.channels < 1 or info.channels > MAX_CHANNELS:
        raise ValueError(f"bad channels: {info.channels}")
    bio.seek(0)
    arr, sr = sf.read(bio, always_2d=True, dtype="float32")
    planar = np.ascontiguousarray(arr.T)
    return AudioData(samples=planar, sample_rate=int(sr), channels=planar.shape[0],
                     frames=planar.shape[1], bit_depth=0, format=fmt_hint or "WAV")


# --------------------------------------------------------------------------
# Owned minimal WAV writer (used for raw recording path / deterministic
# test fixtures; bypasses libsndfile to give full control over the bytes)
# --------------------------------------------------------------------------

def write_wav_pcm16_raw(path: str, samples_interleaved: np.ndarray, sr: int,
                        channels: int, overwrite: bool = False) -> None:
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(path)
    arr = np.clip(samples_interleaved, -1.0, 1.0)
    pcm = (arr * 32767.0).astype("<i2")
    with wave.open(path, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def write_wav_pcm24_raw(path: str, samples_interleaved: np.ndarray, sr: int,
                        channels: int, overwrite: bool = False) -> None:
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(path)
    arr = np.clip(samples_interleaved, -1.0, 1.0)
    # 24-bit signed little-endian
    v = (arr * 8388607.0).astype(np.int32)
    bytes24 = v.astype("<i4").tobytes()
    # strip the high byte of each int32 -> keep 3 low bytes
    arr32 = v.astype("<i4").view(np.uint8).reshape(-1, 4)[:, :3]
    pcm = np.ascontiguousarray(arr32).tobytes()
    # build WAV header manually
    data = pcm
    byte_rate = sr * channels * 3
    block_align = channels * 3
    header = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
    header += b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, sr, byte_rate, block_align, 24)
    header += b"data" + struct.pack("<I", len(data))
    with open(path, "wb") as f:
        f.write(header)
        f.write(data)


def audio_file_sha256(path: str) -> str:
    return sha256_file(path)


__all__ = [
    "AudioData", "MAX_CHANNELS", "MAX_FRAMES", "MAX_FILE_BYTES",
    "sniff_format", "supported_formats", "read_audio", "write_audio",
    "read_audio_bytes", "write_wav_pcm16_raw", "write_wav_pcm24_raw",
    "audio_file_sha256",
]
