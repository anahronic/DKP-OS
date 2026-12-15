# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Plugin devices of a session (DKP-DEV-011-R1, stage D): which plugin binary a device uses, live hosts for
playback and separate clones for offline export.

A device stores ``plugin_id`` ("clap:<id>" / "vst3:<class id>", portable) and ``plugin_path`` (this computer);
when the path is missing the registry of scanned plugins resolves the id. A crashed plugin stays crashed (a
silent placeholder in playback, a typed error in export) until the user restarts it — no automatic crash loop.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from ..plugins.host import PluginError, PluginHostProcess, PluginManager, PluginRegistry


def resolve(dev, registry: Optional[PluginRegistry]) -> Tuple[str, str, str]:
    """(format, path, plugin id) of a plugin device; PluginError("missing") if it is not on this computer."""
    uid = dev.plugin_id or ""
    fmt, _, pid = uid.partition(":")
    if fmt not in ("clap", "vst3") or not pid:
        raise PluginError("invalid", f"device {dev.id}: plugin id {uid!r} is not '<clap|vst3>:<id>'")
    path = dev.plugin_path
    if not path or not os.path.exists(path):
        entry = registry.find(uid) if registry is not None else None
        path = entry.get("path") if entry else None
    if not path or not os.path.exists(path):
        raise PluginError("missing", f"plugin {uid} is not installed on this computer")
    return fmt, path, pid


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
        fmt, path, pid = resolve(dev, self.registry)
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
        fmt, path, pid = resolve(dev, self.registry)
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


__all__ = ["ClonePlugins", "LivePlugins", "resolve"]
