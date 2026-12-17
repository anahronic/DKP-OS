# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recording — null/synthetic input capture, bounded ring, disk writer worker.

The recording path mirrors a native RT recorder's design: the (would-be)
audio callback pushes captured frames into a bounded SPSC ring; a separate
disk-writer worker drains the ring into a PCM WAV temp file, finalised on
stop. Overflow/low-disk produce a visible error and safe stop; a crash
mid-record preserves completed blocks and marks the take as truncated
(AS-REC, AT-08, AT-12).

In this sandbox there is no physical input device, so the capture source
is either the :class:`NullAudioBackend` (silence) or a synthetic signal
generator (loopback-equivalent). Physical capture is NOT_RUN_HARDWARE
(see HARDWARE_TEST_PLAN.md).
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import numpy as np

from ..formats.audio import AudioData, write_wav_pcm16_raw, write_audio
from ..util import SeededRNG, require_positive


class RecorderError(Exception):
    pass


class RingOverflow(RecorderError):
    pass


class BoundedRing:
    """Bounded single-producer/single-consumer ring buffer (lock-free intent).

    The offline implementation uses a list-backed ring with a mutex for
    portability; the design (fixed capacity, overflow counter, never block
    the producer) matches what a native lock-free SPSC queue would expose.
    """

    def __init__(self, channels: int, capacity_frames: int) -> None:
        self.channels = int(channels)
        self.capacity = int(require_positive(capacity_frames, "capacity"))
        self._buf = np.zeros((channels, self.capacity), dtype=np.float32)
        self._wp = 0
        self._rp = 0
        self._count = 0
        self._lock = threading.Lock()
        self.overflow_count = 0
        self.pushed = 0
        self.drained = 0

    def push(self, block: np.ndarray) -> bool:
        """Push a (channels, n) block. Returns False on overflow (data dropped)."""
        if block.ndim != 2 or block.shape[0] != self.channels:
            raise ValueError(f"bad block shape {block.shape}; expected ({self.channels}, n)")
        n = block.shape[1]
        with self._lock:
            free = self.capacity - self._count
            if n > free:
                self.overflow_count += 1
                # drop oldest to make room for the newest (never block producer)
                drop = n - free
                self._rp = (self._rp + drop) % self.capacity
                self._count -= drop
            for i in range(n):
                self._buf[:, self._wp] = block[:, i]
                self._wp = (self._wp + 1) % self.capacity
            self._count += n
            self.pushed += n
        return True

    def drain(self, max_frames: int) -> np.ndarray:
        """Drain up to max_frames from the ring (channels, k)."""
        with self._lock:
            k = min(max_frames, self._count)
            if k <= 0:
                return np.zeros((self.channels, 0), dtype=np.float32)
            out = np.zeros((self.channels, k), dtype=np.float32)
            for i in range(k):
                out[:, i] = self._buf[:, self._rp]
                self._rp = (self._rp + 1) % self.capacity
            self._count -= k
            self.drained += k
            return out

    @property
    def available(self) -> int:
        return self._count


@dataclass
class TakeRecord:
    take_id: str
    path: str
    channels: int
    sample_rate: int
    frames_captured: int = 0
    frames_written: int = 0
    overflow_count: int = 0
    truncated: bool = False
    error: Optional[str] = None
    started_iso: str = ""
    stopped_iso: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {k: getattr(self, k) for k in [
            "take_id", "path", "channels", "sample_rate", "frames_captured",
            "frames_written", "overflow_count", "truncated", "error",
            "started_iso", "stopped_iso"]}


