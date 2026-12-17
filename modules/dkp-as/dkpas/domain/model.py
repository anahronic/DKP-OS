# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Domain layer — pure project model, no Qt/JUCE/Python-audio deps.

All entities are dataclasses with explicit schema_version and a
``to_dict``/``from_dict`` round-trip. The canonical project state lives here
and nowhere else (see ARCHITECTURE.md §"single source of truth").

Entities: TempoMap, Marker, AutomationPoint, AutomationLane, Asset, Clip,
Take, DeviceState, PresetRef, Route, Track, Scene, RenderSpec, Session.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ..util import (
    SCHEMA_VERSION, derived_uuid, new_uuid, require_finite, require_non_negative,
    require_positive, safe_id, clamp,
)

# --------------------------------------------------------------------------
# Musical time — rational ticks (PPQ) so tempo changes preserve semantics
# --------------------------------------------------------------------------

PPQ_DEFAULT = 960  # pulses per quarter note


class SchemaError(ValueError):
    """An ill-formed or ill-typed session document (the typed refusal of ``Session.from_dict``)."""


def _ident(v: Any, what: str) -> str:
    if not isinstance(v, str) or not v:
        raise TypeError(f"{what}: not a non-empty string")
    return v


@dataclass(frozen=True)
class TimeSignature:
    numerator: int
    denominator: int

    def __post_init__(self) -> None:
        if not (1 <= self.numerator <= 64):
            raise ValueError(f"bad numerator: {self.numerator}")
        if self.denominator not in (1, 2, 4, 8, 16, 32, 64):
            raise ValueError(f"bad denominator: {self.denominator}")
        if self.numerator * (64 // self.denominator) <= 0:
            raise ValueError("bad signature")

    def to_dict(self) -> Dict[str, int]:
        return {"numerator": self.numerator, "denominator": self.denominator}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TimeSignature":
        return cls(int(d["numerator"]), int(d["denominator"]))

    def __copy__(self) -> "TimeSignature":
        return self

    def __deepcopy__(self, memo) -> "TimeSignature":
        return self


@dataclass(frozen=True)
class TempoEvent:
    """Immutable (R1-E, 60-minute Live soak): copies of the session (undo snapshots, autosave, render snapshots)
    share the events instead of copying them — a live performance adds tempo changes for as long as it lasts, and
    200 undo snapshots each holding their own copy of that history made memory grow with the performance."""
    # absolute tick position where this tempo takes effect
    tick: int
    bpm: float            # beats per minute
    signature: TimeSignature = field(default_factory=lambda: TimeSignature(4, 4))

    def __copy__(self) -> "TempoEvent":
        return self

    def __deepcopy__(self, memo) -> "TempoEvent":
        return self

    def __post_init__(self) -> None:
        if self.tick < 0:
            raise ValueError("negative tick")
        require_positive(self.bpm, "bpm")
        if not (20.0 <= self.bpm <= 400.0):
            raise ValueError(f"bpm out of range: {self.bpm}")

    def to_dict(self) -> Dict[str, Any]:
        return {"tick": self.tick, "bpm": self.bpm, "signature": self.signature.to_dict()}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TempoEvent":
        return cls(int(d["tick"]), float(d["bpm"]), TimeSignature.from_dict(d["signature"]))


@dataclass
class TempoMap:
    ppq: int = PPQ_DEFAULT
    events: List[TempoEvent] = field(default_factory=lambda: [TempoEvent(0, 120.0)])

    def __post_init__(self) -> None:
        if self.ppq <= 0 or self.ppq > 9600:
            raise ValueError(f"bad ppq: {self.ppq}")
        if not self.events:
            self.events = [TempoEvent(0, 120.0)]
        # ensure sorted by tick; first at tick 0
        self.events.sort(key=lambda e: e.tick)
        if self.events[0].tick != 0:
            raise ValueError("first tempo event must be at tick 0")

    # ---- tick <-> time conversions --------------------------------------
    def tick_to_seconds(self, tick: int) -> float:
        """Cumulative seconds at the given tick, honouring tempo changes."""
        seconds = 0.0
        last_tick = 0
        last_bpm = self.events[0].bpm
        for ev in self.events:
            if ev.tick <= tick:
                if ev.tick > last_tick:
                    seconds += (ev.tick - last_tick) / (last_bpm / 60.0 * self.ppq)
                last_tick = ev.tick
                last_bpm = ev.bpm
            else:
                break
        seconds += (tick - last_tick) / (last_bpm / 60.0 * self.ppq)
        return seconds

    def seconds_to_tick(self, seconds: float) -> int:
        """Inverse of tick_to_seconds (returns nearest tick)."""
        if seconds <= 0:
            return 0
        acc = 0.0
        last_tick = 0
        last_bpm = self.events[0].bpm
        for i, ev in enumerate(self.events):
            next_ev = self.events[i + 1] if i + 1 < len(self.events) else None
            seg_bpm = ev.bpm
            seg_end_tick = next_ev.tick if next_ev else None
            ticks_per_sec = seg_bpm / 60.0 * self.ppq
            if seg_end_tick is None:
                return int(round(last_tick + (seconds - acc) * ticks_per_sec))
            seg_seconds = (seg_end_tick - ev.tick) / ticks_per_sec
            if acc + seg_seconds >= seconds:
                return int(round(ev.tick + (seconds - acc) * ticks_per_sec))
            acc += seg_seconds
            last_tick = seg_end_tick
        return int(round(last_tick + (seconds - acc) * (last_bpm / 60.0 * self.ppq)))

    def beat_count(self, tick: int) -> float:
        return tick / self.ppq

    def to_dict(self) -> Dict[str, Any]:
        return {"ppq": self.ppq, "events": [e.to_dict() for e in self.events]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "TempoMap":
        return cls(int(d.get("ppq", PPQ_DEFAULT)), [TempoEvent.from_dict(e) for e in d.get("events", [])])


# --------------------------------------------------------------------------
# Markers / Scenes
# --------------------------------------------------------------------------

@dataclass
class Marker:
    id: str
    tick: int
    name: str
    color: str = "#888888"

    def __post_init__(self) -> None:
        safe_id(self.id)
        if self.tick < 0:
            raise ValueError("negative tick")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("empty marker name")

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "tick": self.tick, "name": self.name, "color": self.color}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Marker":
        return cls(d["id"], int(d["tick"]), d["name"], d.get("color", "#888888"))


@dataclass
class Scene:
    """A row of the Live session grid. Its index in Session.scenes is the slot index of every track."""
    id: str
    name: str
    color: str = "#cccccc"
    follow_action: str = "stop"   # stop|next|previous|none
    tempo: Optional[float] = None  # R1-E: launching the scene sets this tempo at the launch boundary

    def __post_init__(self) -> None:
        if self.tempo is not None:
            require_finite(self.tempo, "scene tempo")
            if not (1.0 <= float(self.tempo) <= 999.0):
                raise ValueError("scene tempo out of range")

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "color": self.color, "follow_action": self.follow_action,
                "tempo": self.tempo}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Scene":
        t = d.get("tempo")
        return cls(d["id"], d["name"], d.get("color", "#cccccc"), d.get("follow_action", "stop"),
                   float(t) if t is not None else None)


