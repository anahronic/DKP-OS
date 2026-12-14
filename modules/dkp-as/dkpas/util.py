# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Common utilities: deterministic UUIDs, hashing, validation, safe numerics.

No third-party deps beyond stdlib + numpy. Everything here is pure and
reusable by both the offline engine and a future native binding layer.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import uuid
from dataclasses import asdict, is_dataclass
from enum import Enum
from typing import Any, Iterable

import numpy as np

# --------------------------------------------------------------------------
# Versioning / identity
# --------------------------------------------------------------------------

SCHEMA_VERSION = 2


def new_uuid() -> str:
    """Return a v4 UUID string. Deterministic only if PYTHONHASHSEED/python-seed
    is fixed externally; for project assets prefer :func:`derived_uuid`."""
    return str(uuid.uuid4())


def derived_uuid(*parts: Any) -> str:
    """Deterministic UUID v5 (DNS namespace) from arbitrary parts.

    Used so re-opening a project with the same content yields the same IDs —
    a requirement for reproducible renders (AT-10).
    """
    name = "|".join(_stable_str(p) for p in parts)
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, name))


def _stable_str(obj: Any) -> str:
    if isinstance(obj, (str, int, float, bool)):
        return str(obj)
    if is_dataclass(obj):
        return json.dumps(asdict(obj), sort_keys=True, default=_stable_default)
    if isinstance(obj, Enum):
        return f"{obj.__class__.__name__}.{obj.name}"
    return repr(obj)


def _stable_default(o: Any) -> Any:
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, Enum):
        return _stable_str(o)
    if is_dataclass(o):
        return asdict(o)
    raise TypeError(f"not serializable: {type(o)!r}")


def stable_json_dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, default=_stable_default, ensure_ascii=False)


def stable_json_dumpb(obj: Any) -> bytes:
    return stable_json_dumps(obj).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# --------------------------------------------------------------------------
# Safe numerics — reject NaN/Inf in project data
# --------------------------------------------------------------------------

def is_finite_number(x: Any) -> bool:
    if isinstance(x, (int, bool)):
        return True
    if isinstance(x, float):
        return math.isfinite(x)
    if isinstance(x, (np.floating, np.integer)):
        return bool(np.isfinite(x))
    return False


def require_finite(x: Any, name: str = "value") -> float:
    if not is_finite_number(x):
        raise ValueError(f"{name} must be finite, got {x!r}")
    return float(x)


def require_non_negative(x: Any, name: str = "value") -> float:
    v = require_finite(x, name)
    if v < 0:
        raise ValueError(f"{name} must be non-negative, got {v}")
    return v


def require_positive(x: Any, name: str = "value") -> float:
    v = require_finite(x, name)
    if v <= 0:
        raise ValueError(f"{name} must be positive, got {v}")
    return v


def clamp(x: float, lo: float, hi: float) -> float:
    if not math.isfinite(x):
        return lo
    return float(max(lo, min(hi, x)))


# --------------------------------------------------------------------------
# dB conversions
# --------------------------------------------------------------------------

def db_to_gain(db: float) -> float:
    return float(10.0 ** (require_finite(db, "db") / 20.0))


def gain_to_db(g: float) -> float:
    g = require_finite(g, "gain")
    if g <= 0.0:
        return -float("inf")
    return float(20.0 * math.log10(g))


# --------------------------------------------------------------------------
# Path safety — traversal / symlink escape protection
# --------------------------------------------------------------------------

_VALID_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def safe_id(name: str) -> str:
    if not isinstance(name, str) or not _VALID_ID_RE.fullmatch(name):
        raise ValueError(f"unsafe id: {name!r}")
    return name


def safe_join(base: str, *parts: str) -> str:
    """Join paths under base, rejecting traversal and symlink escape.

    Resolves real paths and asserts the result is inside base. Symlinks that
    point outside base are rejected (THREAT_MODEL: symlink/junction escape).
    """
    base_abs = os.path.realpath(base)
    joined = os.path.join(base_abs, *[p for p in parts if p not in (None, "")])
    real = os.path.realpath(joined)
    if real != base_abs and not real.startswith(base_abs + os.sep):
        raise PermissionError(f"path escapes base: {joined!r} -> {real!r}")
    return real


def bounded_int(x: Any, lo: int, hi: int, name: str = "int") -> int:
    try:
        v = int(x)
    except (TypeError, ValueError) as e:
        raise ValueError(f"{name} not an int: {x!r}") from e
    if v < lo or v > hi:
        raise ValueError(f"{name} out of bounds [{lo},{hi}]: {v}")
    return v


