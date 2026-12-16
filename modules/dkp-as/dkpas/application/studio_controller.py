# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""StudioController — the single application service (DEV-007 §2 / AS7-02).

WHY THIS EXISTS
---------------
Before v0.7.0 there was no orchestrator: the GUI built its own native graph and
started its own device (`_open_device("null")`), the host worker kept a second
fake `_state`/`_position`, and the CLI rendered through the Python oracle with
no transport at all. Three callers, three state machines, three export paths.
The result (per the coordinator) was "component test PASS, product function
FAIL": the C++ engine was tested, but the Qt button still drove the old path.

StudioController is the ONE place that:
  * owns the canonical Session + UndoStack (model = source of truth);
  * derives the native graph from a specific Session revision (graph = derived);
  * drives ONE NativeEngine with ONE device (selected, not hardcoded null);
  * renders offline from an immutable snapshot via a NEW graph instance — the
    live engine/transport are never mutated by export;
  * exposes status from REAL native transport telemetry (position, meters), not
    a flipped boolean.

GUI, CLI and the host adapter all call this service. The Python RenderEngine
remains an independent oracle (used by the CLI `render` path and by tests); it
is NEVER an invisible fallback in the production transport.

INVARIANTS (enforced here + checked by tests)
  * Session mutation (gain/pan/mute/solo/record/MIDI/clip) goes through
    execute_edit -> UndoStack -> publish_revision. No direct field writes.
  * Offline export takes self.snapshot() (a deepcopy) and compiles a throwaway
    graph; the live engine's graph/transport are untouched.
  * select_device chooses the device; play() opens THAT device (duplex when any
    track is record-armed). "null"/"fakeA"/"fakeB" are explicit test devices,
    never a hidden substitution for a missing physical device.
  * On open/start failure the engine is stopped, the device released, and state
    rolled back; success is reported only after a confirmed start.
"""
from __future__ import annotations

import copy
import hashlib
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..util import ensure_dir
from ..domain.model import (ASSET_KIND_AUDIO, Asset, Clip, RenderSpec, Session,
                            TRACK_AUDIO, TRACK_MASTER, TRACK_INSTRUMENT, TRACK_MIDI,
                            Take, Track)
from ..domain.undo import (Command, UndoStack, cmd_add_asset, cmd_add_clip,
                           cmd_composite, cmd_set_gain, cmd_set_mute,
                           cmd_set_pan, cmd_set_record_armed, cmd_set_solo)
from .render_plan import (EmptyProjectError, RenderPlan, RenderRangeError,
                          clip_frame_span, make_render_plan, tick_to_frame)


# --------------------------------------------------------------------------
# Device selection (AS7-02 / DEV-007 §4)
# --------------------------------------------------------------------------
# Mirrors native/include/dkpas/device.h mode constants.
DEV_NULL = 0
DEV_PLAYBACK = 1
DEV_CAPTURE = 2
DEV_DUPLEX = 3

# Explicit test drivers (DEV-007 §4): "Null/fake only by explicit test-mode
# choice, with visible marking, not a hidden substitution."
TEST_DEVICES = {"null", "fakeA", "fakeB"}


@dataclass
class DeviceConfig:
    """A persisted, user-confirmed device choice. ``backend`` is "miniaudio" for
    a physical device or "null"/"fakeA"/"fakeB" for an explicit test driver.
    ``device_id`` is the native id (stable "playback:<hash>:<n>" / "capture:…", "<playback>+<capture>" for
    duplex, "null", "fakeA", "fakeB") or None for the system default device of the mode.

    DKP OS (D3, AS8R-03): the default is the system default *physical* output — a test driver only by explicit
    choice and visibly marked ("[TEST] …"); no device -> a typed error, never a synthetic substitute."""
    backend: str = "miniaudio"
    device_id: Optional[str] = None
    mode: int = DEV_PLAYBACK
    sample_rate: int = 48000
    channels: int = 2
    block_size: int = 256
    is_test_device: bool = False
    label: str = "System default output"

    @property
    def is_capture(self) -> bool:
        return self.mode in (DEV_CAPTURE, DEV_DUPLEX)

    @classmethod
    def system_default(cls, mode: int = DEV_PLAYBACK) -> "DeviceConfig":
        label = {DEV_PLAYBACK: "System default output", DEV_CAPTURE: "System default input",
                 DEV_DUPLEX: "System default input + output"}.get(mode, "System default device")
        return cls(backend="miniaudio", device_id=None, mode=mode, is_test_device=False, label=label)

    @classmethod
    def physical(cls, device_id: str, name: str, mode: int = DEV_PLAYBACK) -> "DeviceConfig":
        if not device_id or device_id in TEST_DEVICES:
            raise ValueError(f"not a physical device id: {device_id!r}")
        return cls(backend="miniaudio", device_id=device_id, mode=mode, is_test_device=False, label=name)

    @classmethod
    def test(cls, name: str = "fakeA", mode: int = DEV_DUPLEX) -> "DeviceConfig":
        """Explicit test driver: null (silence), fakeA (440 Hz input), fakeB (880 Hz input)."""
        if name not in TEST_DEVICES:
            raise ValueError(f"unknown test device {name!r}")
        what = {"null": "silent input", "fakeA": "440 Hz synthetic input", "fakeB": "880 Hz synthetic input"}[name]
        return cls(backend=name, device_id=name, mode=mode, is_test_device=True, label=f"[TEST] {name} — {what}")


@dataclass
class ExportResult:
    path: str
    frames: int
    sample_rate: int
    channels: int
    revision: int
    plan: RenderPlan
    bytes: int = 0
    sha256: str = ""
    engine: str = "native"
    report: Optional[Dict[str, Any]] = None        # R1-F: render log (loudness, QC, conversion, dither)
    report_path: Optional[str] = None


class ControllerError(Exception):
    """Typed controller failure. ``code`` matches the host error taxonomy."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------