# R1-E: Live session ------------------------------------------------------------------------------------------
LAUNCH_MODES = ("trigger", "gate", "toggle", "repeat")
FOLLOW_ACTIONS = ("none", "stop", "again", "next", "previous", "first", "last", "any", "other")
# launch quantisation -> engine value (0 immediate, >0 beats, <0 bars)
QUANTIZATION = {"none": 0.0, "1/32": 0.125, "1/16": 0.25, "1/8": 0.5, "1/4": 1.0, "1/2": 2.0,
                "1 bar": -1.0, "2 bars": -2.0, "4 bars": -4.0, "8 bars": -8.0}
LIVE_ACTIONS = ("launch", "scene", "stop", "stop_all", "back", "panic", "master_mute", "record")


@dataclass
class SessionSlot:
    """A clip in the Live session grid (track column x scene row). Audio: a take, positions in frames. MIDI: a MIDI
    asset, positions in ticks (follow the tempo map). The same transport and graph play it as the arrangement."""
    id: str
    track_id: str
    scene: int
    kind: str = "audio"                  # audio | midi
    take_id: Optional[str] = None
    midi_asset_id: Optional[str] = None
    length: int = 0                      # audio frames / MIDI ticks; 0 = the whole take / one bar of MIDI
    start: int = 0                       # start marker (relative to the clip)
    loop: bool = True
    loop_start: int = 0
    loop_end: int = 0                    # 0 = the clip length
    gain: float = 1.0
    pan: float = 0.0
    reversed: bool = False
    fade_in: int = 0                     # audio frames
    fade_out: int = 0
    launch_mode: str = "trigger"
    quantization: Optional[str] = None   # None = the session's launch quantisation
    legato: bool = False
    follow_action: str = "none"
    follow_after: float = 0.0            # beats of playback before the follow action
    name: str = ""
    color: str = "#4a90d9"

    def __post_init__(self) -> None:
        safe_id(self.id)
        safe_id(self.track_id)
        if not (0 <= int(self.scene) < 256):
            raise ValueError("slot scene out of range")
        if self.kind not in ("audio", "midi"):
            raise ValueError(f"bad slot kind: {self.kind}")
        if self.kind == "audio" and not self.take_id:
            raise ValueError("audio slot without a take")
        if self.kind == "midi" and not self.midi_asset_id:
            raise ValueError("MIDI slot without a MIDI asset")
        for name in ("length", "start", "loop_start", "loop_end", "fade_in", "fade_out"):
            if int(getattr(self, name)) < 0:
                raise ValueError(f"negative slot {name}")
        require_finite(self.gain, "gain")
        require_finite(self.pan, "pan")
        require_finite(self.follow_after, "follow_after")
        if not (0.0 <= self.gain <= 16.0) or not (-1.0 <= self.pan <= 1.0) or self.follow_after < 0:
            raise ValueError("slot gain/pan/follow out of range")
        if self.launch_mode not in LAUNCH_MODES:
            raise ValueError(f"bad launch mode: {self.launch_mode}")
        if self.quantization is not None and self.quantization not in QUANTIZATION:
            raise ValueError(f"bad quantization: {self.quantization}")
        if self.follow_action not in FOLLOW_ACTIONS:
            raise ValueError(f"bad follow action: {self.follow_action}")

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "id", "track_id", "scene", "kind", "take_id", "midi_asset_id", "length", "start", "loop", "loop_start",
            "loop_end", "gain", "pan", "reversed", "fade_in", "fade_out", "launch_mode", "quantization", "legato",
            "follow_action", "follow_after", "name", "color")}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SessionSlot":
        return cls(
            d["id"], d["track_id"], int(d["scene"]), d.get("kind", "audio"), d.get("take_id"),
            d.get("midi_asset_id"), int(d.get("length", 0)), int(d.get("start", 0)), bool(d.get("loop", True)),
            int(d.get("loop_start", 0)), int(d.get("loop_end", 0)), float(d.get("gain", 1.0)),
            float(d.get("pan", 0.0)), bool(d.get("reversed", False)), int(d.get("fade_in", 0)),
            int(d.get("fade_out", 0)), d.get("launch_mode", "trigger"), d.get("quantization"),
            bool(d.get("legato", False)), d.get("follow_action", "none"), float(d.get("follow_after", 0.0)),
            d.get("name", ""), d.get("color", "#4a90d9"))


