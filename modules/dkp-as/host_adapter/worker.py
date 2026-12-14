#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
# host_adapter/worker.py v0.7.0 — DKP-AS out-of-process DKP-OS module.
#
# Implements the REAL dkp-module-rpc/1 contract from
# dkpreadeditor/core/module_boot.py @ phase-2-code-studio 206f7a4:
#   - entry(ctx) -> handler with commands() / call(method, params) / shutdown()
#   - requests use `method` (not `cmd`); responses are {id, result} or
#     {id, error:{code, message}} (NO `ok` field)
#   - the loader (module_boot) owns the JSON Lines protocol loop; the module
#     must NOT implement a second incompatible loop.
#
# `entry(ctx)` is the contract entry point used by the real DKP-OS loader. The
# `__main__` block below is a FAITHFUL mini-module_boot for standalone/probe use:
# it reads JSON Lines, builds a Context, calls entry(ctx), and drives
# commands()/call()/shutdown() exactly as module_boot does — so the handler is
# the single source of truth and the standalone path exercises the same code.
#
# Commands do REAL work: status reflects live state, transport play/stop change
# it, render writes an actual WAV file in scoped storage. AI commands are
# typed-unavailable (permission_denied) when no ai.generate grant is present —
# never faked. RT audio stays on native shared memory, never in the JSON stream.
import json
import os
import sys
import wave
from pathlib import Path

PROTOCOL = "dkp-module-rpc/1"
MAX_LINE = 1024 * 1024


# ---- Standalone Context (mimics module_boot.Context for the __main__ path) ----
class FeatureUnavailable(Exception):
    """A typed "unavailable" result (DKP OS D8): the feature exists in the protocol but not in this version."""
    code = "unavailable"


class _StandaloneContext:
    def __init__(self, out):
        self.module_id = "dkp-as"
        self.state_dir = str(Path.cwd())
        self.granted = ()           # no permissions granted in standalone
        self._out = out
        self.closed = False

    def emit(self, name, data=None):
        self._send({"method": "dkp.event", "params": {"name": name, "data": data or {}}})

    def log(self, text, level="info"):
        self._send({"method": "dkp.log", "params": {"level": level, "text": str(text)[:4000]}})

    def cancelled(self):
        return False

    def request(self, method, params=None, timeout=30.0):
        # Standalone: no DKP-OS services. AI/net/secret are unavailable.
        raise PermissionError(f"DKP-OS service '{method}' unavailable in standalone")

    def _send(self, msg):
        self._out.write(json.dumps(msg, separators=(",", ":")) + "\n")
        self._out.flush()


