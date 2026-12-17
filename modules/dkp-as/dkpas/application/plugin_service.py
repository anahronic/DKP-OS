# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plugin devices of a session (DKP-DEV-011-R1, stage D): which plugin binary a device uses, live hosts for
playback and separate clones for offline export.

A device stores ``plugin_id`` ("clap:<id>" / "vst3:<class id>", portable) and ``plugin_path`` (where it was on the
computer that saved the project). The binary that runs is never taken from the project (audit R1-4: a project could
ship a library and point ``plugin_path`` at it): inside the DKP OS sandbox only a scanned registry entry runs, its file
must lie in a plugin folder DKP OS granted (``DKPAS_PLUGIN_DIRS``, permission ``plugins.read``), must not be in
quarantine and must still have the SHA-256 recorded by the scan. Outside the sandbox the same registry rule holds;
``plugin_path`` is used only when the user explicitly trusted that very file (the plugin host refuses any other
unsandboxed plugin). A crashed plugin stays crashed (a silent placeholder in playback, a typed error in export) until
the user restarts it — no automatic crash loop.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..plugins.host import PluginError, PluginHostProcess, PluginManager, PluginRegistry, file_sha256, sandboxed

_verified: Dict[str, Tuple[tuple, str]] = {}
_verified_lock = threading.Lock()


def granted_dirs() -> List[str]:
    """The plugin folders DKP OS opened to this module (empty without ``plugins.read``)."""
    return [d for d in os.environ.get("DKPAS_PLUGIN_DIRS", "").split(os.pathsep) if d]


def _norm(p: str) -> str:
    return os.path.normcase(os.path.realpath(p))


def inside(path: str, dirs: Iterable[str]) -> bool:
    """True if ``path`` (links resolved) lies inside one of ``dirs`` (links resolved)."""
    rp = _norm(path)
    for d in dirs:
        rd = _norm(d)
        try:
            if os.path.commonpath([rp, rd]) == rd and rp != rd:
                return True
        except ValueError:                           # another drive
            continue
    return False


def _signature(path: str) -> tuple:
    p = Path(path)
    files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
    out = []
    for f in files:
        st = f.stat()
        out.append((str(f), st.st_size, st.st_mtime_ns))
    return tuple(out)


def verify_unchanged(path: str, sha256: str) -> None:
    """PluginError("changed") unless the file (a .vst3 bundle: every file in it) still has the scanned SHA-256.
    The hash is recomputed when size or modification time of any file differs from the last verified state."""
    if not sha256:
        raise PluginError("changed", f"{path}: no SHA-256 recorded by the scan; scan the plugins again")
    try:
        sig = _signature(path)
    except OSError as e:
        raise PluginError("missing", f"{path}: {e}") from None
    with _verified_lock:
        if _verified.get(path) == (sig, sha256):
            return
    try:
        actual = file_sha256(path)
    except OSError as e:
        raise PluginError("missing", f"{path}: {e}") from None
    if actual != sha256:
        raise PluginError("changed", f"{path} changed since it was scanned; scan the plugins again before it runs")
    with _verified_lock:
        _verified[path] = (sig, sha256)


