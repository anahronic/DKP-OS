# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage E (AT-21, AS6-07, AS7-17, D11): Live session through the product's controller — quantised launch of
clips and scenes at the exact sample, capture of the performance into the arrangement (the arrangement then renders
the same audio as the live performance), scene tempo committed to the project, launch modes, controller/keyboard
mappings, recording into empty slots, persistence. The engine is driven block by block (offline path of the same
engine and graph), so every sample can be checked."""
import hashlib
import math

import numpy as np
import pytest

from dkpas.application.live_service import EngineTempo, LiveError
from dkpas.application.session_compiler import _midi_events, topology_key
from dkpas.application.studio_controller import DeviceConfig, DEV_DUPLEX, StudioController
from dkpas.domain.model import (ASSET_KIND_MIDI, Asset, Clip, LiveMapping, RenderSpec, Scene, Session, SessionSlot,
                                Take, Track, TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER)
from dkpas.formats import AudioData
from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile
from dkpas.native_bridge import NativeEngine, compile_session_to_native_graph, is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
SR = 48000
BAR = 96000                 # 4/4 at 120 bpm
BEAT = 24000


class LiveProj:
    def __init__(self):
        self.s = Session(id="lv", name="Live", sample_rate=SR, render_spec=RenderSpec(sample_rate=SR, channels=2))
        self.s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER)]
        self.mem = {}

    def track(self, tid, kind=TRACK_AUDIO, **kw):
        self.s.tracks.append(Track(id=tid, name=tid, kind=kind, **kw))

    def audio(self, aid, sig):
        sig = np.atleast_2d(np.asarray(sig, np.float32))
        if sig.shape[0] == 1:
            sig = np.vstack([sig, sig * 0.5])
        self.mem[aid] = AudioData(sig, SR, 2, sig.shape[1])
        self.s.assets.append(Asset(id=aid, kind="audio", name=aid, rel_path=f"assets/{aid}.wav",
                                   sha256=hashlib.sha256(aid.encode()).hexdigest(), size_bytes=1, sample_rate=SR,
                                   channels=2, frames=sig.shape[1]))
        self.s.takes.append(Take(id=f"k_{aid}", asset_id=aid, start_frame=0, length_frames=sig.shape[1]))
        return f"k_{aid}"

    def midi(self, aid, notes, length_ticks):
        """notes: (tick, length, key, velocity)"""
        evs = []
        for t, ln, k, v in notes:
            evs.append(MidiEvent(t, "note_on", 0, k, v))
            if ln is not None:
                evs.append(MidiEvent(t + ln, "note_off", 0, k, 0))
        evs.append(MidiEvent(length_ticks, "eot"))
        tr = MidiTrack(name="m", events=evs)
        tr.sort()
        self.mem[aid] = StandardMidiFile(1, 960, [tr])
        self.s.assets.append(Asset(id=aid, kind=ASSET_KIND_MIDI, name=aid, rel_path=f"midi/{aid}.mid",
                                   sha256=hashlib.sha256(aid.encode()).hexdigest(), size_bytes=1))
        return aid

    def slot(self, tid, scene, **kw):
        sl = SessionSlot(id=f"s_{tid}_{scene}", track_id=tid, scene=scene, **kw)
        self.s.slots.append(sl)
        return sl

    def loader(self, a):
        if a.id in self.mem:
            return self.mem[a.id]
        from dkpas.application.project_store import load_asset
        return load_asset(self.root, a)

    def controller(self, root=None):
        self.root = root
        ctrl = StudioController(session=self.s, project_root=root, asset_loader=self.loader)
        return ctrl


def ramp(n, k=1.0):
    return (k * (np.arange(n) + 1) / n).astype(np.float32)


def start(ctrl):
    eng = ctrl._ensure_engine()
    assert ctrl._push_revision()
    eng.start()
    return eng


def run(ctrl, eng, until, out):
    while eng.position < until:
        out.append(eng.process_block(256).reshape(-1, 2).copy())
        ctrl.status()
        ctrl.live.poll()


def render_arrangement(s, loader, frames):
    g = compile_session_to_native_graph(s, loader, block_size=256)
    eng = NativeEngine(SR, 2, 256)
    try:
        eng.open()
        assert eng.set_graph(g) == 0
        out, done = [], 0
        while done < frames:
            out.append(eng.process_block(256).reshape(-1, 2).copy())
            done += 256
        return np.concatenate(out)[:frames]
    finally:
        if not g.transferred:
            g.destroy()
        eng.shutdown()


def test_scene_launch_starts_every_track_on_the_bar_sample():
    p = LiveProj()
    p.track("a"); p.track("b")
    p.slot("a", 0, take_id=p.audio("ra", ramp(30000)))
    p.slot("b", 0, take_id=p.audio("dc", np.full(48000, 0.5)))
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 1024, y)
    r = ctrl.live.launch_scene(0)
    assert r["quantization"] == -1.0
    run(ctrl, eng, BAR + 4096, y)
    y = np.concatenate(y)
    st = ctrl.live.poll()["tracks"] or ctrl.live.tracks
    assert ctrl.live.tracks["a"]["started_at"] == BAR and ctrl.live.tracks["b"]["started_at"] == BAR
    assert np.all(y[:BAR] == 0.0) and abs(y[BAR, 0]) > 0.0
    assert ctrl.live.tracks["a"]["playing"] == 0 and ctrl.live.tracks["a"]["owns"]
    ctrl.shutdown()


def test_captured_performance_renders_exactly_like_the_live_performance():
    p = LiveProj()
    p.track("a"); p.track("b", gain_db=-3.0)
    p.slot("a", 0, take_id=p.audio("r1", ramp(30000)), gain=0.9)
    p.slot("a", 1, take_id=p.audio("r2", ramp(20000, -0.7)), loop=False, fade_out=480, fade_in=64)
    p.slot("b", 0, take_id=p.audio("r3", np.sin(np.arange(40000) / 37.0)), start=5000, loop_start=2000,
           loop_end=25000, reversed=True, gain=0.8, pan=0.3)
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 1024, y)
    ctrl.live.capture_start()
    ctrl.live.launch_scene(0)
    run(ctrl, eng, 100000, y)
    ctrl.live.launch("a", 1)                                   # one-shot at bar 3, ends by itself
    run(ctrl, eng, 200000, y)
    ctrl.live.stop("b", "1/4")
    run(ctrl, eng, 230000, y)
    ctrl.live.launch("a", 0, "none")                           # immediate
    run(ctrl, eng, 260000, y)
    res = ctrl.live.capture_stop()
    end = int(eng.position)
    y = np.concatenate(y)[:end]
    assert res["clips"] >= 4 and set(res["tracks"]) == {"a", "b"}
    starts = sorted((c.track_id, c.start_tick) for c in p.s.clips)
    assert ("a", BAR) in starts and ("b", BAR) in starts and ("a", 2 * BAR) in starts
    # the arrangement alone (fresh engine, no session state) reproduces the performance sample for sample
    z = render_arrangement(p.s, p.loader, end)
    assert np.max(np.abs(z - y)) < 1e-6, float(np.max(np.abs(z - y)))
    assert np.max(np.abs(y[BAR:BAR + 1000])) > 0.01
    ctrl.shutdown()


def test_captured_midi_clip_keeps_the_note_timing():
    p = LiveProj()
    p.track("m", TRACK_INSTRUMENT)
    aid = p.midi("mm", [(0, 480, 60, 100), (960, 480, 64, 90), (2400, None, 67, 110)], 3840)
    p.slot("m", 0, kind="midi", midi_asset_id=aid, length=3840, loop=True, loop_start=960, loop_end=3840)
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 2048, y)
    ctrl.live.capture_start()
    ctrl.live.launch("m", 0)
    run(ctrl, eng, 3 * BAR + 30000, y)
    ctrl.live.stop("m", "none")
    run(ctrl, eng, 3 * BAR + 40000, y)
    ctrl.live.capture_stop()
    clips = [c for c in p.s.clips if c.track_id == "m"]
    assert len(clips) == 1 and clips[0].kind == "midi"
    samples, kinds, _c, d1, _d2 = _midi_events(p.s, clips, ctrl.loader())
    ons = [(s, k) for s, kd, k in zip(samples, kinds, d1) if kd == 1]
    tempo = EngineTempo(p.s)
    # expected: first pass from beat 4 (bar 2) at beats 0, 1, 2.5; then loop [1, 4) every 3 beats
    exp, b = [], 4.0
    exp += [(tempo.sample_at(b + 0.0), 60), (tempo.sample_at(b + 1.0), 64), (tempo.sample_at(b + 2.5), 67)]
    k = 0
    while True:
        ps = 4.0 + 4.0 + 3.0 * k
        for off, key in ((0.0, 64), (1.5, 67)):
            smp = tempo.sample_at(ps + off)
            if smp < 3 * BAR + 30000:
                exp.append((smp, key))
        if tempo.sample_at(ps) > 3 * BAR + 30000:
            break
        k += 1
    exp = sorted(x for x in exp if x[0] < 3 * BAR + 30000)
    assert sorted(ons) == exp
    # every note that sounded was released in the clip (the stop and the loop wraps end held notes)
    offs = sum(1 for kd in kinds if kd == 0)
    assert offs >= len(ons)
    ctrl.shutdown()


def test_scene_tempo_is_heard_at_the_boundary_and_committed_to_the_project():
    p = LiveProj()
    p.track("a")
    p.s.scenes = [Scene("s0", "A"), Scene("s1", "B", tempo=90.0)]
    p.slot("a", 0, take_id=p.audio("dc", np.full(48000, 0.25)))
    p.slot("a", 1, take_id=p.audio("dc2", np.full(48000, 0.5)))
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 1024, y)
    ctrl.live.launch_scene(1)
    run(ctrl, eng, BAR + 4096, y)
    ev = [e for e in ctrl.live.recent if e["kind"] == "tempo"]
    assert ev and ev[0]["sample"] == BAR and ev[0]["beat"] == 90.0
    tm = p.s.tempo_map
    assert [(e.tick, e.bpm) for e in tm.events] == [(0, 120.0), (4 * 960, 90.0)]
    ctrl.live.launch_scene(0)                                  # next bar at 90 bpm: 4 beats of 32000 samples
    run(ctrl, eng, BAR + 140000, y)
    st = ctrl.live.tracks["a"]
    assert st["playing"] == 0 and st["started_at"] == BAR + 4 * 32000
    ctrl.shutdown()


def test_launch_modes_and_controller_and_keyboard_mappings():
    p = LiveProj()
    p.track("a"); p.track("b")
    p.slot("a", 0, take_id=p.audio("dc", np.full(48000, 0.25)), launch_mode="gate", quantization="none")
    p.slot("b", 0, take_id=p.audio("dc2", np.full(48000, 0.5)), launch_mode="toggle", quantization="1/4")
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 1024, y)
    ctrl.live.learn("launch", "a", 0)
    assert ctrl.live.handle_midi(1, 0, 36, 100)["mapped"]["source"] == "note:0:36"
    ctrl.live.learn("launch", "b", 0)
    ctrl.live.handle_key("q", True)
    ctrl.live.learn("stop_all")
    ctrl.live.handle_midi(2, 0, 20, 127)
    assert {m.source for m in p.s.live_mappings} == {"note:0:36", "key:q", "cc:0:20"}
    # gate: note on plays (immediate), note off stops
    ctrl.live.handle_midi(1, 0, 36, 100)
    run(ctrl, eng, 10240, y)
    assert ctrl.live.tracks["a"]["playing"] == 0
    ctrl.live.handle_midi(0, 0, 36, 0)
    run(ctrl, eng, 12288, y)
    assert ctrl.live.tracks["a"]["playing"] is None
    # toggle: first press launches on the next beat, second press stops
    ctrl.live.handle_key("q", True)
    run(ctrl, eng, 2 * BEAT + 512, y)
    assert ctrl.live.tracks["b"]["playing"] == 0 and ctrl.live.tracks["b"]["started_at"] == BEAT
    ctrl.live.handle_key("q", True)
    run(ctrl, eng, 3 * BEAT + 512, y)
    assert ctrl.live.tracks["b"]["playing"] is None
    # CC >= 64 -> stop all; unmapped input is ignored
    assert ctrl.live.handle_midi(1, 0, 99, 100) is None
    ctrl.live.handle_midi(2, 0, 20, 127)
    ctrl.shutdown()


def test_back_to_arrangement_and_panic():
    p = LiveProj()
    p.track("a")
    tk = p.audio("arr", np.full(400000, 0.25))
    p.s.clips.append(Clip(id="c1", track_id="a", start_tick=0, length_ticks=400000, timebase="sample", kind="audio",
                          take_id=tk))
    p.slot("a", 0, take_id=p.audio("dc", np.full(48000, 0.5)))
    p.slot("a", 1, take_id=p.audio("dc2", np.full(48000, 0.75)))
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 2048, y)
    ref = np.concatenate(y)[1000, 0]
    ctrl.live.launch("a", 0)
    run(ctrl, eng, BAR + 4096, y)
    y2 = np.concatenate(y)
    assert abs(y2[BAR + 1000, 0] / ref - 2.0) < 1e-6           # only the slot (0.5), the arrangement (0.25) is silent
    ctrl.live.back_to_arrangement()
    run(ctrl, eng, BAR + 20000, y)
    y3 = np.concatenate(y)
    assert abs(y3[BAR + 19000, 0] - ref) < 1e-7                # arrangement again
    ctrl.live.launch("a", 1, "4 bars")                           # queued far ahead
    run(ctrl, eng, BAR + 30000, y)
    ctrl.live.panic()
    run(ctrl, eng, 5 * BAR, y)
    assert ctrl.live.tracks["a"]["playing"] is None
    assert any(e["kind"] == "cancelled" for e in ctrl.live.recent)
    ctrl.shutdown()


def test_record_into_empty_slots_midi_and_audio(tmp_path):
    p = LiveProj()
    p.track("m", TRACK_INSTRUMENT)
    p.track("a")
    ctrl = p.controller(str(tmp_path))
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 1024, y)
    r = ctrl.live.record_slot("m", 2)
    assert r["starts_at"] == BAR
    run(ctrl, eng, BAR + 512, y)
    eng.send_midi([(1, 0, 60, 100)], "t:m:inst")               # played into the instrument while recording
    run(ctrl, eng, BAR + 24576, y)
    eng.send_midi([(0, 0, 60, 0)], "t:m:inst")
    run(ctrl, eng, BAR + 30000, y)
    stop = ctrl.live.record_slot_stop()
    assert stop["stops_at"] == 2 * BAR
    run(ctrl, eng, 2 * BAR + 2048, y)
    sl = ctrl.live.slot("m", 2)
    assert sl is not None and sl.kind == "midi" and sl.length == 4 * 960
    smf = ctrl.loader()(next(a for a in p.s.assets if a.id == sl.midi_asset_id))
    notes = [(e.tick, e.kind, e.data1) for e in smf.tracks[0].events if e.kind in ("note_on", "note_off")]
    assert notes[0] == (20, "note_on", 60) and notes[1][1] == "note_off" and abs(notes[1][0] - 983) <= 1  # 512 / 24576 samples, 25 per tick
    run(ctrl, eng, 3 * BAR + 2048, y)
    assert ctrl.live.tracks["m"]["playing"] == 2                # the new clip plays from the next bar
    # audio: the engine input (a constant 0.3 here) is recorded between the boundaries, the transport keeps going
    eng._in_buf[:] = 0.3
    eng._device_config = DeviceConfig.test("fakeA", DEV_DUPLEX)   # harness: offline engine stands for a duplex device
    r = ctrl.live.record_slot("a", 0, "1 bar")
    run(ctrl, eng, r["starts_at"] + 1000, y)
    ctrl.live.record_slot_stop()
    run(ctrl, eng, r["starts_at"] + BAR + 2048, y)
    sl = ctrl.live.slot("a", 0)
    assert sl is not None and sl.kind == "audio" and sl.length == BAR
    take = next(t for t in p.s.takes if t.id == sl.take_id)
    data = ctrl.loader()(next(a for a in p.s.assets if a.id == take.asset_id))
    seg = data.samples[0, take.start_frame:take.start_frame + take.length_frames]
    assert len(seg) == BAR and np.allclose(seg, 0.3, atol=1e-6)      # 24-bit file
    ctrl.shutdown()


def test_grid_persists_and_only_slot_contents_change_the_graph():
    p = LiveProj()
    p.track("a")
    p.s.scenes = [Scene("s0", "A", tempo=100.0)]
    sl = p.slot("a", 0, take_id=p.audio("dc", np.full(1000, 0.5)), follow_action="next", follow_after=4.0)
    p.s.live_mappings.append(LiveMapping("note:9:36", "scene", None, 0))
    p.s.launch_quantization = "2 bars"
    s2 = Session.from_dict(p.s.to_dict())
    assert s2.slots[0].to_dict() == sl.to_dict() and s2.scenes[0].tempo == 100.0
    assert s2.live_mappings[0].source == "note:9:36" and s2.launch_quantization == "2 bars"
    k0 = topology_key(p.s)
    p.s.slots[0].launch_mode = "toggle"; p.s.launch_quantization = "1/4"
    assert topology_key(p.s) == k0                            # launch behaviour is not part of the graph
    p.s.slots[0].gain = 0.5
    assert topology_key(p.s) != k0                            # slot content is
    with pytest.raises(ValueError):
        SessionSlot(id="x", track_id="a", scene=0, kind="audio")          # an audio slot needs a take
    with pytest.raises(ValueError):
        p.s.slots.append(SessionSlot(id="dup", track_id="a", scene=0, take_id="k_dc"))
        Session.from_dict(p.s.to_dict())                                  # one clip per grid cell


def test_unknown_slot_and_bad_quantization_are_refused():
    p = LiveProj()
    p.track("a")
    ctrl = p.controller()
    with pytest.raises(LiveError):
        ctrl.live.launch("a", 3)
    with pytest.raises(LiveError):
        ctrl.live.launch_scene(0, "3 bars")
    ctrl.shutdown()


def test_live_tempo_is_performance_not_an_undo_step_and_survives_undo():
    """Soak finding: live tempo changes as undo steps made every kept snapshot grow (memory rising for the whole
    performance). Now they are kept in the project and in every snapshot, and are not undo steps."""
    p = LiveProj()
    p.track("a")
    p.slot("a", 0, take_id=p.audio("dc", np.full(48000, 0.25)))
    ctrl = p.controller()
    eng = start(ctrl)
    y = []
    run(ctrl, eng, 1024, y)
    ctrl.set_gain("a", -3.0)                                   # an ordinary edit before the performance
    depth = ctrl.stack.depth()
    for k, bpm in enumerate((100.0, 110.0, 130.0)):
        ctrl.live.set_tempo(bpm, "1 bar")
        run(ctrl, eng, (k + 1) * 2 * BAR + 4096, y)
    assert ctrl.stack.depth() == depth                          # no undo steps from the performance
    events = [(e.tick, e.bpm) for e in p.s.tempo_map.events]
    assert [b for _t, b in events] == [120.0, 100.0, 110.0, 130.0]
    snap = ctrl.stack._undo[-1]
    assert snap.tempo_map.events[-1] is p.s.tempo_map.events[-1]  # shared, not copied per snapshot
    ctrl.undo()                                                  # undo the gain edit: the tempo history stays
    assert [(e.tick, e.bpm) for e in p.s.tempo_map.events] == events and p.s.track("a").gain_db == 0.0
    ctrl.shutdown()


def test_a_live_tempo_change_survives_a_graph_compiled_before_it_was_committed():
    """60-minute soak finding: two live tempo changes T1, T2; the project receives T1 and the engine gets a graph
    compiled with T1 only, adopted AFTER the commit command reached the engine. Clearing the engine's list of live
    changes on commit lost T2 in that graph (launches then landed off the grid that was heard). A live change is
    now released only when an adopted graph holds it: T2 is re-applied and the launch lands on the grid of both."""
    from dkpas.domain.model import TempoEvent
    p = LiveProj()
    p.track("a")
    p.slot("a", 0, take_id=p.audio("dc", np.full(48000, 0.25)))
    ctrl = p.controller()
    eng = start(ctrl)

    def blocks(n):
        for _ in range(n):
            eng.process_block(256)
    blocks(4)
    eng.live_command("tempo", quant=0.0, bpm=90.0)
    blocks(4)
    eng.live_command("tempo", quant=0.0, bpm=150.0)
    blocks(4)
    tempo = [e for e in eng.live_events() if e["kind"] == "tempo"]
    assert [e["beat"] for e in tempo] == [90.0, 150.0]
    s1, s2 = tempo[0]["sample"], tempo[1]["sample"]
    eng.live_command("tempo_commit")                       # the commit reaches the engine first ...
    blocks(1)
    sig = p.s.tempo_map.events[0].signature
    t1 = int(round(EngineTempo(p.s).beat_at(s1) * p.s.ppq))
    p.s.tempo_map.events = [p.s.tempo_map.events[0], TempoEvent(t1, 90.0, sig)]
    assert ctrl._push_revision()                            # ... then a graph compiled with T1 only
    blocks(2)
    both = Session.from_dict(p.s.to_dict())
    t2 = int(round(EngineTempo(both).beat_at(s2) * both.ppq))
    both.tempo_map.events.append(TempoEvent(t2, 150.0, sig))
    pos = eng.position
    eng.live_command("launch", "a", 0, quant=1.0)
    blocks(200)
    started = [e for e in eng.live_events() if e["kind"] == "started"]
    assert started
    want = EngineTempo(both).next_boundary(pos, 1.0)
    assert abs(started[0]["sample"] - want) <= 1, (started[0]["sample"], want)
    without_t2 = EngineTempo(p.s).next_boundary(pos, 1.0)
    assert abs(without_t2 - want) > 100                     # the check can tell the two grids apart
    ctrl.shutdown()
