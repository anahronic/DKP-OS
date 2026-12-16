# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage C (AS7-07, AS6-04, AT-09, AT-15, AT-20, AS3-02/04, AS4-06): project routing compiled into the native
graph — post/pre-fader sends, returns, groups, buses, sidechain, parallel chains, PDC at every merge, solo/mute,
routing cycles, sample-accurate automation of volume/pan/mute/sends/devices, playback = export (block-size
independent). Expected values are computed from the routing, not taken from the engine."""
import hashlib
import math

import numpy as np
import pytest

from dkpas.application.session_compiler import CompileError, mix_params, topology_key
from dkpas.domain.model import (Asset, AutomationLane, AutomationPoint, Clip, DeviceState, RenderSpec, Route,
                                Session, Take, Track, TRACK_AUDIO, TRACK_AUX, TRACK_GROUP, TRACK_MASTER)
from dkpas.formats import AudioData
from dkpas.native_bridge import NativeEngine, compile_session_to_native_graph, is_available

from .r1_util import SR, sine, tone_amp

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
LAW = math.cos(math.pi / 4)          # track pan law at centre (-3 dB)


class Proj:
    """A small session built in memory with an asset loader (no files)."""

    def __init__(self):
        self.s = Session(id="r1", name="R1", sample_rate=SR, render_spec=RenderSpec(sample_rate=SR, channels=2))
        self.s.tracks = [Track(id="master", name="M", kind=TRACK_MASTER)]
        self.audio = {}

    def track(self, tid, kind=TRACK_AUDIO, **kw):
        t = Track(id=tid, name=tid, kind=kind, **kw)
        self.s.tracks.append(t)
        return t

    def clip(self, tid, sig, at=0):
        aid = f"a_{tid}_{len(self.audio)}"
        sig = np.atleast_2d(np.asarray(sig, np.float32))
        self.audio[aid] = AudioData(sig, SR, sig.shape[0], sig.shape[1])
        self.s.assets.append(Asset(id=aid, kind="audio", name=aid, rel_path=f"assets/{aid}.wav", sha256=hashlib.sha256(aid.encode()).hexdigest(),
                                   size_bytes=1, sample_rate=SR, channels=sig.shape[0], frames=sig.shape[1]))
        self.s.takes.append(Take(id=f"k_{aid}", asset_id=aid, start_frame=0, length_frames=sig.shape[1]))
        self.s.clips.append(Clip(id=f"c_{aid}", track_id=tid, start_tick=at, length_ticks=sig.shape[1],
                                 timebase="sample", kind="audio", take_id=f"k_{aid}"))

    def route(self, rid, src, dst, kind, gain=1.0):
        self.s.routes.append(Route(id=rid, src_track_id=src, dst_track_id=dst, kind=kind, gain=gain))

    def render(self, frames, block=256):
        g = compile_session_to_native_graph(self.s, lambda a: self.audio[a.id], block_size=block)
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
            return np.concatenate(out)[lat:lat + frames]               # latency-compensated, as the export
        finally:
            if not g.transferred:
                g.destroy()
            eng.shutdown()


def test_post_fader_send_to_a_return_adds_the_wet_path_once():
    p = Proj()
    p.track("a"); p.track("ret", TRACK_AUX)
    p.clip("a", sine(440, SR, 0.5))
    p.route("s1", "a", "ret", "post_fader", 0.5)
    y = p.render(SR)
    expect = 0.5 * LAW + 0.5 * LAW * 0.5 * LAW                       # dry + send(post) through the return fader
    assert abs(tone_amp(y[4800:, 0], 440) - expect) < 1e-4


def test_pre_fader_send_ignores_the_fader_post_fader_follows_it():
    for kind, expect in (("pre_fader", 0.5 * 0.5 * LAW), ("post_fader", 0.0)):
        p = Proj()
        p.track("a", gain_db=-200.0); p.track("ret", TRACK_AUX)
        p.clip("a", sine(440, SR, 0.5))
        p.route("s1", "a", "ret", kind, 0.5)
        y = p.render(SR // 2)
        assert abs(tone_amp(y[4800:, 0], 440) - expect) < 1e-4, kind


def test_group_bus_sums_its_children_once_and_its_fader_and_mute_apply():
    p = Proj()
    p.track("g", TRACK_GROUP, gain_db=-6.0)
    p.track("a", parent_track_id="g"); p.track("b", parent_track_id="g")
    p.clip("a", sine(440, SR, 0.4)); p.clip("b", sine(660, SR, 0.2))
    y = p.render(SR // 2)
    gg = 10 ** (-6 / 20) * LAW
    assert abs(tone_amp(y[4800:, 0], 440) - 0.4 * LAW * gg) < 1e-4
    assert abs(tone_amp(y[4800:, 0], 660) - 0.2 * LAW * gg) < 1e-4
    p.s.track("g").muted = True
    assert np.max(np.abs(p.render(SR // 4))) == 0.0


def test_solo_in_place_keeps_destinations_sources_and_returns():
    p = Proj()
    p.track("g", TRACK_GROUP)
    p.track("a", parent_track_id="g"); p.track("b"); p.track("ret", TRACK_AUX)
    p.clip("a", sine(440, SR, 0.4)); p.clip("b", sine(660, SR, 0.4))
    p.route("s1", "b", "ret", "post_fader", 1.0)
    p.s.track("a").solo = True                                         # a + its group; b and its send silent
    y = p.render(SR // 2)
    assert tone_amp(y[4800:, 0], 440) > 0.1 and tone_amp(y[4800:, 0], 660) < 1e-6
    p.s.track("a").solo = False
    p.s.track("g").solo = True                                         # soloing the group keeps its children
    y = p.render(SR // 2)
    assert tone_amp(y[4800:, 0], 440) > 0.1 and tone_amp(y[4800:, 0], 660) < 1e-6
    p.s.track("g").solo = False
    p.s.track("b").solo = True                                         # b + its return (solo-safe)
    y = p.render(SR // 2)
    assert abs(tone_amp(y[4800:, 0], 660) - (0.4 * LAW + 0.4 * LAW * LAW)) < 1e-4
    assert tone_amp(y[4800:, 0], 440) < 1e-6


def test_sidechain_compressor_ducks_a_track_on_another_track():
    p = Proj()
    p.track("kick"); p.track("bass")
    key = np.zeros(SR, np.float32); key[SR // 2:] = 0.9
    p.clip("kick", key); p.clip("bass", sine(110, SR, 0.3))
    p.s.track("bass").devices.append(DeviceState(id="c", device_type="native:FX-03", name="Comp",
                                                 params={"threshold": -30.0, "ratio": 10.0, "attack": 1.0,
                                                         "release": 20.0, "knee": 0.0, "sidechain": 1.0}))
    p.route("sc1", "kick", "bass", "sidechain")
    p.s.track("kick").gain_db = -200.0                                 # key not heard: the feed is pre-fader
    y = p.render(SR)
    before = tone_amp(y[SR // 4:SR // 2, 0], 110)
    after = tone_amp(y[3 * SR // 4:, 0], 110)
    assert abs(before - 0.3 * LAW) < 1e-3 and 20 * math.log10(after / before) < -20
    assert np.max(np.abs(y[:, :])) < 0.3                                # the kick itself is silent
    p.s.track("kick").muted = True                                      # a muted track has no effect at all
    z = p.render(SR)
    assert abs(tone_amp(z[3 * SR // 4:, 0], 110) - 0.3 * LAW) < 1e-3


def _impulse(n=SR, at=10000, amp=0.5):
    x = np.zeros(n, np.float32)
    x[at] = amp
    return x


def test_pdc_aligns_parallel_paths_with_different_latencies():
    p = Proj()
    p.track("a"); p.track("b"); p.track("r1", TRACK_AUX); p.track("r2", TRACK_AUX)
    p.clip("a", _impulse()); p.clip("b", _impulse())
    p.s.track("a").devices.append(DeviceState(id="d", device_type="native:TST-DELAY", name="lat",
                                              params={"delay_samples": 300.0}))
    p.s.track("r1").devices.append(DeviceState(id="d1", device_type="native:TST-DELAY", name="lat",
                                               params={"delay_samples": 100.0}))
    p.s.track("r2").devices.append(DeviceState(id="d2", device_type="native:TST-DELAY", name="lat",
                                               params={"delay_samples": 777.0}))
    p.route("s1", "b", "r1", "post_fader", 1.0); p.route("s2", "b", "r2", "pre_fader", 1.0)
    y = p.render(SR)
    nz = np.flatnonzero(np.abs(y[:, 0]) > 1e-6)
    assert list(nz) == [10000]                                         # every path lands on the same sample
    expect = 0.5 * LAW + 0.5 * LAW + 0.5 * LAW * LAW + 0.5 * LAW   # a, b, b->r1 (post-fader), b->r2 (pre-fader)
    assert abs(y[10000, 0] - expect) < 1e-5


def test_routing_cycle_is_a_typed_error():
    p = Proj()
    p.track("g1", TRACK_GROUP, parent_track_id="g2"); p.track("g2", TRACK_GROUP, parent_track_id="g1")
    p.track("a", parent_track_id="g1")
    p.clip("a", sine(440, 4800, 0.5))
    with pytest.raises(CompileError) as e:
        p.render(4800)
    assert e.value.code == "routing"
    q = Proj()
    q.track("a"); q.track("r", TRACK_AUX)
    q.route("s1", "a", "r", "post_fader"); q.route("s2", "r", "a", "post_fader")
    with pytest.raises(CompileError):
        q.render(4800)                                                  # a send loop: a is no return -> routing


def test_volume_automation_is_sample_accurate_and_ramps_in_db():
    p = Proj()
    t = p.track("a")
    p.clip("a", np.full(SR, 0.5, np.float32))
    t.automation.append(AutomationLane("volume", [AutomationPoint(0, -20.0, "step"), AutomationPoint(SR // 4, 0.0),
                                                  AutomationPoint(SR // 2, -12.0)]))
    import dataclasses
    p.s.tempo_map.events[0] = dataclasses.replace(p.s.tempo_map.events[0], bpm=120.0)   # events are immutable
    tpq = p.s.tempo_map.ppq
    for pt in t.automation[0].points:                                   # ticks: lane points are musical time
        pt.tick = int(round(pt.tick / SR * 2 * tpq))
    y = p.render(SR)[:, 0]
    step_at = SR // 4
    assert abs(y[step_at - 1] - 0.5 * LAW * 10 ** (-20 / 20)) < 1e-6    # step holds until the next point
    assert abs(y[step_at] - 0.5 * LAW) < 1e-6                           # exactly at the sample of the point
    mid = step_at + SR // 8                                             # half way of a 0 -> -12 dB ramp: -6 dB
    assert abs(20 * math.log10(y[mid] / (0.5 * LAW)) + 6.0) < 0.01
    assert abs(y[SR - 1] - 0.5 * LAW * 10 ** (-12 / 20)) < 1e-6


def test_pan_mute_send_and_device_automation():
    p = Proj()
    t = p.track("a"); p.track("ret", TRACK_AUX)
    p.clip("a", np.full(SR, 0.5, np.float32))
    p.route("s1", "a", "ret", "pre_fader", 0.0)
    t.devices.append(DeviceState(id="u", device_type="native:FX-01", name="Util", params={"gain_db": 0.0}))
    tpq = p.s.tempo_map.ppq
    q = lambda frame: int(round(frame / SR * 2 * tpq))                  # noqa: E731  (120 BPM)
    t.automation += [AutomationLane("pan", [AutomationPoint(0, -1.0, "step"), AutomationPoint(q(SR // 2), 1.0, "step")]),
                     AutomationLane("send.s1", [AutomationPoint(0, 0.0, "step"), AutomationPoint(q(SR // 4), 1.0, "step")]),
                     AutomationLane("dev.u.gain_db", [AutomationPoint(0, 0.0, "step"),
                                                      AutomationPoint(q(3 * SR // 4), -6.0, "step")]),
                     AutomationLane("mute", [AutomationPoint(0, 0.0), AutomationPoint(q(7 * SR // 8), 1.0)])]
    y = p.render(SR)
    i0, i1, i2, i3 = SR // 8, 3 * SR // 8, 5 * SR // 8, 13 * SR // 16
    assert abs(y[i0, 0] - 0.5) < 1e-6 and abs(y[i0, 1]) < 1e-6         # hard left, no send yet
    assert abs(y[i1, 1] - 0.5 * LAW) < 1e-6                             # pre-fader send opened (ignores pan)
    assert abs(y[i2, 1] - (0.5 + 0.5 * LAW)) < 1e-6                     # hard right + return
    g6 = 10 ** (-6 / 20)
    assert abs(y[i3, 1] - (0.5 * g6 + 0.5 * g6 * LAW)) < 1e-6           # utility -6 dB before the send tap
    assert np.max(np.abs(y[7 * SR // 8 + 1:, :])) == 0.0                # muted (pre-fader sends too)


def test_live_parameters_cover_mix_sends_and_devices_and_topology_ignores_them():
    p = Proj()
    t = p.track("a"); p.track("ret", TRACK_AUX)
    p.route("s1", "a", "ret", "post_fader", 0.5)
    t.devices.append(DeviceState(id="eq", device_type="native:FX-02", name="EQ", params={"band1_gain": 3.0}))
    t.devices.append(DeviceState(id="lim", device_type="native:FX-04", name="Lim", params={"lookahead": 2.0}))
    k0 = topology_key(p.s)
    live = mix_params(p.s)
    assert {"t:a:pre", "t:a:fader", "r:s1", "t:a:fx:eq", "t:a:fx:lim", "m:pre", "m:fader"} <= set(live)
    t.gain_db, t.pan, t.muted = -3.0, 0.3, True
    p.s.routes[0].gain = 0.2
    t.devices[0].params["band1_gain"] = -4.0
    assert topology_key(p.s) == k0                                       # live edits: no graph swap
    t.devices[1].params["lookahead"] = 5.0                              # latency changes: a new graph
    assert topology_key(p.s) != k0


def test_playback_equals_export_for_any_block_size():
    p = Proj()
    p.track("g", TRACK_GROUP); p.track("a", parent_track_id="g"); p.track("b"); p.track("r", TRACK_AUX)
    rng = np.random.default_rng(5)
    p.clip("a", (rng.standard_normal(SR) * 0.2).astype(np.float32)); p.clip("b", sine(330, SR, 0.3), at=1234)
    p.s.track("a").devices += [DeviceState(id="c", device_type="native:FX-03", name="C", params={"threshold": -24.0}),
                               DeviceState(id="e", device_type="native:FX-02", name="E", params={"band2_gain": 4.0})]
    p.s.track("r").devices.append(DeviceState(id="v", device_type="native:FX-07", name="V", params={"decay": 0.8}))
    p.s.master().devices.append(DeviceState(id="l", device_type="native:FX-04", name="L", params={"ceiling": -1.0}))
    p.route("s1", "b", "r", "post_fader", 0.4)
    ref = p.render(SR, block=256)
    for bs in (64, 1000, 4096):
        assert np.max(np.abs(p.render(SR, block=bs) - ref)) <= 1e-6, bs
    assert np.max(np.abs(ref)) <= 10 ** (-1 / 20) + 1e-6                # master limiter is in the chain