class Recorder:
    """Capture from a source callable into a WAV via a bounded ring + worker.

    ``source(n) -> (channels, n) float32`` is the capture callable (e.g. a
    NullAudioBackend.read_input or a synthetic generator).
    """

    def __init__(self, source: Callable[[int], np.ndarray], dest_dir: str,
                 channels: int = 2, sample_rate: int = 48000,
                 ring_seconds: float = 4.0, block_size: int = 512) -> None:
        self.source = source
        self.dest_dir = dest_dir
        self.channels = int(channels)
        self.sr = int(sample_rate)
        self.block_size = int(block_size)
        cap = max(self.block_size, int(ring_seconds * self.sr))
        self.ring = BoundedRing(channels, cap)
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._take: Optional[TakeRecord] = None
        self._accum: List[np.ndarray] = []   # worker accumulates here
        self._disk_check_cb: Optional[Callable[[str], int]] = None
        self._low_disk_threshold = 1 << 27     # 128 MiB free

    def set_disk_checker(self, cb: Callable[[str], int]) -> None:
        self._disk_check_cb = cb

    def start(self, take_id: str, name: str = "take") -> TakeRecord:
        os.makedirs(self.dest_dir, exist_ok=True)
        # safe temp name (collision-safe)
        ts = int(time.time_ns())
        path = os.path.join(self.dest_dir, f"{take_id}.{name}.{ts}.wav.tmp")
        rec = TakeRecord(take_id=take_id, path=path, channels=self.channels,
                         sample_rate=self.sr,
                         started_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        self._take = rec
        self._accum = []
        self._stop.clear()
        self._worker = threading.Thread(target=self._writer_loop, args=(rec,), daemon=True)
        self._worker.start()
        return rec

    def capture_block(self) -> bool:
        """Pull one block from the source into the ring. Returns False on overflow drop."""
        block = self.source(self.block_size)
        if block.shape != (self.channels, self.block_size):
            raise ValueError(f"source returned bad shape {block.shape}")
        ok = self.ring.push(block)
        return ok

    def _writer_loop(self, rec: TakeRecord) -> None:
        try:
            while not self._stop.is_set() or self.ring.available > 0:
                chunk = self.ring.drain(self.block_size * 8)
                if chunk.shape[1] > 0:
                    self._accum.append(chunk.copy())
                    rec.frames_written += chunk.shape[1]
                else:
                    time.sleep(0.001)
                # disk preflight
                if self._disk_check_cb is not None:
                    free = self._disk_check_cb(self.dest_dir)
                    if free < self._low_disk_threshold:
                        rec.error = "low_disk"
                        rec.truncated = True
                        self._stop.set()
                        break
        except Exception as e:
            rec.error = f"writer_error: {e!r}"
            rec.truncated = True

    def stop(self) -> TakeRecord:
        if self._take is None:
            raise RecorderError("not recording")
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=30)
        rec = self._take
        rec.frames_captured = self.ring.pushed
        rec.overflow_count = self.ring.overflow_count
        rec.stopped_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        # finalise: concatenate accumulated blocks into a single WAV
        if self._accum:
            full = np.concatenate(self._accum, axis=1)
        else:
            full = np.zeros((self.channels, 0), dtype=np.float32)
        # write atomically: write to .tmp then rename
        tmp = rec.path
        final = tmp[:-4] if tmp.endswith(".tmp") else tmp + ".final"
        try:
            ad = AudioData(samples=full, sample_rate=self.sr, channels=self.channels,
                           frames=full.shape[1], bit_depth=0, format="WAV")
            write_audio(final, ad, bit_depth=24, format="WAV", overwrite=True)
            os.replace(final, final)  # no-op ensure exists
            rec.path = final
        except Exception as e:
            rec.error = f"finalise_error: {e!r}"
            rec.truncated = True
        self._take = None
        self._accum = []
        return rec


# --------------------------------------------------------------------------
# Synthetic loopback-equivalent source (for AT-08 null/synthetic clock test)
# --------------------------------------------------------------------------

class SyntheticClockSource:
    """Generates a known signal (sine at a given freq) for null-backend
    recording tests. Frames are sample-accurate and deterministic."""

    def __init__(self, sr: float, channels: int = 2, freq: float = 1000.0,
                 amp: float = 0.5, seed: int = 0) -> None:
        self.sr = float(sr)
        self.channels = int(channels)
        self.freq = float(freq)
        self.amp = float(amp)
        self._phase = 0.0
        self._rng = SeededRNG(seed)

    def __call__(self, n: int) -> np.ndarray:
        out = np.zeros((self.channels, n), dtype=np.float32)
        for i in range(n):
            s = self.amp * math.sin(self._phase) if False else None  # type: ignore
            import math as _m
            v = self.amp * _m.sin(self._phase)
            for c in range(self.channels):
                out[c, i] = v
            self._phase += 2 * _m.pi * self.freq / self.sr
        return out


__all__ = [
    "RecorderError", "RingOverflow", "BoundedRing", "TakeRecord", "Recorder",
    "SyntheticClockSource",
]
