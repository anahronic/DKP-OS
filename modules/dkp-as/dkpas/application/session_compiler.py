# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session compiler v3 (DKP-DEV-011-R1, R1-ENG / stage C): project model -> native graph.

Every track becomes the same chain of nodes and buses::

    sources (clips / instrument / monitored input) -> t:<id>:src
    inserts  t:<id>:fx:<device>  (each writes t:<id>:fx:<device>:out)
    t:<id>:pre    trim, polarity, mute (solo is folded into mute)  -> bus t:<id>:pre   (pre-fader tap)
    t:<id>:fader  fader gain, pan (track pan law, -3 dB centre)    -> bus t:<id>:post  (post-fader tap)
    t:<id>:out    -> destination source bus: a group (parent or explicit output route) or the master (m:src)
    r:<route>     sends pre/post fader -> t:<return or group>:src (gain, mute live)
    sc:<route>    sidechain feeds -> t:<dst>:sc (pre-fader source signal, after its mute: a muted track has no
                  effect; lower the key track's fader to use it as a key only); dynamics with sidechain=1 listen
    master: m:src -> master inserts -> m:pre -> m:fader (balance: unity at centre) -> "master" (engine output)

PDC is applied by the engine at every merge (bus) and at sidechain inputs. Mute, solo, fader, pan, send levels and
device parameters are live parameters (``mix_params``); anything else changes the topology (``topology_key``) and
compiles a new graph. Automation lanes (track ``volume``/``pan``/``mute``, ``send.<route>``,
``dev.<device>.<param>``) are lowered to sample-accurate native lanes. Unsupported content is a typed CompileError,
never silently dropped.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Callable, Dict, List, Optional, Tuple

from ..domain.model import (TRACK_AUDIO, TRACK_AUX, TRACK_GROUP, TRACK_INSTRUMENT, TRACK_MASTER, TRACK_MIDI,
                            INTERP_STEP, Session, Track)
from ..native_params import P
from .render_plan import clip_frame_span, tick_to_frame

MAX_GAIN_LINEAR = 16.0
MASTER_SRC, MASTER_PRE, MASTER_FADER = "m:src", "m:pre", "m:fader"


class CompileError(ValueError):
    """The session cannot be rendered faithfully: ``code`` — invalid, missing_take, missing_asset, unsupported,
    routing. Never "continue": a project with a missing part must not render plausible but wrong audio."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------------------------------------------
# devices: project model -> native processor type and parameters
# ---------------------------------------------------------------------------------------------------------------
def _db2lin(db: float) -> float:
    return min(MAX_GAIN_LINEAR, 10.0 ** (float(db) / 20.0))


def _clamp(v, lo, hi):
    return max(lo, min(hi, float(v)))


def _fx_params(fx: str, prm: Dict[str, float]) -> Tuple[str, Dict[int, float], Tuple[int, ...]]:
    """(native type, {param id: value}, structural ids) for a native effect of the project model."""
    g = prm.get
    if fx in ("FX-01", "TST-GAIN"):
        return "fx.utility", {P.GAIN: _db2lin(g("gain_db", 0.0)), P.PAN: _clamp(g("pan", 0.0), -1, 1),
                              P.POLARITY: 1.0 if g("polarity", 0.0) >= 0.5 else 0.0,
                              P.MONO: 1.0 if g("mono", 0.0) >= 0.5 else 0.0,
                              P.WIDTH: _clamp(g("width", 1.0), 0, 2)}, ()
    if fx == "FX-02":
        out = {P.EQ_HP_ON: 1.0 if g("hp_freq", 20.0) > 20.0 else 0.0, P.EQ_HP_FREQ: _clamp(g("hp_freq", 20.0), 10, 24000),
               P.EQ_HP_Q: _clamp(g("hp_q", 0.707), 0.1, 20),
               P.EQ_LP_ON: 1.0 if g("lp_freq", 20000.0) < 20000.0 else 0.0,
               P.EQ_LP_FREQ: _clamp(g("lp_freq", 20000.0), 10, 24000), P.EQ_LP_Q: _clamp(g("lp_q", 0.707), 0.1, 20)}
        defaults = {1: 100.0, 2: 1000.0, 3: 5000.0, 4: 10000.0}
        for k in range(1, 5):
            base = P.EQ_BAND0 + (k - 1) * 4
            out[base] = float(int(_clamp(g(f"band{k}_type", 0.0), 0, 3)))   # 0 bell (model default), 1/2 shelves
            out[base + 1] = _clamp(g(f"band{k}_freq", defaults[k]), 10, 24000)
            out[base + 2] = _clamp(g(f"band{k}_gain", 0.0), -30, 30)
            out[base + 3] = _clamp(g(f"band{k}_q", 1.0), 0.05, 40)
        return "fx.eq", out, ()
    if fx == "FX-03":
        return "fx.comp", {P.DYN_THRESHOLD: _clamp(g("threshold", -20.0), -80, 0), P.DYN_RATIO: _clamp(g("ratio", 4.0), 1, 100),
                           P.DYN_ATTACK: _clamp(g("attack", 10.0), 0.01, 500), P.DYN_RELEASE: _clamp(g("release", 100.0), 1, 5000),
                           P.DYN_MAKEUP: _clamp(g("makeup", 0.0), -24, 48), P.DYN_KNEE: _clamp(g("knee", 6.0), 0, 24),
                           P.DYN_MIX: _clamp(g("mix", 1.0), 0, 1),
                           P.DYN_SIDECHAIN: 1.0 if g("sidechain", 0.0) >= 0.5 else 0.0}, ()
    if fx == "FX-04":
        return "fx.limiter", {P.LIM_CEILING: _clamp(g("ceiling", -0.1), -30, 0),
                              P.LIM_INPUT: _clamp(-g("threshold", -1.0), -24, 36),
                              P.LIM_RELEASE: _clamp(g("release", 50.0), 1, 2000),
                              P.LIM_LOOKAHEAD: _clamp(g("lookahead", 2.0), 0.5, 20),
                              P.LIM_TRUE_PEAK: 1.0 if g("true_peak", 1.0) >= 0.5 else 0.0}, \
            (P.LIM_LOOKAHEAD, P.LIM_TRUE_PEAK)
    if fx == "FX-05":
        return "fx.gate", {P.DYN_THRESHOLD: _clamp(g("threshold", -40.0), -100, 0), P.DYN_ATTACK: _clamp(g("attack", 1.0), 0.01, 500),
                           P.DYN_HOLD: _clamp(g("hold", 10.0), 0, 2000), P.DYN_RELEASE: _clamp(g("release", 100.0), 1, 5000),
                           P.DYN_HYST: _clamp(g("hysteresis", 6.0), 0, 24), P.DYN_RANGE: -_clamp(g("range", 60.0), 0, 120),
                           P.DYN_RATIO: 2.0 if g("mode", 0.0) >= 0.5 else 100.0,
                           P.DYN_SIDECHAIN: 1.0 if g("sidechain", 0.0) >= 0.5 else 0.0}, ()
    if fx == "FX-06":
        return "fx.delay", {P.DLY_TIME_MS: _clamp(g("time_ms", 250.0), 0, 4000), P.DLY_SYNC: 1.0 if g("sync", 0.0) >= 0.5 else 0.0,
                            P.DLY_BEATS: _clamp(4.0 * g("sync_div", 0.25), 1.0 / 64, 8),
                            P.DLY_FEEDBACK: _clamp(g("feedback", 0.3), 0, 0.98),
                            P.DLY_PINGPONG: 1.0 if g("stereo", 0.0) >= 0.5 else 0.0, P.DLY_MIX: _clamp(g("mix", 0.3), 0, 1),
                            P.DLY_DAMP_HZ: _clamp(g("damp_hz", 20000.0), 200, 24000)}, ()
    if fx == "FX-07":
        return "fx.reverb", {P.REV_DECAY: _clamp(g("decay", 2.0), 0.1, 30), P.REV_PREDELAY: _clamp(g("predelay", 20.0), 0, 500),
                             P.REV_DAMP: _clamp(g("damping", 0.4), 0, 1), P.REV_MIX: _clamp(g("mix", 0.3), 0, 1),
                             P.REV_WIDTH: _clamp(g("width", 0.7), 0, 1), P.REV_SIZE: _clamp(g("size", 1.0), 0.3, 1.5)}, ()
    if fx == "FX-08":
        mode = {0: 0.0, 1: 3.0, 2: 1.0, 3: 4.0}.get(int(round(g("mode", 0.0))), 0.0)
        return "fx.saturator", {P.SAT_DRIVE: _clamp(g("drive", 6.0), 0, 48), P.SAT_OUT: _clamp(g("output", 0.0), -48, 24),
                                P.SAT_MIX: _clamp(g("mix", 1.0), 0, 1), P.SAT_MODE: mode,
                                P.SAT_OVERSAMPLE: 4.0 if g("oversample", 0.0) >= 0.5 else 1.0}, (P.SAT_OVERSAMPLE,)
    if fx == "FX-09":
        delay = _clamp(g("delay", 15.0), 0.1, 50)
        return "fx.chorus", {P.CHO_RATE: _clamp(g("rate", 1.0), 0.01, 20), P.CHO_DEPTH: _clamp(g("depth", 0.3) * delay, 0, 20),
                             P.CHO_DELAY: delay, P.CHO_FEEDBACK: _clamp(g("feedback", 0.2), -0.95, 0.95),
                             P.CHO_SPREAD: _clamp(g("stereo", 0.5), 0, 1), P.CHO_MIX: _clamp(g("mix", 0.4), 0, 1)}, ()
    if fx == "FX-10":
        return "fx.filter", {P.FLT_CUTOFF: _clamp(g("cutoff", 1000.0), 10, 24000), P.FLT_RES: _clamp(g("resonance", 1.0), 0.1, 30),
                             P.FLT_MODE: float(int(_clamp(g("mode", 0.0), 0, 3))), P.FLT_DRIVE: _clamp(g("drive", 0.0), 0, 24),
                             P.FLT_LFO_DEPTH: _clamp(2.0 * g("mod_amount", 0.0), 0, 6),
                             P.FLT_LFO_RATE: _clamp(g("mod_rate", 1.0), 0.01, 20)}, ()
    if fx == "FX-11":
        return "fx.meter", {}, ()
    if fx == "TST-DELAY":
        return "fx.latency", {P.LAT_SAMPLES: float(int(_clamp(g("delay_samples", 0.0), 0, 1 << 20)))}, (P.LAT_SAMPLES,)
    raise CompileError("unsupported", f"unsupported active FX {fx!r}: no such native effect")


_SYNTH = {"osc1_type": "SYN_OSC1_WAVE", "osc1_octave": "SYN_OSC1_OCT", "osc1_detune": "SYN_OSC1_DETUNE",
          "osc1_mix": "SYN_OSC1_MIX", "osc2_type": "SYN_OSC2_WAVE", "osc2_octave": "SYN_OSC2_OCT",
          "osc2_detune": "SYN_OSC2_DETUNE", "osc2_mix": "SYN_OSC2_MIX", "noise_mix": "SYN_NOISE",
          "filter_cutoff": "SYN_CUTOFF", "filter_reso": "SYN_RES", "filter_env_amt": "SYN_FENV", "attack": "SYN_A",
          "decay": "SYN_D", "sustain": "SYN_S", "release": "SYN_R", "glide": "SYN_GLIDE", "lfo_rate": "SYN_LFO_RATE",
          "lfo_to_pitch": "SYN_LFO_PITCH", "lfo_to_cutoff": "SYN_LFO_CUTOFF", "velocity_amt": "SYN_VEL",
          "master_db": "SYN_LEVEL_DB", "pan": "SYN_PAN", "pulse_width": "SYN_PW", "filter_mode": "SYN_FMODE",
          "tune": "SYN_TUNE", "polyphony": "SYN_POLY", "spread": "SYN_SPREAD"}
_SAMPLER = {"attack": "SMP_A", "decay": "SMP_D", "sustain": "SMP_S", "release": "SMP_R", "filter_cutoff": "SMP_CUTOFF",
            "filter_reso": "SMP_RES", "master_db": "SMP_LEVEL_DB", "interpolation": "SMP_INTERP", "tune": "SMP_TUNE",
            "velocity_amt": "SMP_VEL", "start": "SMP_START", "end": "SMP_END", "loop": "SMP_LOOP",
            "loop_start": "SMP_LOOP_START", "loop_end": "SMP_LOOP_END", "reverse": "SMP_REVERSE", "polyphony": "SMP_POLY"}


def _inst_params(inst: str, prm: Dict[str, float]) -> Tuple[str, Dict[int, float]]:
    if inst == "INST-SUB":
        table, ntype = _SYNTH, "synth"
    elif inst == "INST-SMP":
        table, ntype = _SAMPLER, "sampler"
    elif inst == "INST-DRM":
        out = {P.DRUM_LEVEL_DB: float(prm.get("master_db", -3.0)), P.DRUM_BASE_NOTE: float(int(prm.get("base_note", 36)))}
        for k in range(16):
            for name, off in (("level", P.PAD_LEVEL), ("pan", P.PAD_PAN), ("pitch", P.PAD_PITCH), ("choke", P.PAD_CHOKE)):
                key = f"pad{k}_{name}"
                if key in prm:
                    out[k * 4 + off] = float(prm[key])
            if f"pad{k}_out" in prm:
                out[P.PAD_OUT0 + k] = float(int(prm[f"pad{k}_out"]))
        return "drumrack", out
    else:
        raise CompileError("unsupported", f"instrument {inst!r} is not known")
    out = {}
    for k, v in prm.items():
        if k.startswith("_"):
            continue
        if k not in table:
            raise CompileError("unsupported", f"instrument {inst}: parameter {k!r} is not supported natively")
        out[getattr(P, table[k])] = float(v)
    if inst == "INST-SMP" and "interpolation" in prm:     # model: 0 nearest, 1 linear, 2 cubic (same as native)
        out[P.SMP_INTERP] = float(int(_clamp(prm["interpolation"], 0, 2)))
    return ntype, out


PLUGIN_TYPES = ("clap", "vst3")


def is_plugin(dev) -> bool:
    return dev.device_type in PLUGIN_TYPES


def plugin_slots(dev, session: Optional[Session] = None, track: Optional[Track] = None) -> Dict[int, int]:
    """{plugin parameter id: node slot} — the parameters of a plugin device that the project sets ("p<id>" in
    params) or automates ("dev.<device>.p<id>"), in a stable order; at most 96 per plugin."""
    ids = set()
    for k in dev.params:
        if k.startswith("p") and k[1:].isdigit():
            ids.add(int(k[1:]))
    if track is not None:
        for lane in track.automation:
            pre = f"dev.{dev.id}.p"
            if lane.param_id.startswith(pre) and lane.param_id[len(pre):].isdigit():
                ids.add(int(lane.param_id[len(pre):]))
    out = {pid: i for i, pid in enumerate(sorted(ids))}
    if len(out) > 96:
        raise CompileError("unsupported", f"plugin device {dev.id}: more than 96 parameters set or automated")
    return out


def device_native(dev, track: Optional[Track] = None) -> Tuple[str, Dict[int, float], Tuple[int, ...]]:
    """Native type, parameters and structural parameter ids of an enabled device; CompileError if unsupported."""
    dt = dev.device_type
    if dt in PLUGIN_TYPES:
        if not dev.plugin_id:
            raise CompileError("invalid", f"plugin device {dev.id} has no plugin id")
        slots = plugin_slots(dev, track=track)
        return "plugin", {slots[int(k[1:])]: float(v) for k, v in dev.params.items()
                          if k.startswith("p") and k[1:].isdigit()}, ()
    if dt.startswith("native:"):
        return _fx_params(dt.split(":", 1)[1], dict(dev.params))
    if dt.startswith("instrument:"):
        t, prm = _inst_params(dt.split(":", 1)[1], dict(dev.params))
        return t, prm, ()
    raise CompileError("unsupported", f"device {dev.id}: {dt!r} needs the plugin host (stage D); bypass it to render")


# ---------------------------------------------------------------------------------------------------------------
# topology helpers
# ---------------------------------------------------------------------------------------------------------------
def _instrument_device(t: Track):
    if t.instrument_device_id:
        for d in t.devices:
            if d.id == t.instrument_device_id:
                return d
        raise CompileError("invalid", f"track {t.id}: instrument device {t.instrument_device_id} is missing")
    for d in t.devices:
        if d.device_type.startswith("instrument:"):
            return d
    return None                                  # plugin instruments are chosen explicitly (instrument_device_id)


def output_of(session: Session, t: Track) -> str:
    """Destination track id of a track's output (group, aux or master)."""
    for r in session.routes:
        if r.kind == "output" and r.src_track_id == t.id and not r.muted:
            return r.dst_track_id
    if t.parent_track_id:
        return t.parent_track_id
    return "master"


def _src_bus(session: Session, track_id: str) -> str:
    m = session.master()
    if track_id == "master" or (m is not None and track_id == m.id):
        return MASTER_SRC
    return f"t:{track_id}:src"


def audible_mutes(session: Session) -> Dict[str, bool]:
    """Effective mute per non-master track: own mute, or solo-in-place. A soloed track keeps its destinations
    (groups, returns) and its sources (children of a soloed group) audible; aux returns and solo-safe tracks are
    never muted by solo."""
    tracks = [t for t in session.tracks if t.kind != TRACK_MASTER]
    by_id = {t.id: t for t in tracks}
    soloed = {t.id for t in tracks if t.solo}
    if not soloed:
        return {t.id: bool(t.muted) for t in tracks}
    feeds: Dict[str, set] = {t.id: set() for t in tracks}          # src -> destinations (output and sends)
    for t in tracks:
        d = output_of(session, t)
        if d in by_id:
            feeds[t.id].add(d)
    for r in session.routes:
        if r.kind in ("pre_fader", "post_fader") and r.src_track_id in by_id and r.dst_track_id in by_id:
            feeds[r.src_track_id].add(r.dst_track_id)
    audible = set(soloed)
    stack = list(soloed)                                           # downstream of soloed
    while stack:
        x = stack.pop()
        for d in feeds.get(x, ()):
            if d not in audible:
                audible.add(d); stack.append(d)
    changed = True                                                 # upstream of soloed groups
    while changed:
        changed = False
        for t in tracks:
            if t.id not in audible and output_of(session, t) in soloed:
                audible.add(t.id); soloed.add(t.id); changed = True
    out = {}
    for t in tracks:
        safe = t.solo_safe or t.kind == TRACK_AUX
        out[t.id] = bool(t.muted) or (t.id not in audible and not safe)
    return out


def validate(session: Session) -> None:
    """Typed errors before any node is built (D7, R1)."""
    tracks = {t.id: t for t in session.tracks}
    if len(tracks) != len(session.tracks):
        raise CompileError("invalid", "duplicate track id")
    takes = {t.id: t for t in session.takes}
    assets = {a.id: a for a in session.assets}
    for t in session.tracks:
        if not (math.isfinite(t.gain_db) and math.isfinite(t.pan)) or not -1.0 <= t.pan <= 1.0:
            raise CompileError("invalid", f"track {t.id}: gain/pan out of range")
        for d in t.devices:
            if d.enabled and not d.bypass:
                try:
                    device_native(d, t)
                except CompileError as e:        # context: which track and device; how to proceed
                    raise CompileError(e.code, f"{e} (track {t.id}, device {d.id}); bypass it (enabled=False) or "
                                               f"remove it before render") from None
                for z in d.samples:
                    if z["asset_id"] not in assets:
                        raise CompileError("missing_asset", f"device {d.id}: sample asset {z['asset_id']} is missing")
    for c in session.clips:
        if c.track_id not in tracks:
            raise CompileError("invalid", f"clip {c.id} refers to a missing track {c.track_id}")
        tr = tracks[c.track_id]
        if tr.kind in (TRACK_GROUP, TRACK_AUX, TRACK_MASTER):
            raise CompileError("invalid", f"{tr.kind} track {tr.id} cannot hold clips (clip {c.id})")
        if c.muted:
            continue
        if tr.kind == TRACK_AUDIO:
            if not c.take_id or c.take_id not in takes:
                raise CompileError("missing_take", f"audio clip {c.id} has no take ({c.take_id!r})")
            if takes[c.take_id].asset_id not in assets:
                raise CompileError("missing_asset", f"take {c.take_id} refers to a missing asset {takes[c.take_id].asset_id}")
            if abs(c.stretch_ratio - 1.0) > 1e-9 or c.pitch_semitones != 0:
                raise CompileError("unsupported", f"clip {c.id}: time stretch / pitch shift of audio clips is not "
                                                  f"available in the native engine yet")
        if c.midi_asset_id is not None and c.midi_asset_id not in assets:
            raise CompileError("missing_asset", f"clip {c.id} refers to a missing MIDI asset {c.midi_asset_id}")
    for r in session.routes:
        for end in (r.src_track_id, r.dst_track_id):
            if end != "master" and end not in tracks:
                raise CompileError("routing", f"route {r.id}: unknown track {end}")
        if r.kind in ("insert", "input"):
            raise CompileError("unsupported", f"route {r.id}: kind {r.kind!r} (external insert/input routing) is "
                                              f"not supported")
        if r.kind in ("pre_fader", "post_fader", "sidechain"):
            dst = tracks.get(r.dst_track_id)
            if r.kind != "sidechain" and (dst is None or dst.kind not in (TRACK_AUX, TRACK_GROUP)):
                raise CompileError("routing", f"route {r.id}: sends go to return (aux) or group tracks")
            if r.src_track_id == r.dst_track_id:
                raise CompileError("routing", f"route {r.id}: a track cannot send to itself")
        if not (math.isfinite(r.gain) and 0.0 <= r.gain <= MAX_GAIN_LINEAR):
            raise CompileError("invalid", f"route {r.id}: gain out of range")
    for t in session.tracks:
        if t.kind == TRACK_MASTER:
            continue
        d = output_of(session, t)
        if d != "master" and (d not in tracks or tracks[d].kind not in (TRACK_GROUP, TRACK_AUX, TRACK_MASTER)):
            raise CompileError("routing", f"track {t.id}: output goes to {d}, which is not a group, return or master")


# ---------------------------------------------------------------------------------------------------------------
# live parameters and topology
# ---------------------------------------------------------------------------------------------------------------
def mix_params(session: Session) -> Dict[str, Dict[int, float]]:
    """{node id: {param id: value}} of every live parameter — the single source of truth for the mix (compiler
    and live updates): mute (with solo), polarity, fader, pan, master, send levels, device parameters."""
    out: Dict[str, Dict[int, float]] = {}
    mutes = audible_mutes(session)
    for t in session.tracks:
        if t.kind == TRACK_MASTER:
            out[MASTER_PRE] = {P.MUTE: 1.0 if t.muted else 0.0, P.POLARITY: 1.0 if t.polarity_invert else 0.0}
            out[MASTER_FADER] = {P.GAIN: _db2lin(t.gain_db), P.PAN: _clamp(t.pan, -1, 1)}
            pre = "m"
        else:
            out[f"t:{t.id}:pre"] = {P.MUTE: 1.0 if mutes[t.id] else 0.0, P.POLARITY: 1.0 if t.polarity_invert else 0.0}
            out[f"t:{t.id}:fader"] = {P.GAIN: _db2lin(t.gain_db), P.PAN: _clamp(t.pan, -1, 1)}
            pre = f"t:{t.id}"
        for d in t.devices:
            if d.enabled and not d.bypass:
                _ty, prm, structural = device_native(d, t)
                node = f"{pre}:inst" if d.device_type.startswith("instrument:") else f"{pre}:fx:{d.id}"
                out[node] = {k: v for k, v in prm.items() if k not in structural}
    if session.master() is None:
        out[MASTER_PRE] = {P.MUTE: 0.0, P.POLARITY: 0.0}
        out[MASTER_FADER] = {P.GAIN: 1.0, P.PAN: 0.0}
    for r in session.routes:
        if r.kind in ("pre_fader", "post_fader"):
            out[f"r:{r.id}"] = {P.GAIN: float(r.gain), P.MUTE: 1.0 if r.muted else 0.0}
    return out


def topology_key(session: Session) -> str:
    """Hash of everything that defines the graph EXCEPT live parameters (mute, solo, fader, pan, polarity, send
    levels/mute, non-structural device parameters, revision). Equal keys -> live parameter update; different ->
    compile and swap a new graph."""
    d = session.to_dict()
    d.pop("revision", None)
    for t in d.get("tracks", []):
        for k in ("gain_db", "pan", "muted", "solo", "solo_safe", "polarity_invert"):
            t.pop(k, None)                       # arming stays: with monitor "auto" it adds the input node
        for dev in t.get("devices", []):
            kind = str(dev.get("device_type", ""))
            dev.pop("opaque_state_b64", None)
            if kind in PLUGIN_TYPES:
                dev["params"] = sorted(dev.get("params", {}))   # which parameters are mapped, not their values
                continue
            if kind.startswith(("native:", "instrument:")):
                keep = STRUCTURAL_MODEL_PARAMS.get(kind.split(":", 1)[1], ())
                dev["params"] = {k: v for k, v in dev.get("params", {}).items() if k in keep}
    for r in d.get("routes", []):
        if r.get("kind") in ("pre_fader", "post_fader"):
            r.pop("gain", None)
            r.pop("muted", None)
    # R1-E: launch behaviour and controller mappings are not part of the graph; slot contents and scene tempi are
    d.pop("launch_quantization", None)
    d.pop("live_mappings", None)
    d["scenes"] = [{"tempo": sc.get("tempo")} for sc in d.get("scenes", [])]
    for sl in d.get("slots", []):
        for k in ("launch_mode", "quantization", "legato", "name", "color"):
            sl.pop(k, None)
    d["_in_memory"] = {a.id: hashlib.sha256(bytes(a._smf_bytes)).hexdigest()
                       for a in session.assets if getattr(a, "_smf_bytes", None) is not None}
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()


# native parameters that only take discrete values (automated as steps)
_SWITCH_IDS = {
    "fx.utility": (P.POLARITY, P.MONO),
    "fx.eq": (P.EQ_HP_ON, P.EQ_LP_ON) + tuple(P.EQ_BAND0 + 4 * k for k in range(4)),
    "fx.comp": (P.DYN_SIDECHAIN,), "fx.gate": (P.DYN_SIDECHAIN, P.DYN_RATIO),
    "fx.delay": (P.DLY_SYNC, P.DLY_PINGPONG), "fx.saturator": (P.SAT_MODE,), "fx.filter": (P.FLT_MODE,),
    "synth": (P.SYN_OSC1_WAVE, P.SYN_OSC2_WAVE, P.SYN_OSC1_OCT, P.SYN_OSC2_OCT, P.SYN_FMODE, P.SYN_POLY),
    "sampler": (P.SMP_LOOP, P.SMP_REVERSE, P.SMP_INTERP, P.SMP_POLY),
    "drumrack": tuple(k * 4 + P.PAD_CHOKE for k in range(16)) + tuple(P.PAD_OUT0 + k for k in range(16))
                + (P.DRUM_BASE_NOTE,),
}

# model parameters that change the graph structure (latency, oversampling): editing them recompiles the graph
STRUCTURAL_MODEL_PARAMS = {"FX-04": ("lookahead", "true_peak"), "FX-08": ("oversample",), "TST-DELAY": ("delay_samples",)}


def _native_ids_for(dev, model_param: str) -> Tuple[int, ...]:
    """Native parameter ids that one model parameter of a device writes (probe two values)."""
    from ..domain.model import DeviceState
    _t, a, _s = device_native(dev)
    for delta in (0.37, -0.37, 3.0):
        probe = dict(dev.params)
        probe[model_param] = probe.get(model_param, 0.0) + delta
        try:
            _t2, b, _s2 = device_native(DeviceState(dev.id, dev.device_type, dev.name, probe, samples=dev.samples))
        except CompileError:
            continue
        ids = tuple(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        if ids:
            return ids
    return ()


# ---------------------------------------------------------------------------------------------------------------
# compile
# ---------------------------------------------------------------------------------------------------------------
_KIND = {"note_off": 0, "note_on": 1, "cc": 2, "pitch": 3, "pc": 4, "pressure": 5, "poly": 6}


def _midi_events(session: Session, clips, loader) -> Tuple[list, list, list, list, list]:
    samples, kinds, chans, d1, d2 = [], [], [], [], []
    tm, sr = session.tempo_map, session.sample_rate
    for c in clips:
        if c.muted or c.midi_asset_id is None:
            continue
        asset = next(a for a in session.assets if a.id == c.midi_asset_id)
        smf = loader(asset)
        if smf is None:
            raise CompileError("missing_asset", f"clip {c.id}: MIDI asset {asset.id} could not be read")
        start_s, end_s = clip_frame_span(c, session)
        transpose = int(round(c.pitch_semitones))
        for mtrack in smf.tracks:
            for ev in mtrack.events:
                kind = _KIND.get(ev.kind)
                if kind is None:
                    continue                             # meta events: no sound
                if c.timebase == "sample":
                    t0 = tm.seconds_to_tick(start_s / sr)
                    s = start_s + int(round((tm.tick_to_seconds(t0 + ev.tick) - tm.tick_to_seconds(t0)) * sr))
                else:
                    s = int(round(tm.tick_to_seconds(c.start_tick + ev.tick) * sr))
                if s >= end_s and kind != 0:              # events after the clip end are cut (note-offs kept)
                    continue
                a, b = int(ev.data1), int(ev.data2)
                if kind in (0, 1, 6):
                    a = max(0, min(127, a + transpose))
                if kind == 1 and b == 0:
                    kind = 0
                samples.append(min(s, end_s) if kind == 0 else s)
                kinds.append(kind); chans.append(int(ev.channel) & 15); d1.append(a & 127); d2.append(b & 127)
    return samples, kinds, chans, d1, d2


def _tempo(session: Session):
    tm = session.tempo_map
    samples, bpm, num, den = [], [], [], []
    for ev in tm.events:
        s = tick_to_frame(ev.tick, session)
        if samples and s <= samples[-1]:
            samples[-1], bpm[-1], num[-1], den[-1] = samples[-1], ev.bpm, ev.signature.numerator, ev.signature.denominator
            continue
        samples.append(s); bpm.append(ev.bpm); num.append(ev.signature.numerator); den.append(ev.signature.denominator)
    if not samples or samples[0] != 0:
        samples.insert(0, 0); bpm.insert(0, bpm[0] if bpm else 120.0); num.insert(0, 4); den.insert(0, 4)
    return samples, bpm, num, den


def _asset_key(asset) -> str:
    """Cache key: same id, content hash and path -> the same native buffer (in-memory MIDI is never cached)."""
    return f"{asset.id}:{asset.sha256}:{asset.rel_path}"


def compile_session(session: Session, loader: Callable, assets=None, block_size: int = 256,
                    include_metronome: bool = False, monitor_inputs: Optional[Dict[str, Tuple[int, int]]] = None,
                    plugins=None, missing_plugins: str = "error", stem_of=None, master_chain: bool = True,
                    loudness_meter: bool = False):
    """Build and prepare the native graph of a session. ``assets`` is a native_bridge.AssetCache shared between
    compilations (no audio copy on rebuild); ``monitor_inputs`` maps track id -> (first input channel, count) for
    input monitoring; ``plugins`` provides running plugin hosts (``attach(device, sample_rate, block)`` ->
    (stream file, {plugin param id: (min, max)})). A plugin that cannot run is a typed error
    (``missing_plugins="error"``, export) or a silent placeholder with a warning (``"placeholder"``, playback).
    Returns the NativeGraph with ``latency``, ``live`` (mix_params), ``mix_nodes``, ``track_nodes`` and
    ``warnings`` attributes."""
    from ..native_bridge import AssetCache, NativeGraph
    validate(session)
    cache = assets if assets is not None else AssetCache()
    sr = int(session.sample_rate)
    ch = int(getattr(session.render_spec, "channels", 2))
    g = NativeGraph(sr, ch)
    g.warnings = []
    g.plugin_nodes = {}
    g.compile_options = {"plugins": plugins, "missing_plugins": missing_plugins, "block": int(block_size)}
    g.stem_options = {"stem_of": set(stem_of) if stem_of is not None else None, "master_chain": bool(master_chain),
                      "loudness_meter": bool(loudness_meter)}
    try:
        _build(g, session, loader, cache, include_metronome, monitor_inputs or {})
        try:
            g.prepare()
        except Exception as e:               # e.g. a feedback loop through groups/sends/sidechains
            raise CompileError("routing", f"the routing cannot be scheduled: {e}") from None
    except Exception:
        g.destroy()
        raise
    finally:
        if assets is None:
            cache.clear()                            # the graph holds its own references
    g.latency_frames = g.latency()
    g.live = mix_params(session)
    g.mix_nodes = {nid: nid for nid in g.live}
    return g


def _build(g, session: Session, loader, cache, include_metronome: bool, monitor_inputs) -> None:
    from ..formats.audio import AudioData
    samples, bpm, num, den = _tempo(session)
    g.set_tempo(samples, bpm, num, den)
    g.set_ppq(int(session.ppq))                     # R1-E: live tempo changes on the project's tick grid
    live = mix_params(session)
    tracks = [t for t in session.tracks if t.kind != TRACK_MASTER]
    takes = {t.id: t for t in session.takes}
    assets = {a.id: a for a in session.assets}
    sr = session.sample_rate
    g.track_nodes = {}

    decoded_frames: Dict[int, int] = {}

    def load_audio(asset) -> int:
        ad = loader(asset)
        if not isinstance(ad, AudioData):
            raise CompileError("missing_asset", f"asset {asset.id} could not be decoded as audio")
        if int(ad.sample_rate) != int(sr):
            raise CompileError("unsupported", f"asset {asset.id}: {ad.sample_rate} Hz in a {sr} Hz project "
                                              f"(convert it on import)")
        h = cache.get(_asset_key(asset), ad.samples, ad.sample_rate)
        x = ad.samples
        decoded_frames[h] = int(x.shape[-1] if getattr(x, "ndim", 1) == 2 else len(x))
        return h

    def frames_of(h: int) -> int:
        """The frames the decoded audio really has — never the asset record's ``frames`` (a project or autosave may
        say anything there; fuzzing found a record longer than its file reaching the engine as an invalid clip)."""
        return decoded_frames[h]
    load_audio.frames_of = frames_of               # the Live part (_live) places slots with the same truth

    def apply(node: str, params: Dict[int, float]) -> None:
        for pid, val in params.items():
            g.node_param(node, pid, val)

    def chain(prefix: str, t: Optional[Track], src_bus: str, out_bus: str, pre_node: str, fader_node: str,
              post_bus: str, pre_bus: str) -> None:
        cur = src_bus
        devices = t.devices if t is not None else []
        inst = _instrument_device(t) if t is not None and t.kind in (TRACK_INSTRUMENT, TRACK_MIDI) else None
        sc_bus = f"{prefix}:sc"
        has_sc = t is not None and any(r.kind == "sidechain" and r.dst_track_id == t.id and not r.muted
                                       for r in session.routes)
        for d in devices:
            if d is inst or not d.enabled or d.bypass:
                continue
            ntype, prm, _structural = device_native(d, t)
            node = f"{prefix}:fx:{d.id}"
            if ntype == "plugin":
                if not _plugin_node(g, node, d, t, session, cur, f"{node}:out"):
                    cur = f"{node}:out"
                    continue
            else:
                g.add_node(node, ntype, cur, f"{node}:out")
            apply(node, prm)
            if has_sc and prm.get(P.DYN_SIDECHAIN, 0.0) == 1.0 and ntype in ("fx.comp", "fx.gate"):
                g.set_sidechain(node, sc_bus)
            cur = f"{node}:out"
        g.add_node(pre_node, "gain", cur, pre_bus)          # trim/polarity/mute, metered (pre-fader)
        apply(pre_node, live[pre_node])
        # tracks: constant-power pan law (-3 dB at centre); master: balance (unity at centre), both metered
        g.add_node(fader_node, "gain" if t is None or t.kind == TRACK_MASTER else "strip", pre_bus, post_bus)
        apply(fader_node, live[fader_node])
        if out_bus:
            g.add_node(f"{prefix}:out", "send", post_bus, out_bus)
            stem = getattr(g, "stem_options", {}).get("stem_of")
            if stem is not None and out_bus == MASTER_SRC and t is not None and t.id not in stem:
                g.node_param(f"{prefix}:out", P.GAIN, 0.0)       # R1-F stems: only the chosen top-level streams

    for t in tracks:
        prefix = f"t:{t.id}"
        src = f"{prefix}:src"
        nodes = {"src": src, "pre": f"{prefix}:pre", "fader": f"{prefix}:fader", "post": f"{prefix}:post"}
        g.add_node(f"{prefix}:silence", "send", "", src)    # every source bus exists even without sources
        if t.kind == TRACK_AUDIO:
            clips = [c for c in session.clips_of(t.id) if not c.muted]
            if clips:
                node = f"{prefix}:clips"
                g.add_node(node, "clips", "", src)
                for c in clips:
                    take = takes[c.take_id]
                    asset = assets[take.asset_id]
                    h = load_audio(asset)
                    start, end = clip_frame_span(c, session)
                    length = max(1, end - start)
                    frames = frames_of(h)
                    src_off = int(getattr(take, "start_frame", 0) or 0)
                    if src_off + length > frames:
                        length = max(0, frames - src_off)
                    if length <= 0:
                        continue
                    if c.timebase == "sample":
                        fi, fo = int(c.fade_in_ticks), int(c.fade_out_ticks)
                    else:
                        fi = max(0, tick_to_frame(c.start_tick + c.fade_in_ticks, session) - start)
                        fo = max(0, end - tick_to_frame(c.start_tick + c.length_ticks - c.fade_out_ticks, session))
                    g.add_clip(node, h, start, src_off, length, float(c.gain), _clamp(c.pan, -1, 1),
                               min(fi, length), min(fo, length), bool(c.reversed))
                nodes["clips"] = node
        elif t.kind in (TRACK_INSTRUMENT, TRACK_MIDI):
            inst = _instrument_device(t)
            node = f"{prefix}:inst"
            if inst is None or not inst.enabled or inst.bypass:
                ntype, prm = ("sine_inst", {}) if inst is None else ("sine_inst", {})
                if inst is not None:              # a bypassed instrument plays nothing (not a test tone)
                    ntype = None
            else:
                ntype, prm, _s = device_native(inst, t)
            if ntype == "plugin":
                if _plugin_node(g, node, inst, t, session, "", src):
                    apply(node, prm)
                    g.add_midi64(node, *_midi_events(session, session.clips_of(t.id), loader))
                    nodes["inst"] = node
                ntype = None
            if ntype is not None:
                g.add_node(node, ntype, "", src)
                apply(node, prm)
                if inst is not None:
                    for z in inst.samples:
                        h = load_audio(assets[z["asset_id"]])
                        g.set_sample(node, z["slot"], h, z["root"], z["lo_key"], z["hi_key"], z["lo_vel"], z["hi_vel"])
                    if ntype == "drumrack":
                        # separate pad outputs feed return tracks named by routes "<track>.padN" -> aux track
                        outs = sorted({int(inst.params.get(f"pad{k}_out", 0)) for k in range(16)} - {0})
                        for o in outs:
                            dst = next((r.dst_track_id for r in session.routes
                                        if r.kind == "output" and r.src_track_id == t.id and r.id.endswith(f".pad{o}")),
                                       None)
                            if dst is None:
                                raise CompileError("routing", f"track {t.id}: drum pad output {o} has no destination "
                                                              f"route '<id>.pad{o}'")
                            g.add_aux_out(node, _src_bus(session, dst))
                ev = _midi_events(session, session.clips_of(t.id), loader)
                g.add_midi64(node, *ev)
                nodes["inst"] = node
        if t.id in monitor_inputs:
            first, count = monitor_inputs[t.id]
            node = f"{prefix}:in"
            g.add_node(node, "input", "", src)
            g.node_param(node, P.INPUT_FIRST, float(first))
            g.node_param(node, P.INPUT_COUNT, float(count))
            nodes["input"] = node
        chain(prefix, t, src, _src_bus(session, output_of(session, t)), f"{prefix}:pre", f"{prefix}:fader",
              f"{prefix}:post", f"{prefix}:pre")
        g.track_nodes[t.id] = nodes
    # sends and sidechain feeds
    for r in session.routes:
        if r.muted and r.kind == "sidechain":
            continue
        if r.kind in ("pre_fader", "post_fader"):
            tap = "pre" if r.kind == "pre_fader" else "post"
            src_bus = f"t:{r.src_track_id}:{tap}"
            node = f"r:{r.id}"
            g.add_node(node, "send", src_bus, _src_bus(session, r.dst_track_id))
            apply(node, live[node])
        elif r.kind == "sidechain":
            g.add_node(f"sc:{r.id}", "send", f"t:{r.src_track_id}:pre", f"t:{r.dst_track_id}:sc")
    # master
    m = session.master()
    _live(g, session, load_audio, loader)
    g.add_node("m:silence", "send", "", MASTER_SRC)
    if getattr(g, "stem_options", {}).get("master_chain", True):
        chain("m", m, MASTER_SRC, "", MASTER_PRE, MASTER_FADER, "master", "m:pre")
    else:                                                # R1-F stems at the master input
        g.add_node("m:stem", "send", MASTER_SRC, "master")
    if getattr(g, "stem_options", {}).get("loudness_meter"):
        g.add_node("m:loudness", "fx.loudness", "master", "m:loudness:out")   # R1-F: live EBU Mode meter
    g.track_nodes["master"] = {"src": MASTER_SRC, "pre": MASTER_PRE, "fader": MASTER_FADER, "post": "master"}
    if include_metronome:
        g.add_node("metronome", "metronome", "", "master")
    _automation(g, session)


FOLLOW_CODES = {"none": 0, "stop": 1, "again": 2, "next": 3, "previous": 4, "first": 5, "last": 6, "any": 7,
                "other": 8}


MAX_SLOT_BEATS = 1e6           # the longest MIDI region of a Live slot the engine takes


def slot_midi_events(session: Session, slot, loader):
    """(beats, kinds, channels, d1, d2, length_beats) of a MIDI slot: SMF ticks -> beats of the session PPQ."""
    asset = next(a for a in session.assets if a.id == slot.midi_asset_id)
    smf = loader(asset)
    if smf is None:
        raise CompileError("missing_asset", f"slot {slot.id}: MIDI asset {asset.id} could not be read")
    ppq = float(session.ppq)
    bar_ticks = int(round(session.tempo_map.events[0].signature.numerator * 4 * ppq
                          / session.tempo_map.events[0].signature.denominator)) if session.tempo_map.events else int(4 * ppq)
    length_t = int(slot.length) if slot.length else bar_ticks
    beats, kinds, chans, d1, d2 = [], [], [], [], []
    for mtrack in smf.tracks:
        for ev in mtrack.events:
            kind = _KIND.get(ev.kind)
            if kind is None:
                continue
            a, b = int(ev.data1) & 127, int(ev.data2) & 127
            if kind == 1 and b == 0:
                kind = 0
            t = int(ev.tick)
            if t >= length_t and kind != 0:
                continue                                  # after the clip end (note-offs end at the clip end)
            beats.append(min(t, length_t) / ppq)
            kinds.append(kind); chans.append(int(ev.channel) & 15); d1.append(a); d2.append(b)
    return beats, kinds, chans, d1, d2, length_t / ppq


def _live(g, session: Session, load_audio, loader) -> None:
    """R1-E: the session grid. Audio slots play from a launcher node into the track's source bus (the arrangement
    clip player is the gate); MIDI slots play through the track's instrument. Scene tempi go with the graph."""
    slots = getattr(session, "slots", [])
    for i, sc in enumerate(session.scenes):
        if getattr(sc, "tempo", None):
            g.live_scene(i, float(sc.tempo))
    if not slots:
        return
    takes = {t.id: t for t in session.takes}
    assets = {a.id: a for a in session.assets}
    for t in session.tracks:
        mine = [sl for sl in slots if sl.track_id == t.id]
        if not mine:
            continue
        nodes = g.track_nodes.get(t.id, {})
        audio = [sl for sl in mine if sl.kind == "audio"]
        midi = [sl for sl in mine if sl.kind == "midi"]
        if audio and t.kind != TRACK_AUDIO:
            raise CompileError("unsupported", f"track {t.id}: audio slots need an audio track")
        if midi and t.kind not in (TRACK_INSTRUMENT, TRACK_MIDI):
            raise CompileError("unsupported", f"track {t.id}: MIDI slots need an instrument track")
        if midi and "inst" not in nodes:
            raise CompileError("unsupported", f"track {t.id}: MIDI slots need an enabled instrument")
        launcher = ""
        if audio:
            launcher = f"t:{t.id}:live"
            g.add_node(launcher, "launcher", "", nodes["src"])
            nodes["live"] = launcher
        g.live_track(t.id, launcher, nodes.get("inst", "") if midi else "",
                     nodes.get("clips", "") if t.kind == TRACK_AUDIO else "")
        for sl in mine:
            if sl.kind == "audio":
                take = takes[sl.take_id]
                asset = assets[take.asset_id]
                h = load_audio(asset)
                src = int(getattr(take, "start_frame", 0) or 0)
                avail = load_audio.frames_of(h) - src
                take_len = min(int(take.length_frames or avail), avail)
                length = min(int(sl.length) or take_len, take_len)
                if length <= 0 or sl.start >= length:
                    raise CompileError("invalid", f"slot {sl.id}: empty audio region")
                loop_end = int(sl.loop_end) or length
                if sl.loop and not (0 <= sl.loop_start < loop_end <= length):
                    raise CompileError("invalid", f"slot {sl.id}: loop outside the clip")
                g.live_audio_slot(t.id, sl.scene, h, src, length, int(sl.start), int(sl.loop_start), loop_end,
                                  bool(sl.loop), float(sl.gain), _clamp(sl.pan, -1, 1), min(int(sl.fade_in), length),
                                  min(int(sl.fade_out), length), bool(sl.reversed))
            else:
                beats, kinds, chans, d1, d2, len_b = slot_midi_events(session, sl, loader)
                ppq = float(session.ppq)
                loop_end_b = (int(sl.loop_end) / ppq) if sl.loop_end else len_b
                # the engine's limits, checked here like the audio slots above (fuzzing, audit R1-2: a slot of 1.4
                # million beats reached the engine and was refused untyped)
                if not (0 < len_b <= MAX_SLOT_BEATS) or not (0 <= int(sl.start) / ppq < len_b):
                    raise CompileError("invalid", f"slot {sl.id}: the MIDI region is out of range "
                                                  f"(1 .. {MAX_SLOT_BEATS:.0f} beats)")
                if sl.loop and not (0 <= int(sl.loop_start) / ppq < loop_end_b <= len_b):
                    raise CompileError("invalid", f"slot {sl.id}: loop outside the clip")
                g.live_midi_slot(t.id, sl.scene, beats, kinds, chans, d1, d2, len_b, int(sl.start) / ppq,
                                 int(sl.loop_start) / ppq, loop_end_b, bool(sl.loop))
            if sl.follow_action != "none" and sl.follow_after > 0:
                g.live_follow(t.id, sl.scene, float(sl.follow_after), FOLLOW_CODES[sl.follow_action])
        g.track_nodes[t.id] = nodes


def _plugin_node(g, node: str, dev, track: Track, session: Session, in_bus: str, out_bus: str) -> bool:
    """A plugin device: attach a running plugin host, map the project's parameters to node slots. False when it was
    replaced by a silent placeholder (playback only; export raises)."""
    from ..native_bridge import NativeError
    opts = getattr(g, "compile_options", {})
    provider = opts.get("plugins")
    why = None
    attached = None
    if provider is None:
        why = "plugins are not available here"
    else:
        try:
            attached = provider.attach(dev, session.sample_rate, opts.get("block", 256))
        except Exception as e:                       # PluginError / OSError: unavailable, crashed, missing file
            why = str(e)
    if attached is not None:
        shm, ranges = attached
        try:
            g.add_node(node, "plugin", in_bus, out_bus)
            g.plugin_attach(node, shm)
            for pid, slot in plugin_slots(dev, track=track).items():
                lo, hi = ranges.get(pid, (0.0, 1.0))
                g.plugin_map_param(node, slot, pid, lo, hi)
            g.plugin_nodes[node] = dev.id
            return True
        except NativeError as e:
            why = str(e)
    if opts.get("missing_plugins", "error") == "error":
        raise CompileError("plugin_missing", f"plugin {dev.plugin_id} ({dev.name}) cannot run: {why}")
    g.add_node(node, "send", in_bus, out_bus)          # silent placeholder: the device and its state stay in the project
    g.node_param(node, P.MUTE, 1.0)
    g.warnings.append({"device": dev.id, "plugin": dev.plugin_id, "reason": why})
    return False


def _automation(g, session: Session) -> None:
    """Lower automation lanes (read/touch/latch/write all play back their points; recording happens in the
    controller). Values: volume in dB, pan -1..1, mute 0/1, send.<route> linear gain, dev.<device>.<param> in the
    device's model units."""
    from ..domain.model import DeviceState
    sr = session.sample_rate
    master = session.master()
    master_chain = getattr(g, "stem_options", {}).get("master_chain", True)
    for t in session.tracks:
        prefix = "m" if t.kind == TRACK_MASTER else f"t:{t.id}"
        if t.kind == TRACK_MASTER and not master_chain:
            continue                                     # R1-F stems at the master input: no master chain
        for lane in t.automation:
            if not lane.points:
                continue
            pos = [tick_to_frame(p.tick, session) for p in lane.points]
            pid = lane.param_id
            shapes = [1 if p.interp == INTERP_STEP else 0 for p in lane.points]
            if pid in ("volume", "gain_db"):
                vals = [_db2lin(p.value) for p in lane.points]
                shapes = [1 if s == 1 else 2 for s in shapes]           # linear in dB
                g.add_automation(f"{prefix}:fader", P.GAIN, pos, vals, shapes)
            elif pid == "pan":
                g.add_automation(f"{prefix}:fader", P.PAN, pos, [_clamp(p.value, -1, 1) for p in lane.points], shapes)
            elif pid == "mute":
                g.add_automation(f"{prefix}:pre", P.MUTE, pos, [1.0 if p.value >= 0.5 else 0.0 for p in lane.points],
                                 [1] * len(pos))
            elif pid.startswith("send."):
                rid = pid[5:]
                if not any(r.id == rid and r.kind in ("pre_fader", "post_fader") for r in session.routes):
                    raise CompileError("invalid", f"track {t.id}: automation of unknown send {rid}")
                g.add_automation(f"r:{rid}", P.GAIN, pos, [_clamp(p.value, 0, MAX_GAIN_LINEAR) for p in lane.points],
                                 shapes)
            elif pid.startswith("dev."):
                dev_id, _, mparam = pid[4:].rpartition(".")
                dev = next((d for d in t.devices if d.id == dev_id), None)
                if dev is None or not dev.enabled or dev.bypass:
                    raise CompileError("invalid", f"track {t.id}: automation of unknown or bypassed device {dev_id}")
                node = f"{prefix}:inst" if dev.device_type.startswith("instrument:") or (
                    is_plugin(dev) and dev.id == t.instrument_device_id) else f"{prefix}:fx:{dev.id}"
                if is_plugin(dev):
                    if node not in getattr(g, "plugin_nodes", {}):
                        continue                         # placeholder: nothing to automate
                    slot = plugin_slots(dev, track=t).get(int(mparam[1:]) if mparam[1:].isdigit() else -1)
                    if slot is None or not mparam.startswith("p"):
                        raise CompileError("invalid", f"{pid}: plugin parameters are written p<id>")
                    g.add_automation(node, slot, pos, [float(p.value) for p in lane.points], shapes)
                    continue
                kind = dev.device_type.split(":", 1)[1]
                if mparam in STRUCTURAL_MODEL_PARAMS.get(kind, ()):
                    raise CompileError("unsupported", f"{pid}: a structural parameter (latency, oversampling) cannot "
                                                      f"be automated")
                ids = _native_ids_for(dev, mparam)
                if not ids:
                    raise CompileError("unsupported", f"{pid}: parameter {mparam!r} is not automatable")
                lanes: Dict[int, List[float]] = {k: [] for k in ids}
                for p in lane.points:
                    probe = DeviceState(dev.id, dev.device_type, dev.name, {**dev.params, mparam: float(p.value)},
                                        samples=dev.samples)
                    _ty, prm, _structural = device_native(probe)
                    for k in ids:
                        lanes[k].append(prm[k])
                ntype = device_native(dev)[0]
                for k, vals in lanes.items():
                    # switch-like native parameters (on/off, modes, integers) step; continuous ones follow the lane
                    switch = k in _SWITCH_IDS.get(ntype, ())
                    g.add_automation(node, k, pos, vals, [1] * len(vals) if switch else shapes)
            else:
                raise CompileError("unsupported", f"track {t.id}: unknown automation parameter {pid!r}")


__all__ = ["CompileError", "audible_mutes", "compile_session", "device_native", "mix_params", "output_of",
           "topology_key", "validate"]