@dataclass
class LiveMapping:
    """A controller (MIDI note/CC) or computer-key binding to a Live action. source: "note:<ch>:<n>",
    "cc:<ch>:<n>" or "key:<name>"."""
    source: str
    action: str
    track_id: Optional[str] = None
    scene: int = -1

    def __post_init__(self) -> None:
        parts = str(self.source).split(":")
        ok = (len(parts) == 3 and parts[0] in ("note", "cc") and parts[1].isdigit() and parts[2].isdigit()
              and 0 <= int(parts[1]) <= 15 and 0 <= int(parts[2]) <= 127) or \
             (len(parts) == 2 and parts[0] == "key" and 0 < len(parts[1]) <= 32)
        if not ok:
            raise ValueError(f"bad mapping source: {self.source}")
        if self.action not in LIVE_ACTIONS:
            raise ValueError(f"bad mapping action: {self.action}")
        if self.track_id is not None:
            safe_id(self.track_id)

    def to_dict(self) -> Dict[str, Any]:
        return {"source": self.source, "action": self.action, "track_id": self.track_id, "scene": self.scene}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "LiveMapping":
        return cls(d["source"], d["action"], d.get("track_id"), int(d.get("scene", -1)))


# --------------------------------------------------------------------------
# Automation
# --------------------------------------------------------------------------

INTERP_LINEAR = "linear"
INTERP_STEP = "step"


@dataclass
class AutomationPoint:
    tick: int
    value: float            # normalized 0..1 or physical, depending on param spec
    interp: str = INTERP_LINEAR

    def __post_init__(self) -> None:
        if self.tick < 0:
            raise ValueError("negative tick")
        require_finite(self.value, "value")
        if self.interp not in (INTERP_LINEAR, INTERP_STEP):
            raise ValueError(f"bad interp: {self.interp}")

    def to_dict(self) -> Dict[str, Any]:
        return {"tick": self.tick, "value": float(self.value), "interp": self.interp}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "AutomationPoint":
        return cls(int(d["tick"]), float(d["value"]), d.get("interp", INTERP_LINEAR))


@dataclass
class AutomationLane:
    param_id: str
    points: List[AutomationPoint] = field(default_factory=list)
    mode: str = "read"   # read|write|touch|latch

    def __post_init__(self) -> None:
        safe_id(self.param_id)
        if self.mode not in ("read", "write", "touch", "latch"):
            raise ValueError(f"bad mode: {self.mode}")

    def sample_at_tick(self, tick: int, default: float = 0.0) -> float:
        if not self.points:
            return default
        if tick <= self.points[0].tick:
            return self.points[0].value
        for i in range(1, len(self.points)):
            p0, p1 = self.points[i - 1], self.points[i]
            if p0.tick <= tick <= p1.tick:
                if p1.interp == INTERP_STEP or p0.interp == INTERP_STEP:
                    return p0.value
                t = (tick - p0.tick) / max(1, p1.tick - p0.tick)
                return p0.value + (p1.value - p0.value) * t
        return self.points[-1].value

    def to_dict(self) -> Dict[str, Any]:
        return {"param_id": self.param_id, "mode": self.mode,
                "points": [p.to_dict() for p in self.points]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "AutomationLane":
        return cls(d["param_id"], [AutomationPoint.from_dict(p) for p in d.get("points", [])],
                   d.get("mode", "read"))


# --------------------------------------------------------------------------
# Assets
# --------------------------------------------------------------------------

ASSET_KIND_AUDIO = "audio"
ASSET_KIND_MIDI = "midi"
ASSET_KIND_SF2 = "sf2"
ASSET_KIND_SFZ = "sfz"


@dataclass
class Asset:
    id: str
    kind: str
    name: str
    # managed path relative to project assets dir; never absolute
    rel_path: str
    sha256: str
    size_bytes: int
    sample_rate: Optional[int] = None
    channels: Optional[int] = None
    frames: Optional[int] = None
    bit_depth: Optional[int] = None

    def __post_init__(self) -> None:
        safe_id(self.id)
        if self.kind not in (ASSET_KIND_AUDIO, ASSET_KIND_MIDI, ASSET_KIND_SF2, ASSET_KIND_SFZ):
            raise ValueError(f"bad asset kind: {self.kind}")
        if self.size_bytes < 0 or self.size_bytes > (1 << 40):
            raise ValueError("bad asset size")
        if not isinstance(self.sha256, str) or len(self.sha256) != 64:
            raise ValueError("bad sha256")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "name": self.name,
            "rel_path": self.rel_path, "sha256": self.sha256,
            "size_bytes": self.size_bytes, "sample_rate": self.sample_rate,
            "channels": self.channels, "frames": self.frames, "bit_depth": self.bit_depth,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Asset":
        return cls(
            d["id"], d["kind"], d["name"], d["rel_path"], d["sha256"],
            int(d["size_bytes"]),
            d.get("sample_rate"), d.get("channels"), d.get("frames"), d.get("bit_depth"),
        )


# --------------------------------------------------------------------------
# Clips / Takes
# --------------------------------------------------------------------------

@dataclass
class Take:
    id: str
    asset_id: str          # audio asset backing this take
    start_frame: int       # offset into the source asset
    length_frames: int
    gain: float = 1.0
    name: str = ""

    def __post_init__(self) -> None:
        safe_id(self.id)
        if self.start_frame < 0 or self.length_frames < 0:
            raise ValueError("negative take offset/length")
        require_finite(self.gain, "gain")

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "asset_id": self.asset_id, "start_frame": self.start_frame,
                "length_frames": self.length_frames, "gain": self.gain, "name": self.name}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Take":
        return cls(d["id"], d["asset_id"], int(d["start_frame"]), int(d["length_frames"]),
                   float(d.get("gain", 1.0)), d.get("name", ""))