def resolve(dev, registry: Optional[PluginRegistry], trusted: Optional[Iterable[str]] = None) -> Tuple[str, str, str]:
    """(format, path, plugin id) of a plugin device. PluginError: "invalid" (bad id), "missing" (not scanned on this
    computer), "permission_denied" (outside the granted plugin folders), "quarantined", "changed" (other SHA-256)."""
    uid = dev.plugin_id or ""
    fmt, _, pid = uid.partition(":")
    if fmt not in ("clap", "vst3") or not pid:
        raise PluginError("invalid", f"device {dev.id}: plugin id {uid!r} is not '<clap|vst3>:<id>'")
    hint = dev.plugin_path
    if (not sandboxed() and hint and os.path.exists(hint)
            and _norm(hint) in {_norm(t) for t in (trusted or ())}):
        return fmt, hint, pid                        # unsandboxed: the very file the user trusted
    entry = registry.find(uid) if registry is not None else None
    if entry and entry.get("format", fmt) == fmt and isinstance(entry.get("path"), str):
        path = entry["path"]
        if sandboxed():
            dirs = granted_dirs()
            if not dirs:
                raise PluginError("permission_denied", f"plugin {uid}: plugin folders are not granted "
                                                       "(permission plugins.read)")
            if not inside(path, dirs):
                raise PluginError("permission_denied", f"plugin {uid}: {path} is outside the granted plugin folders")
        if path in registry.data.get("quarantine", {}):
            raise PluginError("quarantined", f"plugin {uid} is in quarantine; scan it again")
        if not os.path.exists(path):
            raise PluginError("missing", f"plugin {uid} is not installed on this computer any more ({path})")
        verify_unchanged(path, str(entry.get("sha256") or ""))
        return fmt, path, pid
    raise PluginError("missing", f"plugin {uid} is not in the scanned plugins of this computer")


def _reg(registry):
    """A registry or a callable returning one (the controller loads its registry lazily)."""
    return registry() if callable(registry) else registry


def _ranges(params: List[Dict[str, Any]]) -> Dict[int, Tuple[float, float]]:
    out = {}
    for p in params:
        try:
            out[int(p["id"])] = (float(p.get("min", 0.0)), float(p.get("max", 1.0)))
        except (KeyError, TypeError, ValueError):
            continue
    return out


class LivePlugins:
    """``plugins=`` provider for the live graph: one host per device, kept across rebuilds."""

    def __init__(self, manager: PluginManager, registry: Optional[PluginRegistry] = None):
        self.manager = manager
        self.registry = registry
        self.crashed: Dict[str, str] = {}

    def attach(self, dev, sample_rate: int, block: int):
        if dev.id in self.crashed:
            raise PluginError("crashed", f"the plugin crashed earlier ({self.crashed[dev.id]}); restart it")
        fmt, path, pid = resolve(dev, _reg(self.registry), self.manager.trusted)
        m = self.manager.ensure(dev.id, fmt, path, pid, sample_rate, block, dev.opaque_state_b64)
        return m.host.shm, _ranges(m.params)

    def restart(self, device_id: str) -> None:
        self.crashed.pop(device_id, None)
        m = self.manager.instances.pop(device_id, None)
        if m and m.host:
            m.host.kill()


class ClonePlugins:
    """``plugins=`` provider for offline export: a fresh instance per device with the live instance's state (or
    the saved state), stopped when the export ends. An export never shares the live instance."""

    def __init__(self, manager: Optional[PluginManager], registry: Optional[PluginRegistry] = None,
                 workdir: Optional[str] = None, trusted: Optional[set] = None):
        self.manager = manager
        self.registry = registry
        self.workdir = workdir or (manager.workdir if manager else None)
        self.trusted = trusted if trusted is not None else (manager.trusted if manager else set())
        self.hosts: List[PluginHostProcess] = []

    def attach(self, dev, sample_rate: int, block: int):
        fmt, path, pid = resolve(dev, _reg(self.registry), self.trusted)
        state = None
        if self.manager is not None and dev.id in self.manager.instances:
            state = self.manager.state(dev.id)
        state = state or dev.opaque_state_b64
        from ..plugins.host import sandboxed
        trusted = sandboxed() or os.path.realpath(path) in {os.path.realpath(t) for t in self.trusted}
        h = PluginHostProcess(fmt, path, pid, sample_rate, block, self.workdir, trusted=trusted)
        self.hosts.append(h)
        if state:
            h.set_state(state)
        return h.shm, _ranges(h.params())

    def close(self) -> None:
        for h in self.hosts:
            h.stop()
        self.hosts.clear()


__all__ = ["ClonePlugins", "LivePlugins", "granted_dirs", "inside", "resolve", "verify_unchanged"]
