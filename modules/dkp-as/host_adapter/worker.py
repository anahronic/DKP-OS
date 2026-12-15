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

# R1-F: inside the module sandbox, loading SciPy's BLAS DLL after the other native libraries of the module had been
# loaded hung forever in the DLL initialisation (faulthandler: scipy/linalg/blas.py, create_module; seen in the
# export of tests/test_audio_studio.py; a fresh sandboxed process loads it in 1.5 s). SciPy's DSP is therefore loaded
# first, before NumPy's consumers and the engine; BLAS runs single-threaded (Audio Studio needs no BLAS threads).
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")
try:                                    # load SciPy's DSP (and its BLAS) first, before any other native library
    import scipy.signal  # noqa: F401,E402
except ImportError:
    pass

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
        # DKP OS (R1-B): with the user's audio.playback / audio.record permissions the sound card is reached
        # through the DKP OS audio broker (the sandbox itself has no device access). Without them only the
        # explicit, labelled fakeA test device is available.
        self._ctrl.host_only_devices = True          # inside DKP OS: devices only through the DKP OS broker
        self._audio_granted = set()
        self._sync_grants()
        self._play_device = DeviceConfig(backend="fakeA", device_id="fakeA",
                                         mode=DEV_DUPLEX, is_test_device=True,
                                         label="fakeA (host test, 440 Hz)")
        self._ctrl.select_device(self._play_device)  # R1-E: a Live launch starts the transport on this device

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
            # R1-B: sound devices through DKP OS (the user's audio.playback / audio.record permissions)
            {"id": "as.audio.devices", "title": "Audio Studio: звуковые устройства", "permissions": ["read"],
             "shared": False},
            {"id": "as.audio.select", "title": "Audio Studio: выбрать звуковое устройство", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "device_id": {"type": "string"}, "mode": {"type": "integer"}, "name": {"type": "string"}}}},
            {"id": "as.track.arm", "title": "Audio Studio: готовность дорожки к записи", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "track_id": {"type": "string"}, "armed": {"type": "boolean"},
                 "monitor": {"type": "string", "enum": ["off", "auto", "in"]}}, "required": ["track_id"]}},
            {"id": "as.record.start", "title": "Audio Studio: начать запись", "permissions": ["write"], "shared": False},
            {"id": "as.transport.loop", "title": "Audio Studio: петля транспорта", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "start": {"type": "integer"}, "end": {"type": "integer"}, "enabled": {"type": "boolean"}},
                 "required": ["start", "end"]}},
            {"id": "as.record.stop", "title": "Audio Studio: остановить запись", "permissions": ["write"],
             "shared": False},
        ] + self._live_commands()

    @staticmethod
    def _live_commands():
        """R1-E: Live session. Every launch/stop happens at the engine's quantised sample; as.live.poll returns
        the grid state and the transitions with their exact samples."""
        S = {"type": "string"}
        I = {"type": "integer"}
        Q = {"type": ["string", "number"]}

        def cmd(cid, title, perm, props=None, required=()):
            c = {"id": cid, "title": f"Audio Studio Live: {title}", "permissions": [perm], "shared": False}
            if props is not None:
                c["params"] = {"type": "object", "properties": props, "required": list(required)}
            return c
        return [
            cmd("as.live.poll", "состояние сетки", "read"),
            cmd("as.live.launch", "запустить клип", "write", {"track_id": S, "scene": I, "quantization": Q},
                ("track_id", "scene")),
            cmd("as.live.release", "отпустить клип (gate/repeat)", "write", {"track_id": S, "scene": I},
                ("track_id", "scene")),
            cmd("as.live.scene", "запустить сцену", "write", {"scene": I, "quantization": Q}, ("scene",)),
            cmd("as.live.stop", "остановить дорожку", "write", {"track_id": S, "quantization": Q}, ("track_id",)),
            cmd("as.live.stop_all", "остановить все клипы", "write", {"quantization": Q}),
            cmd("as.live.back", "вернуться к аранжировке", "write", {"track_id": S}),
            cmd("as.live.panic", "аварийная остановка", "write"),
            cmd("as.live.tempo", "сменить темп", "write", {"bpm": {"type": "number"}, "quantization": Q}, ("bpm",)),
            cmd("as.live.master_mute", "заглушить мастер", "write", {"muted": {"type": "boolean"}}),
            cmd("as.live.capture.start", "записывать исполнение в аранжировку", "write"),
            cmd("as.live.capture.stop", "завершить запись исполнения", "write"),
            cmd("as.live.record.start", "записать клип в пустой слот", "write",
                {"track_id": S, "scene": I, "quantization": Q}, ("track_id", "scene")),
            cmd("as.live.record.stop", "закончить запись клипа", "write", {"quantization": Q}),
            cmd("as.live.learn", "назначить контроллер", "write", {"action": S, "track_id": S, "scene": I},
                ("action",)),
            cmd("as.live.midi", "сообщение контроллера", "write",
                {"kind": I, "channel": I, "data1": I, "data2": I}, ("kind", "channel", "data1", "data2")),
            cmd("as.live.key", "клавиша", "write", {"name": S, "pressed": {"type": "boolean"}}, ("name",)),
            cmd("as.live.slot.set", "поместить клип в слот", "write",
                {"track_id": S, "scene": I, "clip_id": S, "take_id": S, "midi_asset_id": S, "loop": {"type": "boolean"},
                 "launch_mode": S, "quantization": Q, "follow_action": S, "follow_after": {"type": "number"},
                 "legato": {"type": "boolean"}}, ("track_id", "scene")),
            cmd("as.live.slot.clear", "очистить слот", "write", {"track_id": S, "scene": I}, ("track_id", "scene")),
            cmd("as.live.scene.set", "сцена (имя, темп)", "write",
                {"scene": I, "name": S, "tempo": {"type": ["number", "null"]}}, ("scene",)),
            cmd("as.live.quantization", "квантование запуска", "write", {"value": S}, ("value",)),
            # R1-F: master loudness meter (EBU Mode) and stems
            {"id": "as.meter.loudness", "title": "Audio Studio: громкость мастера (EBU R 128)", "permissions": ["read"],
             "shared": False},
            {"id": "as.meter.control", "title": "Audio Studio: измеритель громкости (сброс, пауза)",
             "permissions": ["write"], "shared": False, "params": {"type": "object", "properties": {
                 "op": {"type": "string", "enum": ["reset", "pause", "run"]}}, "required": ["op"]}},
            {"id": "as.restore.analyze", "title": "Audio Studio: анализ клипа (щелчки, гул, клиппинг)",
             "permissions": ["read"], "shared": False,
             "params": {"type": "object", "properties": {"clip_id": {"type": "string"}}, "required": ["clip_id"]}},
            {"id": "as.restore.preview", "title": "Audio Studio: реставрация — прослушивание A/B", "permissions": ["read"],
             "shared": False, "params": {"type": "object", "properties": {
                 "clip_id": {"type": "string"}, "chain": {"type": "array"}, "start": {"type": "integer"},
                 "length": {"type": "integer"}, "selection": {"type": "array"}}, "required": ["clip_id", "chain"]}},
            {"id": "as.restore.apply", "title": "Audio Studio: реставрация клипа", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "clip_id": {"type": "string"}, "chain": {"type": "array"}, "selection": {"type": "array"}},
                 "required": ["clip_id", "chain"]}},
            {"id": "as.render.stems", "title": "Audio Studio: экспорт стемов", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {"path": {"type": "string"}},
                                          "required": ["path"]}},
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

    def _sync_grants(self):
        """Grants arrive with dkp.hello (after entry): attach the broker as soon as they are known."""
        granted = tuple(getattr(self.ctx, "granted", None) or ())
        self._audio_granted = {g for g in ("audio.playback", "audio.record") if g in granted}
        if self._audio_granted and self._ctrl.device_broker is None and hasattr(self.ctx, "request"):
            from dkpas.application.device_broker import HostDeviceBroker  # type: ignore
            self._ctrl.device_broker = HostDeviceBroker(self.ctx.request, str(self.ctx.state_dir))

    def call(self, method, params):
        params = params or {}
        self._sync_grants()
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
        if method == "as.audio.devices":
            return self._ctrl.list_devices()
        if method == "as.audio.select":
            return self._select_device(params)
        if method == "as.track.arm":
            tid = params.get("track_id")
            if not isinstance(tid, str):
                raise ValueError("track_id")
            if "monitor" in params:
                self._ctrl.set_monitor(tid, str(params["monitor"]))
            rev = self._ctrl.set_record_armed(tid, bool(params.get("armed", True)))
            return {"revision": rev}
        if method == "as.record.start":
            return self._ctrl.start_recording()
        if method == "as.transport.loop":
            return self._ctrl.set_loop(int(params["start"]), int(params["end"]), bool(params.get("enabled", True)))
        if method == "as.record.stop":
            return self._ctrl.stop_recording()
        if method == "as.transport.stop":
            return self._ctrl.stop()
        if method == "as.render":
            return self._render(params)
        if method in ("as.project.open", "as.project.import"):
            return self._open_project(params)
        if method == "as.meter.loudness":
            return {"loudness": self._ctrl.loudness()}
        if method == "as.meter.control":
            return self._ctrl.loudness_control(str(params.get("op")))
        if method.startswith("as.restore."):
            from dkpas.application.restoration_service import RestorationError  # type: ignore
            try:
                rs = self._ctrl.restoration
                if method == "as.restore.analyze":
                    return rs.analyze(str(params["clip_id"]))
                if method == "as.restore.preview":
                    r = rs.preview(str(params["clip_id"]), list(params["chain"]), int(params.get("start", 0)),
                                   params.get("length"), params.get("selection"))
                    return {k: v for k, v in r.items() if k not in ("processed", "difference")}
                if method == "as.restore.apply":
                    return rs.apply(str(params["clip_id"]), list(params["chain"]), params.get("selection"))
            except RestorationError as e:
                e.code = {"not_found": "invalid_params", "invalid": "invalid_params", "state": "context_unavailable",
                          "cancelled": "cancelled"}.get(e.code, "failed")
                raise
            raise KeyError(method)
        if method == "as.render.stems":
            return self._ctrl.export_stems(self._scope_check(str(params["path"])))
        if method.startswith("as.live."):
            from dkpas.application.live_service import LiveError  # type: ignore
            try:
                return self._live(method[len("as.live."):], params)
            except LiveError as e:
                # DKP OS command vocabulary: a refused Live action is a parameter or context problem, not a crash
                e.code = {"not_found": "invalid_params", "invalid": "invalid_params", "unsupported": "invalid_params",
                          "state": "context_unavailable", "device": "context_unavailable",
                          "busy": "budget_exceeded"}.get(e.code, "failed")
                raise
        if method in ("as.ai.preview", "as.ai.apply"):
            # Without the host grant: permission_denied. With it: not implemented in this version — a typed
            # "unavailable", never a fake result (the supplier fell through to KeyError after the request).
            if "ai.generate" not in (getattr(self.ctx, "granted", None) or ()):
                raise PermissionError("ai.generate grant not present")
            raise FeatureUnavailable("AI preview/apply is not available in this version of DKP Audio Studio")
        raise KeyError(method)

    def _live(self, op, p):
        """R1-E: Live commands (dkpas.application.live_service)."""
        lv = self._ctrl.live
        q = p.get("quantization")
        if op == "poll":
            return lv.poll()
        if op == "launch":
            return lv.launch(str(p["track_id"]), int(p["scene"]), q)
        if op == "release":
            return lv.release(str(p["track_id"]), int(p["scene"])) or {}
        if op == "scene":
            return lv.launch_scene(int(p["scene"]), q)
        if op == "stop":
            return lv.stop(str(p["track_id"]), q)
        if op == "stop_all":
            return lv.stop_all(q)
        if op == "back":
            return lv.back_to_arrangement(p.get("track_id"))
        if op == "panic":
            return lv.panic()
        if op == "tempo":
            return lv.set_tempo(float(p["bpm"]), q)
        if op == "master_mute":
            return lv.master_mute(p.get("muted"))
        if op == "capture.start":
            return lv.capture_start()
        if op == "capture.stop":
            return lv.capture_stop()
        if op == "record.start":
            return lv.record_slot(str(p["track_id"]), int(p["scene"]), q)
        if op == "record.stop":
            return lv.record_slot_stop(q)
        if op == "learn":
            return lv.learn(str(p["action"]), p.get("track_id"), int(p.get("scene", -1)))
        if op == "midi":
            return lv.handle_midi(int(p["kind"]), int(p["channel"]), int(p["data1"]), int(p["data2"])) or {}
        if op == "key":
            return lv.handle_key(str(p["name"]), bool(p.get("pressed", True))) or {}
        if op == "slot.set":
            return self._ctrl.live_set_slot(str(p["track_id"]), int(p["scene"]), p)
        if op == "slot.clear":
            return self._ctrl.live_clear_slot(str(p["track_id"]), int(p["scene"]))
        if op == "scene.set":
            return self._ctrl.live_set_scene(int(p["scene"]), p.get("name"), p.get("tempo", "keep"))
        if op == "quantization":
            return self._ctrl.live_set_quantization(str(p["value"]))
        raise KeyError(f"as.live.{op}")

    def _select_device(self, params):
        """Choose the device of play/record: a physical device through DKP OS (needs the permission of its
        direction), or a test driver by name."""
        dev_id = params.get("device_id")
        mode = int(params.get("mode", 1))
        if mode not in (1, 2, 3):
            raise ValueError("mode: 1 playback, 2 capture, 3 duplex")
        if dev_id in ("fakeA", "fakeB", "null"):
            self._play_device = self._DeviceConfig.test(dev_id, mode=mode)
        else:
            need = {"audio.playback"} if mode == 1 else {"audio.record"} if mode == 2 else {"audio.playback", "audio.record"}
            if not need <= self._audio_granted:
                raise PermissionError(f"DKP OS permission needed: {', '.join(sorted(need - self._audio_granted))}")
            if not isinstance(dev_id, str) or not dev_id:
                cfg = self._DeviceConfig.system_default(mode)
            else:
                cfg = self._DeviceConfig.physical(dev_id, str(params.get("name") or dev_id), mode=mode)
            self._play_device = cfg
        self._ctrl.select_device(self._play_device)
        return {"device": self._play_device.label, "mode": mode, "test": self._play_device.is_test_device}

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
                "revision": res.revision, "bytes": res.bytes, "sha256": res.sha256, "engine": res.engine,
                "loudness": (res.report or {}).get("loudness"), "qc": (res.report or {}).get("qc")}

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