@dataclass
class Clip:
    id: str
    track_id: str
    # position on the timeline, in ticks (musical) when timebase='beat',
    # or in frames (absolute) when timebase='sample'.
    start_tick: int
    length_ticks: int
    timebase: str = "beat"        # beat | sample
    # content reference: audio take OR midi asset OR instrument clip
    kind: str = "audio"           # audio | midi | instrument
    take_id: Optional[str] = None
    midi_asset_id: Optional[str] = None
    # clip-level ops (non-destructive — modify source offset/time transform)
    gain: float = 1.0
    pan: float = 0.0              # -1..+1
    muted: bool = False
    reversed: bool = False
    color: str = "#4a90d9"
    fade_in_ticks: int = 0
    fade_out_ticks: int = 0
    # warp/pitch (P1 surface; engine honours stretch_ratio if instrument/elastic)
    stretch_ratio: float = 1.0
    pitch_semitones: float = 0.0
    name: str = ""

    def __post_init__(self) -> None:
        safe_id(self.id)
        safe_id(self.track_id)
        if self.start_tick < 0 or self.length_ticks < 0:
            raise ValueError("negative clip position/length")
        if self.timebase not in ("beat", "sample"):
            raise ValueError(f"bad timebase: {self.timebase}")
        if self.kind not in ("audio", "midi", "instrument"):
            raise ValueError(f"bad clip kind: {self.kind}")
        require_finite(self.gain, "gain")
        require_finite(self.pan, "pan")
        if not (-1.0 <= self.pan <= 1.0):
            raise ValueError("pan out of range")
        if self.stretch_ratio <= 0 or self.stretch_ratio > 64:
            raise ValueError("bad stretch_ratio")

    @property
    def end_tick(self) -> int:
        return self.start_tick + self.length_ticks

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "track_id": self.track_id,
            "start_tick": self.start_tick, "length_ticks": self.length_ticks,
            "timebase": self.timebase, "kind": self.kind,
            "take_id": self.take_id, "midi_asset_id": self.midi_asset_id,
            "gain": self.gain, "pan": self.pan, "muted": self.muted,
            "reversed": self.reversed, "color": self.color,
            "fade_in_ticks": self.fade_in_ticks, "fade_out_ticks": self.fade_out_ticks,
            "stretch_ratio": self.stretch_ratio, "pitch_semitones": self.pitch_semitones,
            "name": self.name,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Clip":
        return cls(
            d["id"], d["track_id"], int(d["start_tick"]), int(d["length_ticks"]),
            d.get("timebase", "beat"), d.get("kind", "audio"),
            d.get("take_id"), d.get("midi_asset_id"),
            float(d.get("gain", 1.0)), float(d.get("pan", 0.0)),
            bool(d.get("muted", False)), bool(d.get("reversed", False)),
            d.get("color", "#4a90d9"), int(d.get("fade_in_ticks", 0)),
            int(d.get("fade_out_ticks", 0)), float(d.get("stretch_ratio", 1.0)),
            float(d.get("pitch_semitones", 0.0)), d.get("name", ""),
        )


# --------------------------------------------------------------------------
# Routing / Devices / Presets
# --------------------------------------------------------------------------

@dataclass
class Route:
    id: str
    src_track_id: str          # "input", or a track/group id
    dst_track_id: str          # "master", or a track/group id
    kind: str = "post_fader"   # pre_fader | post_fader | insert | sidechain
    gain: float = 1.0
    muted: bool = False
    # bus layout for this connection
    channels: int = 2

    def __post_init__(self) -> None:
        safe_id(self.id)
        if self.kind not in ("pre_fader", "post_fader", "insert", "sidechain", "input", "output"):
            raise ValueError(f"bad route kind: {self.kind}")
        require_finite(self.gain, "gain")
        if self.channels not in (1, 2, 4, 6, 8):
            raise ValueError(f"bad channel count: {self.channels}")

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "src_track_id": self.src_track_id,
                "dst_track_id": self.dst_track_id, "kind": self.kind,
                "gain": self.gain, "muted": self.muted, "channels": self.channels}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Route":
        return cls(d["id"], d["src_track_id"], d["dst_track_id"], d.get("kind", "post_fader"),
                   float(d.get("gain", 1.0)), bool(d.get("muted", False)), int(d.get("channels", 2)))


