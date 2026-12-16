# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project operations for the DKP OS Audio Studio panel (DKP-DEV-011-R1, stage G): a new project, the project state
as data (what the panel draws), tracks (add, set), audio import (converted to the project rate), plugins (scan of the
standard folders, insert on a track). Every model change is an undoable edit of the controller."""
from __future__ import annotations

import copy
import hashlib
import os
import sys
from typing import Any, Dict, List, Optional

import numpy as np

from ..domain.model import (ASSET_KIND_AUDIO, Asset, Clip, DeviceState, RenderSpec, Session, Take, TempoEvent,
                            TempoMap, TimeSignature, Track, TRACK_AUDIO, TRACK_AUX, TRACK_INSTRUMENT, TRACK_MASTER,
                            new_uuid)
from ..domain.undo import Command, cmd_add_track
from .render_plan import clip_frame_span


class OpsError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def new_project(ctrl, bundle: str, name: str, sample_rate: int = 48000, bpm: float = 120.0) -> Dict[str, Any]:
    """Create and open an empty project (a master track) at ``bundle``; an existing project is not replaced."""
    from ..formats import save_session
    if os.path.exists(bundle):
        raise OpsError("exists", f"{os.path.basename(bundle)} already exists")
    if sample_rate not in (44100, 48000, 88200, 96000):
        raise OpsError("invalid", "sample rate: 44100, 48000, 88200 or 96000")
    s = Session(id=new_uuid()[:12], name=(name or "Project")[:200], sample_rate=int(sample_rate),
                tempo_map=TempoMap(960, [TempoEvent(0, float(bpm), TimeSignature(4, 4))]),
                render_spec=RenderSpec(sample_rate=int(sample_rate), channels=2))
    s.tracks = [Track(id="master", name="Master", kind=TRACK_MASTER)]
    save_session(bundle, s, overwrite=False)
    return ctrl.open_project(bundle)


def state(ctrl) -> Dict[str, Any]:
    """The project as plain data for a UI: tracks with their mix and devices, clips in seconds, the Live grid."""
    s = ctrl.session
    sr = float(s.sample_rate)
    tracks = []
    for t in s.tracks:
        tracks.append({"id": t.id, "name": t.name, "kind": t.kind, "gain_db": round(t.gain_db, 3),
                       "pan": round(t.pan, 3), "muted": t.muted, "solo": t.solo, "armed": t.record_armed,
                       "monitor": getattr(t, "monitor_mode", "auto"),
                       "devices": [{"id": d.id, "type": d.device_type, "name": d.name, "plugin_id": d.plugin_id,
                                    "enabled": d.enabled, "bypass": d.bypass} for d in t.devices]})
    clips = []
    for c in s.clips:
        a, b = clip_frame_span(c, s)
        clips.append({"id": c.id, "track_id": c.track_id, "kind": c.kind, "name": c.name, "start_s": round(a / sr, 4),
                      "length_s": round((b - a) / sr, 4), "muted": c.muted})
    return {"id": s.id, "name": s.name, "revision": s.revision, "sample_rate": s.sample_rate,
            "project_root": ctrl.project_root, "dirty": ctrl.dirty() if callable(getattr(ctrl, "dirty", None)) else None,
            "tempo": [{"tick": e.tick, "bpm": e.bpm, "signature": [e.signature.numerator, e.signature.denominator]}
                      for e in s.tempo_map.events],
            "tracks": tracks, "clips": clips, "slots": [x.to_dict() for x in s.slots],
            "scenes": [x.to_dict() for x in s.scenes], "launch_quantization": s.launch_quantization,
            "can_undo": ctrl.stack.can_undo, "can_redo": ctrl.stack.can_redo,
            "routes": [r.to_dict() for r in s.routes]}


def add_track(ctrl, kind: str, name: Optional[str] = None) -> Dict[str, Any]:
    if kind not in (TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_AUX):
        raise OpsError("invalid", "track kind: audio, instrument or aux")
    ids = {t.id for t in ctrl.session.tracks}
    n = len(ctrl.session.tracks)
    tid = f"tr{n}"
    while tid in ids:
        n += 1
        tid = f"tr{n}"
    tr = Track(id=tid, name=(name or f"{kind.capitalize()} {n}")[:200], kind=kind)
    if kind == TRACK_INSTRUMENT:
        tr.devices.append(DeviceState(id=f"d-{tid}", device_type="instrument:INST-SUB", name="Sub Synth",
                                      params={}))
    rev = ctrl.execute_edit(cmd_add_track(tr))
    return {"track_id": tid, "revision": rev}


def set_track(ctrl, track_id: str, **kw) -> Dict[str, Any]:
    try:
        t = ctrl.session.track(track_id)
    except KeyError:
        raise OpsError("not_found", f"no track {track_id}") from None
    rev = None
    if kw.get("gain_db") is not None:
        g = float(kw["gain_db"])
        if not (-120.0 <= g <= 24.0):
            raise OpsError("invalid", "gain_db: -120 ... +24")
        rev = ctrl.set_gain(track_id, g)
    if kw.get("pan") is not None:
        p = float(kw["pan"])
        if not (-1.0 <= p <= 1.0):
            raise OpsError("invalid", "pan: -1 ... 1")
        rev = ctrl.set_pan(track_id, p)
    if kw.get("muted") is not None:
        rev = ctrl.set_mute(track_id, bool(kw["muted"]))
    if kw.get("solo") is not None:
        rev = ctrl.set_solo(track_id, bool(kw["solo"]))
    if kw.get("name") is not None:
        new, old = str(kw["name"])[:200], t.name

        def ap(s, v=new):
            s.track(track_id).name = v

        def un(s, v=old):
            s.track(track_id).name = v
        rev = ctrl.execute_edit(Command(f"rename {track_id}", ap, un))
    return {"revision": rev if rev is not None else ctrl.session.revision}


def import_audio(ctrl, src: str, track_id: str, start_s: float = 0.0) -> Dict[str, Any]:
    """Copy an audio file into the project (converted to the project rate when needed, 32-bit float WAV in
    ``assets/import/``) and place it as a clip on an audio track. The source file is only read."""
    import soundfile as sf
    from .project_store import resolve
    if not ctrl.project_root:
        raise OpsError("state", "open or create a project first")
    try:
        tr = ctrl.session.track(track_id)
    except KeyError:
        raise OpsError("not_found", f"no track {track_id}") from None
    if tr.kind != TRACK_AUDIO:
        raise OpsError("invalid", "audio clips go to audio tracks")
    try:
        info = sf.info(src)
    except Exception as e:                        # noqa: BLE001 — unreadable or unsupported file: typed
        raise OpsError("invalid", f"not a readable audio file: {e}") from None
    if info.frames <= 0 or info.channels not in (1, 2):
        raise OpsError("invalid", "only mono or stereo audio files are imported")
    sr_p = int(ctrl.session.sample_rate)
    key = new_uuid()[:12]
    rel = f"assets/import/{key}.wav"
    dest = resolve(ctrl.project_root, rel)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    frames = 0
    try:
        with sf.SoundFile(src) as fin, sf.SoundFile(tmp, "w", samplerate=sr_p, channels=info.channels,
                                                    subtype="FLOAT", format="WAV") as fout:
            rs = None
            if int(info.samplerate) != sr_p:
                from ..mastering.resample import StreamResampler
                rs = StreamResampler(int(info.samplerate), sr_p, info.channels)
            while True:
                blk = fin.read(65536, dtype="float64", always_2d=True)
                if not len(blk):
                    break
                y = rs.process(blk) if rs is not None else blk
                if len(y):
                    fout.write(y.astype(np.float32))
                    frames += len(y)
            if rs is not None:
                y = rs.flush()
                if len(y):
                    fout.write(y.astype(np.float32))
                    frames += len(y)
        h, size = hashlib.sha256(), 0
        with open(tmp, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
                size += len(chunk)
        os.replace(tmp, dest)
    except Exception as e:                        # noqa: BLE001 — no partial file stays in the project
        try:
            os.remove(tmp)
        except OSError:
            pass
        if isinstance(e, (OSError, RuntimeError, ValueError)):
            raise OpsError("invalid", f"import failed: {e}") from None
        raise
    name = os.path.basename(src)[:200]
    asset = Asset(id=f"as-imp-{key}", kind=ASSET_KIND_AUDIO, name=name, rel_path=rel,
                  sha256=h.hexdigest(), size_bytes=size, sample_rate=sr_p,
                  channels=info.channels, frames=frames, bit_depth=32)
    take = Take(id=f"tk-imp-{key}", asset_id=asset.id, start_frame=0, length_frames=frames, name=name)
    clip = Clip(id=f"cl-imp-{key}", track_id=track_id, start_tick=int(round(max(0.0, float(start_s)) * sr_p)),
                length_ticks=frames, timebase="sample", kind="audio", take_id=take.id, name=name)

    def ap(s, a=asset, t=take, c=clip):
        s.assets.append(copy.deepcopy(a))
        s.takes.append(copy.deepcopy(t))
        s.clips.append(copy.deepcopy(c))

    def un(s, ids=(asset.id, take.id, clip.id)):
        s.assets = [x for x in s.assets if x.id != ids[0]]
        s.takes = [x for x in s.takes if x.id != ids[1]]
        s.clips = [x for x in s.clips if x.id != ids[2]]
    rev = ctrl.execute_edit(Command(f"import {name}", ap, un))
    return {"clip_id": clip.id, "asset_id": asset.id, "frames": frames, "converted_from": int(info.samplerate),
            "revision": rev}


def standard_plugin_dirs() -> List[str]:
    """The standard CLAP and VST3 folders of this system (existing ones only)."""
    out = []
    if sys.platform == "win32":
        common = os.environ.get("COMMONPROGRAMFILES", r"C:\Program Files\Common Files")
        local = os.environ.get("LOCALAPPDATA", "")
        out += [os.path.join(common, "CLAP"), os.path.join(common, "VST3")]
        if local:
            out += [os.path.join(local, "Programs", "Common", "CLAP"), os.path.join(local, "Programs", "Common", "VST3")]
    else:
        home = os.path.expanduser("~")
        out += [os.path.join(home, ".clap"), "/usr/lib/clap", "/usr/local/lib/clap",
                os.path.join(home, ".vst3"), "/usr/lib/vst3", "/usr/local/lib/vst3"]
    extra = os.environ.get("DKPAS_PLUGIN_DIRS", "")
    out += [p for p in extra.split(os.pathsep) if p]
    seen, res = set(), []
    for p in out:
        if p not in seen and os.path.isdir(p):
            seen.add(p)
            res.append(p)
    return res


def registry(ctrl):
    from ..plugins.host import PluginRegistry
    if ctrl.plugin_registry is None:
        base = ctrl._plugin_workdir()
        ctrl.plugin_registry = PluginRegistry(os.path.join(base, "plugins.json"))
    return ctrl.plugin_registry


def scan_plugins(ctrl, paths: Optional[List[str]] = None, force: bool = False) -> Dict[str, Any]:
    reg = registry(ctrl)
    dirs = list(paths) if paths else standard_plugin_dirs()
    res = reg.scan_paths(dirs, force=force)
    return {"dirs": dirs, **res, "plugins": list_plugins(ctrl)["plugins"]}


def is_instrument(info: Dict[str, Any]) -> bool:
    """The plugin host reports ``category`` "instrument" (CLAP feature ``instrument``, VST3 subcategory
    ``Instrument``) or "effect"."""
    return str(info.get("category", "")).lower() == "instrument"


def list_plugins(ctrl) -> Dict[str, Any]:
    reg = registry(ctrl)
    return {"plugins": [{"key": k, "name": v.get("name"), "vendor": v.get("vendor"), "format": v.get("format"),
                         "instrument": is_instrument(v), "path": v.get("path")}
                        for k, v in sorted(reg.data["plugins"].items())],
            "quarantine": [{"path": k, "error": v.get("error")} for k, v in reg.data["quarantine"].items()]}


def add_plugin(ctrl, track_id: str, key: str) -> Dict[str, Any]:
    reg = registry(ctrl)
    info = reg.find(key)
    if info is None:
        raise OpsError("not_found", f"plugin {key} is not in the scanned list")
    try:
        tr = ctrl.session.track(track_id)
    except KeyError:
        raise OpsError("not_found", f"no track {track_id}") from None
    fmt = info.get("format")
    dev_id = f"pl-{new_uuid()[:8]}"
    dev = DeviceState(id=dev_id, device_type=fmt, name=str(info.get("name") or key)[:200],
                      plugin_id=f"{fmt}:{info.get('id')}", plugin_path=info.get("path"))
    instrument = is_instrument(info)
    if instrument and tr.kind != TRACK_INSTRUMENT:
        raise OpsError("invalid", "an instrument plugin goes on an instrument track")

    def ap(s, d=dev, inst=instrument):
        t = s.track(track_id)
        t.devices.append(copy.deepcopy(d))
        if inst:
            t.instrument_device_id = d.id

    old = copy.deepcopy(tr)

    def un(s, old=old):
        s.tracks = [copy.deepcopy(old) if t.id == old.id else t for t in s.tracks]
    rev = ctrl.execute_edit(Command(f"add plugin {key}", ap, un))
    return {"device_id": dev_id, "revision": rev}