# --------------------------------------------------------------------------
# Sample-rate / time helpers
# --------------------------------------------------------------------------

VALID_SAMPLE_RATES = (44100, 48000, 88200, 96000, 176400, 192000)
VALID_BUFFER_SIZES = (32, 64, 128, 256, 512, 1024, 2048)


def require_sample_rate(sr: Any) -> int:
    v = int(sr)
    if v not in VALID_SAMPLE_RATES:
        raise ValueError(f"unsupported sample rate: {v}; valid={VALID_SAMPLE_RATES}")
    return v


def require_buffer_size(n: Any) -> int:
    v = int(n)
    if v not in VALID_BUFFER_SIZES:
        raise ValueError(f"unsupported buffer size: {v}; valid={VALID_BUFFER_SIZES}")
    return v


# --------------------------------------------------------------------------
# Deterministic PRNG — seeded, reproducible for fixtures and humanize
# --------------------------------------------------------------------------

class SeededRNG:
    """SplitMix64-based deterministic generator (numpy-free, portable)."""

    __slots__ = ("_state",)

    def __init__(self, seed: int) -> None:
        if not isinstance(seed, int):
            raise TypeError("seed must be int")
        self._state = (seed & 0xFFFFFFFFFFFFFFFF) or 0x9E3779B97F4A7C15

    def next_u64(self) -> int:
        s = (self._state + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
        self._state = s
        z = s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
        return z ^ (z >> 31)

    def next_float(self) -> float:
        return (self.next_u64() >> 11) * (1.0 / (1 << 53))

    def next_int(self, lo: int, hi: int) -> int:
        if hi <= lo:
            return lo
        return lo + (self.next_u64() % (hi - lo))

    def normal(self, n: int) -> np.ndarray:
        # Box-Muller
        out = np.empty(n, dtype=np.float64)
        i = 0
        while i < n:
            u1 = max(self.next_float(), 1e-12)
            u2 = self.next_float()
            r = math.sqrt(-2.0 * math.log(u1))
            out[i] = r * math.cos(2.0 * math.pi * u2)
            i += 1
            if i < n:
                out[i] = r * math.sin(2.0 * math.pi * u2)
                i += 1
        return out

    def uniform(self, n: int, lo: float = -1.0, hi: float = 1.0) -> np.ndarray:
        return np.array([lo + (hi - lo) * self.next_float() for _ in range(n)], dtype=np.float64)


def denormal_suppress(buf: np.ndarray) -> np.ndarray:
    """Flush denormals to zero on a numpy buffer (RT-safe pattern mirrored
    in the offline path so behaviour matches native intent)."""
    if buf.dtype.kind != "f":
        return buf
    tiny = np.finfo(buf.dtype).tiny
    out = np.where(np.abs(buf) < tiny, 0.0, buf)
    return np.where(np.isnan(buf), 0.0, out)


def mono_to_stereo(x: np.ndarray) -> np.ndarray:
    if x.ndim == 1:
        return np.stack([x, x], axis=0)
    if x.ndim == 2 and x.shape[0] == 1:
        return np.repeat(x, 2, axis=0)
    if x.ndim == 2 and x.shape[0] == 2:
        return x
    raise ValueError(f"unsupported channel layout: shape={x.shape}")


def to_mono(x: np.ndarray) -> np.ndarray:
    if x.ndim == 1:
        return x
    return x.mean(axis=0)


__all__ = [
    "SCHEMA_VERSION", "new_uuid", "derived_uuid", "stable_json_dumps",
    "stable_json_dumpb", "sha256_bytes", "sha256_file",
    "is_finite_number", "require_finite", "require_non_negative",
    "require_positive", "clamp", "db_to_gain", "gain_to_db",
    "safe_id", "safe_join", "bounded_int",
    "VALID_SAMPLE_RATES", "VALID_BUFFER_SIZES",
    "require_sample_rate", "require_buffer_size",
    "SeededRNG", "denormal_suppress", "mono_to_stereo", "to_mono",
]


def ensure_dir(path: str) -> str:
    """Create a folder (and missing parents) unless it already exists. DKP OS (D8): ``os.makedirs(existing,
    exist_ok=True)`` checks the parents first; in an isolated (AppContainer) process a parent of the module folder
    is not visible, makedirs then recurses to the drive root and fails with "Access denied" although the target
    exists. Checking the target itself first avoids touching invisible parents."""
    if os.path.isdir(path):
        return path
    os.makedirs(path, exist_ok=True)
    return path