# ---- The handler (the real contract) ----
class ASHandler:
    """DKP-AS module handler. entry(ctx) returns this.

    AS7-16 (7H): the handler is a thin adapter over StudioController. It does
    REAL work — open_project validates scope/schema/assets and returns a session
    id/revision; play/stop/status use REAL native transport telemetry; render
    writes the loaded project through controller.export (NO 440Hz demo, NO silent
    fallback). Typed errors (not_found / permission_denied / invalid_params /
    unavailable / state) replace the v0.6.0 {"accepted": True} placeholder and
    the always-success render. AI commands keep requiring the ai.generate grant.
    """

    def __init__(self, ctx):
        self.ctx = ctx
        # Make the dkpas package importable (host runs out-of-process from the
        # module root; src/ is a sibling of host_adapter/).
        root = str(Path(__file__).resolve().parents[1])     # DKP OS layout: dkpas/ is in the module root
        if root not in sys.path:
            sys.path.insert(0, root)
        from dkpas.application import StudioController, DeviceConfig, DEV_DUPLEX  # type: ignore
        from dkpas.native_bridge import is_available  # type: ignore
        self._StudioController = StudioController
        self._DeviceConfig = DeviceConfig
        self._native_available = is_available()
        self._ctrl = StudioController(project_root=str(ctx.state_dir))
        # Host play uses the explicit fakeA test device (no sound card in a
        # sandbox). It is clearly labelled, not a hidden physical substitution.
        self._play_device = DeviceConfig(backend="fakeA", device_id="fakeA",
                                         mode=DEV_DUPLEX, is_test_device=True,
                                         label="fakeA (host test, 440 Hz)")

    def commands(self):
        # Permissions are the HONEST set the handler actually needs. as.render is
        # write (it produces a file). as.project.open is read. AI needs
        # ai.generate. DEV-007 §8: "Permissions in command spec only the allowed
        # dictionary" — no ai.generate on non-AI commands.
        return [
            {"id": "as.status", "title": "Audio Studio: состояние", "permissions": ["read"], "shared": True},
            {"id": "as.transport.play", "title": "Audio Studio: воспроизвести", "permissions": ["write"], "shared": False},
            {"id": "as.transport.stop", "title": "Audio Studio: остановить", "permissions": ["write"], "shared": False},
            {"id": "as.render", "title": "Audio Studio: экспорт в файл", "permissions": ["write"], "shared": False,
             "params": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
            {"id": "as.project.open", "title": "Audio Studio: открыть проект", "permissions": ["read"], "shared": False,
             "params": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
            # DKP OS (D8): command permissions come only from the host dictionary (read/write/net) — the
            # supplier's "ai.generate" here made the real ProcessModuleHost refuse the whole module. AI preview/
            # apply are not implemented yet: they are not offered; a direct call is a typed refusal.
        ]

    def _scope_check(self, path: str) -> str:
        """Resolve path under the host state_dir (scope). Absolute paths and
        traversal/symlinks that escape the root -> permission_denied. DEV-007 §8."""
        from dkpas.application.project_store import real_path   # D8: works inside AppContainer for new files
        root = real_path(str(self.ctx.state_dir))
        p = path if os.path.isabs(path) else os.path.join(root, path)
        rp = real_path(p)
        # allow the path itself or anything under the root
        if rp != root and not rp.startswith(root + os.sep):
            raise PermissionError(f"path '{path}' out of scope (root={root})")
        return rp

    def call(self, method, params):
        params = params or {}
        if method == "as.status":
            st = self._ctrl.status()
            st["engine"] = "dkpas 0.7.0"
            st["native"] = self._native_available
            return st
        if method == "as.transport.play":
            if not self._native_available:
                raise PermissionError("native engine not built (SDK-free); play unavailable")
            res = self._ctrl.play(self._play_device)
            return res
        if method == "as.transport.stop":
            return self._ctrl.stop()
        if method == "as.render":
            return self._render(params)
        if method in ("as.project.open", "as.project.import"):
            return self._open_project(params)
        if method in ("as.ai.preview", "as.ai.apply"):
            # Without the host grant: permission_denied. With it: not implemented in this version — a typed
            # "unavailable", never a fake result (the supplier fell through to KeyError after the request).
            if "ai.generate" not in (getattr(self.ctx, "granted", None) or ()):
                raise PermissionError("ai.generate grant not present")
            raise FeatureUnavailable("AI preview/apply is not available in this version of DKP Audio Studio")
        raise KeyError(method)

    def _open_project(self, params):
        path = params.get("path")
        if not path:
            raise ValueError("open requires 'path'")
        scoped = self._scope_check(path)
        res = self._ctrl.open_project(scoped)
        return {"session_id": res["session_id"], "revision": res["revision"],
                "project_root": res["project_root"],
                "missing_assets": res.get("missing_assets", [])}

    def _render(self, params):
        path = params.get("path")
        if not path:
            raise ValueError("render requires 'path'")
        scoped = self._scope_check(path)
        # No project loaded -> state error (not a 440Hz demo or silence).
        if not self._ctrl.session.clips and not self._ctrl.session.tracks:
            raise RuntimeError("no project loaded: open a project before render")
        # DKP OS (D5/D8): the production render service with the native engine — no silent switch to the
        # Python reference when the engine is missing (a typed "unavailable" error instead)
        res = self._ctrl.export(scoped, engine="native")
        return {"path": res.path, "frames": res.frames,
                "sample_rate": res.sample_rate, "channels": res.channels,
                "revision": res.revision, "bytes": res.bytes, "sha256": res.sha256, "engine": res.engine}

    def shutdown(self):
        self._ctrl.shutdown()


def entry(ctx):
    """Contract entry point: ctx -> handler. Called by module_boot (real DKP-OS)
    or by the standalone __main__ loop below."""
    return ASHandler(ctx)


# ---- Standalone mini-module_boot (probe / standalone use) ----
def _error(exc):
    code = "failed"
    for cls, c in ((PermissionError, "permission_denied"), (FileNotFoundError, "not_found"),
                   (KeyError, "not_found"), (ValueError, "invalid_params"), (TypeError, "invalid_params")):
        if isinstance(exc, cls): code = c; break
    if hasattr(exc, "code"): code = str(getattr(exc, "code"))
    return {"code": code, "message": str(exc)[:4000]}


def main():
    ctx = _StandaloneContext(sys.stdout)
    handler = entry(ctx)
    for raw in sys.stdin:
        if len(raw) > MAX_LINE:
            ctx._send({"id": None, "error": {"code": "oversized_line", "message": "session terminated"}})
            return 1
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            ctx._send({"id": None, "error": {"code": "malformed_json", "message": "session terminated"}})
            return 1
        rid = msg.get("id")
        # Accept `method` (real contract) and `cmd` (legacy alias) for interop.
        method = msg.get("method") or msg.get("cmd")
        params = msg.get("params") or {}
        if not method:
            ctx._send({"id": rid, "error": {"code": "invalid_params", "message": "missing method"}})
            continue
        try:
            if method == "dkp.hello":
                result = {"protocol": PROTOCOL, "module": ctx.module_id,
                          "commands": list(handler.commands())}
            else:
                result = handler.call(method, params)
            ctx._send({"id": rid, "result": result})
        except Exception as e:
            ctx._send({"id": rid, "error": _error(e)})
    handler.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
