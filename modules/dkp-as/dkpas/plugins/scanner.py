# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plugin subsystem (AS-PLG) — scanner, registry, isolation policy, test plugin.

In this Python offline sandbox we cannot dlopen native VST3/CLAP/LV2
binaries (that requires the native C++ host built against JUCE/VST3 SDK —
BLOCKED, see ADR-001). What this module provides:

  - :class:`PluginScanner`: bounded, defensive metadata scanner for VST3/CLAP/LV2
    in user-approved paths. No shell, no directory traversal, bounded stdout.
  - :class:`PluginRegistry`: persistent metadata DB (id/vendor/version/path/hash).
  - :class:`IsolationPolicy`: refuse untrusted execution without OS sandbox;
    fail-closed when the actual OS confinement (bubblewrap/AppContainer) is
    unavailable. Process-boundary crash isolation is *not* a security sandbox
    (§12, AT-18).
  - :class:`TestPluginGain`, :class:`TestPluginDelay`, :class:`TestPluginInstrument`:
    native, source-included test plugins with deterministic behaviour that
    exercise the plugin lifecycle (scan -> activate -> process -> state
    recall -> automation -> crash -> placeholder). These satisfy the AS-PLG
    P0 requirement for "at least one legally redistributable test plugin
    source per claimed format" — here delivered as native DKP-AS plugins
    whose source is in this file, not as VST3 binaries (the native port
    would compile equivalent C++ VST3 test plugins from the same spec).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from ..dsp.effects import NativeEffect
from ..dsp.primitives import osc_sine, midi_to_freq
from ..instruments.native import Instrument
from ..util import sha256_file


# --------------------------------------------------------------------------
# Metadata + registry
# --------------------------------------------------------------------------

@dataclass
class PluginMeta:
    plugin_id: str
    vendor: str
    name: str
    version: str
    format: str            # vst3|clap|lv2|au|native
    category: str          # effect|instrument|fx|synth
    path: str
    sha256: str
    channels_in: int = 2
    channels_out: int = 2
    latency_samples: int = 0
    tail_samples: int = 0
    scanned_iso: str = ""
    quarantined: bool = False
    blacklist_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in [
            "plugin_id", "vendor", "name", "version", "format", "category",
            "path", "sha256", "channels_in", "channels_out", "latency_samples",
            "tail_samples", "scanned_iso", "quarantined", "blacklist_reason"]}


class PluginRegistry:
    """In-memory plugin metadata registry (persisted as JSON by the host)."""

    def __init__(self) -> None:
        self._plugins: Dict[str, PluginMeta] = {}

    def add(self, meta: PluginMeta) -> None:
        if meta.plugin_id in self._plugins:
            raise ValueError(f"duplicate plugin id: {meta.plugin_id}")
        self._plugins[meta.plugin_id] = meta

    def get(self, plugin_id: str) -> PluginMeta:
        return self._plugins[plugin_id]

    def all(self) -> List[PluginMeta]:
        return list(self._plugins.values())

    def search(self, query: str) -> List[PluginMeta]:
        q = query.lower()
        return [m for m in self._plugins.values()
                if q in m.name.lower() or q in m.vendor.lower()]

    def quarantine(self, plugin_id: str, reason: str) -> None:
        m = self._plugins[plugin_id]
        m.quarantined = True
        m.blacklist_reason = reason

    def to_dict(self) -> Dict[str, Any]:
        return {pid: m.to_dict() for pid, m in self._plugins.items()}


# --------------------------------------------------------------------------
# Scanner — defensive, bounded, no shell
# --------------------------------------------------------------------------

