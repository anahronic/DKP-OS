# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1-ENG (AT-03, AT-04, AT-10, AT-14, AT-20, AS3-05, AS7-07): native engine at every supported rate and block size,
transport loop, clip operations, deterministic render after save/reopen of a project with routing, automation,
devices and instruments, MIDI panic and seek."""
import hashlib
import math
import os

import numpy as np
import pytest

from dkpas.domain.model import (Asset, AutomationLane, AutomationPoint, Clip, DeviceState, RenderSpec, Route,
                                Session, Take, Track, TRACK_AUDIO, TRACK_AUX, TRACK_INSTRUMENT, TRACK_MASTER)
from dkpas.formats import AudioData, load_session, save_session, write_audio
from dkpas.native_bridge import (MIDI_CC, MIDI_NOTE_ON, AssetCache, NativeEngine, NativeGraph,
                                 compile_session_to_native_graph, is_available)
from dkpas.native_params import P

from .r1_util import SR, render_graph, sine, tone_amp

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
LAW = math.cos(math.pi / 4)


@pytest.mark.parametrize("sr", [44100, 48000, 88200, 96000])
def test_every_rate_and_block_size_places_the_impulse_exactly(sr):
    frames = sr // 2 + 37                                              # a final partial block every time
    imp = np.zeros(frames, np.float32)
    imp[12345] = 0.75

    def build(g, assets):
        g.add_node("c", "clips", "", "master")
        g.add_clip("c", assets.get("i", imp, sr), 0, 0, frames)
    ref = None
    for bs in (32, 64, 128, 256, 512, 1024, 2048):
        y = render_graph(build, frames, sr=sr, block=bs)
        assert y.shape == (frames, 2)
        nz = np.flatnonzero(np.abs(y[:, 0]) > 0)
        assert list(nz) == [12345] and y[12345, 0] == pytest.approx(0.75, abs=1e-7), (sr, bs)
        if ref is not None:
            assert np.array_equal(y, ref)
        ref = y


def test_transport_loop_wraps_at_the_exact_sample_and_keeps_tails():
    imp = np.zeros(SR, np.float32)
    imp[100] = 1.0

    def build(g, assets):
        g.add_node("c", "clips", "", "dly")
        g.add_clip("c", assets.get("i", imp, SR), 0, 0, SR)
        g.add_node("d", "fx.delay", "dly", "master")
        for k, v in {P.DLY_TIME_MS: 10.0, P.DLY_FEEDBACK: 0.0, P.DLY_MIX: 1.0}.items():
            g.node_param("d", k, v)
    wraps = {}

    def hook(eng):
        eng.set_loop(0, 5000, True)                                    # loop [0, 5000)
        wraps["eng"] = eng
    y = render_graph(build, 12000, block=256, engine_hook=hook)[:, 0]
    # the impulse at 100 comes back every 5000 samples; its 10 ms echo (480) too
    for k in range(3):
        assert abs(y[k * 5000 + 100 + 480] - 1.0) < 1e-6
    assert np.count_nonzero(np.abs(y) > 0.5) == 3


def _project(tmp_path):
    """A project with routing, automation, a native synth with MIDI, a sampler, effects and a master limiter."""
    from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_file
    bundle = str(tmp_path / "r1.dkpas")
    os.makedirs(os.path.join(bundle, "assets"), exist_ok=True)
    s = Session(id="r1p", name="R1", sample_rate=SR, render_spec=RenderSpec(sample_rate=SR, channels=2))

    def audio(aid, sig):
        rel = f"assets/{aid}.wav"
        write_audio(os.path.join(bundle, rel), AudioData(sig.reshape(1, -1), SR, 1, len(sig)), bit_depth=32,
                    format="WAV", overwrite=True)
        raw = open(os.path.join(bundle, rel), "rb").read()
        s.assets.append(Asset(id=aid, kind="audio", name=aid, rel_path=rel, sha256=hashlib.sha256(raw).hexdigest(),
                              size_bytes=len(raw), sample_rate=SR, channels=1, frames=len(sig), bit_depth=32))
    audio("a1", sine(220, SR, 0.4))
    audio("smp", sine(1000, SR // 2, 0.6))
    mf = StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=[MidiEvent(0, "note_on", 0, 60, 100),
                                                     MidiEvent(960, "note_off", 0, 60, 0),
                                                     MidiEvent(480, "note_on", 0, 67, 90),
                                                     MidiEvent(1440, "note_off", 0, 67, 0)])])
    mrel = "assets/m.mid"
    write_smf_file(mf, os.path.join(bundle, mrel))
    raw = open(os.path.join(bundle, mrel), "rb").read()
    s.assets.append(Asset(id="mid", kind="midi", name="m", rel_path=mrel, sha256=hashlib.sha256(raw).hexdigest(),
                          size_bytes=len(raw)))
    s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER,
                      devices=[DeviceState(id="lim", device_type="native:FX-04", name="L", params={"ceiling": -1.0})]),
                Track(id="aud", name="A", kind=TRACK_AUDIO, pan=-0.3,
                      devices=[DeviceState(id="eq", device_type="native:FX-02", name="EQ", params={"band2_gain": 3.0})],
                      automation=[AutomationLane("volume", [AutomationPoint(0, -6.0), AutomationPoint(1920, 0.0)])]),
                Track(id="syn", name="S", kind=TRACK_INSTRUMENT, instrument_device_id="sub",
                      devices=[DeviceState(id="sub", device_type="instrument:INST-SUB", name="Sub",
                                           params={"filter_cutoff": 2500.0, "master_db": -8.0})]),
                Track(id="smp", name="Smp", kind=TRACK_INSTRUMENT, instrument_device_id="sp",
                      devices=[DeviceState(id="sp", device_type="instrument:INST-SMP", name="Sampler",
                                           params={"master_db": -6.0},
                                           samples=[{"slot": 0, "asset_id": "smp", "root": 60}])]),
                Track(id="ret", name="R", kind=TRACK_AUX,
                      devices=[DeviceState(id="rv", device_type="native:FX-07", name="Verb", params={"decay": 0.6})])]
    s.takes = [Take(id="k1", asset_id="a1", start_frame=0, length_frames=SR)]
    s.clips = [Clip(id="c1", track_id="aud", start_tick=0, length_ticks=SR, timebase="sample", kind="audio",
                    take_id="k1", fade_in_ticks=480, fade_out_ticks=4800),
               Clip(id="c2", track_id="syn", start_tick=0, length_ticks=1920, kind="midi", midi_asset_id="mid"),
               Clip(id="c3", track_id="smp", start_tick=960, length_ticks=1920, kind="midi", midi_asset_id="mid")]
    s.routes = [Route(id="s1", src_track_id="aud", dst_track_id="ret", kind="post_fader", gain=0.5),
                Route(id="s2", src_track_id="syn", dst_track_id="ret", kind="pre_fader", gain=0.3)]
    s.track("aud").sends = ["s1"]
    save_session(bundle, s, overwrite=True)
    return bundle, s


def _render(session, bundle, frames=2 * SR, block=256):
    from dkpas.application.project_store import load_asset
    loader = lambda a: load_asset(bundle, a)                         # noqa: E731
    g = compile_session_to_native_graph(session, loader, block_size=block)
    lat = g.latency_frames
    eng = NativeEngine(SR, 2, block)
    try:
        eng.open()
        assert eng.set_graph(g) == 0
        out, need = [], frames + lat
        while need > 0:
            n = min(block, need)
            out.append(eng.process_block(n).reshape(-1, 2).copy())
            need -= n
        return np.concatenate(out)[lat:lat + frames]
    finally:
        eng.shutdown()


def test_save_reopen_renders_identically_with_routing_automation_devices_and_instruments(tmp_path):
    bundle, s = _project(tmp_path)
    a = _render(s, bundle)
    reopened = load_session(bundle)[0]                                # (session, manifest)
    assert reopened.to_dict() == s.to_dict()                          # canonical content equivalent
    b = _render(reopened, bundle)
    c = _render(reopened, bundle, block=1000)
    assert np.max(np.abs(a - b)) == 0.0 and np.max(np.abs(a - c)) <= 1e-6
    assert np.all(np.isfinite(a)) and np.sqrt(np.mean(a ** 2)) > 0.01
    assert np.max(np.abs(a)) <= 10 ** (-1 / 20) + 1e-6                 # master limiter
    # every source is audible: audio 220 Hz, synth C4/G4, sampler (1 kHz sample transposed G4 -> 1.5 kHz)
    assert tone_amp(a[SR // 2:SR, 0], 220) > 0.05
    assert tone_amp(a[2400:SR // 2, 0], 261.63) > 0.005
    assert tone_amp(a[SR // 2 + SR // 4:SR + SR // 4, 0], 1000 * 2 ** (7 / 12)) > 0.005


def test_clip_operations_offset_fades_reverse_gain_pan():
    ramp = np.linspace(0.0, 1.0, 10000).astype(np.float32)

    def build(g, assets):
        g.add_node("c", "clips", "", "master")
        h = assets.get("r", ramp, SR)
        g.add_clip("c", h, 1000, 2000, 4000, gain=0.5, pan=-1.0)                     # source offset, gain, pan
        g.add_clip("c", h, 6000, 0, 1000, reverse=True)                                # reversed
        g.add_clip("c", h, 8000, 9000, 1000, fade_in=500, fade_out=200)               # fades
    y = render_graph(build, 10000)
    assert abs(y[1000, 0] - 0.5 * ramp[2000] * 1.0) < 1e-6 and y[1000, 1] == 0.0     # hard left
    assert abs(y[4999, 0] - 0.5 * ramp[5999]) < 1e-6 and y[5000, 0] == 0.0
    assert abs(y[6000, 0] - ramp[999]) < 1e-6 and abs(y[6999, 0] - ramp[0]) < 1e-6
    assert abs(y[8000, 0]) < 1e-7 and abs(y[8250, 0] - ramp[9250] * 0.5) < 1e-6     # fade-in from 0
    assert abs(y[8999, 0] - ramp[9999] * (1 / 200)) < 1e-6                          # fade-out to the last sample


def test_midi_panic_and_seek_release_held_notes():
    env = {P.SYN_OSC1_WAVE: 0, P.SYN_A: 0.0, P.SYN_D: 0.0, P.SYN_S: 1.0, P.SYN_R: 0.02, P.SYN_LEVEL_DB: 0.0,
           P.SYN_OSC2_MIX: 0.0, P.SYN_CUTOFF: 20000, P.SYN_FENV: 0}

    def build(g, assets):
        g.add_node("i", "synth", "", "master")
        for k, v in env.items():
            g.node_param("i", k, v)
        g.add_midi64("i", [0, SR // 4], [MIDI_NOTE_ON, MIDI_CC], [0, 0], [69, 123], [100, 0])   # all notes off
    y = render_graph(build, SR)[:, 0]
    assert np.max(np.abs(y[1000:SR // 4])) > 0.5 and np.max(np.abs(y[SR // 4 + 2000:])) == 0.0
    # seek while a note is held: the instrument releases (no stuck note); live MIDI reaches the target node
    a = AssetCache()
    g = NativeGraph(SR, 2)
    g.add_node("i", "synth", "", "master")
    for k, v in env.items():
        g.node_param("i", k, v)
    g.prepare()
    eng = NativeEngine(SR, 2, 256)
    try:
        eng.open(); eng.set_graph(g)
        eng.set_midi_target("i")
        assert eng.send_midi([(MIDI_NOTE_ON, 0, 69, 100)])
        x = np.concatenate([eng.process_block(256) for _ in range(40)]).reshape(-1, 2)
        assert np.max(np.abs(x[1000:, 0])) > 0.5                       # held live note
        eng.seek(0)
        z = np.concatenate([eng.process_block(256) for _ in range(40)]).reshape(-1, 2)
        assert np.max(np.abs(z[2000:, 0])) == 0.0                      # seek released it
    finally:
        eng.shutdown()
        a.clear()
