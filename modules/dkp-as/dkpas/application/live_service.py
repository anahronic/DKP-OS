# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Live session control (DKP-DEV-011-R1, stage E).

The session grid is played by the native engine in the same graph and transport as the arrangement (core/live.cpp):
launches, scenes, stops, "back to arrangement", panic and tempo changes are commands applied at the exact quantised
sample; every transition comes back through the engine's event log. This module turns the log into UI state,
commits live tempo changes to the project, records the performance into the arrangement (the captured arrangement
renders the same audio as the live performance), records new clips into empty slots and maps controller notes/CCs
and computer keys to Live actions.
"""
from __future__ import annotations

import copy
import hashlib
import math
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

from ..domain.model import (ASSET_KIND_AUDIO, ASSET_KIND_MIDI, Asset, Clip, LiveMapping, QUANTIZATION, SessionSlot,
                            Take, TempoEvent, TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MIDI, new_uuid)
from ..domain.undo import Command, cmd_composite



def _now(eng) -> int:
    """The transport position now. ``NativeEngine.position`` is refreshed only when the meters are polled (or a block
    is processed offline); while a device drives the engine, read the engine's own sample clock (audit R1-3: a slot
    recording finished at a normal stop used a stale position and was not committed)."""
    if getattr(eng, "_device", None) is not None and getattr(eng, "_playing", False):
        try:
            return int(eng.poll_meter()[2])
        except Exception:                                   # noqa: BLE001
            pass
    return int(eng.position)


def _without_cell(slots, slot):
    """One clip per cell (audit 2, M1: a clip put into the cell while it recorded made a second slot there, which
    the project reader refuses as a duplicate): the recording replaces it; undo brings it back."""
    return [x for x in slots if not (x.track_id == slot.track_id and x.scene == slot.scene)]

class LiveError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------- tempo map: the engine's arithmetic in Python (dkpas_graph_set_tempo + TempoMap) ----------------
class EngineTempo:
    """Tempo segments built exactly like the native graph (same sample positions, beats and bar origins), so the
    boundaries computed here are the engine's boundaries."""

    def __init__(self, session):
        from .session_compiler import _tempo
        samples, bpm, num, den = _tempo(session)
        self.sr = float(session.sample_rate)
        self.segs: List[Tuple[int, float, float, int, int, float]] = []
        beat = bar_beat = 0.0
        for k in range(len(samples)):
            if k > 0:
                ps, pb, pbpm, pn, pd, pbar = self.segs[-1]
                beat = pb + (samples[k] - ps) * pbpm / (60.0 * self.sr)
                bpb = pn * 4.0 / pd
                bars = math.ceil((beat - pbar) / bpb - 1e-9)
                changed = (num[k] != pn or den[k] != pd)
                bar_beat = pbar + bars * bpb if changed else pbar
                if bar_beat > beat + 1e-9 and changed:
                    bar_beat = beat
            self.segs.append((int(samples[k]), beat, float(bpm[k]), int(num[k]), int(den[k]), bar_beat))

    def _seg(self, sample: int):
        cur = self.segs[0]
        for s in self.segs:
            if s[0] <= sample:
                cur = s
            else:
                break
        return cur

    def beat_at(self, sample: int) -> float:
        s = self._seg(sample)
        return s[1] + (sample - s[0]) * s[2] / (60.0 * self.sr)

    def sample_at(self, beat: float) -> int:
        i = 0
        while i + 1 < len(self.segs) and self.segs[i + 1][1] <= beat:
            i += 1
        s = self.segs[i]
        x = (beat - s[1]) * 60.0 * self.sr / s[2]
        return s[0] + int(math.floor(x + 0.5) if x >= 0 else -math.floor(-x + 0.5))

    def next_boundary(self, sample: int, quant: float) -> int:
        if quant == 0.0:
            return int(sample)
        s = self._seg(sample)
        b = self.beat_at(sample)
        step = (s[3] * 4.0 / s[4]) * (-quant) if quant < 0 else quant
        k = math.ceil((b - s[5]) / step - 1e-9)
        return max(int(sample), self.sample_at(s[5] + k * step))


_KIND_NAMES = {0: "note_off", 1: "note_on", 2: "cc", 3: "pitch", 4: "pc", 5: "pressure", 6: "poly"}