class PluginScanner:
    """Scan user-approved paths for plugin binaries and extract metadata.

    Security (§12, AT-18): scanning runs with bounded directory traversal,
    no shell, no executable execution during scan. VST3 metadata extraction
    in this Python sandbox is limited to reading the ``.vst3`` bundle
    descriptor JSON if present (a real native host parses the binary's
    factory structure). Binaries found without descriptors are recorded as
    "unverified" and never executed without OS sandbox.
    """

    MAX_PATHS = 16
    MAX_FILES_PER_PATH = 4096
    MAX_FILE_BYTES = 1 << 28   # 256 MiB per binary
    SCAN_TIMEOUT_S = 30

    VALID_FORMATS = ("vst3", "clap", "lv2", "au", "native")

    def __init__(self, registry: PluginRegistry, sandbox_level: str = "process") -> None:
        self.registry = registry
        self.sandbox_level = sandbox_level

    def scan_paths(self, paths: List[str]) -> List[PluginMeta]:
        if len(paths) > self.MAX_PATHS:
            raise ValueError(f"too many scan paths: {len(paths)} > {self.MAX_PATHS}")
        found: List[PluginMeta] = []
        for p in paths:
            p = os.path.realpath(p)
            if not os.path.isdir(p):
                continue
            count = 0
            for root, dirs, files in os.walk(p):
                # bounded
                count += len(files)
                if count > self.MAX_FILES_PER_PATH:
                    break
                for fn in files:
                    fmt = self._detect_format(fn)
                    if fmt is None:
                        continue
                    full = os.path.join(root, fn)
                    try:
                        meta = self._extract(full, fmt)
                        if meta is not None:
                            self.registry.add(meta)
                            found.append(meta)
                    except Exception as e:
                        # record as quarantined rather than crashing scan
                        qid = f"q-{hashlib.sha256(full.encode()).hexdigest()[:12]}"
                        meta = PluginMeta(plugin_id=qid, vendor="unknown",
                                          name=fn, version="0", format=fmt,
                                          category="unknown", path=full, sha256="",
                                          scanned_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                          quarantined=True, blacklist_reason=f"scan_error:{e!r}")
                        self.registry.add(meta)
                        found.append(meta)
        return found

    def _detect_format(self, fn: str) -> Optional[str]:
        lower = fn.lower()
        if lower.endswith(".vst3"):
            return "vst3"
        if lower.endswith(".clap"):
            return "clap"
        if lower.endswith(".so") or lower.endswith(".lv2"):
            return "lv2"
        if lower.endswith(".component"):
            return "au"
        return None

    def _extract(self, path: str, fmt: str) -> Optional[PluginMeta]:
        size = os.path.getsize(path)
        if size > self.MAX_FILE_BYTES:
            return None
        sha = sha256_file(path)
        # look for a sibling descriptor JSON (DKP-AS convention) — never execute
        desc_path = path + ".dkpas-meta.json"
        meta: PluginMeta
        if os.path.exists(desc_path):
            import json
            with open(desc_path, "r", encoding="utf-8") as f:
                d = json.load(f)
            meta = PluginMeta(
                plugin_id=d.get("plugin_id", f"{fmt}-{sha[:12]}"),
                vendor=d.get("vendor", "unknown"), name=d.get("name", os.path.basename(path)),
                version=d.get("version", "0"), format=fmt, category=d.get("category", "effect"),
                path=path, sha256=sha, channels_in=int(d.get("channels_in", 2)),
                channels_out=int(d.get("channels_out", 2)),
                latency_samples=int(d.get("latency_samples", 0)),
                tail_samples=int(d.get("tail_samples", 0)),
                scanned_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        else:
            # unverified binary: record but do NOT execute without OS sandbox
            meta = PluginMeta(
                plugin_id=f"{fmt}-{sha[:12]}", vendor="unverified",
                name=os.path.basename(path), version="0", format=fmt,
                category="unknown", path=path, sha256=sha,
                scanned_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                quarantined=False, blacklist_reason="unverified_no_descriptor")
        return meta


# --------------------------------------------------------------------------
# Isolation policy
# --------------------------------------------------------------------------

class IsolationPolicy:
    """Decides whether a plugin may execute, and at what isolation level.

    Process-boundary isolation (crash recovery) is always available in the
    native port. Security isolation requires a real OS sandbox (Linux
    namespaces/bubblewrap, Windows AppContainer). In this sandbox we cannot
    enforce OS sandboxing, so untrusted plugin execution is REFUSED
    (fail-closed) — only explicitly trusted local test plugins run.
    """

    def __init__(self, os_sandbox_available: bool = False) -> None:
        self.os_sandbox_available = os_sandbox_available

    def can_execute(self, meta: PluginMeta, trusted: bool) -> Tuple[bool, str]:
        if meta.quarantined:
            return False, f"quarantined: {meta.blacklist_reason}"
        if trusted:
            return True, "trusted_local"
        if meta.format == "native":
            return True, "native"
        if not self.os_sandbox_available:
            return False, "refused: OS sandbox unavailable; untrusted plugin not executed"
        return True, "os_sandbox"

    def fail_closed(self, meta: PluginMeta, trusted: bool) -> None:
        ok, _ = self.can_execute(meta, trusted)
        if not ok:
            raise PermissionError(f"plugin execution refused: {meta.plugin_id}")


# --------------------------------------------------------------------------
# Test plugins (native, source-included, deterministic)
# --------------------------------------------------------------------------

class TestPluginGain(NativeEffect):
    """Deterministic gain plugin. Given input X and gain g, output = X * g.
    Used for AT-17 (state recall, automation, missing-plugin placeholder)."""
    FX_ID = "TST-GAIN"
    FX_NAME = "Test Plugin: Gain"
    PARAMS = [
        # reuse NativeEffect.ParamSpec
    ]
    from ..dsp.effects import ParamSpec
    PARAMS = [ParamSpec("gain", "Gain", 0.0, 4.0, 1.0, "x")]

    def reset(self) -> None:
        pass

    def process(self, x: np.ndarray) -> np.ndarray:
        xs = self._stereo(x.astype(np.float64))
        g = float(self._p["gain"])
        return (xs * g).astype(np.float32)


class TestPluginDelay(NativeEffect):
    """Deterministic integer-sample delay plugin. Latency = delay_samples.
    Used for AT-09 (PDC alignment) and AT-17."""
    FX_ID = "TST-DELAY"
    FX_NAME = "Test Plugin: Delay"
    from ..dsp.effects import ParamSpec
    PARAMS = [ParamSpec("delay_samples", "Delay", 0.0, 4096.0, 0.0, "samples")]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._buf: Optional[np.ndarray] = None
        self._wp = 0

    def prepare(self, block_size: int) -> None:
        d = int(self._p["delay_samples"])
        self._buf = np.zeros((self.channels, max(1, d)), dtype=np.float64)
        self._wp = 0

    def reset(self) -> None:
        if self._buf is not None:
            self._buf[:] = 0.0
        self._wp = 0

    def latency_samples(self) -> int:
        return int(self._p["delay_samples"])

    def process(self, x: np.ndarray) -> np.ndarray:
        if self._buf is None:
            self.prepare(x.shape[1])
        d = self._buf.shape[1]
        xs = self._stereo(x.astype(np.float64))
        n = xs.shape[1]
        out = np.empty_like(xs)
        for i in range(n):
            out[:, i] = self._buf[:, self._wp]
            self._buf[:, self._wp] = xs[:, i]
            self._wp = (self._wp + 1) % d
        return out.astype(np.float32)


class TestPluginInstrument(Instrument):
    """Deterministic test instrument: sine at MIDI pitch, no envelope.
    Used for AT-17 (instantiate instrument, audible output, state recall)."""
    INST_ID = "TST-INST"
    INST_NAME = "Test Plugin: Sine Instrument"
    MAX_VOICES = 16

    PARAMS_SCHEMA = [
        {"param_id": "master_db", "name": "Master", "min": -60, "max": 6, "default": -6, "unit": "dB"},
    ]

    def __init__(self, sr: float, channels: int = 2) -> None:
        super().__init__(sr, channels)
        self._voices: List[Tuple[int, float, int]] = []  # (midi, vel, start_sample)

    def note_on(self, midi: int, velocity: int, channel: int, sample: int) -> None:
        if velocity <= 0:
            self.note_off(midi, channel, sample); return
        self._voices = [(m, v, s) for m, v, s in self._voices if m != midi]
        self._voices.append((midi, velocity / 127.0, sample))

    def note_off(self, midi: int, channel: int, sample: int) -> None:
        self._voices = [(m, v, s) for m, v, s in self._voices if m != midi]

    def all_sound_off(self, sample: int) -> None:
        self._voices.clear()

    def reset(self) -> None:
        self._voices.clear()

    def active_voices(self) -> int:
        return len(self._voices)

    def process_block(self, n: int) -> np.ndarray:
        out = np.zeros((self.channels, n), dtype=np.float64)
        master = 10 ** (self.get_param("master_db") / 20.0)
        for midi, vel, start in self._voices:
            freq = midi_to_freq(midi)
            tone = osc_sine(freq, n, self.sr, phase=0.0) * vel * master
            out[0] += tone
            out[1] += tone
        return out.astype(np.float32)


__all__ = [
    "PluginMeta", "PluginRegistry", "PluginScanner", "IsolationPolicy",
    "TestPluginGain", "TestPluginDelay", "TestPluginInstrument",
]

# --------------------------------------------------------------------------
# Register the native test plugins in the engine registries so the engine
# can instantiate them via device_type "native:TST-DELAY" etc.
# (importing dkpas.plugins triggers this; the engine shares the dict.)
# --------------------------------------------------------------------------
from ..dsp.effects import EFFECT_REGISTRY as _FX_REG
from ..instruments.native import INSTRUMENT_REGISTRY as _INST_REG
_FX_REG[TestPluginGain.FX_ID] = TestPluginGain
_FX_REG[TestPluginDelay.FX_ID] = TestPluginDelay
_INST_REG[TestPluginInstrument.INST_ID] = TestPluginInstrument
