# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Project operations for the DKP OS Audio Studio panel (DKP-DEV-011-R1, stage G): a new project, the project state
as data (what the panel draws), tracks (add, set), audio import (converted to the project rate), plugins (scan of the
standard folders, insert on a track). Every model change is an undoable edit of the controller."""
from __future__ import annotations

import copy
import hashlib
import json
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
            "project_root": ctrl.project_root, "dirty": bool(ctrl.dirty),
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
    if not (MIN_IMPORT_RATE <= int(info.samplerate) <= MAX_IMPORT_RATE):
        # a damaged or crafted header (fuzzing found 33 MHz .. 1.9 GHz): the converter would need gigabytes
        raise OpsError("invalid", f"sample rate {int(info.samplerate)} Hz is outside "
                                  f"{MIN_IMPORT_RATE}..{MAX_IMPORT_RATE} Hz")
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
                if not np.isfinite(blk).all():
                    # a damaged float file: NaN / infinite samples would break playback and export (fuzzing, R1-11)
                    raise ValueError("the file contains NaN or infinite samples")
                y = rs.process(blk) if rs is not None else blk
                if len(y):
                    fout.write(_finite32(y))
                    frames += len(y)
            if rs is not None:
                y = rs.flush()
                if len(y):
                    fout.write(_finite32(y))
                    frames += len(y)
        if frames <= 0:
            raise ValueError("the file contains no audio frames")    # a header that promises frames it lacks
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


MIN_IMPORT_RATE, MAX_IMPORT_RATE = 1000, 768000


def _finite32(y):
    """float32 samples; a value beyond the float32 range (infinite after the conversion) is refused."""
    y32 = y.astype(np.float32)
    if not np.isfinite(y32).all():
        raise ValueError("the file contains samples beyond the float range")
    return y32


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


# ---------------------------------------------------------------------------------------------------------------
# R1-G (AT-25, AS-QA-003-11): MIDI clips and automation edited from the DKP OS panel
# ---------------------------------------------------------------------------------------------------------------
MAX_NOTES = 20000


def _note_list(notes) -> List[tuple]:
    out = []
    if not isinstance(notes, list) or len(notes) > MAX_NOTES:
        raise OpsError("invalid", f"notes: a list of at most {MAX_NOTES} [tick, length, key, velocity]")
    for n in notes:
        try:
            tick, length, key, vel = (int(n[0]), int(n[1]), int(n[2]), int(n[3]))
        except (TypeError, ValueError, IndexError):
            raise OpsError("invalid", "a note is [tick, length, key, velocity]") from None
        if tick < 0 or length <= 0 or not (0 <= key <= 127) or not (1 <= vel <= 127):
            raise OpsError("invalid", "note out of range (tick >= 0, length > 0, key 0..127, velocity 1..127)")
        out.append((tick, length, key, vel))
    return sorted(out)


def _asset_in_use(s, asset_id: str) -> bool:
    """Any clip, take, Live slot or device (sampler zones) of the session refers to the asset."""
    if any(c.midi_asset_id == asset_id for c in s.clips) or any(t.asset_id == asset_id for t in s.takes):
        return True
    if any(sl.midi_asset_id == asset_id for sl in getattr(s, "slots", [])):
        return True
    for t in s.tracks:
        for d in t.devices:
            if asset_id in json.dumps(d.to_dict(), default=str):
                return True
    return False


def set_midi_clip(ctrl, track_id: str, notes, length_ticks: int, start_tick: int = 0,
                  clip_id: Optional[str] = None) -> Dict[str, Any]:
    """Create or replace a MIDI clip of an instrument track from a note list (the project's PPQ). The notes are an
    in-memory MIDI asset written into the project on Save; one undoable edit."""
    from ..domain.model import ASSET_KIND_MIDI
    from ..midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
    try:
        tr = ctrl.session.track(track_id)
    except KeyError:
        raise OpsError("not_found", f"no track {track_id}") from None
    if tr.kind != TRACK_INSTRUMENT:
        raise OpsError("invalid", "MIDI clips go to instrument tracks")
    length_ticks, start_tick = int(length_ticks), int(start_tick)
    if length_ticks <= 0 or start_tick < 0:
        raise OpsError("invalid", "length > 0 and start >= 0")
    ns = _note_list(notes)
    if any(t >= length_ticks for t, _l, _k, _v in ns):
        raise OpsError("invalid", "a note starts after the end of the clip")
    ev = []
    for t, ln, k, v in ns:
        ev += [MidiEvent(t, "note_on", 0, k, v), MidiEvent(min(t + ln, length_ticks), "note_off", 0, k, 0)]
    ev.sort(key=lambda e: (e.tick, 0 if e.kind == "note_off" else 1))
    ppq = int(ctrl.session.tempo_map.ppq)
    data = write_smf_bytes(StandardMidiFile(format=1, division=ppq, tracks=[MidiTrack(events=ev)]))
    key = new_uuid()[:12]
    asset = Asset(id=f"as-midi-{key}", kind=ASSET_KIND_MIDI, name=f"{tr.name}.mid", rel_path=f"assets/midi/{key}.mid",
                  sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    setattr(asset, "_smf_bytes", data)
    old = None
    if clip_id:
        old = next((c for c in ctrl.session.clips if c.id == clip_id), None)
        if old is None or old.track_id != track_id or old.midi_asset_id is None:
            raise OpsError("not_found", f"no MIDI clip {clip_id} on track {track_id}")
    cid = clip_id or f"cl-midi-{key}"
    clip = Clip(id=cid, track_id=track_id, start_tick=start_tick, length_ticks=length_ticks, kind="midi",
                midi_asset_id=asset.id, name=old.name if old else tr.name)
    before = copy.deepcopy((ctrl.session.assets, ctrl.session.clips))

    def ap(s, a=asset, c=clip, superseded=(old.midi_asset_id if old else None)):
        s.clips = [x for x in s.clips if x.id != c.id] + [copy.deepcopy(c)]
        if superseded and not _asset_in_use(s, superseded):
            # audit R1-13: the replaced notes are not kept (an orphan .mid on every Save, in every autosave and
            # undo snapshot); undo restores them
            s.assets = [x for x in s.assets if x.id != superseded]
        s.assets.append(a)                                 # the bytes travel with the object (not deep-copied twice)

    def un(s, before=before):
        s.assets, s.clips = copy.deepcopy(before)
    rev = ctrl.execute_edit(Command(f"MIDI clip {cid}", ap, un))
    return {"clip_id": cid, "asset_id": asset.id, "notes": len(ns), "revision": rev}


def get_midi_clip(ctrl, clip_id: str) -> Dict[str, Any]:
    """The notes of a MIDI clip as [tick, length, key, velocity] (note-on/off pairs of every channel)."""
    clip = next((c for c in ctrl.session.clips if c.id == clip_id), None)
    if clip is None or clip.midi_asset_id is None:
        raise OpsError("not_found", f"no MIDI clip {clip_id}")
    asset = next((a for a in ctrl.session.assets if a.id == clip.midi_asset_id), None)
    if asset is None:
        raise OpsError("not_found", f"the MIDI file of clip {clip_id} is missing")
    smf = ctrl.loader()(asset)
    if smf is None:
        raise OpsError("invalid", "the MIDI file of the clip cannot be read")
    notes, open_ = [], {}
    for tr in smf.tracks:
        for e in sorted(tr.events, key=lambda e: e.tick):
            if e.kind == "note_on" and e.data2 > 0:
                open_.setdefault((e.channel, e.data1), []).append((e.tick, e.data2))
            elif e.kind in ("note_off", "note_on"):
                st = open_.get((e.channel, e.data1))
                if st:
                    t0, vel = st.pop(0)
                    notes.append([t0, max(1, e.tick - t0), e.data1, vel])
    return {"clip_id": clip_id, "track_id": clip.track_id, "start_tick": clip.start_tick,
            "length_ticks": clip.length_ticks, "ppq": int(ctrl.session.tempo_map.ppq), "notes": sorted(notes)}


def automation_params(ctrl, track_id: str) -> List[str]:
    """Parameters of a track that can be automated: volume, pan, mute, its sends, native device parameters."""
    from .session_compiler import _native_ids_for
    try:
        tr = ctrl.session.track(track_id)
    except KeyError:
        raise OpsError("not_found", f"no track {track_id}") from None
    out = ["volume", "pan", "mute"] + [f"send.{r}" for r in tr.sends
                                       if any(x.id == r and x.kind in ("pre_fader", "post_fader")
                                              for x in ctrl.session.routes)]
    for d in tr.devices:
        if d.device_type.startswith("native:") or d.device_type.startswith("instrument:"):
            for p in sorted(d.params):
                try:
                    if _native_ids_for(d, p):
                        out.append(f"dev.{d.id}.{p}")
                except Exception:                             # noqa: BLE001 — not automatable
                    pass
    return out


def set_automation(ctrl, track_id: str, param: str, points) -> Dict[str, Any]:
    """Replace the automation lane of one parameter ([[tick, value, "linear"|"step"], ...]; empty removes it); the
    parameter must be one the engine can automate; one undoable edit."""
    from ..domain.model import AutomationLane, AutomationPoint
    params = automation_params(ctrl, track_id)
    if param not in params:
        raise OpsError("invalid", f"{param} cannot be automated on this track ({', '.join(params[:12])} …)")
    if not isinstance(points, list) or len(points) > 10000:
        raise OpsError("invalid", "points: a list of at most 10000 [tick, value, interp]")
    pts = []
    try:
        for p in points:
            pts.append(AutomationPoint(int(p[0]), float(p[1]), str(p[2]) if len(p) > 2 else "linear"))
    except (TypeError, ValueError, IndexError) as e:
        raise OpsError("invalid", f"a point is [tick, value, interp]: {e}") from None
    pts.sort(key=lambda p: p.tick)
    if param == "volume" and any(not (-120.0 <= p.value <= 24.0) for p in pts):
        raise OpsError("invalid", "volume points: -120 ... +24 dB")
    if param == "pan" and any(not (-1.0 <= p.value <= 1.0) for p in pts):
        raise OpsError("invalid", "pan points: -1 ... 1")
    old = copy.deepcopy(ctrl.session.track(track_id).automation)

    def ap(s, pts=pts):
        t = s.track(track_id)
        t.automation = [x for x in t.automation if x.param_id != param] + (
            [AutomationLane(param, copy.deepcopy(pts))] if pts else [])

    def un(s, old=old):
        s.track(track_id).automation = copy.deepcopy(old)
    rev = ctrl.execute_edit(Command(f"automation {track_id} {param}", ap, un))
    return {"track_id": track_id, "param": param, "points": len(pts), "revision": rev}


def get_automation(ctrl, track_id: str) -> Dict[str, Any]:
    try:
        tr = ctrl.session.track(track_id)
    except KeyError:
        raise OpsError("not_found", f"no track {track_id}") from None
    return {"track_id": track_id, "params": automation_params(ctrl, track_id),
            "lanes": {l.param_id: [[p.tick, p.value, p.interp] for p in l.points] for l in tr.automation}}


# ---------------------------------------------------------------------------------------------------------------
# R1-G (AT-11, AS-QA-003-11): timeline editing — move, trim, split, delete clips (audio and MIDI)
# ---------------------------------------------------------------------------------------------------------------
def _clip(ctrl, clip_id: str):
    c = next((x for x in ctrl.session.clips if x.id == clip_id), None)
    if c is None:
        raise OpsError("not_found", f"no clip {clip_id}")
    return c


def _to_units(ctrl, clip, seconds: float) -> int:
    """Seconds on the timeline -> the clip's units (frames for sample-timebase clips, ticks for beat clips)."""
    s = ctrl.session
    if seconds < 0:
        raise OpsError("invalid", "a position before the start of the project")
    if clip.timebase == "sample":
        return int(round(float(seconds) * s.sample_rate))
    return int(s.tempo_map.seconds_to_tick(float(seconds)))


def _units_to_frames(ctrl, clip, units: int) -> int:
    """Clip-relative units (from the clip start) -> source frames of an audio take."""
    if clip.timebase == "sample":
        return int(units)
    tm, sr = ctrl.session.tempo_map, ctrl.session.sample_rate
    t0 = tm.tick_to_seconds(clip.start_tick)
    return int(round((tm.tick_to_seconds(clip.start_tick + units) - t0) * sr))


def _snapshot_edit(ctrl, name: str, fn) -> int:
    """One undoable edit of clips/takes/assets: ``fn(session)`` changes them; undo restores the previous lists."""
    before = copy.deepcopy((ctrl.session.clips, ctrl.session.takes, ctrl.session.assets))

    def un(s, before=before):
        s.clips, s.takes, s.assets = copy.deepcopy(before)
    return ctrl.execute_edit(Command(name, fn, un))


def _midi_part(ctrl, clip, a: int, b: int, name: str):
    """A new in-memory MIDI asset with the notes of ``clip`` in [a, b) ticks (clip-relative), shifted to start at 0;
    a note crossing a boundary is cut there."""
    notes = get_midi_clip(ctrl, clip.id)["notes"]
    part = []
    for t, ln, k, v in notes:
        s0, s1 = max(t, a), min(t + ln, b)
        if s1 > s0:
            part.append([s0 - a, s1 - s0, k, v])
    from ..domain.model import ASSET_KIND_MIDI
    from ..midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
    ev = []
    for t, ln, k, v in part:
        ev += [MidiEvent(t, "note_on", 0, k, v), MidiEvent(t + ln, "note_off", 0, k, 0)]
    ev.sort(key=lambda e: (e.tick, 0 if e.kind == "note_off" else 1))
    data = write_smf_bytes(StandardMidiFile(format=1, division=int(ctrl.session.tempo_map.ppq),
                                            tracks=[MidiTrack(events=ev)]))
    key = new_uuid()[:12]
    asset = Asset(id=f"as-midi-{key}", kind=ASSET_KIND_MIDI, name=name[:200], rel_path=f"assets/midi/{key}.mid",
                  sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    setattr(asset, "_smf_bytes", data)
    return asset


def move_clip(ctrl, clip_id: str, start_s: float, track_id: Optional[str] = None) -> Dict[str, Any]:
    """Move a clip to ``start_s`` seconds (and to another track of the same kind)."""
    c = _clip(ctrl, clip_id)
    start = _to_units(ctrl, c, start_s)
    dest = track_id or c.track_id
    try:
        tr = ctrl.session.track(dest)
    except KeyError:
        raise OpsError("not_found", f"no track {dest}") from None
    want = TRACK_AUDIO if c.kind == "audio" else TRACK_INSTRUMENT
    if tr.kind != want:
        raise OpsError("invalid", f"a {c.kind} clip goes to an {want} track")

    def ap(s):
        x = next(x for x in s.clips if x.id == clip_id)
        x.start_tick, x.track_id = start, dest
    return {"clip_id": clip_id, "revision": _snapshot_edit(ctrl, f"move {clip_id}", ap)}


def trim_clip(ctrl, clip_id: str, start_s: Optional[float] = None, end_s: Optional[float] = None) -> Dict[str, Any]:
    """Trim a clip to [start_s, end_s) on the timeline (inside its current extent): the start of an audio clip moves
    its source offset (a new take), the start of a MIDI clip drops and shifts its notes (a new MIDI file)."""
    c = _clip(ctrl, clip_id)
    a = c.start_tick if start_s is None else _to_units(ctrl, c, start_s)
    b = c.start_tick + c.length_ticks if end_s is None else _to_units(ctrl, c, end_s)
    if not (c.start_tick <= a < b <= c.start_tick + c.length_ticks):
        raise OpsError("invalid", "the trimmed range must lie inside the clip and not be empty")
    da = a - c.start_tick
    new_take = new_asset = None
    if c.kind == "audio" and c.take_id and da:
        tk = next(t for t in ctrl.session.takes if t.id == c.take_id)
        new_take = Take(id=f"tk-{new_uuid()[:12]}", asset_id=tk.asset_id,
                        start_frame=tk.start_frame + _units_to_frames(ctrl, c, da),
                        length_frames=max(1, tk.length_frames - _units_to_frames(ctrl, c, da)), name=tk.name)
    if c.midi_asset_id and da:
        new_asset = _midi_part(ctrl, c, da, b - c.start_tick, c.name or c.id)

    def ap(s, nt=new_take, na=new_asset):
        x = next(x for x in s.clips if x.id == clip_id)
        if nt is not None:
            s.takes.append(copy.deepcopy(nt))
            x.take_id = nt.id
        if na is not None:
            s.assets.append(na)
            x.midi_asset_id = na.id
        x.start_tick, x.length_ticks = a, b - a
    return {"clip_id": clip_id, "revision": _snapshot_edit(ctrl, f"trim {clip_id}", ap)}


def split_clip(ctrl, clip_id: str, at_s: float) -> Dict[str, Any]:
    """Split a clip at ``at_s`` seconds into two clips that play exactly what the one clip played."""
    c = _clip(ctrl, clip_id)
    p = _to_units(ctrl, c, at_s)
    if not (c.start_tick < p < c.start_tick + c.length_ticks):
        raise OpsError("invalid", "the split point must lie inside the clip")
    d = p - c.start_tick
    right = copy.deepcopy(c)
    right.id = f"cl-{new_uuid()[:12]}"
    right.start_tick, right.length_ticks = p, c.length_ticks - d
    right.fade_in_ticks, left_fade_out = 0, 0
    new_take = None
    left_asset = right_asset = None
    if c.kind == "audio" and c.take_id:
        tk = next(t for t in ctrl.session.takes if t.id == c.take_id)
        off = _units_to_frames(ctrl, c, d)
        new_take = Take(id=f"tk-{new_uuid()[:12]}", asset_id=tk.asset_id, start_frame=tk.start_frame + off,
                        length_frames=max(1, tk.length_frames - off), name=tk.name)
        right.take_id = new_take.id
    if c.midi_asset_id:
        left_asset = _midi_part(ctrl, c, 0, d, (c.name or c.id) + " A")
        right_asset = _midi_part(ctrl, c, d, c.length_ticks, (c.name or c.id) + " B")
        right.midi_asset_id = right_asset.id

    def ap(s, nt=new_take, la=left_asset, ra=right_asset, right=right):
        x = next(x for x in s.clips if x.id == clip_id)
        x.length_ticks, x.fade_out_ticks = d, left_fade_out
        if la is not None:
            s.assets.extend([la, ra])
            x.midi_asset_id = la.id
        if nt is not None:
            s.takes.append(copy.deepcopy(nt))
        s.clips.append(copy.deepcopy(right))
    rev = _snapshot_edit(ctrl, f"split {clip_id}", ap)
    return {"clip_id": clip_id, "right_clip_id": right.id, "revision": rev}


def delete_clip(ctrl, clip_id: str) -> Dict[str, Any]:
    """Remove a clip from the timeline (its files stay in the project; undo brings it back)."""
    _clip(ctrl, clip_id)

    def ap(s):
        s.clips = [x for x in s.clips if x.id != clip_id]
    return {"clip_id": clip_id, "revision": _snapshot_edit(ctrl, f"delete {clip_id}", ap)}