@dataclass
class DeviceState:
    """A node on a track's FX/instrument chain (native or plugin placeholder)."""
    id: str
    device_type: str            # native:fx_id | vst3 | clap | lv2 | au | instrument:*
    name: str
    params: Dict[str, float] = field(default_factory=dict)
    # for plugins: scanned metadata
    plugin_id: Optional[str] = None
    bypass: bool = False
    # reported latency in samples (PDC); set by device after configure
    latency_samples: int = 0
    tail_samples: int = 0
    enabled: bool = True
    # opaque saved binary state for plugins (base64), bounded
    opaque_state_b64: Optional[str] = None
    # R1 (stage D): where the plugin binary is on this computer (plugin_id = "<clap|vst3>:<plugin id>" is the
    # portable identity; a missing path makes the device a placeholder that keeps its state)
    plugin_path: Optional[str] = None
    # R1: samples of an instrument device — sampler zones / drum pads:
    # {"slot", "asset_id", "root", "lo_key", "hi_key", "lo_vel", "hi_vel"} (asset ids refer to session assets)
    samples: List[Dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        safe_id(self.id)
        if not isinstance(self.device_type, str) or not self.device_type:
            raise ValueError("bad device_type")
        if len(self.samples) > 128:
            raise ValueError("too many device samples")
        norm = []
        for z in self.samples:
            if not isinstance(z, dict):
                raise ValueError("bad device sample")
            zz = {"slot": int(z.get("slot", 0)), "asset_id": safe_id(str(z.get("asset_id", ""))),
                  "root": int(z.get("root", 60)), "lo_key": int(z.get("lo_key", 0)), "hi_key": int(z.get("hi_key", 127)),
                  "lo_vel": int(z.get("lo_vel", 0)), "hi_vel": int(z.get("hi_vel", 127))}
            if not (0 <= zz["slot"] < 32 and 0 <= zz["root"] <= 127 and 0 <= zz["lo_key"] <= zz["hi_key"] <= 127
                    and 0 <= zz["lo_vel"] <= zz["hi_vel"] <= 127):
                raise ValueError("bad device sample range")
            norm.append(zz)
        self.samples = norm
        if self.latency_samples < 0 or self.latency_samples > (1 << 24):
            raise ValueError("bad latency")
        if self.tail_samples < 0 or self.tail_samples > (1 << 28):
            raise ValueError("bad tail")
        for k, v in self.params.items():
            require_finite(v, f"param {k}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "device_type": self.device_type, "name": self.name,
            "params": dict(self.params), "plugin_id": self.plugin_id,
            "bypass": self.bypass, "latency_samples": self.latency_samples,
            "tail_samples": self.tail_samples, "enabled": self.enabled,
            "opaque_state_b64": self.opaque_state_b64,
            "samples": [dict(z) for z in self.samples],
            "plugin_path": self.plugin_path,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DeviceState":
        return cls(
            d["id"], d["device_type"], d["name"],
            {k: float(v) for k, v in d.get("params", {}).items()},
            d.get("plugin_id"), bool(d.get("bypass", False)),
            int(d.get("latency_samples", 0)), int(d.get("tail_samples", 0)),
            bool(d.get("enabled", True)), d.get("opaque_state_b64"),
            samples=[dict(z) for z in d.get("samples", [])],
            plugin_path=d.get("plugin_path"),
        )


@dataclass
class PresetRef:
    preset_id: str
    name: str
    bank: str = "factory"

    def to_dict(self) -> Dict[str, Any]:
        return {"preset_id": self.preset_id, "name": self.name, "bank": self.bank}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "PresetRef":
        return cls(d["preset_id"], d["name"], d.get("bank", "factory"))


# --------------------------------------------------------------------------
# Track
# --------------------------------------------------------------------------

TRACK_AUDIO = "audio"
TRACK_MIDI = "midi"
TRACK_INSTRUMENT = "instrument"
TRACK_GROUP = "group"
TRACK_AUX = "aux"
TRACK_MASTER = "master"


@dataclass
class Track:
    id: str
    name: str
    kind: str
    color: str = "#4a90d9"
    # mixer strip
    gain_db: float = 0.0
    pan: float = 0.0          # -1..+1
    muted: bool = False
    solo: bool = False
    solo_safe: bool = False
    record_armed: bool = False
    input_channels: int = 2
    monitor_mode: str = "off"  # off | auto | in
    polarity_invert: bool = False
    # device chain (inserts) ordered
    devices: List[DeviceState] = field(default_factory=list)
    # post-fader sends (route ids)
    sends: List[str] = field(default_factory=list)
    # for instrument tracks: the instrument device
    instrument_device_id: Optional[str] = None
    # group parent
    parent_track_id: Optional[str] = None
    visible: bool = True
    locked: bool = False
    height_px: int = 80
    automation: List[AutomationLane] = field(default_factory=list)
    # clip ids on this track
    clip_ids: List[str] = field(default_factory=list)
    frozen: bool = False
    # recording pre-roll buffer in frames (P1 pre-record)
    preroll_frames: int = 0

    def __post_init__(self) -> None:
        safe_id(self.id)
        if self.kind not in (TRACK_AUDIO, TRACK_MIDI, TRACK_INSTRUMENT, TRACK_GROUP, TRACK_AUX, TRACK_MASTER):
            raise ValueError(f"bad track kind: {self.kind}")
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("empty track name")
        require_finite(self.gain_db, "gain_db")
        require_finite(self.pan, "pan")
        if not (-1.0 <= self.pan <= 1.0):
            raise ValueError("pan out of range")
        if self.input_channels not in (1, 2, 4, 6, 8):
            raise ValueError("bad input_channels")
        if self.monitor_mode not in ("off", "auto", "in"):
            raise ValueError(f"bad monitor_mode: {self.monitor_mode}")
        if self.height_px < 24 or self.height_px > 2000:
            raise ValueError("bad track height")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "kind": self.kind, "color": self.color,
            "gain_db": self.gain_db, "pan": self.pan, "muted": self.muted, "solo": self.solo,
            "solo_safe": self.solo_safe, "record_armed": self.record_armed,
            "input_channels": self.input_channels, "monitor_mode": self.monitor_mode,
            "polarity_invert": self.polarity_invert,
            "devices": [d.to_dict() for d in self.devices],
            "sends": list(self.sends), "instrument_device_id": self.instrument_device_id,
            "parent_track_id": self.parent_track_id, "visible": self.visible,
            "locked": self.locked, "height_px": self.height_px,
            "automation": [a.to_dict() for a in self.automation],
            "clip_ids": list(self.clip_ids), "frozen": self.frozen,
            "preroll_frames": self.preroll_frames,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Track":
        return cls(
            d["id"], d["name"], d["kind"], d.get("color", "#4a90d9"),
            float(d.get("gain_db", 0.0)), float(d.get("pan", 0.0)),
            bool(d.get("muted", False)), bool(d.get("solo", False)),
            bool(d.get("solo_safe", False)), bool(d.get("record_armed", False)),
            int(d.get("input_channels", 2)), d.get("monitor_mode", "off"),
            bool(d.get("polarity_invert", False)),
            [DeviceState.from_dict(x) for x in d.get("devices", [])],
            list(d.get("sends", [])), d.get("instrument_device_id"),
            d.get("parent_track_id"), bool(d.get("visible", True)),
            bool(d.get("locked", False)), int(d.get("height_px", 80)),
            [AutomationLane.from_dict(x) for x in d.get("automation", [])],
            list(d.get("clip_ids", [])), bool(d.get("frozen", False)),
            int(d.get("preroll_frames", 0)),
        )


# --------------------------------------------------------------------------
# RenderSpec / Session
# --------------------------------------------------------------------------

@dataclass
class RenderSpec:
    sample_rate: int = 48000
    channels: int = 2
    bit_depth: int = 24         # 16/24/32 for PCM int; 0 means float32
    format: str = "WAV"         # WAV|AIFF|FLAC|OGG|MP3|WAVEX|RF64
    start_tick: int = 0
    end_tick: Optional[int] = None      # None = project end
    tail_seconds: float = 2.0
    dither: str = "off"         # off | triangular | rectangular
    normalize_to_lufs: Optional[float] = None   # target integrated LUFS
    ceiling_db: float = -0.1
    stems: bool = False         # render stems per track/group
    stem_policy: str = "post_fader"  # pre_fader | post_fader
    realtime: bool = False      # forced realtime (for external inserts)
    include_automatic_tail: bool = True
    # R1-F: lossy quality 0..1 (OGG/OPUS/MP3), dither seed (None: random; a number only for reproducible tests),
    # stems through the master chain (default: taken at the master input, so they sum to the mix before it)
    quality: float = 0.7
    dither_seed: Optional[int] = None
    stem_master_chain: bool = False

    def __post_init__(self) -> None:
        if self.sample_rate not in (44100, 48000, 88200, 96000, 176400, 192000):
            raise ValueError("bad sample_rate")
        if self.channels not in (1, 2, 4, 6, 8):
            raise ValueError("bad channels")
        if self.bit_depth not in (0, 16, 24, 32):
            raise ValueError("bad bit_depth")
        if self.format not in ("WAV", "AIFF", "FLAC", "OGG", "OPUS", "MP3", "WAVEX", "RF64", "W64"):
            raise ValueError("bad format")
        require_finite(self.quality, "quality")
        if not (0.0 <= self.quality <= 1.0):
            raise ValueError("bad quality")
        if self.normalize_to_lufs is not None:
            require_finite(self.normalize_to_lufs, "normalize_to_lufs")
            if not (-70.0 <= float(self.normalize_to_lufs) <= 0.0):
                raise ValueError("bad normalisation target")
        require_non_negative(self.tail_seconds, "tail_seconds")
        if self.dither not in ("off", "triangular", "rectangular"):
            raise ValueError("bad dither")
        if self.ceiling_db > 0 or self.ceiling_db < -24:
            raise ValueError("bad ceiling")
        if self.stem_policy not in ("pre_fader", "post_fader"):
            raise ValueError("bad stem_policy")

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in [
            "sample_rate", "channels", "bit_depth", "format",
            "start_tick", "end_tick", "tail_seconds", "dither",
            "normalize_to_lufs", "ceiling_db", "stems", "stem_policy",
            "realtime", "include_automatic_tail", "quality", "dither_seed", "stem_master_chain"]}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RenderSpec":
        return cls(**{k: d.get(k) for k in [
            "sample_rate", "channels", "bit_depth", "format",
            "start_tick", "end_tick", "tail_seconds", "dither",
            "normalize_to_lufs", "ceiling_db", "stems", "stem_policy",
            "realtime", "include_automatic_tail", "quality", "dither_seed", "stem_master_chain"] if k in d})


@dataclass
class Session:
    id: str
    name: str
    schema_version: int = SCHEMA_VERSION  # v2
    revision: int = 0
    sample_rate: int = 48000
    ppq: int = PPQ_DEFAULT
    tempo_map: TempoMap = field(default_factory=TempoMap)
    tracks: List[Track] = field(default_factory=list)
    clips: List[Clip] = field(default_factory=list)
    takes: List[Take] = field(default_factory=list)
    assets: List[Asset] = field(default_factory=list)
    routes: List[Route] = field(default_factory=list)
    markers: List[Marker] = field(default_factory=list)
    scenes: List[Scene] = field(default_factory=list)
    slots: List[SessionSlot] = field(default_factory=list)          # R1-E: Live session grid
    launch_quantization: str = "1 bar"
    live_mappings: List[LiveMapping] = field(default_factory=list)
    render_spec: RenderSpec = field(default_factory=RenderSpec)
    metadata: Dict[str, Any] = field(default_factory=dict)
    ui_layout: Dict[str, Any] = field(default_factory=dict)
    author: Optional[str] = None
    created_iso: str = ""
    modified_iso: str = ""

    def __post_init__(self) -> None:
        safe_id(self.id)
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("empty session name")
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {self.schema_version}")
        # validate id uniqueness and dangling refs
        track_ids = {t.id for t in self.tracks}
        clip_ids = {c.id for c in self.clips}
        take_ids = {t.id for t in self.takes}
        asset_ids = {a.id for a in self.assets}
        if len(track_ids) != len(self.tracks):
            raise ValueError("duplicate track id")
        if len(clip_ids) != len(self.clips):
            raise ValueError("duplicate clip id")
        for c in self.clips:
            if c.track_id not in track_ids:
                raise ValueError(f"clip {c.id} -> dangling track {c.track_id}")
            if c.take_id and c.take_id not in take_ids:
                raise ValueError(f"clip {c.id} -> dangling take {c.take_id}")
            if c.midi_asset_id and c.midi_asset_id not in asset_ids:
                raise ValueError(f"clip {c.id} -> dangling midi asset {c.midi_asset_id}")
        for t in self.takes:
            if t.asset_id not in asset_ids:
                raise ValueError(f"take {t.id} -> dangling asset {t.asset_id}")
        # R1-E: Live grid — one slot per (track, scene), references resolve
        seen_cells, slot_ids = set(), set()
        for sl in getattr(self, "slots", []):
            if sl.track_id not in track_ids:
                raise ValueError(f"slot {sl.id} -> dangling track {sl.track_id}")
            if sl.take_id and sl.take_id not in take_ids:
                raise ValueError(f"slot {sl.id} -> dangling take {sl.take_id}")
            if sl.midi_asset_id and sl.midi_asset_id not in asset_ids:
                raise ValueError(f"slot {sl.id} -> dangling midi asset {sl.midi_asset_id}")
            if (sl.track_id, sl.scene) in seen_cells or sl.id in slot_ids:
                raise ValueError(f"duplicate slot {sl.id} ({sl.track_id}, scene {sl.scene})")
            seen_cells.add((sl.track_id, sl.scene))
            slot_ids.add(sl.id)
        if getattr(self, "launch_quantization", "1 bar") not in QUANTIZATION:
            raise ValueError(f"bad launch quantization: {self.launch_quantization}")
        # exactly one master track
        masters = [t for t in self.tracks if t.kind == TRACK_MASTER]
        if len(masters) > 1:
            raise ValueError("multiple master tracks")

    # ---- convenience accessors ------------------------------------------
    def track(self, tid: str) -> Track:
        for t in self.tracks:
            if t.id == tid:
                return t
        raise KeyError(tid)

    def clips_of(self, tid: str) -> List[Clip]:
        return [c for c in self.clips if c.track_id == tid]

    def asset(self, aid: str) -> Asset:
        for a in self.assets:
            if a.id == aid:
                return a
        raise KeyError(aid)

    def master(self) -> Optional[Track]:
        ms = [t for t in self.tracks if t.kind == TRACK_MASTER]
        return ms[0] if ms else None

    # ---- serialization ---------------------------------------------------
    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "schema_version": self.schema_version,
            "revision": self.revision, "sample_rate": self.sample_rate, "ppq": self.ppq,
            "tempo_map": self.tempo_map.to_dict(),
            "tracks": [t.to_dict() for t in self.tracks],
            "clips": [c.to_dict() for c in self.clips],
            "takes": [t.to_dict() for t in self.takes],
            "assets": [a.to_dict() for a in self.assets],
            "routes": [r.to_dict() for r in self.routes],
            "markers": [m.to_dict() for m in self.markers],
            "scenes": [s.to_dict() for s in self.scenes],
            "slots": [s.to_dict() for s in self.slots],
            "launch_quantization": self.launch_quantization,
            "live_mappings": [m.to_dict() for m in self.live_mappings],
            "render_spec": self.render_spec.to_dict(),
            "metadata": dict(self.metadata),
            "ui_layout": dict(self.ui_layout),
            "author": self.author, "created_iso": self.created_iso,
            "modified_iso": self.modified_iso,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Session":
        """A session from its document (a project manifest, an autosave: untrusted). An ill-formed or ill-typed
        document — a missing field, an object where a number belongs, an infinite number where an integer belongs —
        is refused with ``SchemaError`` (a ValueError); the deserializer does nothing else that could raise those
        (audit R1-11: the callers no longer catch every exception, so a real defect stays visible)."""
        if not isinstance(d, dict):
            raise SchemaError("session: not an object")
        try:
            s = cls._from_dict(d)
        except SchemaError:
            raise
        except (AttributeError, TypeError, KeyError, ValueError, OverflowError, IndexError) as e:
            raise SchemaError(f"session: {type(e).__name__}: {e}"[:500]) from None
        check_document(s)
        return s

    @classmethod
    def _from_dict(cls, d: Dict[str, Any]) -> "Session":
        # construct with minimal required fields, then attach collections
        # to keep __post_init__ happy (it validates references)
        s = cls.__new__(cls)
        s.id = _ident(d["id"], "session id")
        s.name = str(d["name"])
        s.schema_version = int(d.get("schema_version", SCHEMA_VERSION))
        s.revision = int(d.get("revision", 0))
        s.sample_rate = int(d.get("sample_rate", 48000))
        s.ppq = int(d.get("ppq", PPQ_DEFAULT))
        s.tempo_map = TempoMap.from_dict(d.get("tempo_map", {}))
        s.tracks = [Track.from_dict(t) for t in d.get("tracks", [])]
        s.clips = [Clip.from_dict(c) for c in d.get("clips", [])]
        s.takes = [Take.from_dict(t) for t in d.get("takes", [])]
        s.assets = [Asset.from_dict(a) for a in d.get("assets", [])]
        s.routes = [Route.from_dict(r) for r in d.get("routes", [])]
        s.markers = [Marker.from_dict(m) for m in d.get("markers", [])]
        s.scenes = [Scene.from_dict(sx) for sx in d.get("scenes", [])]
        s.slots = [SessionSlot.from_dict(x) for x in d.get("slots", [])]
        s.launch_quantization = d.get("launch_quantization", "1 bar")
        s.live_mappings = [LiveMapping.from_dict(x) for x in d.get("live_mappings", [])]
        s.render_spec = RenderSpec.from_dict(d.get("render_spec", {}))
        s.metadata = dict(d.get("metadata", {}))
        s.ui_layout = dict(d.get("ui_layout", {}))
        s.author = d.get("author")
        s.created_iso = d.get("created_iso", "")
        s.modified_iso = d.get("modified_iso", "")
        s.__post_init__()
        return s

    def clone(self) -> "Session":
        return copy.deepcopy(self)


# --------------------------------------------------------------------------
# Checks of a deserialized document (audit R1-11: found by fuzzing the studio's use of a parsed project or
# autosave — lists as ids, NaN gains, a zero tempo or sample rate passed the parser and broke the panel state,
# the graph compiler and the engine with untyped errors). Every field must have its declared type; the values the
# studio computes with must be in range.
# --------------------------------------------------------------------------
_MAX_INT = 1 << 53
_MAX_TICK = 1 << 40                  # ~18 years at 960 PPQ and 120 BPM
_RANGES = {                          # (class, field): (min, max) — None: unbounded on that side; gains: the engine's 0..16
    ("Session", "sample_rate"): (8000, 768000), ("Session", "revision"): (0, None), ("Session", "ppq"): (1, 96000),
    ("TempoMap", "ppq"): (1, 96000), ("TempoEvent", "tick"): (0, _MAX_TICK), ("TempoEvent", "bpm"): (1.0, 999.0),
    ("Track", "gain_db"): (-200.0, 48.0), ("Track", "pan"): (-1.0, 1.0), ("Track", "input_channels"): (0, 64),
    ("Track", "height_px"): (0, 100000), ("Track", "preroll_frames"): (0, _MAX_TICK),
    ("DeviceState", "latency_samples"): (0, 1 << 31), ("DeviceState", "tail_samples"): (0, 1 << 40),
    ("Clip", "start_tick"): (0, _MAX_TICK), ("Clip", "length_ticks"): (1, _MAX_TICK),
    ("Clip", "gain"): (0.0, 16.0), ("Clip", "pan"): (-1.0, 1.0), ("Clip", "fade_in_ticks"): (0, _MAX_TICK),
    ("Clip", "fade_out_ticks"): (0, _MAX_TICK), ("Clip", "stretch_ratio"): (1e-3, 1e3),
    ("Clip", "pitch_semitones"): (-96.0, 96.0),
    ("Take", "start_frame"): (0, _MAX_TICK), ("Take", "length_frames"): (0, _MAX_TICK), ("Take", "gain"): (0.0, 16.0),
    ("Asset", "size_bytes"): (0, None), ("Asset", "sample_rate"): (1, 768000), ("Asset", "channels"): (1, 64),
    ("Asset", "frames"): (0, None), ("Asset", "bit_depth"): (0, 64),
    ("Route", "gain"): (0.0, 16.0), ("Route", "channels"): (1, 64), ("Marker", "tick"): (0, _MAX_TICK),
    ("Scene", "tempo"): (1.0, 999.0),
    ("SessionSlot", "scene"): (0, 100000), ("SessionSlot", "length"): (0, _MAX_TICK), ("SessionSlot", "start"): (0, _MAX_TICK),
    ("SessionSlot", "loop_start"): (0, _MAX_TICK), ("SessionSlot", "loop_end"): (0, _MAX_TICK),
    ("SessionSlot", "gain"): (0.0, 16.0), ("SessionSlot", "pan"): (-1.0, 1.0), ("SessionSlot", "fade_in"): (0, _MAX_TICK),
    ("SessionSlot", "fade_out"): (0, _MAX_TICK), ("SessionSlot", "follow_after"): (0.0, 1e6),
    ("LiveMapping", "scene"): (-1, 100000),
    ("RenderSpec", "sample_rate"): (8000, 768000), ("RenderSpec", "channels"): (1, 8), ("RenderSpec", "bit_depth"): (0, 64),
    ("RenderSpec", "start_tick"): (0, _MAX_TICK), ("RenderSpec", "end_tick"): (0, _MAX_TICK),
    ("RenderSpec", "tail_seconds"): (0.0, 3600.0), ("RenderSpec", "normalize_to_lufs"): (-100.0, 0.0),
    ("RenderSpec", "ceiling_db"): (-100.0, 0.0), ("RenderSpec", "quality"): (0.0, 1.0),
    ("AutomationPoint", "tick"): (0, _MAX_TICK),
}


def _check_value(v: Any, t: str, where: str) -> None:
    import dataclasses
    import math
    if t.startswith("Optional["):
        if v is None:
            return
        t = t[9:-1]
    if t == "int":
        if isinstance(v, bool) or not isinstance(v, int) or abs(v) > _MAX_INT:
            raise SchemaError(f"{where}: not an integer in range")
    elif t == "float":
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise SchemaError(f"{where}: not a finite number")
    elif t == "str":
        if not isinstance(v, str):
            raise SchemaError(f"{where}: not a string")
    elif t == "bool":
        if not isinstance(v, bool):
            raise SchemaError(f"{where}: not true/false")
    elif t.startswith("List["):
        if not isinstance(v, list):
            raise SchemaError(f"{where}: not a list")
        for i, x in enumerate(v):
            _check_value(x, t[5:-1], f"{where}[{i}]")
    elif t.startswith("Dict["):
        if not isinstance(v, dict) or not all(isinstance(k, str) for k in v):
            raise SchemaError(f"{where}: not an object")
        if t == "Dict[str, float]":
            for k, x in v.items():
                _check_value(x, "float", f"{where}.{k}")
    elif dataclasses.is_dataclass(v):
        _check_object(v, where)
    elif t != "Any":
        raise SchemaError(f"{where}: unexpected value")


def _check_object(obj: Any, where: str) -> None:
    import dataclasses
    name = type(obj).__name__
    for f in dataclasses.fields(obj):
        v = getattr(obj, f.name, None)
        w = f"{where}.{f.name}"
        _check_value(v, str(f.type), w)
        rng = _RANGES.get((name, f.name))
        if rng is not None and v is not None:
            lo, hi = rng
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                raise SchemaError(f"{w}: {v!r} out of range")
    if name == "Session":
        for coll in ("tracks", "clips", "takes", "assets", "routes", "markers", "scenes", "slots"):
            for x in getattr(obj, coll, []) or []:
                _ident(getattr(x, "id", None), f"{coll} id")


def check_document(s: "Session") -> None:
    """``SchemaError`` unless every field of the session has its declared type and the values the studio computes
    with are in range (called by ``Session.from_dict``)."""
    try:
        _check_object(s, "session")
    except TypeError as e:                          # _ident
        raise SchemaError(f"session: {e}") from None


def validate_session(s: "Session") -> None:
    """What ``Session.from_dict`` checks, on a session in memory: references and uniqueness (``__post_init__``) and
    ``check_document``. ValueError (SchemaError) — the studio applies no edit that would fail it (audit 2, M1: one
    validation for writing and reading)."""
    try:
        s.__post_init__()
    except SchemaError:
        raise
    except (TypeError, KeyError, ValueError) as e:
        raise SchemaError(f"session: {e}") from None
    check_document(s)


__all__ = [
    "PPQ_DEFAULT", "TimeSignature", "TempoEvent", "TempoMap",
    "Marker", "Scene", "AutomationPoint", "AutomationLane",
    "SessionSlot", "LiveMapping", "LAUNCH_MODES", "FOLLOW_ACTIONS", "QUANTIZATION", "LIVE_ACTIONS",
    "INTERP_LINEAR", "INTERP_STEP",
    "Asset", "ASSET_KIND_AUDIO", "ASSET_KIND_MIDI", "ASSET_KIND_SF2", "ASSET_KIND_SFZ",
    "Take", "Clip", "Route", "DeviceState", "PresetRef", "Track",
    "TRACK_AUDIO", "TRACK_MIDI", "TRACK_INSTRUMENT", "TRACK_GROUP", "TRACK_AUX", "TRACK_MASTER",
    "RenderSpec", "Session",
]
