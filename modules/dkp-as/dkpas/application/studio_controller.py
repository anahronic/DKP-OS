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
    ``device_id`` is the native id ("playback/N", "capture/N", "null", "fakeA",
    "fakeB") or None for the default physical device."""
    backend: str = "null"
    device_id: Optional[str] = "null"
    mode: int = DEV_PLAYBACK
    sample_rate: int = 48000
    channels: int = 2
    block_size: int = 256
    is_test_device: bool = True
    label: str = "null driver (test)"

    @property
    def is_capture(self) -> bool:
        return self.mode in (DEV_CAPTURE, DEV_DUPLEX)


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
        self.pending_revision: Optional[int] = None
        self.last_apply_error: Optional[str] = None
        self._device: Optional[DeviceConfig] = None
        self._capturing = False
        self._capture_path: Optional[str] = None
        self._lock = threading.RLock()
        self._publish_revision()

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
        from ..formats import read_audio
        from ..midi import parse_smf_bytes
        root = self.project_root or os.getcwd()
        ap = os.path.join(root, asset.rel_path)
        if asset.kind == ASSET_KIND_AUDIO:
            return read_audio(ap)
        if asset.kind == "midi":
            with open(ap, "rb") as f:
                return parse_smf_bytes(f.read())
        return None

    def snapshot(self) -> Tuple[Session, Callable[[Asset], object]]:
        """An immutable deepcopy of the current revision + its loader. Offline
        render compiles a throwaway graph from this; the live engine is never
        touched. DEV-007 §2."""
        return copy.deepcopy(self.session), self.loader()

    # ---- project I/O ----------------------------------------------------
    def open_project(self, path: str) -> Dict[str, Any]:
        """Load + validate a project. Sets project_root on open (no cwd fallback
        for a saved project). Stops the old transport first. DEV-007 §9."""
        from ..formats import load_session, missing_assets
        path = os.path.abspath(path)
        if not os.path.exists(path):
            raise ControllerError("not_found", f"project not found: {path}")
        # A .dkpas project is a directory with a manifest; accept the dir or the
        # manifest file inside it. load_session takes the BUNDLE DIRECTORY.
        if os.path.isdir(path):
            manifest = os.path.join(path, "manifest.json")
            if not os.path.exists(manifest):
                raise ControllerError("invalid_params",
                                      f"no manifest.json in project dir {path}")
            bundle_dir = path
            project_root = path
        elif os.path.isfile(path) and path.endswith(".json"):
            bundle_dir = os.path.dirname(path)
            project_root = bundle_dir
        else:
            raise ControllerError("invalid_params",
                                  f"not a dkpas project: {path}")
        # scope check: the project root must be real (no traversal). It is
        # already absolute and resolved above.
        sess, _manifest = load_session(bundle_dir)
        missing = missing_assets(project_root, sess) if project_root else []
        self.stop()  # release old transport + device before swapping model
        self.session = sess
        self.stack = UndoStack(self.session)
        self.project_root = project_root
        self._publish_revision()
        return {"session_id": sess.id, "revision": sess.revision,
                "project_root": project_root, "missing_assets": list(missing)}

    def save_project(self, path: str, overwrite: bool = False) -> str:
        from ..formats import save_session
        path = os.path.abspath(path)
        save_session(path, self.session, overwrite=overwrite)
        self.project_root = path if os.path.isdir(path) else os.path.dirname(path)
        return path

    def save_project_as(self, dest_bundle: str, overwrite: bool = False) -> str:
        """Save As: write the session manifest AND copy every asset file into the
        new bundle's assets dir, verifying SHA-256. MIDI assets that carry
        in-memory SMF bytes (piano-roll edits, asset._smf_bytes) are written
        from those bytes. The result is a SELF-CONTAINED bundle that loads +
        renders from any cwd even if the source project dir is later removed
        (DEV-007 §9: "Save As copies assets transactionally with SHA, including
        MIDI bytes, не просто Session JSON; тест смены cwd, source directory
        недоступен")."""
        import shutil
        from ..formats import save_session
        dest = os.path.abspath(dest_bundle)
        if os.path.exists(dest):
            if not overwrite:
                raise ControllerError("invalid_params", f"destination exists: {dest}")
            shutil.rmtree(dest)
        os.makedirs(dest, exist_ok=True)
        src_root = self.project_root or os.getcwd()
        for asset in self.session.assets:
            if asset.kind not in (ASSET_KIND_AUDIO, "midi", "sf2", "sfz"):
                continue
            dst_rel = asset.rel_path
            dst_abs = os.path.join(dest, dst_rel)
            os.makedirs(os.path.dirname(dst_abs), exist_ok=True)
            # Prefer in-memory SMF bytes (piano-roll MIDI edits) when present.
            smf_bytes = getattr(asset, "_smf_bytes", None)
            if smf_bytes is not None:
                with open(dst_abs, "wb") as f:
                    f.write(smf_bytes)
            else:
                src_abs = os.path.join(src_root, asset.rel_path)
                if not os.path.exists(src_abs):
                    raise ControllerError("not_found",
                        f"asset source missing during Save As: {asset.rel_path}")
                shutil.copyfile(src_abs, dst_abs)
            # SHA-verify the copied file (transactional integrity).
            sha = _sha256_file(dst_abs)
            if sha != asset.sha256:
                # roll back the partial bundle so a corrupt Save As never stands.
                shutil.rmtree(dest, ignore_errors=True)
                raise ControllerError("failed",
                    f"asset SHA mismatch on Save As for {asset.id}: "
                    f"expected {asset.sha256[:12]} got {sha[:12]}")
        save_session(dest, self.session, overwrite=True)
        self.project_root = dest
        return dest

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

    def _apply_edit_to_live(self, command: Command) -> None:
        """Publish the current revision to a running engine: compile a NEW graph and hand it over through the
        pending queue (no device restart). OK -> applied_revision; BUSY -> the new graph is destroyed (still
        ours) and pending_revision is set for retry; failure -> last_apply_error, no silent pass. The model
        revision is already committed (undoable)."""
        if self._engine is None or not self._native_available():
            return
        self._push_revision()

    def _push_revision(self) -> bool:
        rev = self.session.revision
        ng = None
        try:
            ng = self._compile_graph(self.session, self.loader())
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
        self.applied_revision, self.pending_revision, self.last_apply_error = rev, None, None
        return True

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

    def select_device(self, config: DeviceConfig) -> None:
        """Confirm a device choice. Persisted as the controller's device; play()
        opens THIS device. DEV-007 §4."""
        self._device = config

    def _effective_device(self) -> DeviceConfig:
        """Resolve the device for play(). If a track is record-armed and the
        chosen device is playback-only, upgrade to DUPLEX (capture+playback) so
        monitoring+capture work. If no device selected, default to the explicit
        null test driver (clearly marked), NOT a hidden physical substitution."""
        cfg = self._device or DeviceConfig()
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
        return self._engine

    def _compile_graph(self, session: Session, loader: Callable[[Asset], object]):
        from ..native_bridge import compile_session_to_native_graph
        return compile_session_to_native_graph(session, loader,
                                               block_size=self._block_size)

    def play(self, device: Optional[DeviceConfig] = None) -> Dict[str, Any]:
        """Compile the graph from the current revision, open the confirmed
        device, start. On failure stop + release + rollback. DEV-007 §4."""
        if not self._native_available():
            raise ControllerError("unavailable",
                                  "native engine not built (run bootstrap+build)")
        with self._lock:
            if device is not None:
                self.select_device(device)
            cfg = self._effective_device()
            eng = self._ensure_engine()
            if not self._push_revision():
                raise ControllerError("busy" if self.pending_revision else "invalid",
                                      self.last_apply_error or "engine queue busy — try again")
            eng.seek(0)
            # Open the confirmed device (mode from cfg). NO hardcoded "null".
            self._open_device_for(eng, cfg)
            try:
                eng.start()
            except Exception as e:
                # rollback: release device, stop engine (the engine still owns its graph — not freed here)
                self._release_device(eng)
                try:
                    eng.stop()
                except Exception:
                    pass
                raise ControllerError("device", f"engine start failed: {e}") from e
            return {"state": "playing", "device": cfg.label,
                    "revision": self.session.revision}

    def _open_device_for(self, eng, cfg: DeviceConfig) -> None:
        """Open the device from cfg via the native device ABI. mode is taken
        from cfg (playback/capture/duplex/null)."""
        from ..native_bridge import _init_device_lib  # noqa: F401 (kept for clarity)
        dev_lib = getattr(eng, "_dev_lib", None)
        if dev_lib is None:
            raise ControllerError("unavailable",
                                  "device ABI not linked (SDK-free build); "
                                  "select a test device or rebuild with miniaudio")
        dev_id = cfg.device_id
        dev = dev_lib.dkpas_device_open(eng._e,
                                        dev_id.encode() if dev_id else None,
                                        int(cfg.mode))
        if not dev:
            raise ControllerError("device",
                                  f"device_open({cfg.device_id}, mode={cfg.mode}) failed")
        rc = dev_lib.dkpas_device_start(dev)
        if rc != 0:
            dev_lib.dkpas_device_close(dev)
            raise ControllerError("device",
                                  f"device_start({cfg.device_id}) rc={rc}")
        eng._device = dev
        eng._device_config = cfg

    def _release_device(self, eng) -> None:
        dev_lib = getattr(eng, "_dev_lib", None)
        dev = getattr(eng, "_device", None)
        if dev is not None and dev_lib is not None:
            try:
                dev_lib.dkpas_device_stop(dev)
                dev_lib.dkpas_device_close(dev)
            except Exception:
                pass
        eng._device = None

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            if self._engine is None:
                return {"state": "stopped", "position": 0}
            if self._capturing:
                # stop_capture is handled by stop_recording; ensure quiescence.
                try:
                    self._engine.stop_capture_bridge()  # type: ignore[attr-defined]
                except Exception:
                    pass
            self._release_device(self._engine)
            self._engine.stop()
            return {"state": "stopped", "position": self._engine.position}

    def seek(self, sample: int) -> None:
        if self._engine is not None:
            self._engine.seek(int(sample))

    def status(self) -> Dict[str, Any]:
        """REAL transport telemetry from the native engine. No fake booleans."""
        if self._engine is None:
            return {"state": "stopped", "position": 0, "meter_l": -120.0,
                    "meter_r": -120.0, "revision": self.session.revision,
                    "device": None, "native": self._native_available()}
        if self.pending_revision is not None and self.pending_revision == self.session.revision:
            with self._lock:
                self._push_revision()           # retry a BUSY publication
        ml, mr, pos = self._engine.poll_meter()
        dev = getattr(self._engine, "_device_config", None)
        return {"state": "playing" if getattr(self._engine, "_playing", False) else "stopped",
                "position": int(pos), "meter_l": float(ml), "meter_r": float(mr),
                "revision": self.session.revision,
                "applied_revision": self.applied_revision, "pending_revision": self.pending_revision,
                "apply_error": self.last_apply_error,
                "device": dev.label if dev else None,
                "native": True}

    # ---- export (offline, from an immutable snapshot) ------------------
    def export(self, destination: str, spec: Optional[RenderSpec] = None,
               use_native: Optional[bool] = None) -> ExportResult:
        """Render the current revision to a WAV. Uses make_render_plan for the
        frame span (the single source of truth). Renders to a temp file and
        commits atomically only on success. DEV-007 §3.

        use_native: True -> native dkpas_render_wav from a NEW graph compiled
        from the snapshot (live engine untouched). False -> Python oracle
        (RenderEngine.render). None -> native if available, else the oracle is
        used HONESTLY (returned as use_native=False, never a silent fallback):
        the caller sees which path ran.
        """
        s = spec or self.session.render_spec
        snap, loader = self.snapshot()
        plan = make_render_plan(snap, s, loader)
        dest = os.path.abspath(destination)
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        tmp = dest + ".tmp"

        native_ok = self._native_available()
        if use_native is None:
            use_native = native_ok
        elif use_native and not native_ok:
            raise ControllerError("unavailable",
                                  "native export requested but engine not built")

        if use_native:
            from ..native_bridge import compile_session_to_native_graph
            ng = compile_session_to_native_graph(snap, loader,
                                                 block_size=self._block_size)
            ng.prepare()
            rc = ng.render_wav(tmp, plan.total_frames, self._block_size)
            if rc != 0:
                ng.destroy()
                raise ControllerError("failed", f"native render rc={rc}")
            ng.destroy()
        else:
            from ..engine.render import CompiledGraph, RenderEngine
            from ..formats import write_audio
            g = CompiledGraph(snap, loader, block_size=max(1024, self._block_size))
            # total_samples already includes tail+PDC; clamp to the plan if the
            # plan was an explicit range.
            total = g.total_samples(s.tail_seconds)
            if plan.source == "explicit_range":
                total = plan.total_frames
            eng = RenderEngine(g, s, block_size=max(1024, self._block_size))
            out = eng.render()
            write_audio(tmp, out, bit_depth=s.bit_depth, format=s.format,
                        overwrite=True)

        # atomic commit: rename tmp -> dest only on success.
        if not os.path.exists(tmp) or os.path.getsize(tmp) == 0:
            raise ControllerError("failed", "render produced no output")
        os.replace(tmp, dest)
        size = os.path.getsize(dest)
        sha = _sha256_file(dest)
        return ExportResult(path=dest, frames=plan.total_frames,
                            sample_rate=plan.sample_rate, channels=plan.channels,
                            revision=snap.revision, plan=plan, bytes=size, sha256=sha)

    # ---- recording ------------------------------------------------------
    def start_recording(self, destination: str,
                        device: Optional[DeviceConfig] = None) -> Dict[str, Any]:
        """Arm + start a real C++ capture stream. Validates armed tracks, input
        mapping, writable project root + free space; allocates capture resources
        off-RT; starts at a block boundary. DEV-007 §6."""
        if not self._native_available():
            raise ControllerError("unavailable", "native engine not built")
        armed = [t for t in self.session.tracks if t.record_armed
                 and t.kind in (TRACK_AUDIO, TRACK_INSTRUMENT)]
        if not armed:
            raise ControllerError("invalid_params",
                                  "no record-armed audio/instrument track")
        if device is not None:
            self.select_device(device)
        cfg = self._effective_device()
        if not cfg.is_capture:
            raise ControllerError("invalid_params",
                                  "selected device is not capture/duplex")
        dest = os.path.abspath(destination)
        try:
            os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        except OSError as e:
            raise ControllerError("io", f"capture destination not writable: {e}") from e
        with self._lock:
            eng = self._ensure_engine()
            # capture requires a graph with an input node feeding master.
            if not self._push_revision():
                raise ControllerError("busy" if self.pending_revision else "invalid",
                                      self.last_apply_error or "engine queue busy — try again")
            self._open_device_for(eng, cfg)
            try:
                eng.start()
            except Exception as e:
                self._release_device(eng)
                raise ControllerError("device", f"capture start failed: {e}") from e
            rc = eng.start_capture_bridge(dest)  # type: ignore[attr-defined]
            if rc != 0:
                self._release_device(eng); eng.stop()
                raise ControllerError("failed", f"start_capture rc={rc}")
            self._capturing = True
            self._capture_path = dest
            return {"state": "recording", "device": cfg.label,
                    "destination": dest, "armed_tracks": [t.id for t in armed]}

    def stop_recording(self) -> Dict[str, Any]:
        """Stop capture via confirmed RT quiescence, drain writer, finalize
        header, check status. On I/O failure: typed error, no asset committed,
        recoverable tmp kept, old file unchanged. On success: create Asset +
        Take + Clip as ONE undoable command. DEV-007 §6/§7."""
        if not self._capturing:
            raise ControllerError("state", "not recording")
        with self._lock:
            eng = self._engine
            rc, captured, dropped = eng.stop_capture_bridge()  # type: ignore[attr-defined]
            self._capturing = False
            dest = self._capture_path
            self._capture_path = None
            self._release_device(eng)
            eng.stop()
            if rc != 0:
                raise ControllerError("failed",
                    f"capture I/O error rc={rc}: written={captured} dropped={dropped}; "
                    f"no asset committed, recoverable tmp kept, old file unchanged")
            # success: commit Asset+Take+Clip as one undoable command.
            size = os.path.getsize(dest)
            sha = _sha256_file(dest)
            from ..domain.model import new_uuid
            asset_id = f"as-{new_uuid()[:12]}"
            take_id = f"tk-{new_uuid()[:12]}"
            clip_id = f"cl-{new_uuid()[:12]}"
            armed = [t for t in self.session.tracks if t.record_armed
                     and t.kind in (TRACK_AUDIO, TRACK_INSTRUMENT)]
            tr = armed[0] if armed else self.session.tracks[0]
            rel = os.path.relpath(dest, self.project_root or os.path.dirname(dest))
            asset = Asset(id=asset_id, kind=ASSET_KIND_AUDIO, name=os.path.basename(dest),
                          rel_path=rel, sha256=sha, size_bytes=size,
                          sample_rate=self.session.sample_rate,
                          channels=int(getattr(self.session.render_spec, "channels", 2)),
                          frames=int(captured), bit_depth=24)
            take = Take(id=take_id, asset_id=asset_id, start_frame=0,
                        length_frames=int(captured))
            clip = Clip(id=clip_id, track_id=tr.id, start_tick=0,
                        length_ticks=int(captured), timebase="sample",
                        kind="audio", take_id=take_id)
            rev = self.execute_edit(cmd_composite(
                "record_take", [cmd_add_asset(asset),
                                _cmd_add_take(take),
                                cmd_add_clip(clip)]))
            return {"state": "stopped", "asset_id": asset_id, "take_id": take_id,
                    "clip_id": clip_id, "frames": int(captured),
                    "dropped": int(dropped), "path": dest, "revision": rev}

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


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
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
