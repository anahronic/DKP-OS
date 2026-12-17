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
        self._ctrl.start_autosave()                  # R1-G: a changed project is autosaved at least every 60 s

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
             "params": {"type": "object", "properties": {
                 "path": {"type": "string"}, "format": {"type": "string"}, "sample_rate": {"type": "integer"},
                 "bit_depth": {"type": "integer"}, "dither": {"type": "string"},
                 "normalize_lufs": {"type": ["number", "null"]}, "ceiling_db": {"type": "number"},
                 "quality": {"type": "number"}, "channels": {"type": "integer"}, "tail_seconds": {"type": "number"}},
                 "required": ["path"]}},
            {"id": "as.project.open", "title": "Audio Studio: открыть проект", "permissions": ["read"], "shared": False,
             "params": {"type": "object", "properties": {"path": {"type": "string"},
                                                         "discard_changes": {"type": "boolean"}},
                        "required": ["path"]}},
            # R1-B: sound devices through DKP OS (the user's audio.playback / audio.record permissions)
            {"id": "as.audio.devices", "title": "Audio Studio: звуковые устройства", "permissions": ["read"],
             "shared": False},
            {"id": "as.audio.select", "title": "Audio Studio: выбрать звуковое устройство", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "device_id": {"type": "string"}, "mode": {"type": "integer"}, "name": {"type": "string"},
                 "block": {"type": "integer", "enum": [64, 128, 256, 512, 1024, 2048]}}}},
            {"id": "as.track.arm", "title": "Audio Studio: готовность дорожки к записи", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "track_id": {"type": "string"}, "armed": {"type": "boolean"},
                 "monitor": {"type": "string", "enum": ["off", "auto", "in"]}}, "required": ["track_id"]}},
            {"id": "as.record.start", "title": "Audio Studio: начать запись", "permissions": ["write"], "shared": False,
             "params": {"type": "object", "properties": {"punch_in": {"type": "integer"},
                                                         "punch_out": {"type": "integer"}}}},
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
            prefix = "Audio Studio Live" if cid.startswith("as.live.") else "Audio Studio"
            c = {"id": cid, "title": f"{prefix}: {title}", "permissions": [perm], "shared": False}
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
            # R1-G: project, tracks, edits, import and plugins for the DKP OS Audio Studio panel
            cmd("as.project.list", "проекты", "read"),
            cmd("as.project.new", "новый проект", "write", {"name": S, "sample_rate": I, "bpm": {"type": "number"},
                                                             "discard_changes": {"type": "boolean"}}, ("name",)),
            cmd("as.project.save", "сохранить проект", "write"),
            cmd("as.project.state", "состояние проекта", "read"),
            cmd("as.project.recover", "восстановление после сбоя", "write",
                {"action": {"type": "string", "enum": ["autosave", "discard", "keep", "take"]}, "rel_path": S},
                ("action",)),
            cmd("as.track.add", "добавить дорожку", "write", {"kind": S, "name": S}, ("kind",)),
            cmd("as.track.set", "параметры дорожки", "write",
                {"track_id": S, "gain_db": {"type": "number"}, "pan": {"type": "number"}, "muted": {"type": "boolean"},
                 "solo": {"type": "boolean"}, "name": S}, ("track_id",)),
            cmd("as.edit.undo", "отменить", "write"),
            cmd("as.edit.redo", "повторить", "write"),
            cmd("as.clip.import", "импорт аудиофайла", "write", {"path": S, "track_id": S, "start_s": {"type": "number"}},
                ("path", "track_id")),
            cmd("as.plugin.scan", "найти плагины (CLAP, VST3)", "write", {"force": {"type": "boolean"}}),
            cmd("as.plugin.list", "найденные плагины", "read"),
            cmd("as.plugin.add", "вставить плагин на дорожку", "write", {"track_id": S, "key": S},
                ("track_id", "key")),
            cmd("as.plugin.params", "параметры плагина", "read", {"device_id": S}, ("device_id",)),
            cmd("as.plugin.set", "параметр плагина", "write", {"device_id": S, "param_id": I,
                                                               "value": {"type": "number"}},
                ("device_id", "param_id", "value")),
            cmd("as.plugin.gui", "окно плагина", "write", {"device_id": S}, ("device_id",)),
            cmd("as.plugin.status", "состояние плагинов", "read"),
            cmd("as.plugin.restart", "перезапустить плагин", "write", {"device_id": S}, ("device_id",)),
            cmd("as.midi.clip.set", "MIDI-клип (ноты)", "write",
                {"track_id": S, "clip_id": S, "notes": {"type": "array"}, "length_ticks": I, "start_tick": I},
                ("track_id", "notes", "length_ticks")),
            cmd("as.midi.clip.get", "ноты MIDI-клипа", "read", {"clip_id": S}, ("clip_id",)),
            cmd("as.automation.set", "автоматизация параметра", "write",
                {"track_id": S, "param": S, "points": {"type": "array"}}, ("track_id", "param", "points")),
            cmd("as.automation.get", "автоматизация дорожки", "read", {"track_id": S}, ("track_id",)),
            cmd("as.clip.move", "переместить клип", "write",
                {"clip_id": S, "start_s": {"type": "number"}, "track_id": S}, ("clip_id", "start_s")),
            cmd("as.clip.trim", "обрезать клип", "write",
                {"clip_id": S, "start_s": {"type": ["number", "null"]}, "end_s": {"type": ["number", "null"]}},
                ("clip_id",)),
            cmd("as.clip.split", "разрезать клип", "write", {"clip_id": S, "at_s": {"type": "number"}},
                ("clip_id", "at_s")),
            cmd("as.clip.delete", "удалить клип", "write", {"clip_id": S}, ("clip_id",)),
            # R1-F: master loudness meter (EBU Mode) and stems
            {"id": "as.meter.loudness", "title": "Audio Studio: громкость мастера (EBU R 128)", "permissions": ["read"],
             "shared": False},
            {"id": "as.meter.tracks", "title": "Audio Studio: уровни дорожек", "permissions": ["read"],
             "shared": False},
            {"id": "as.engine.metrics", "title": "Audio Studio: метрики реального времени движка", "permissions": ["read"],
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
            {"id": "as.render.midi", "title": "Audio Studio: экспорт MIDI", "permissions": ["write"],
             "shared": False, "params": {"type": "object", "properties": {
                 "path": {"type": "string"}, "track_ids": {"type": "array"}}, "required": ["path"]}},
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
            a, b = params.get("punch_in"), params.get("punch_out")
            if (a is None) != (b is None) or (a is not None and not (0 <= int(a) < int(b))):
                raise ValueError("punch: punch_in < punch_out, both in samples")
            return self._ctrl.start_recording(punch=(int(a), int(b)) if a is not None else None)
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
        if method in _OPS_COMMANDS:
            from dkpas.application.project_ops import OpsError  # type: ignore
            from dkpas.application.studio_controller import ControllerError  # type: ignore
            from dkpas.plugins.host import PluginError  # type: ignore
            try:
                return self._ops(method, params)
            except (OpsError, ControllerError, PluginError) as e:
                e.code = ops_code(e.code)
                raise
        if method == "as.meter.loudness":
            return {"loudness": self._ctrl.loudness()}
        if method == "as.meter.tracks":
            return {"tracks": self._ctrl.track_meters()}
        if method == "as.engine.metrics":
            return self._ctrl.engine_metrics()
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
        if method == "as.render.midi":
            from dkpas.application.studio_controller import ControllerError  # type: ignore
            try:
                ids = params.get("track_ids")
                return self._ctrl.export_midi(self._scope_check(str(params["path"])),
                                              [str(x) for x in ids] if ids else None)
            except ControllerError as e:
                e.code = {"not_found": "invalid_params", "invalid": "context_unavailable"}.get(e.code, "failed")
                raise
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

    def _ops(self, method, p):
        from dkpas.application import project_ops as O  # type: ignore
        from dkpas.formats.project_io import MANIFEST_NAME  # type: ignore
        c = self._ctrl
        root = Path(str(self.ctx.state_dir))
        if method == "as.project.list":
            found = []
            for d in sorted(root.iterdir()) if root.is_dir() else []:
                if d.is_dir() and (d.suffix == ".dkpas" or (d / MANIFEST_NAME).exists()):
                    found.append(d.name)
            return {"projects": found, "current": c.project_root}
        if method == "as.project.new":
            self._unsaved_guard(p)
            name = str(p["name"]).strip()
            safe = "".join(ch for ch in name if ch.isalnum() or ch in " -_")[:80].strip() or "project"
            dest = self._scope_check(safe + ".dkpas")
            r = O.new_project(c, dest, name, int(p.get("sample_rate", 48000)), float(p.get("bpm", 120.0)))
            return {"session_id": r["session_id"], "project_root": r["project_root"]}
        if method == "as.project.save":
            return {"path": c.save_project()}
        if method == "as.project.state":
            st = O.state(c)
            st["recovery"] = c.recovery()
            st["autosave"] = {"last": c.last_autosave, "error": c.autosave_error, "interval_s": c.autosave_interval}
            return st
        if method == "as.project.recover":
            act = str(p["action"])
            if act == "autosave":
                return c.restore_autosave()
            if act == "discard":
                c.discard_autosave()
                return {"recovery": c.recovery()}
            if act == "keep":                                   # decide later: kept aside, autosave runs again
                return {"kept_as": c.keep_autosave_aside(), "recovery": c.recovery()}
            return c.restore_take(str(p.get("rel_path") or ""))
        if method == "as.track.add":
            return O.add_track(c, str(p["kind"]), p.get("name"))
        if method == "as.track.set":
            return O.set_track(c, str(p["track_id"]), **{k: p.get(k) for k in ("gain_db", "pan", "muted", "solo", "name")})
        if method == "as.edit.undo":
            return {"undone": bool(c.undo()), "revision": c.session.revision}
        if method == "as.edit.redo":
            return {"redone": bool(c.redo()), "revision": c.session.revision}
        if method == "as.clip.import":
            src = self._scope_check(str(p["path"]))
            try:
                return O.import_audio(c, src, str(p["track_id"]), float(p.get("start_s", 0.0)))
            finally:
                # audit R1-13: the copy DKP OS handed over in inbox/ is not kept (the project has its own copy)
                from dkpas.application.project_store import real_path   # type: ignore
                if os.path.dirname(src) == os.path.join(real_path(str(self.ctx.state_dir)), "inbox"):
                    try:
                        os.remove(src)
                    except OSError:
                        pass
        if method == "as.plugin.scan":
            # only the folders DKP OS opened to this module (permission plugins.read): never a guess at system paths
            dirs = [d for d in os.environ.get("DKPAS_PLUGIN_DIRS", "").split(os.pathsep) if d]
            if not dirs:
                raise O.OpsError("permission_denied", "plugin folders are not granted (permission plugins.read) "
                                                      "or there are no CLAP/VST3 folders on this system")
            return O.scan_plugins(c, dirs, force=bool(p.get("force", False)))
        if method == "as.plugin.list":
            return O.list_plugins(c)
        if method == "as.plugin.add":
            return O.add_plugin(c, str(p["track_id"]), str(p["key"]))
        if method == "as.plugin.params":
            return {"params": c.plugin_params(str(p["device_id"]))}
        if method == "as.plugin.set":
            return {"revision": c.set_plugin_param(str(p["device_id"]), int(p["param_id"]), float(p["value"]))}
        if method == "as.plugin.gui":
            return c.show_plugin_editor(str(p["device_id"]))
        if method == "as.plugin.status":
            return c.plugin_status()
        if method == "as.plugin.restart":
            c.restart_plugin(str(p["device_id"]))
            return c.plugin_status()
        if method == "as.midi.clip.set":
            return O.set_midi_clip(c, str(p["track_id"]), p["notes"], int(p["length_ticks"]),
                                   int(p.get("start_tick", 0)), (str(p["clip_id"]) if p.get("clip_id") else None))
        if method == "as.midi.clip.get":
            return O.get_midi_clip(c, str(p["clip_id"]))
        if method == "as.automation.set":
            return O.set_automation(c, str(p["track_id"]), str(p["param"]), p["points"])
        if method == "as.automation.get":
            return O.get_automation(c, str(p["track_id"]))
        if method == "as.clip.move":
            return O.move_clip(c, str(p["clip_id"]), float(p["start_s"]),
                               str(p["track_id"]) if p.get("track_id") else None)
        if method == "as.clip.trim":
            return O.trim_clip(c, str(p["clip_id"]), p.get("start_s"), p.get("end_s"))
        if method == "as.clip.split":
            return O.split_clip(c, str(p["clip_id"]), float(p["at_s"]))
        if method == "as.clip.delete":
            return O.delete_clip(c, str(p["clip_id"]))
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
        if params.get("block") is not None:
            self._ctrl.set_block_size(int(params["block"]))     # AT-06: 128 frames at 48 kHz
        import dataclasses
        self._play_device = dataclasses.replace(self._play_device, block_size=self._ctrl.block_size)
        self._ctrl.select_device(self._play_device)
        return {"device": self._play_device.label, "mode": mode, "test": self._play_device.is_test_device,
                "block": self._ctrl.block_size}

    def _open_project(self, params):
        path = params.get("path")
        if not path:
            raise ValueError("open requires 'path'")
        scoped = self._scope_check(path)
        self._unsaved_guard(params)
        res = self._ctrl.open_project(scoped)
        return {"session_id": res["session_id"], "revision": res["revision"],
                "project_root": res["project_root"],
                "missing_assets": res.get("missing_assets", []), "recovery": res.get("recovery")}

    def _unsaved_guard(self, params):
        """Another project would replace one with unsaved changes: refused unless the caller says to discard them
        (the DKP OS panel asks the user first). Data is never dropped silently."""
        from dkpas.application.project_ops import OpsError  # type: ignore
        if self._ctrl.dirty and self._ctrl.project_root and not params.get("discard_changes"):
            raise OpsError("context_unavailable", "the open project has unsaved changes: save them or pass "
                                                  "discard_changes")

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
        spec = self._spec(params)
        res = self._ctrl.export(scoped, spec, engine="native")
        return {"path": res.path, "frames": res.frames,
                "sample_rate": res.sample_rate, "channels": res.channels,
                "revision": res.revision, "bytes": res.bytes, "sha256": res.sha256, "engine": res.engine,
                "loudness": (res.report or {}).get("loudness"), "qc": (res.report or {}).get("qc")}

    def _spec(self, params):
        """RenderSpec from the request (R1-F export options); unspecified values come from the project."""
        import copy as _copy
        from dkpas.domain.model import RenderSpec  # type: ignore
        base = _copy.deepcopy(self._ctrl.session.render_spec)
        keys = {"format": "format", "sample_rate": "sample_rate", "bit_depth": "bit_depth", "dither": "dither",
                "normalize_lufs": "normalize_to_lufs", "ceiling_db": "ceiling_db", "quality": "quality",
                "channels": "channels", "tail_seconds": "tail_seconds"}
        d = base.to_dict()
        for k, attr in keys.items():
            if k in params:
                d[attr] = params[k]
        if "sample_rate" not in params:
            d["sample_rate"] = int(self._ctrl.session.sample_rate)
        return RenderSpec.from_dict(d)

    def shutdown(self):
        self._ctrl.shutdown()


def entry(ctx):
    """Contract entry point: ctx -> handler. Called by module_boot (real DKP-OS)
    or by the standalone __main__ loop below."""
    return ASHandler(ctx)


# ---- Standalone mini-module_boot (probe / standalone use) ----
def ops_code(code: str) -> str:
    """Typed refusals of the studio -> DKP OS command codes. A refusal ("not now": a stopped plugin, unsaved
    changes, a plugin editor this platform cannot show) is context_unavailable; a plugin that crashed or hung during
    the call is a failure (audit R1-10: it was reported as context_unavailable and a bound action dropped it)."""
    return {"not_found": "invalid_params", "invalid": "invalid_params", "exists": "invalid_params",
            "state": "context_unavailable", "context_unavailable": "context_unavailable",
            "refused": "context_unavailable", "unavailable": "context_unavailable",
            "permission_denied": "permission_denied"}.get(code, "failed")


_OPS_COMMANDS = frozenset({
    "as.project.list", "as.project.new", "as.project.save", "as.project.state", "as.track.add", "as.track.set",
    "as.edit.undo", "as.edit.redo", "as.clip.import", "as.plugin.scan", "as.plugin.list", "as.plugin.add",
    "as.plugin.params", "as.plugin.set", "as.plugin.gui", "as.plugin.status", "as.plugin.restart",
    "as.project.recover", "as.midi.clip.set", "as.midi.clip.get", "as.automation.set", "as.automation.get",
    "as.clip.move", "as.clip.trim", "as.clip.split", "as.clip.delete"})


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