class LiveSession:
    """Live control of a StudioController (``ctrl.live``)."""

    def __init__(self, ctrl):
        self.ctrl = ctrl
        self._lock = threading.RLock()
        self.reset_state()

    # ---------------- state ----------------
    def reset_state(self) -> None:
        self.tracks: Dict[str, Dict[str, Any]] = {}
        self.recent: List[Dict[str, Any]] = []
        self._capture: Optional[Dict[str, Any]] = None
        self._held: Dict[Tuple[str, int], str] = {}
        self._record: Optional[Dict[str, Any]] = None
        self._learn: Optional[Dict[str, Any]] = None
        self.errors: List[str] = []

    def engine_stopped(self) -> None:
        """Transport stopped: every clip stops, the arrangement owns every track again (the engine is reset)."""
        with self._lock:
            eng = self.ctrl._engine
            if eng is not None:
                try:
                    eng.live_reset()
                except Exception:
                    pass
            capture, record = self._capture, self._record
            self.reset_state()
            self._capture, self._record = capture, record

    def _session(self):
        return self.ctrl.session

    def slot(self, track_id: str, scene: int) -> Optional[SessionSlot]:
        return next((s for s in self._session().slots if s.track_id == track_id and s.scene == int(scene)), None)

    def _quant(self, slot: Optional[SessionSlot] = None, override=None) -> float:
        name = override if override is not None else (slot.quantization if slot is not None and slot.quantization
                                                      else self._session().launch_quantization)
        if isinstance(name, (int, float)):
            q = float(name)
            if not (-64.0 <= q <= 64.0) or not math.isfinite(q):
                raise LiveError("invalid", f"quantization {name} out of range")
            return q
        if name not in QUANTIZATION:
            raise LiveError("invalid", f"unknown quantization {name!r}")
        return QUANTIZATION[name]

    def _engine(self, start: bool = True):
        eng = self.ctrl._engine
        if eng is None or not getattr(eng, "_playing", False):
            if not start:
                return eng
            self.ctrl.play()                     # launching starts the transport (same transport and graph)
            eng = self.ctrl._engine
        return eng

    def _cmd(self, op: str, track_id: Optional[str] = None, slot: int = -1, quant: float = 0.0, legato: bool = False,
             bpm: float = 0.0, start: bool = True) -> int:
        eng = self._engine(start)
        if eng is None:
            raise LiveError("state", "the transport is not running")
        seq = eng.live_command(op, track_id, int(slot), float(quant), bool(legato), float(bpm))
        if seq is None:
            raise LiveError("busy", "the Live command queue is full — try again")
        return seq

    def _track(self, track_id: str):
        try:
            return self._session().track(track_id)
        except KeyError:
            raise LiveError("not_found", f"no track {track_id}") from None

    # ---------------- actions ----------------
    def launch(self, track_id: str, scene: int, quant=None) -> Dict[str, Any]:
        with self._lock:
            self._track(track_id)
            sl = self.slot(track_id, scene)
            if sl is None:
                raise LiveError("not_found", f"track {track_id} has no clip in scene {scene}")
            st = self.tracks.get(track_id, {})
            if sl.launch_mode == "toggle" and st.get("playing") == int(scene):
                return self.stop(track_id, quant if quant is not None else sl.quantization)   # the slot's grid
            q = self._quant(sl, quant)
            seq = self._cmd("launch", track_id, int(scene), q, sl.legato)
            if sl.launch_mode in ("gate", "repeat"):
                self._held[(track_id, int(scene))] = sl.launch_mode
            return {"seq": seq, "track_id": track_id, "scene": int(scene), "quantization": q}

    def release(self, track_id: str, scene: int) -> Optional[Dict[str, Any]]:
        """Button/key/note released: gate stops the clip at once, repeat stops retriggering."""
        with self._lock:
            mode = self._held.pop((track_id, int(scene)), None)
            if mode is None:
                return None
            self._cmd("cancel", track_id, start=False)
            return {"seq": self._cmd("stop", track_id, -1, 0.0, start=False)}

    def launch_scene(self, scene: int, quant=None) -> Dict[str, Any]:
        with self._lock:
            if not (0 <= int(scene) < 256):
                raise LiveError("invalid", "scene out of range")
            q = self._quant(None, quant)
            return {"seq": self._cmd("scene", None, int(scene), q), "scene": int(scene), "quantization": q}

    def stop(self, track_id: str, quant=None) -> Dict[str, Any]:
        with self._lock:
            self._track(track_id)
            return {"seq": self._cmd("stop", track_id, -1, self._quant(None, quant), start=False)}

    def stop_all(self, quant=None) -> Dict[str, Any]:
        with self._lock:
            return {"seq": self._cmd("stop_all", None, -1, self._quant(None, quant), start=False)}

    def back_to_arrangement(self, track_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            if track_id is not None:
                self._track(track_id)
            return {"seq": self._cmd("back", track_id, -1, 0.0, start=False)}

    def panic(self) -> Dict[str, Any]:
        """Emergency stop: queued launches cancelled, clips stopped (2 ms fade), all notes off on every instrument.
        A running capture or recording is not touched (it keeps its frames)."""
        with self._lock:
            self._held.clear()
            eng = self.ctrl._engine
            if eng is None:
                return {"seq": None}
            seq = eng.live_command("panic")
            return {"seq": seq}

    def set_tempo(self, bpm: float, quant=None) -> Dict[str, Any]:
        with self._lock:
            if not (1.0 <= float(bpm) <= 999.0):
                raise LiveError("invalid", "tempo out of range")
            return {"seq": self._cmd("tempo", None, -1, self._quant(None, quant), bpm=float(bpm))}

    def master_mute(self, muted: Optional[bool] = None) -> Dict[str, Any]:
        m = self._session().master()
        if m is None:
            raise LiveError("not_found", "no master track")
        value = (not m.muted) if muted is None else bool(muted)
        self.ctrl.set_mute(m.id, value)
        return {"master_muted": value}

    # ---------------- event log ----------------
    def poll(self) -> Dict[str, Any]:
        """Drain the engine's Live events into the grid state; commit tempo changes; feed capture/recording."""
        with self._lock:
            eng = self.ctrl._engine
            events = eng.live_events() if eng is not None else []
            keys = {}
            from ..native_bridge import node_key
            for t in self._session().tracks:
                keys[node_key(t.id)] = t.id
            inst_keys = {node_key(f"t:{t.id}:inst"): t.id for t in self._session().tracks}
            out = []
            for ev in events:
                tid = keys.get(ev["track_key"]) or inst_keys.get(ev["track_key"])
                ev = dict(ev, track_id=tid)
                out.append(ev)
                self._apply_event(ev)
            self.recent = (self.recent + out)[-256:]
            self._record_tick()
            return {"tracks": copy.deepcopy(self.tracks), "events": out,
                    "capturing": self._capture is not None,
                    "recording": None if self._record is None else {k: self._record[k] for k in
                                                                    ("track_id", "scene", "q_start", "stop_at")}}

    def _apply_event(self, ev: Dict[str, Any]) -> None:
        kind, tid, slot, smp = ev["kind"], ev["track_id"], ev["slot"], ev["sample"]
        st = self.tracks.setdefault(tid, {"playing": None, "started_at": None, "queued": None, "queued_at": None,
                                          "owns": False}) if tid else None
        cap = self._capture
        if kind == "queued" and st is not None:
            st["queued"], st["queued_at"] = (slot if slot >= 0 else ("stop" if slot == -1 else "back")), smp
        elif kind == "started" and st is not None:
            st.update(playing=slot, started_at=smp, start_beat=ev["beat"], queued=None, queued_at=None, owns=True)
            if cap is not None:
                cap["open"][tid] = {"slot": slot, "start": smp, "beat": ev["beat"], "from": smp}
            if self._held.get((tid, slot)) == "repeat":            # retrigger at every quantisation step
                sl = self.slot(tid, slot)
                try:
                    self._cmd("launch", tid, slot, self._quant(sl), start=False)
                except LiveError:
                    pass
        elif kind in ("stopped", "ended") and st is not None:
            if st.get("playing") == slot:
                st["playing"] = None
            if st.get("queued") in ("stop",):
                st["queued"] = st["queued_at"] = None
            if cap is not None and tid in cap["open"]:
                o = cap["open"].pop(tid)
                cap["intervals"].append(dict(o, track_id=tid, end=smp, fade=ev["fade"] if kind == "stopped" else 0))
        elif kind == "back" and st is not None:
            st.update(owns=False, queued=None, queued_at=None)
            if cap is not None:
                cap["back"].append((tid, smp))
        elif kind == "cancelled" and st is not None:
            st["queued"] = st["queued_at"] = None
        elif kind == "tempo":
            self._commit_tempo(smp, ev["beat"])
        elif kind == "failed":
            self.errors = (self.errors + [f"{tid or '-'}: Live command {ev['seq']} failed (slot {slot})"])[-20:]
        elif kind == "midi_in":
            rec = self._record
            if rec is not None and rec["kind"] == "midi" and tid == rec["track_id"]:
                rec["midi"].append((smp, ev["midi"]))

    def _commit_tempo(self, sample: int, bpm: float) -> None:
        """A tempo change made live (scene tempo or tempo command) becomes part of the project's tempo map at the
        same position, so later graphs, exports and the arrangement agree with what was heard."""
        s = self._session()
        # the engine put the change on the tick grid with its own arithmetic: the same arithmetic gives the tick
        tick = int(round(EngineTempo(s).beat_at(int(sample)) * s.ppq))
        sig = next((e for e in reversed(s.tempo_map.events) if e.tick <= tick), s.tempo_map.events[0]).signature
        ev = TempoEvent(tick, float(bpm), copy.deepcopy(sig))      # one immutable event shared by every snapshot

        def apply(sess, tick=tick, ev=ev):
            evs = [e for e in sess.tempo_map.events if e.tick < tick]
            sess.tempo_map.events = (evs or sess.tempo_map.events[:1]) + [ev] if tick > 0 else [ev]

        # performance, not an edit: kept in the project and through undo/redo, not an undo step
        self.ctrl.apply_live_change("live_tempo", apply)
        eng = self.ctrl._engine
        if eng is not None:
            eng.live_command("tempo_commit")

    # ---------------- performance capture into the arrangement ----------------
    def capture_start(self) -> Dict[str, Any]:
        with self._lock:
            if self._capture is not None:
                raise LiveError("state", "already capturing")
            loop = getattr(self.ctrl, "_loop", None)
            if loop is not None and loop[2]:
                raise LiveError("unsupported", "switch the transport loop off to record the performance "
                                               "(the arrangement is linear)")
            eng = self._engine()
            pos = _now(eng)
            self.poll()
            self._capture = {"t0": pos, "open": {}, "intervals": [], "back": []}
            for tid, st in self.tracks.items():          # clips already playing are captured from now on
                if st.get("playing") is not None:
                    self._capture["open"][tid] = {"slot": st["playing"], "start": st["started_at"],
                                                  "beat": st.get("start_beat", 0.0), "from": pos}
            return {"capturing": True, "from": pos}

    def capture_stop(self) -> Dict[str, Any]:
        """Write the captured performance into the arrangement as ONE undoable edit: on every track that played
        session clips, the arrangement in the captured spans is replaced by the clips that played there."""
        with self._lock:
            if self._capture is None:
                raise LiveError("state", "not capturing")
            self.poll()
            cap, self._capture = self._capture, None
            eng = self.ctrl._engine
            end = _now(eng) if eng is not None else cap["t0"]
            for tid, o in cap["open"].items():
                cap["intervals"].append(dict(o, track_id=tid, end=end, fade=0))
            intervals = [iv for iv in cap["intervals"] if iv["end"] > max(iv["from"], cap["t0"])]
            if not intervals:
                return {"clips": 0, "tracks": []}
            return self._write_capture(intervals, cap["t0"])

    def _write_capture(self, intervals: List[Dict[str, Any]], t0: int) -> Dict[str, Any]:
        s = self._session()
        tempo = EngineTempo(s)
        new_assets, new_takes, new_clips, spans = [], [], [], {}
        for iv in intervals:
            sl = self.slot(iv["track_id"], iv["slot"])
            if sl is None:
                continue
            a = max(iv["from"], t0)
            spans.setdefault(iv["track_id"], []).append((a, iv["end"]))
            if sl.kind == "audio":
                self._capture_audio(s, sl, iv, a, new_takes, new_clips)
            else:
                self._capture_midi(s, tempo, sl, iv, a, new_assets, new_clips)
        trims = _replace_spans(s, spans, self.ctrl.loader())
        cmds = []

        def edit(sess, assets=new_assets, takes=new_takes, clips=new_clips, trims=trims):
            for x in assets:
                sess.assets.append(copy.deepcopy(x))
            sess.takes.extend(copy.deepcopy(takes))
            remove = {c for c, _ in trims}
            sess.clips = [c for c in sess.clips if c.id not in remove]
            for _cid, parts in trims:
                for kind, obj in parts:
                    if kind == "asset":
                        sess.assets.append(copy.deepcopy(obj))
                    elif kind == "take":
                        sess.takes.append(copy.deepcopy(obj))
                    else:
                        sess.clips.append(copy.deepcopy(obj))
            sess.clips.extend(copy.deepcopy(clips))

        before = copy.deepcopy((s.assets, s.takes, s.clips))

        def undo(sess, before=before):
            sess.assets, sess.takes, sess.clips = copy.deepcopy(before)
        cmds.append(Command("live_capture", edit, undo))
        rev = self.ctrl.execute_edit(cmd_composite("live_capture", cmds))
        return {"clips": len(new_clips), "tracks": sorted(spans), "revision": rev,
                "replaced": len(trims)}

    @staticmethod
    def _audio_region(s, sl: SessionSlot) -> Tuple[int, int, int, int, int]:
        take = next(t for t in s.takes if t.id == sl.take_id)
        asset = next(a for a in s.assets if a.id == take.asset_id)
        src = int(take.start_frame or 0)
        avail = int(asset.frames or 0) - src if asset.frames else int(take.length_frames)
        take_len = min(int(take.length_frames or avail), avail)
        length = min(int(sl.length) or take_len, take_len)
        loop_end = int(sl.loop_end) or length
        return src, length, int(sl.loop_start), loop_end, take.asset_id

    def _capture_audio(self, s, sl, iv, a, new_takes, new_clips) -> None:
        src, length, ls, le, asset_id = self._audio_region(s, sl)
        S0, E = int(iv["start"]), int(iv["end"])
        start = int(sl.start)
        loop = bool(sl.loop) and le > ls
        first = (le - start) if loop else (length - start)
        e_a, e_b = a - S0, E - S0
        if not loop:
            e_b = min(e_b, first)
        passes = [(0, first, start)]
        if loop:
            L = le - ls
            k = max(0, int((e_a - first) // L)) if e_a > first else 0
            ps = first + k * L
            while ps < e_b:
                passes.append((ps, ps + L, ls))
                ps += L
        pieces = []
        for ps, pe, c0 in passes:
            lo, hi = max(ps, e_a), min(pe, e_b)
            if hi > lo:
                pieces.append((lo, hi, c0 + (lo - ps)))
        for n, (lo, hi, cfrom) in enumerate(pieces):
            ln = hi - lo
            key = new_uuid()[:12]
            take_start = (src + length - (cfrom + ln)) if sl.reversed else (src + cfrom)
            take = Take(id=f"lvt-{key}", asset_id=asset_id, start_frame=int(take_start), length_frames=int(ln))
            fi = min(int(sl.fade_in), ln) if lo == 0 else 0
            fo = 0
            if n == len(pieces) - 1:
                if iv.get("fade") and hi == E - S0:
                    fo = min(int(iv["fade"]), ln)
                elif not loop and hi == first and sl.fade_out:
                    fo = min(int(sl.fade_out), ln)
            new_takes.append(take)
            new_clips.append(Clip(id=f"lvc-{key}", track_id=sl.track_id, start_tick=int(S0 + lo), length_ticks=int(ln),
                                  timebase="sample", kind="audio", take_id=take.id, gain=float(sl.gain),
                                  pan=float(sl.pan), reversed=bool(sl.reversed), fade_in_ticks=fi, fade_out_ticks=fo,
                                  name=f"{sl.name or 'live'} {n + 1}"))

    def _capture_midi(self, s, tempo: EngineTempo, sl, iv, a, new_assets, new_clips) -> None:
        from .session_compiler import slot_midi_events
        from ..midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
        loader = self.ctrl.loader()
        beats, kinds, chans, d1, d2, len_b = slot_midi_events(s, sl, loader)
        ppq = float(s.ppq)
        start_b = int(sl.start) / ppq
        loop = bool(sl.loop)
        le_b = (int(sl.loop_end) / ppq) if sl.loop_end else len_b
        ls_b = int(sl.loop_start) / ppq
        loop = loop and le_b > ls_b
        first = (le_b - start_b) if loop else (len_b - start_b)
        B0 = float(iv["beat"])
        Ba, Be = tempo.beat_at(a), tempo.beat_at(int(iv["end"]))
        e0, e1 = Ba - B0, Be - B0
        if not loop:
            e1 = min(e1, first)
        evs = sorted(zip(beats, kinds, chans, d1, d2), key=lambda x: (x[0], 0 if x[1] == 0 else 1))
        out: List[Tuple[float, int, int, int, int]] = []   # absolute elapsed beats
        held = set()

        def emit(c_lo, c_hi, el_lo):
            for (b, k, c, x, y) in evs:
                if c_lo <= b < c_hi:
                    el = el_lo + (b - c_lo)
                    out.append((el, k, c, x, y))
                    if k == 1 and y > 0:
                        held.add((c, x))
                    elif k == 0 or (k == 1 and y == 0):
                        held.discard((c, x))

        def release(el):
            for (c, x) in sorted(held):
                out.append((el, 0, c, x, 0))
            held.clear()
        if e0 < first:
            lo, hi = max(e0, 0.0), min(e1, first)
            if hi > lo:
                emit(start_b + lo, start_b + hi, lo)
        if loop and e1 > first:
            L = le_b - ls_b
            k = math.floor((max(e0, first) - first) / L)
            while True:
                ps = first + k * L
                if ps >= e1:
                    break
                lo, hi = max(e0, ps), min(e1, ps + L)
                if ps >= e0:
                    release(ps)
                if hi > lo:
                    emit(ls_b + (lo - ps), ls_b + (hi - ps), lo)
                k += 1
        release(e1)
        clip_start_tick = int(round(Ba * ppq))
        tr = MidiTrack(name=sl.name or "live")
        for (el, k, c, x, y) in out:
            tick = int(round((B0 + el) * ppq)) - clip_start_tick
            tr.add(MidiEvent(max(0, tick), _KIND_NAMES[k], c, x, y))
        length_t = max(1, int(round(Be * ppq)) - clip_start_tick)
        tr.add(MidiEvent(length_t, "eot"))
        tr.sort()
        data = write_smf_bytes(StandardMidiFile(1, int(s.ppq), [tr]))
        key = new_uuid()[:12]
        asset = Asset(id=f"lvm-{key}", kind=ASSET_KIND_MIDI, name=f"live-{key}.mid", rel_path=f"midi/live-{key}.mid",
                      sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
        asset._smf_bytes = data
        new_assets.append(asset)
        new_clips.append(Clip(id=f"lvc-{key}", track_id=sl.track_id, start_tick=clip_start_tick, length_ticks=length_t,
                              timebase="beat", kind="midi", midi_asset_id=asset.id, name=sl.name or "live"))

    # ---------------- recording into an empty slot ----------------
    def record_slot(self, track_id: str, scene: int, quant=None) -> Dict[str, Any]:
        """Start recording a new clip into an empty slot at the next quantisation boundary. Audio tracks record the
        engine input (the transport keeps running, the take is cut on the boundaries); instrument tracks record the
        live MIDI played into the track. Stop with ``record_slot_stop`` (ends at the next boundary)."""
        with self._lock:
            tr = self._track(track_id)
            if self._record is not None:
                raise LiveError("state", "a slot is already recording")
            if getattr(self.ctrl, "_capturing", False):     # audit R1-8: one capture at a time
                raise LiveError("state", "a recording is running: stop it first")
            if self.slot(track_id, scene) is not None:
                raise LiveError("state", f"scene {scene} of {track_id} is not empty")
            if not self.ctrl.project_root:
                raise LiveError("state", "save the project first — a recording is stored inside the project folder")
            eng = self._engine()
            q = self._quant(None, quant)
            tempo = EngineTempo(self._session())
            pos = _now(eng)
            q_start = tempo.next_boundary(pos, q if q != 0.0 else 0.0)
            rec = {"track_id": track_id, "scene": int(scene), "q_start": int(q_start), "stop_at": None, "quant": q}
            if tr.kind == TRACK_AUDIO:
                cfg = getattr(eng, "_device_config", None)
                if cfg is None or not cfg.is_capture:
                    raise LiveError("device", "recording needs an input: select a duplex/capture device and play")
                from .project_store import resolve
                key = new_uuid()[:12]
                rel = f"assets/rec/live-{key}.wav"
                dest = resolve(self.ctrl.project_root, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if eng.start_capture_bridge(dest) != 0:
                    raise LiveError("failed", "the input capture could not start")
                rec.update(kind="audio", key=key, rel=rel, path=dest)
                # audit R1-3: like a normal take, a note next to the file — after a crash it is found and restored
                from .autosave import write_rec_note
                try:
                    write_rec_note(dest, {"track_id": track_id, "sample_rate": int(eng.sr), "channels": int(eng.ch),
                                          "start_frame": -1, "position": int(pos), "scene": int(scene)})
                except OSError:
                    pass
            elif tr.kind in (TRACK_INSTRUMENT, TRACK_MIDI):
                eng.live_capture_midi(True)
                rec.update(kind="midi", midi=[])
            else:
                raise LiveError("unsupported", f"track {track_id} cannot record clips")
            self._record = rec
            return {"recording": True, "track_id": track_id, "scene": int(scene), "starts_at": int(q_start)}

    def recording_slot(self) -> bool:
        return self._record is not None

    def recording_cell(self) -> Optional[Tuple[str, int]]:
        rec = self._record
        return (rec["track_id"], int(rec["scene"])) if rec is not None else None

    def finish_recording_on_shutdown(self) -> Optional[Dict[str, Any]]:
        """Audit R1-3: a normal stop finishes a slot recording into the project (what was recorded up to now)
        instead of leaving a file no asset refers to."""
        with self._lock:
            rec = self._record
            eng = self.ctrl._engine
            if rec is None or eng is None:
                return None
            pos = _now(eng)
            rec["stop_at"] = max(int(rec["q_start"]) + 1, pos)
            self._record = None
            return self._finish_record(rec)

    def record_slot_stop(self, quant=None) -> Dict[str, Any]:
        with self._lock:
            rec = self._record
            if rec is None:
                raise LiveError("state", "no slot is recording")
            eng = self.ctrl._engine
            q = rec["quant"] if quant is None else self._quant(None, quant)
            pos = _now(eng) if eng is not None else rec["q_start"]
            tempo = EngineTempo(self._session())
            stop_at = tempo.next_boundary(max(pos, rec["q_start"] + 1), q if q != 0.0 else 0.0)
            rec["stop_at"] = int(stop_at)
            self._record_tick()
            return {"stops_at": int(stop_at)}

    def _record_tick(self) -> Optional[Dict[str, Any]]:
        rec = self._record
        eng = self.ctrl._engine
        if rec is None or rec["stop_at"] is None or eng is None:
            return None
        if _now(eng) < rec["stop_at"] + 2 * self.ctrl._block_size and getattr(eng, "_playing", False):
            return None
        self._record = None
        return self._finish_record(rec)

    def _finish_record(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        s = self._session()
        eng = self.ctrl._engine
        q_start, stop_at = int(rec["q_start"]), int(rec["stop_at"])
        if rec["kind"] == "audio":
            from .studio_controller import _sha256_file, _wav_header_facts
            rc, _c, _d = eng.stop_capture_bridge()
            start_frame, frames, dropped, ch = eng.capture_info()
            if rc != 0 or dropped:
                self.errors.append(f"slot recording failed (rc={rc}, dropped={dropped}); nothing committed")
                return {"committed": False}
            if not rec["quant"] and int(start_frame) > q_start:
                # an immediate start: the capture begins with the next engine block, the take with its first frame
                q_start = int(start_frame)
            off = q_start - int(start_frame)
            length = min(stop_at, int(start_frame) + int(frames)) - q_start
            if off < 0 or length <= 0:
                self.errors.append("slot recording: the input did not cover the recorded bars")
                return {"committed": False}
            hdr_frames, hdr_ch, hdr_rate = _wav_header_facts(rec["path"])
            asset = Asset(id=f"as-live-{rec['key']}", kind=ASSET_KIND_AUDIO, name=os.path.basename(rec["path"]),
                          rel_path=rec["rel"], sha256=_sha256_file(rec["path"]),
                          size_bytes=os.path.getsize(rec["path"]), sample_rate=int(hdr_rate), channels=int(hdr_ch),
                          frames=int(hdr_frames), bit_depth=24)
            take = Take(id=f"tk-live-{rec['key']}", asset_id=asset.id, start_frame=int(off), length_frames=int(length))
            slot = SessionSlot(id=f"sl-{rec['key']}", track_id=rec["track_id"], scene=rec["scene"], kind="audio",
                               take_id=take.id, length=int(length), loop=True, name="recorded")

            def apply(sess, asset=asset, take=take, slot=slot):
                sess.assets.append(copy.deepcopy(asset))
                sess.takes.append(copy.deepcopy(take))
                sess.slots = _without_cell(sess.slots, slot) + [copy.deepcopy(slot)]

            def undo(sess, ids=(asset.id, take.id, slot.id)):
                sess.assets = [a for a in sess.assets if a.id != ids[0]]
                sess.takes = [t for t in sess.takes if t.id != ids[1]]
                sess.slots = [x for x in sess.slots if x.id != ids[2]]
        else:
            from ..midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
            eng.live_capture_midi(False)
            tempo = EngineTempo(s)
            ppq = float(s.ppq)
            b0 = tempo.beat_at(q_start)
            length_t = max(1, int(round((tempo.beat_at(stop_at) - b0) * ppq)))
            tr = MidiTrack(name="recorded")
            held = set()
            for smp, (k, c, x, y) in rec["midi"]:
                if not (q_start <= smp < stop_at):
                    continue
                tick = int(round((tempo.beat_at(smp) - b0) * ppq))
                tr.add(MidiEvent(min(tick, length_t), _KIND_NAMES.get(k, "cc"), c, x, y))
                if k == 1 and y > 0:
                    held.add((c, x))
                elif k == 0 or (k == 1 and y == 0):
                    held.discard((c, x))
            for c, x in sorted(held):
                tr.add(MidiEvent(length_t, "note_off", c, x, 0))
            tr.add(MidiEvent(length_t, "eot"))
            tr.sort()
            data = write_smf_bytes(StandardMidiFile(1, int(s.ppq), [tr]))
            key = new_uuid()[:12]
            asset = Asset(id=f"lvm-{key}", kind=ASSET_KIND_MIDI, name=f"slot-{key}.mid", rel_path=f"midi/slot-{key}.mid",
                          sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
            asset._smf_bytes = data
            slot = SessionSlot(id=f"sl-{key}", track_id=rec["track_id"], scene=rec["scene"], kind="midi",
                               midi_asset_id=asset.id, length=int(length_t), loop=True, name="recorded")

            def apply(sess, asset=asset, slot=slot):
                a = copy.deepcopy(asset)
                a._smf_bytes = asset._smf_bytes
                sess.assets.append(a)
                sess.slots = _without_cell(sess.slots, slot) + [copy.deepcopy(slot)]

            def undo(sess, ids=(asset.id, slot.id)):
                sess.assets = [a for a in sess.assets if a.id != ids[0]]
                sess.slots = [x for x in sess.slots if x.id != ids[1]]
        rev = self.ctrl.execute_edit(Command("record_slot", apply, undo))
        if rec["kind"] == "audio":
            self.ctrl._notes_pending.append(rec["path"])
        try:                                             # the new clip plays from the next boundary
            self._cmd("launch", rec["track_id"], rec["scene"], rec["quant"] or -1.0, start=False)
        except LiveError:
            pass
        return {"committed": True, "slot_id": slot.id, "revision": rev, "q_start": q_start, "q_end": stop_at}

    # ---------------- controller / keyboard mapping ----------------
    def learn(self, action: str, track_id: Optional[str] = None, scene: int = -1) -> Dict[str, Any]:
        """The next note/CC/key that arrives is bound to ``action`` (an existing binding of that source is
        replaced: one source, one action)."""
        LiveMapping("key:x", action, track_id, scene)          # validates the action and ids
        self._learn = {"action": action, "track_id": track_id, "scene": int(scene)}
        return {"learning": self._learn}

    def _bind(self, source: str) -> Dict[str, Any]:
        spec, self._learn = self._learn, None
        m = LiveMapping(source, spec["action"], spec["track_id"], spec["scene"])
        old = copy.deepcopy(self._session().live_mappings)

        def apply(sess, m=m):
            sess.live_mappings = [x for x in sess.live_mappings if x.source != m.source] + [copy.deepcopy(m)]

        def undo(sess, old=old):
            sess.live_mappings = copy.deepcopy(old)
        self.ctrl.execute_edit(Command("live_map", apply, undo))
        return {"mapped": m.to_dict()}

    def _dispatch(self, source: str, pressed: bool) -> Optional[Dict[str, Any]]:
        if self._learn is not None and pressed:
            return self._bind(source)
        m = next((x for x in self._session().live_mappings if x.source == source), None)
        if m is None:
            return None
        if not pressed:
            if m.action == "launch" and m.track_id is not None:
                return self.release(m.track_id, m.scene)
            return None
        if m.action == "launch":
            return self.launch(m.track_id, m.scene)
        if m.action == "scene":
            return self.launch_scene(m.scene)
        if m.action == "stop":
            return self.stop(m.track_id)
        if m.action == "stop_all":
            return self.stop_all()
        if m.action == "back":
            return self.back_to_arrangement(m.track_id)
        if m.action == "panic":
            return self.panic()
        if m.action == "master_mute":
            return self.master_mute()
        if m.action == "record":
            if self._record is not None:
                return self.record_slot_stop()
            return self.record_slot(m.track_id, m.scene)
        return None

    def handle_midi(self, kind: int, channel: int, data1: int, data2: int) -> Optional[Dict[str, Any]]:
        """Controller input (note on/off, CC). Mapped sources trigger Live actions; others return None."""
        with self._lock:
            if kind in (0, 1):
                return self._dispatch(f"note:{channel}:{data1}", kind == 1 and data2 > 0)
            if kind == 2:
                return self._dispatch(f"cc:{channel}:{data1}", data2 >= 64)
            return None

    def handle_key(self, name: str, pressed: bool = True) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._dispatch(f"key:{name}", bool(pressed))

    def state(self) -> Dict[str, Any]:
        return self.poll()


def _replace_spans(s, spans: Dict[str, List[Tuple[int, int]]], loader):
    """Arrangement clips of the captured tracks that overlap the captured spans are cut around them (the part before
    and the part after stay; the captured clips replace the middle). Returns [(old clip id, [(kind, obj), ...])]."""
    from .render_plan import clip_frame_span, tick_to_frame
    from ..midi.smf import MidiTrack, StandardMidiFile, write_smf_bytes
    out = []
    for c in list(s.clips):
        rng = spans.get(c.track_id)
        if not rng:
            continue
        cs, ce = clip_frame_span(c, s)
        hits = [(a, b) for a, b in rng if a < ce and b > cs]
        if not hits:
            continue
        keep = [(cs, ce)]
        for a, b in sorted(hits):
            nxt = []
            for x, y in keep:
                if b <= x or a >= y:
                    nxt.append((x, y))
                    continue
                if x < a:
                    nxt.append((x, a))
                if b < y:
                    nxt.append((b, y))
            keep = nxt
        parts = []
        for n, (x, y) in enumerate(keep):
            key = f"{c.id}-cut{n}-{new_uuid()[:6]}"
            if c.kind == "audio" and c.take_id:
                take = next(t for t in s.takes if t.id == c.take_id)
                off, ln, total = x - cs, y - x, ce - cs
                start = (take.start_frame + total - (off + ln)) if c.reversed else (take.start_frame + off)
                nt = Take(id=f"tk-{key}", asset_id=take.asset_id, start_frame=int(start), length_frames=int(ln),
                          gain=take.gain, name=take.name)
                if c.timebase == "sample":
                    fi, fo = int(c.fade_in_ticks), int(c.fade_out_ticks)
                else:
                    fi = max(0, tick_to_frame(c.start_tick + c.fade_in_ticks, s) - cs)
                    fo = max(0, ce - tick_to_frame(c.start_tick + c.length_ticks - c.fade_out_ticks, s))
                nc = copy.deepcopy(c)
                nc.id, nc.take_id, nc.timebase, nc.start_tick, nc.length_ticks = f"cl-{key}", nt.id, "sample", x, ln
                nc.fade_in_ticks = min(fi, ln) if x == cs else 0
                nc.fade_out_ticks = min(fo, ln) if y == ce else 0
                parts += [("take", nt), ("clip", nc)]
            elif c.midi_asset_id:
                tm = s.tempo_map
                t_x = int(tm.seconds_to_tick(x / float(s.sample_rate)))
                t_y = int(tm.seconds_to_tick(y / float(s.sample_rate)))
                c_tick = int(c.start_tick) if c.timebase == "beat" else int(tm.seconds_to_tick(cs / float(s.sample_rate)))
                delta = t_x - c_tick
                nc = copy.deepcopy(c)
                nc.id, nc.timebase, nc.start_tick, nc.length_ticks = f"cl-{key}", "beat", t_x, max(1, t_y - t_x)
                if delta > 0:                        # the part after a captured span: shift the events
                    asset = next(a for a in s.assets if a.id == c.midi_asset_id)
                    smf = loader(asset)
                    if smf is None:
                        continue                     # unreadable MIDI: the original clip stays (nothing lost)
                    tracks = []
                    for mt in smf.tracks:
                        evs = [copy.copy(e) for e in mt.events if e.tick >= delta]
                        for e in evs:
                            e.tick -= delta
                        tracks.append(MidiTrack(mt.name, evs))
                    data = write_smf_bytes(StandardMidiFile(1, smf.division, tracks))
                    na = Asset(id=f"as-{key}", kind=ASSET_KIND_MIDI, name=f"{key}.mid", rel_path=f"midi/{key}.mid",
                               sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
                    na._smf_bytes = data
                    nc.midi_asset_id = na.id
                    parts.append(("asset", na))
                parts.append(("clip", nc))
        out.append((c.id, parts))
    return out