# StudioController
# --------------------------------------------------------------------------
class StudioController:
    def __init__(self, session: Optional[Session] = None,
                 project_root: Optional[str] = None,
                 asset_loader: Optional[Callable[[Asset], object]] = None,
                 block_size: int = 256) -> None:
        self.session = session or self._new_session()
        self.stack = UndoStack(self.session)
        self.project_root = project_root
        self._loader = asset_loader
        self._block_size = int(block_size)
        self._engine = None          # NativeEngine, lazily created
        # AS8R-01 (DKP OS): the controller never keeps a NativeGraph handed to the engine (the engine owns and
        # frees it). It tracks revisions instead: requested (model), applied (engine accepted the graph),
        # pending (BUSY — retried), last_apply_error (compile/ABI failure, visible in status()).
        self.applied_revision: Optional[int] = None
        # D4: the graph the engine holds — its topology key, its mix nodes and the mix values sent to them
        self._graph_topology: Optional[str] = None
        self._mix_nodes: Dict[str, str] = {}
        self._mix_sent: Dict[str, Dict[int, float]] = {}
        # R1-B: set by the DKP OS module adapter — physical devices through the DKP OS audio broker. Inside DKP OS
        # (module sandbox) a physical device is never opened directly, even where the OS would allow it.
        self.device_broker = None
        self.host_only_devices = bool(os.environ.get("DKP_MODULE_ID"))
        # R1-E: Live session (grid launches, scenes, capture into the arrangement, slot recording, mappings)
        from .live_service import LiveSession
        self.live = LiveSession(self)
        from .restoration_service import RestorationService        # R1-F: restoration on clips (derived assets)
        self.restoration = RestorationService(self)
        # R1-D: plugin hosts of this session (created on first use)
        self._plugins = None
        self.plugin_registry = None
        self.trusted_plugins: set = set()
        self._param_target_seq: Optional[int] = None
        self._param_rev: Optional[int] = None
        self.pending_revision: Optional[int] = None
        self.last_apply_error: Optional[str] = None
        self._device: Optional[DeviceConfig] = None
        self._capturing = False
        self._capture_path: Optional[str] = None
        self._capture_meta: Dict[str, Any] = {}
        self._lock = threading.RLock()
        self.asset_issues: list = []          # D2: missing/changed project files (block play/render/save)
        self.last_save = None
        self._publish_revision()
        self.saved_revision = int(self.session.revision)

    # ---- model helpers --------------------------------------------------
    @staticmethod
    def _new_session() -> Session:
        m = Track(id="master", name="Master", kind=TRACK_MASTER, gain_db=-1.0)
        return Session(id="studio", name="Untitled", tracks=[m])

    def _publish_revision(self) -> int:
        self.session.revision = int(getattr(self.session, "revision", 0)) + 1
        return self.session.revision

    def set_asset_loader(self, loader: Callable[[Asset], object]) -> None:
        self._loader = loader

    def loader(self) -> Callable[[Asset], object]:
        if self._loader is not None:
            return self._loader
        return self._default_loader

    def _default_loader(self, asset: Asset):
        """Assets of the current project (no cwd fallback): the bytes are verified by SHA-256 (D2)."""
        from .project_store import StoreError, load_asset
        try:
            return load_asset(self.project_root, asset)
        except StoreError as e:
            raise ControllerError(e.code, str(e)) from None

    def snapshot(self) -> Tuple[Session, Callable[[Asset], object]]:
        """An immutable deepcopy of the current revision + a loader bound to THIS revision's project folder
        (captured now, not the controller's future root): a project switch or a file replaced after the snapshot
        is a typed error, never a different sound (D2). Offline render compiles a throwaway graph from this; the
        live engine is never touched. DEV-007 §2."""
        if self._loader is not None:
            return copy.deepcopy(self.session), self._loader
        root = self.project_root

        def bound(asset: Asset, _root=root):
            from .project_store import StoreError, load_asset
            try:
                return load_asset(_root, asset)
            except StoreError as e:
                raise ControllerError(e.code, str(e)) from None
        return copy.deepcopy(self.session), bound

    # ---- project I/O (one transactional store: application/project_store.py, D2) ----
    def _require_assets_ok(self, action: str) -> None:
        """Missing or modified assets are a typed error before play/render/record/save — never silence."""
        if self.asset_issues:
            first = self.asset_issues[0]
            raise ControllerError("missing_asset", f"{action}: {len(self.asset_issues)} project file(s) missing "
                                                   f"or changed (first: {first.rel_path} — {first.problem})")

    @property
    def dirty(self) -> bool:
        return int(getattr(self.session, "revision", 0)) != self.saved_revision

    def open_project(self, path: str) -> Dict[str, Any]:
        """Validate the project fully BEFORE swapping: on any error the current project, transport and audio
        stay as they were. Assets are checked by size and SHA-256; problems are reported and block
        play/render/save until resolved. No cwd fallback. DEV-007 §9, D2."""
        from .project_store import ProjectStore, StoreError
        try:
            sess, root, issues = ProjectStore.open(path)
        except StoreError as e:
            raise ControllerError(e.code, str(e)) from None
        self.stop()  # release old transport + device before swapping model
        self._close_plugins()                    # R1-D: hosts of the previous project end with it
        self.session = sess
        self.stack = UndoStack(self.session)
        self.project_root = root
        self.live.reset_state()                      # R1-E: the grid state belongs to the old project
        self.asset_issues = list(issues)
        self._publish_revision()
        self.saved_revision = self.session.revision
        return {"session_id": sess.id, "revision": sess.revision, "project_root": root,
                "missing_assets": [i.asset_id for i in issues], "asset_issues": [i.to_dict() for i in issues]}

    def save_project(self, path: Optional[str] = None, overwrite: bool = False) -> str:
        """Save. Into the current bundle (``path`` omitted or the same folder): in place, nothing deleted.
        Into another folder: Save As (``overwrite`` — the user confirmed replacing an existing project)."""
        if path is None or (self.project_root and os.path.abspath(path) == os.path.abspath(self.project_root)):
            return self._store_save(None, False)
        return self.save_project_as(path, overwrite=overwrite)

    def save_project_as(self, dest_bundle: str, overwrite: bool = False) -> str:
        """Save As through the transactional store: verified copies of every asset (in-memory MIDI from its
        bytes) in a staging folder, atomic commit, the replaced project kept aside, rollback on failure.
        ``overwrite`` — explicit confirmation to replace an existing *project*; any other folder is refused.
        DEV-007 §9, D2 (AS8R-02)."""
        return self._store_save(dest_bundle, bool(overwrite))

    # ---- plugins (R1-D) -------------------------------------------------
    def _plugin_workdir(self) -> str:
        import tempfile
        base = os.environ.get("DKP_MODULE_STATE") or tempfile.gettempdir()
        d = os.path.join(base, "plugin-streams")
        os.makedirs(d, exist_ok=True)
        return d

    def plugins(self):
        """The live plugin provider (one host per plugin device, kept across graph rebuilds)."""
        if self._plugins is None:
            from ..plugins.host import PluginManager
            from .plugin_service import LivePlugins

            def crashed(device_id: str, why: str) -> None:
                self._plugins.crashed[device_id] = why
                self.last_apply_error = f"plugin {device_id} crashed: {why} — it is silent until restarted"
            self._plugins = LivePlugins(PluginManager(self._plugin_workdir(), self.trusted_plugins, on_crash=crashed),
                                        self.plugin_registry)
        return self._plugins

    def plugin_device(self, device_id: str):
        for t in self.session.tracks:
            for d in t.devices:
                if d.id == device_id and d.device_type in ("clap", "vst3"):
                    return t, d
        raise ControllerError("not_found", f"no plugin device {device_id}")

    def _running_plugin(self, device_id: str):
        """The live instance of a plugin device; started (with the project's rate and block, the instance the
        playback graph then reuses) when it is not running yet. A crashed plugin stays stopped until restarted."""
        from ..plugins.host import PluginError
        _t, dev = self.plugin_device(device_id)
        prov = self.plugins()
        m = prov.manager.instances.get(device_id)
        if m is not None and m.host is not None and m.host.alive:
            return m
        if device_id in prov.crashed:
            raise ControllerError("state", f"the plugin crashed ({prov.crashed[device_id]}); restart it")
        try:
            prov.attach(dev, self.session.sample_rate, self._block_size)
        except PluginError as e:
            raise ControllerError("state", f"the plugin does not start: {e}") from None
        m = prov.manager.instances.get(device_id)
        if m is None or m.host is None or not m.host.alive:
            raise ControllerError("state", "the plugin does not start")
        return m

    def plugin_params(self, device_id: str) -> List[Dict[str, Any]]:
        return self._running_plugin(device_id).host.params()

    def set_plugin_param(self, device_id: str, param_id: int, value: float) -> int:
        """Undoable plugin parameter: stored as "p<id>" in the device, applied live (no graph swap when the
        parameter is already part of the project; a new one is mapped by a rebuild)."""
        track, dev = self.plugin_device(device_id)
        key = f"p{int(param_id)}"
        old = dev.params.get(key)

        def apply(s: Session, v=float(value)) -> None:
            s.track(track.id).devices[[x.id for x in s.track(track.id).devices].index(device_id)].params[key] = v

        def undo(s: Session, v=old) -> None:
            prm = s.track(track.id).devices[[x.id for x in s.track(track.id).devices].index(device_id)].params
            if v is None:
                prm.pop(key, None)
            else:
                prm[key] = v
        return self.execute_edit(Command(f"plugin {device_id} {key}", apply, undo))

    def show_plugin_editor(self, device_id: str) -> Dict[str, Any]:
        return self._running_plugin(device_id).host.gui_show()

    def restart_plugin(self, device_id: str) -> None:
        self.plugin_device(device_id)
        self.plugins().restart(device_id)
        self._graph_topology = None                     # rebuild: the device gets a new host
        if self._engine is not None:
            self._push_revision()

    def plugin_status(self) -> Dict[str, Any]:
        mgr = self._plugins.manager if self._plugins else None
        out = {}
        for t in self.session.tracks:
            for d in t.devices:
                if d.device_type in ("clap", "vst3"):
                    m = mgr.instances.get(d.id) if mgr else None
                    out[d.id] = {"plugin": d.plugin_id, "running": bool(m and m.host and m.host.alive),
                                 "crashed": (self._plugins.crashed.get(d.id) if self._plugins else None)}
        return {"devices": out, "warnings": list(getattr(self, "plugin_warnings", []))}

    def _close_plugins(self) -> None:
        if self._plugins is not None:
            self._plugins.manager.close()
            self._plugins = None
            self._graph_topology = None

    def _sync_plugin_states(self) -> None:
        """Before saving: the current state of every running plugin goes into its device (opaque, base64)."""
        if self._plugins is None:
            return
        for t in self.session.tracks:
            for d in t.devices:
                if d.device_type in ("clap", "vst3"):
                    try:
                        st = self._plugins.manager.state(d.id)
                    except Exception:
                        st = None
                    if st:
                        d.opaque_state_b64 = st

    def _store_save(self, dest: Optional[str], replace: bool) -> str:
        from .project_store import ProjectStore, StoreError
        self._sync_plugin_states()
        self._require_assets_ok("save")
        try:
            res = ProjectStore.save(self.session, self.project_root, dest, replace=replace)
        except StoreError as e:
            raise ControllerError(e.code, str(e)) from None
        self.project_root = res.path
        self.saved_revision = int(getattr(self.session, "revision", 0))
        self.last_save = res
        return res.path

    # ---- editing (the one mutation path) -------------------------------
    def execute_edit(self, command: Command) -> int:
        """Apply an undoable command and publish a new revision. Structural
        edits (add/remove track/clip/route) invalidate the live graph; parameter
        edits (gain/pan/mute/solo) are applied as a bounded RT control update
        when a graph is attached, otherwise picked up on next compile."""
        with self._lock:
            self.stack.execute(command)
            rev = self._publish_revision()
            self._apply_edit_to_live(command)
            return rev

    def apply_live_change(self, name: str, fn) -> int:
        """R1-E: a change that comes from the performance (a live tempo change): applied to the project and to every
        undo/redo snapshot, so undoing or redoing other edits keeps it, and never an undo step itself. The 60-minute
        Live soak showed why: as undo steps, live tempo changes made the 200 kept snapshots grow with every change
        (memory growing for the whole performance)."""
        with self._lock:
            fn(self.session)
            for snap in list(self.stack._undo) + list(self.stack._redo):
                fn(snap)
            rev = self._publish_revision()
            self._apply_edit_to_live(Command(name, fn, lambda s: None))
            return rev

    def _apply_edit_to_live(self, command: Command) -> None:
        """Publish the current revision to a running engine: compile a NEW graph and hand it over through the
        pending queue (no device restart). OK -> applied_revision; BUSY -> the new graph is destroyed (still
        ours) and pending_revision is set for retry; failure -> last_apply_error, no silent pass. The model
        revision is already committed (undoable)."""
        if self._engine is None or not self._native_available():
            return
        self._push_revision()

    def _push_revision(self) -> bool:
        """Publish the current revision to the engine (D4, AS8R-04). Structural edit (topology changed) ->
        compile a new graph and hand it over (graph swap). Mix edit only (gain, pan, mute, solo, master gain) ->
        live parameters through the bounded RT queue: no swap, voices/delays/position kept, smooth ramp. The
        revision counts as applied only when the engine acknowledges it."""
        from ..native_bridge import topology_key
        rev = self.session.revision
        topo = topology_key(self.session)
        if self._graph_topology is not None and topo == self._graph_topology:
            return self._push_params(rev)
        ng = None
        try:
            ng = self._compile_graph(self.session, self.loader())
            mix_nodes = dict(getattr(ng, "mix_nodes", {}))
            rc = self._engine.set_graph(ng)
        except Exception as e:      # noqa: BLE001 — recorded, shown in status(); transport keeps old graph
            if ng is not None:
                ng.destroy()
            self.last_apply_error = f"revision {rev}: {type(e).__name__}: {e}"
            self.pending_revision = None
            return False
        if rc != 0:                 # BUSY: graph not taken — free it, retry on next status()/edit
            ng.destroy()
            self.pending_revision = rev
            return False
        from ..native_bridge import mix_params
        self._graph_topology = topo
        self._mix_nodes = mix_nodes
        self._mix_sent = {nid: dict(v) for nid, v in mix_params(self.session).items() if nid in mix_nodes}
        self._param_target_seq = None
        self.applied_revision, self.pending_revision, self.last_apply_error = rev, None, None
        return True

    def _push_params(self, rev: int) -> bool:
        """Send changed live values of this revision (R1: every node parameter — mute/solo, fader, pan, polarity,
        send levels, device parameters); BUSY keeps them for a retry (status/next edit)."""
        from ..native_bridge import NativeError, mix_params
        eng = self._engine
        last = None
        try:
            for nid, params in mix_params(self.session).items():
                if nid not in self._mix_nodes:
                    continue
                sent = self._mix_sent.setdefault(nid, {})
                for pid, value in params.items():
                    if sent.get(pid) == value:
                        continue
                    seq = eng.set_node_param(nid, pid, value)
                    if seq is None:
                        self.pending_revision = rev
                        return False
                    last = seq
                    sent[pid] = value
        except NativeError as e:
            self.last_apply_error = f"revision {rev}: {e}"
            self.pending_revision = None
            return False
        self.last_apply_error = None
        if last is None:                        # nothing audible changed (e.g. undo back to the sent values)
            if self._param_target_seq is None:
                self.applied_revision, self.pending_revision = rev, None
            else:
                self._param_rev = rev
                self._check_param_ack()
            return True
        self._param_target_seq, self._param_rev = last, rev
        self.pending_revision = rev
        self._check_param_ack()
        return True

    def _check_param_ack(self) -> None:
        if self._param_target_seq is None or self._engine is None:
            return
        applied, _dropped = self._engine.param_ack()
        if applied >= self._param_target_seq:
            self.applied_revision, self.pending_revision = self._param_rev, None
            self._param_target_seq = None

    def undo(self) -> bool:
        with self._lock:
            ok = self.stack.undo()
            if ok:
                self._publish_revision()
                self._apply_edit_to_live(_RECOMPILE_SENTINEL)
            return ok

    def redo(self) -> bool:
        with self._lock:
            ok = self.stack.redo()
            if ok:
                self._publish_revision()
                self._apply_edit_to_live(_RECOMPILE_SENTINEL)
            return ok

    # convenience typed editors (used by GUI mixer + tests)
    def set_gain(self, track_id: str, new_db: float) -> int:
        old = self.session.track(track_id).gain_db
        return self.execute_edit(cmd_set_gain(track_id, float(new_db), float(old)))

    def set_mute(self, track_id: str, muted: bool) -> int:
        old = self.session.track(track_id).muted
        return self.execute_edit(cmd_set_mute(track_id, bool(muted), bool(old)))

    def set_solo(self, track_id: str, solo: bool) -> int:
        old = self.session.track(track_id).solo
        return self.execute_edit(cmd_set_solo(track_id, bool(solo), bool(old)))

    def set_pan(self, track_id: str, pan: float) -> int:
        old = self.session.track(track_id).pan
        return self.execute_edit(cmd_set_pan(track_id, float(pan), float(old)))

    def set_record_armed(self, track_id: str, armed: bool) -> int:
        old = self.session.track(track_id).record_armed
        return self.execute_edit(cmd_set_record_armed(track_id, bool(armed), bool(old)))

    # ---- device + transport --------------------------------------------
    def _native_available(self) -> bool:
        from ..native_bridge import is_available
        return is_available()

    def set_monitor(self, track_id: str, mode: str) -> int:
        """Input monitoring of a track: "off", "auto" (while armed) or "in" (R1-B). Undoable."""
        if mode not in ("off", "auto", "in"):
            raise ControllerError("invalid_params", f"monitor mode {mode!r}")
        track = self.session.track(track_id)
        old = track.monitor_mode

        def apply(s: Session, v=mode) -> None:
            s.track(track_id).monitor_mode = v

        def undo(s: Session, v=old) -> None:
            s.track(track_id).monitor_mode = v
        return self.execute_edit(Command(f"monitor {track_id}", apply, undo))

    # ---- R1-E: Live grid editing (undoable) -------------------------------------------------------------------
    def live_set_slot(self, track_id: str, scene: int, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Put a clip into a grid cell: from an arrangement clip (``clip_id``), a take (audio) or a MIDI asset.
        Replaces the cell's clip (one clip per cell)."""
        from ..domain.model import SessionSlot, new_uuid
        try:
            tr = self.session.track(track_id)
        except KeyError:
            raise ControllerError("not_found", f"no track {track_id}") from None
        kw: Dict[str, Any] = {}
        if spec.get("clip_id"):
            c = next((x for x in self.session.clips if x.id == spec["clip_id"]), None)
            if c is None:
                raise ControllerError("not_found", f"no clip {spec['clip_id']}")
            if c.kind == "audio":
                kw.update(kind="audio", take_id=c.take_id, gain=c.gain, pan=c.pan, reversed=c.reversed)
                if c.timebase == "sample":
                    kw.update(length=int(c.length_ticks))
            else:
                kw.update(kind="midi", midi_asset_id=c.midi_asset_id, length=int(c.length_ticks))
        elif spec.get("take_id"):
            kw.update(kind="audio", take_id=str(spec["take_id"]))
        elif spec.get("midi_asset_id"):
            kw.update(kind="midi", midi_asset_id=str(spec["midi_asset_id"]))
        else:
            raise ControllerError("invalid_params", "slot.set needs clip_id, take_id or midi_asset_id")
        if kw["kind"] == "audio" and tr.kind != TRACK_AUDIO:
            raise ControllerError("invalid_params", "audio clips go to audio tracks")
        if kw["kind"] == "midi" and tr.kind not in (TRACK_INSTRUMENT, "midi"):
            raise ControllerError("invalid_params", "MIDI clips go to instrument tracks")
        for k in ("loop", "launch_mode", "quantization", "follow_action", "follow_after", "legato", "name"):
            if k in spec and spec[k] is not None:
                kw[k] = spec[k]
        try:
            slot = SessionSlot(id=f"sl-{new_uuid()[:12]}", track_id=track_id, scene=int(scene), **kw)
        except (TypeError, ValueError) as e:
            raise ControllerError("invalid_params", str(e)) from None
        old = copy.deepcopy(self.session.slots)

        def apply(s: Session, slot=slot) -> None:
            s.slots = [x for x in s.slots if not (x.track_id == slot.track_id and x.scene == slot.scene)]
            s.slots.append(copy.deepcopy(slot))

        def undo(s: Session, old=old) -> None:
            s.slots = copy.deepcopy(old)
        rev = self.execute_edit(Command(f"live slot {track_id}/{scene}", apply, undo))
        return {"slot": slot.to_dict(), "revision": rev}

    def live_clear_slot(self, track_id: str, scene: int) -> Dict[str, Any]:
        old = copy.deepcopy(self.session.slots)

        def apply(s: Session) -> None:
            s.slots = [x for x in s.slots if not (x.track_id == track_id and x.scene == int(scene))]

        def undo(s: Session, old=old) -> None:
            s.slots = copy.deepcopy(old)
        return {"revision": self.execute_edit(Command(f"live clear {track_id}/{scene}", apply, undo))}

    def live_set_scene(self, scene: int, name: Optional[str] = None, tempo: Any = "keep") -> Dict[str, Any]:
        """Name and tempo of a scene row (rows up to ``scene`` are created as needed)."""
        from ..domain.model import Scene
        scene = int(scene)
        if not (0 <= scene < 256):
            raise ControllerError("invalid_params", "scene out of range")
        old = copy.deepcopy(self.session.scenes)
        if tempo not in ("keep", None):
            tempo = float(tempo)
            if not (1.0 <= tempo <= 999.0):
                raise ControllerError("invalid_params", "scene tempo out of range")

        def apply(s: Session) -> None:
            while len(s.scenes) <= scene:
                s.scenes.append(Scene(f"scene-{len(s.scenes)}", f"Scene {len(s.scenes) + 1}"))
            sc = s.scenes[scene]
            if name is not None:
                sc.name = str(name)[:200]
            if tempo != "keep":
                sc.tempo = tempo

        def undo(s: Session, old=old) -> None:
            s.scenes = copy.deepcopy(old)
        return {"revision": self.execute_edit(Command(f"live scene {scene}", apply, undo))}

    def live_set_quantization(self, value: str) -> Dict[str, Any]:
        from ..domain.model import QUANTIZATION
        if value not in QUANTIZATION:
            raise ControllerError("invalid_params", f"quantization: one of {', '.join(QUANTIZATION)}")
        old = self.session.launch_quantization

        def apply(s: Session) -> None:
            s.launch_quantization = value

        def undo(s: Session, old=old) -> None:
            s.launch_quantization = old
        return {"revision": self.execute_edit(Command("launch quantization", apply, undo))}

    def select_device(self, config: DeviceConfig) -> None:
        """Confirm a device choice. Persisted as the controller's device; play()
        opens THIS device. DEV-007 §4."""
        self._device = config

    def list_devices(self) -> Dict[str, Any]:
        """Devices for the Audio Settings UI (D3): physical devices of this machine (stable ids, default flag,
        backend) and the explicit test drivers, which are always marked as such. ``error`` — the device layer
        could not enumerate (never silently an empty list)."""
        from ..native_bridge import NativeError, list_devices
        tests = [{"id": n, "label": DeviceConfig.test(n).label, "test": True} for n in ("fakeA", "fakeB", "null")]
        broker = getattr(self, "device_broker", None)
        if broker is None and self.host_only_devices:
            return {"physical": [], "test": tests,
                    "error": "DKP OS has not granted Audio Studio access to sound devices "
                             "(permissions audio.playback / audio.record)"}
        try:
            if broker is not None:                 # R1-B: inside DKP OS — the devices DKP OS lets us use
                physical = broker.devices()
            else:
                physical = list_devices()
            err = None
        except Exception as e:                     # NativeError, BrokerError: an honest error, not an empty list
            physical, err = [], str(e)
        return {"physical": physical, "test": tests, "error": err}

    def _effective_device(self) -> DeviceConfig:
        """Resolve the device for play(). If a track is record-armed and the
        chosen device is playback-only, upgrade to DUPLEX (capture+playback) so
        monitoring+capture work. No device selected -> the SYSTEM DEFAULT physical output (D3, AS8R-03); a test
        driver only by explicit choice; no device on the machine -> typed error at open, no substitute."""
        cfg = self._device or DeviceConfig.system_default()
        if not cfg.is_test_device and cfg.mode == DEV_PLAYBACK:
            armed = any(t.record_armed for t in self.session.tracks
                        if t.kind in (TRACK_AUDIO, TRACK_INSTRUMENT))
            if armed:
                cfg = DeviceConfig(backend=cfg.backend, device_id=cfg.device_id,
                                   mode=DEV_DUPLEX, sample_rate=cfg.sample_rate,
                                   channels=cfg.channels, block_size=cfg.block_size,
                                   is_test_device=cfg.is_test_device,
                                   label=cfg.label + " (duplex, armed)")
        return cfg

    def _ensure_engine(self) -> Any:
        from ..native_bridge import NativeEngine
        if self._engine is None:
            ch = int(getattr(self.session.render_spec, "channels", 2))
            self._engine = NativeEngine(self.session.sample_rate, ch, self._block_size)
            self._engine.open()
            loop = getattr(self, "_loop", None)
            if loop is not None:
                self._engine.set_loop(*loop)
            self._graph_topology = None          # a new engine has no graph yet
        return self._engine

    def _compile_graph(self, session: Session, loader: Callable[[Asset], object]):
        from ..native_bridge import AssetCache, compile_session_to_native_graph
        if getattr(self, "_asset_cache", None) is None:
            self._asset_cache = AssetCache()       # shared by every rebuild: audio is never copied again
        g = compile_session_to_native_graph(session, loader, block_size=self._block_size,
                                            assets=self._asset_cache, monitor_inputs=monitor_inputs(session),
                                            plugins=self.plugins(), missing_plugins="placeholder",
                                            loudness_meter=True)          # R1-F: master EBU Mode meter
        self.plugin_warnings = list(getattr(g, "warnings", []))
        return g

    def play(self, device: Optional[DeviceConfig] = None) -> Dict[str, Any]:
        """Compile the graph from the current revision, open the confirmed
        device, start. On failure stop + release + rollback. DEV-007 §4."""
        if not self._native_available():
            raise ControllerError("unavailable",
                                  "native engine not built (run bootstrap+build)")
        self._require_assets_ok("play")
        with self._lock:
            if device is not None:
                self.select_device(device)
            cfg = self._effective_device()
            eng = self._ensure_engine()
            if getattr(eng, "_playing", False) and getattr(eng, "_device", None) is not None \
                    and getattr(eng, "_device_config", None) == cfg:
                # D3: a repeated Play never starts a second producer on the same engine
                return {"state": "playing", "device": cfg.label, "revision": self.session.revision}
            if not self._push_revision():
                raise ControllerError("busy" if self.pending_revision else "invalid",
                                      self.last_apply_error or "engine queue busy — try again")
            eng.seek(0)
            try:
                eng.start()                 # engine PLAYING before the device delivers callbacks
            except Exception as e:
                raise ControllerError("device", f"engine start failed: {e}") from e
            try:
                # the confirmed device (mode from cfg); NO hardcoded "null", no fallback
                self._open_device_for(eng, cfg)
            except ControllerError:
                try:
                    eng.stop()              # rollback: nothing keeps running (the engine still owns its graph)
                except Exception:
                    pass
                raise
            return {"state": "playing", "device": cfg.label,
                    "revision": self.session.revision}

    def _open_device_for(self, eng, cfg: DeviceConfig) -> None:
        """Open the device from cfg via the native device ABI (mode from cfg). Exactly one producer per engine
        (D3): the same open device is reused; a different one is released first. Every ABI rc is checked.
        R1-B: inside DKP OS (``device_broker`` set) a physical device is a stream of the DKP OS audio broker."""
        dev_lib = getattr(eng, "_dev_lib", None)
        if dev_lib is None:
            raise ControllerError("unavailable",
                                  "device layer not available in this build (ABI missing or mismatched)")
        if getattr(eng, "_device", None) is not None:
            if getattr(eng, "_device_config", None) == cfg:
                return
            self._release_device(eng)
        dev_id = cfg.device_id
        token = None
        broker = getattr(self, "device_broker", None)
        if broker is None and self.host_only_devices and not cfg.is_test_device:
            raise ControllerError("permission_denied", "DKP OS has not granted access to sound devices "
                                                       "(permissions audio.playback / audio.record)")
        if broker is not None and not cfg.is_test_device:
            from .device_broker import BrokerError
            try:
                dev_id, token = broker.open(cfg.device_id, int(cfg.mode), self.session.sample_rate,
                                            int(getattr(self.session.render_spec, "channels", 2)),
                                            int(cfg.block_size))
            except BrokerError as e:
                raise ControllerError("permission_denied" if e.code == "permission_denied" else "device",
                                      f"DKP OS did not open the sound device: {e}") from None
        dev = dev_lib.dkpas_device_open(eng._e,
                                        dev_id.encode() if dev_id else None,
                                        int(cfg.mode))
        if not dev and token is not None:
            broker.close(token)
        if not dev:
            if cfg.is_test_device:
                why = f"test device {cfg.device_id!r} could not be opened"
            elif dev_id:
                why = (f"audio device {cfg.label!r} is not available (unplugged, renamed or busy) — "
                       f"choose a device in Audio Settings")
            else:
                why = ("no audio device available for this mode on this computer — choose a device "
                       "(or, for testing, an explicitly marked test device) in Audio Settings")
            raise ControllerError("device", why)
        rc = int(dev_lib.dkpas_device_start(dev))
        if rc != 0:
            dev_lib.dkpas_device_close(dev)
            if token is not None:
                broker.close(token)
            raise ControllerError("device",
                                  f"device_start({cfg.device_id or 'default'}) rc={rc}")
        eng._device = dev
        eng._device_config = cfg
        eng._broker_token = token

    def _release_device(self, eng) -> None:
        """Stop and close exactly once (the handle is dropped before anything else can use it)."""
        dev_lib = getattr(eng, "_dev_lib", None)
        dev = getattr(eng, "_device", None)
        token = getattr(eng, "_broker_token", None)
        eng._device = None
        eng._device_config = None
        eng._broker_token = None
        if dev is not None and dev_lib is not None:
            dev_lib.dkpas_device_stop(dev)
            dev_lib.dkpas_device_close(dev)
        if token is not None and getattr(self, "device_broker", None) is not None:
            self.device_broker.close(token)        # R1-B: DKP OS releases the sound device

    def device_state(self) -> Dict[str, Any]:
        """{"open", "running", "lost", "label"} of the current device (D3: a lost device is reported, not
        silently replaced)."""
        eng = self._engine
        dev = getattr(eng, "_device", None) if eng is not None else None
        if dev is None:
            return {"open": False, "running": False, "lost": False, "label": None}
        import ctypes
        running, lost = ctypes.c_int(0), ctypes.c_int(0)
        eng._dev_lib.dkpas_device_get_state(dev, ctypes.byref(running), ctypes.byref(lost))
        cfg = getattr(eng, "_device_config", None)
        return {"open": True, "running": bool(running.value), "lost": bool(lost.value),
                "label": cfg.label if cfg else None}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            if self._engine is None:
                return {"state": "stopped", "position": 0}
            if self._capturing:
                # D6: Stop while recording ends the take through the same lifecycle as the Record toggle
                # (commit on success, typed error otherwise) — never a half-stopped capture with stale flags
                res = self.stop_recording()
                return {"state": "stopped", "position": self._engine.position, "recording": res}
            self._release_device(self._engine)
            self._engine.stop()
            self.live.engine_stopped()              # R1-E: clips stop with the transport
            return {"state": "stopped", "position": self._engine.position}

    def set_loop(self, start: int, end: int, enabled: bool = True) -> Dict[str, Any]:
        """Transport loop [start, end) in frames (R1-ENG, AT-04): the engine wraps exactly at the end sample in
        playback and recording; effect tails continue across the wrap."""
        start, end = int(start), int(end)
        if enabled and (start < 0 or end <= start):
            raise ControllerError("invalid_params", "loop: 0 <= start < end")
        self._loop = (start, end, bool(enabled))
        if self._engine is not None:
            self._engine.set_loop(start, end, bool(enabled))
        return {"loop": {"start": start, "end": end, "enabled": bool(enabled)}}

    def seek(self, sample: int) -> None:
        if self._engine is not None:
            self._engine.seek(int(sample))

    def status(self) -> Dict[str, Any]:
        """REAL transport telemetry from the native engine. No fake booleans."""
        if self._engine is None:
            return {"state": "stopped", "position": 0, "meter_l": -120.0,
                    "meter_r": -120.0, "revision": self.session.revision,
                    "device": None, "native": self._native_available()}
        with self._lock:
            self._check_param_ack()             # D4: a revision is applied only when the engine acknowledged it
            if (self.pending_revision is not None and self.pending_revision == self.session.revision
                    and self._param_target_seq is None):
                self._push_revision()           # retry a BUSY publication
        ml, mr, pos = self._engine.poll_meter()
        dev = getattr(self._engine, "_device_config", None)
        return {"state": "playing" if getattr(self._engine, "_playing", False) else "stopped",
                "position": int(pos), "meter_l": float(ml), "meter_r": float(mr),
                "revision": self.session.revision,
                "applied_revision": self.applied_revision, "pending_revision": self.pending_revision,
                "apply_error": self.last_apply_error,
                "device": dev.label if dev else None,
                "device_lost": self.device_state()["lost"],
                "native": True}

    # ---- export (offline, from an immutable snapshot) ------------------
    def export(self, destination: str, spec: Optional[RenderSpec] = None,
               use_native: Optional[bool] = None, *, engine: Optional[str] = None,
               cancel=None, progress=None) -> ExportResult:
        """Export the current revision through the one render service (application/render_service.py, D5):
        an immutable snapshot, make_render_plan (start offset with preroll, exact end, tail), the native engine
        offline into a streaming writer, WAV/AIFF/FLAC at the project rate, temp file + atomic replace, cancel.
        The Python reference engine runs only on explicit request (``engine="oracle"`` or ``use_native=False``)
        and the result names the engine; an unavailable native engine is a typed error, never a silent switch.
        The live engine is never touched. DEV-007 §3, AS8R-05."""
        from .render_service import RenderError, render
        self._require_assets_ok("export")
        if engine is None:
            engine = "oracle" if use_native is False else "native"
        s = spec or self.session.render_spec
        snap, loader = self.snapshot()
        from .plugin_service import ClonePlugins
        clones = ClonePlugins(self._plugins.manager if self._plugins else None, self.plugin_registry,
                              workdir=self._plugin_workdir(), trusted=self.trusted_plugins)
        try:
            res = render(snap, loader, destination, s, engine=engine, block_size=self._block_size,
                         cancel=cancel, progress=progress, plugins=clones)
        except RenderError as e:
            raise ControllerError(e.code, str(e)) from None
        except (EmptyProjectError, RenderRangeError):
            raise                               # typed plan errors, as before
        except ValueError as e:
            raise ControllerError("invalid", str(e)) from None
        return ExportResult(path=res.path, frames=res.frames, sample_rate=res.sample_rate,
                            channels=res.channels, revision=res.revision, plan=res.plan, bytes=res.bytes,
                            sha256=res.sha256, engine=res.engine, report=res.report, report_path=res.report_path)

    def export_midi(self, destination: str, track_ids=None) -> Dict[str, Any]:
        """The arrangement's MIDI as a Standard MIDI File (format 1, project PPQ, tempo map): the events the engine
        plays (application/midi_export.py), from an immutable snapshot."""
        from .midi_export import MidiExportError, export_midi
        snap, loader = self.snapshot()
        try:
            return export_midi(snap, loader, destination, track_ids)
        except MidiExportError as e:
            raise ControllerError("not_found" if e.code == "not_found" else "invalid", str(e)) from None

    def export_stems(self, directory: str, spec: Optional[RenderSpec] = None, *, cancel=None,
                     progress=None) -> Dict[str, Any]:
        """R1-F: one file per top-level stream (tracks, groups, returns into the master) and stems.json with the
        stem policy (render_service.STEM_NOTE)."""
        from .render_service import RenderError, render_stems
        self._require_assets_ok("export")
        s = spec or self.session.render_spec
        snap, loader = self.snapshot()
        from .plugin_service import ClonePlugins
        clones = ClonePlugins(self._plugins.manager if self._plugins else None, self.plugin_registry,
                              workdir=self._plugin_workdir(), trusted=self.trusted_plugins)
        try:
            results, manifest = render_stems(snap, loader, directory, s, block_size=self._block_size,
                                             cancel=cancel, plugins=clones, progress=progress)
        except RenderError as e:
            raise ControllerError(e.code, str(e)) from None
        return {"directory": os.path.abspath(directory), "manifest": manifest,
                "stems": [{"path": r.path, "frames": r.frames, "sha256": r.sha256} for r in results]}

    # ---- R1-F: live loudness meter of the master (EBU Mode) -----------------------------------------------
    def loudness(self) -> Optional[Dict[str, Any]]:
        eng = self._engine
        return eng.loudness("m:loudness") if eng is not None else None

    def loudness_control(self, op: str) -> Dict[str, Any]:
        if op not in ("reset", "pause", "run"):
            raise ControllerError("invalid_params", "loudness control: reset, pause or run")
        if self._engine is None:
            raise ControllerError("state", "the engine is not running")
        self._engine.loudness_control(op, "m:loudness")
        return {"loudness": op}

    # ---- recording ------------------------------------------------------
    def start_recording(self, destination: Optional[str] = None,
                        device: Optional[DeviceConfig] = None) -> Dict[str, Any]:
        """Start a real C++ capture stream (DEV-007 §6, D6/AS8R-06). Everything about the take is fixed NOW:
        the one armed track, the device, rate/channels, and the file — inside the project folder
        (``assets/rec/<id>.wav`` by default; an explicit ``destination`` must resolve inside the project, no
        links). An unsaved project cannot record (the take must live in a project folder)."""
        from .project_store import StoreError, resolve
        if not self._native_available():
            raise ControllerError("unavailable", "native engine not built")
        if self._capturing:
            raise ControllerError("state", "already recording")
        self._require_assets_ok("record")
        if not self.project_root:
            raise ControllerError("state", "save the project first — a recording is stored inside the project folder")
        armed = [t for t in self.session.tracks if t.record_armed
                 and t.kind in (TRACK_AUDIO, TRACK_INSTRUMENT)]
        if not armed:
            raise ControllerError("invalid_params",
                                  "no record-armed audio/instrument track")
        if len(armed) > 1:
            raise ControllerError("unsupported", f"{len(armed)} tracks are armed — this version records one track "
                                                 f"at a time (arm exactly one)")
        if device is not None:
            self.select_device(device)
        cfg = self._effective_device()
        if not cfg.is_capture:
            raise ControllerError("invalid_params",
                                  "selected device is not capture/duplex")
        from ..domain.model import new_uuid
        take_key = new_uuid()[:12]
        if destination is None:
            rel = f"assets/rec/{take_key}.wav"
        else:
            rel = os.path.relpath(os.path.abspath(destination), self.project_root).replace(os.sep, "/")
        try:
            dest = resolve(self.project_root, rel)
            ensure_dir(os.path.dirname(dest))
        except StoreError as e:
            raise ControllerError(e.code, f"recording file must be inside the project folder: {e}") from None
        except OSError as e:
            raise ControllerError("io", f"capture destination not writable: {e}") from e
        with self._lock:
            eng = self._ensure_engine()
            # capture requires a graph with an input node feeding master.
            if not self._push_revision():
                raise ControllerError("busy" if self.pending_revision else "invalid",
                                      self.last_apply_error or "engine queue busy — try again")
            try:
                eng.start()                 # engine first, then the device (D3: one producer)
            except Exception as e:
                raise ControllerError("device", f"capture start failed: {e}") from e
            try:
                # Play -> Record with a playback-only device: the device is replaced by the capture-capable one,
                # never a second producer next to it
                self._open_device_for(eng, cfg)
            except ControllerError:
                try:
                    eng.stop()
                except Exception:
                    pass
                raise
            rc = eng.start_capture_bridge(dest)  # type: ignore[attr-defined]
            if rc != 0:
                self._release_device(eng); eng.stop()
                raise ControllerError("failed", f"start_capture rc={rc}")
            self._capturing = True
            self._capture_path = dest
            self._capture_meta = {"track_id": armed[0].id, "rel_path": rel, "path": dest, "key": take_key,
                                  "sample_rate": int(eng.sr), "channels": int(eng.ch), "device": cfg.label,
                                  "revision": int(self.session.revision)}
            return {"state": "recording", "device": cfg.label,
                    "destination": dest, "armed_tracks": [armed[0].id]}

    def stop_recording(self) -> Dict[str, Any]:
        """Stop capture (RT quiescence, writer drained, header finalised) and commit ONE undoable Asset + Take +
        Clip at the frame where recording really started. Frames are complete frames (the supplier counted
        interleaved samples as frames); the WAV header and size are checked; dropped frames (overflow) or any
        I/O error -> typed error, nothing committed, the partial file kept aside as ``*.incomplete.wav``."""
        if not self._capturing:
            raise ControllerError("state", "not recording")
        with self._lock:
            eng = self._engine
            meta = dict(self._capture_meta)
            rc, _captured, _dropped = eng.stop_capture_bridge()  # type: ignore[attr-defined]
            start_frame, frames, dropped_frames, ch = eng.capture_info()
            self._capturing = False
            dest = self._capture_path
            self._capture_path = None
            self._capture_meta = {}
            self._release_device(eng)
            eng.stop()
            self.live.engine_stopped()
            if rc != 0:
                raise ControllerError("failed",
                    f"capture I/O error rc={rc}: {frames} frames written, {dropped_frames} dropped; "
                    f"no asset committed, recoverable tmp kept, old file unchanged")
            if dropped_frames:
                kept = dest[:-4] + ".incomplete.wav"
                os.replace(dest, kept)
                raise ControllerError("overflow",
                    f"{dropped_frames} frames were lost (the disk or the system could not keep up); the take is "
                    f"not committed — the partial recording is kept as {os.path.basename(kept)}")
            hdr_frames, hdr_ch, hdr_rate = _wav_header_facts(dest)
            size = os.path.getsize(dest)
            if (hdr_frames, hdr_ch, hdr_rate) != (frames, meta["channels"], meta["sample_rate"]) \
                    or size != 44 + frames * ch * 3:
                raise ControllerError("failed", f"recorded file does not match the capture ({hdr_frames} frames "
                                                f"in the header, {frames} captured, {size} bytes)")
            if frames == 0 or start_frame < 0:
                os.remove(dest)
                raise ControllerError("failed", "nothing was captured (no input reached the engine)")
            sha = _sha256_file(dest)
            asset_id = f"as-{meta['key']}"
            take_id = f"tk-{meta['key']}"
            clip_id = f"cl-{meta['key']}"
            asset = Asset(id=asset_id, kind=ASSET_KIND_AUDIO, name=os.path.basename(dest),
                          rel_path=meta["rel_path"], sha256=sha, size_bytes=size,
                          sample_rate=meta["sample_rate"], channels=meta["channels"],
                          frames=int(frames), bit_depth=24)
            take = Take(id=take_id, asset_id=asset_id, start_frame=0,
                        length_frames=int(frames))
            clip = Clip(id=clip_id, track_id=meta["track_id"], start_tick=int(start_frame),
                        length_ticks=int(frames), timebase="sample",
                        kind="audio", take_id=take_id)
            rev = self.execute_edit(cmd_composite(
                "record_take", [cmd_add_asset(asset),
                                _cmd_add_take(take),
                                cmd_add_clip(clip)]))
            return {"state": "stopped", "asset_id": asset_id, "take_id": take_id,
                    "clip_id": clip_id, "frames": int(frames), "start_frame": int(start_frame),
                    "dropped": int(dropped_frames), "path": dest, "revision": rev}

    def shutdown(self) -> None:
        """Idempotent: finalize an active recording (asset committed only on success), release the device,
        shut the engine down (it frees every graph it owns exactly once). A later play() creates a new
        engine. AS8R-01."""
        with self._lock:
            if self._capturing:
                try:
                    self.stop_recording()
                except Exception as e:      # noqa: BLE001 — recording error is reported, shutdown continues
                    self.last_apply_error = f"recording on shutdown: {e}"
                    self._capturing = False
            eng, self._engine = self._engine, None
            if eng is not None:
                try:
                    self._release_device(eng)
                finally:
                    eng.shutdown()
            self.applied_revision = None
            self.pending_revision = None
            self._graph_topology, self._mix_nodes, self._mix_sent = None, {}, {}
            self._param_target_seq = None
            self._close_plugins()
            cache, self._asset_cache = getattr(self, "_asset_cache", None), None
            if cache is not None:
                cache.clear()                    # graphs are gone: the native audio buffers are freed


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def monitor_inputs(session: Session) -> Dict[str, Tuple[int, int]]:
    """Tracks that hear their input (R1-B): monitor "in", or "auto" while armed. Input channels from the first
    device input (mono or stereo by the track's input_channels)."""
    out = {}
    for t in session.tracks:
        if t.kind not in (TRACK_AUDIO, TRACK_INSTRUMENT):
            continue
        if t.monitor_mode == "in" or (t.monitor_mode == "auto" and t.record_armed):
            out[t.id] = (0, 1 if t.input_channels == 1 else 2)
    return out


def _wav_header_facts(path: str) -> Tuple[int, int, int]:
    """(frames, channels, rate) from a PCM WAV header (independent of the writer's counters)."""
    import wave
    with wave.open(path, "rb") as w:
        return w.getnframes(), w.getnchannels(), w.getframerate()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _cmd_add_take(take: Take) -> Command:
    def apply(s: Session) -> None:
        s.takes.append(copy.deepcopy(take))
    def undo(s: Session) -> None:
        s.takes = [t for t in s.takes if t.id != take.id]
    return Command(name="add_take", apply=apply, undo=undo)


class _Sentinel(Command):
    pass


_RECOMPILE_SENTINEL = _Sentinel(name="__recompile__", apply=lambda s: None,
                                undo=lambda s: None)


__all__ = ["StudioController", "DeviceConfig", "ExportResult", "ControllerError",
           "RenderPlan", "make_render_plan", "clip_frame_span",
           "DEV_NULL", "DEV_PLAYBACK", "DEV_CAPTURE", "DEV_DUPLEX", "TEST_DEVICES"]
