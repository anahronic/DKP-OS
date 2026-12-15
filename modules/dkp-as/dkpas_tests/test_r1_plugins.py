# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage D (D10, AS7-13/14/15, AT-17/18/19, AS3-10/11, AS4-11/12/13, AS6-08/09): CLAP and VST 3 plugins run in
their own process and are graph nodes of the engine.

With the locally built test plugins (dkpas_testplug.clap): exact gain and its sample-accurate automation, a
100-frame plugin latency compensated by PDC, an instrument under MIDI, state saved and restored, a crashing and a
hanging plugin that cost only silence (the engine keeps running), scan timeout/crash quarantine. With third-party
plugins (DKPAS_TEST_PLUGINS folder: Airwindows Consolidated, MIT; Surge XT, GPL-3.0 — downloaded for local tests
only, never distributed): scan, load in both formats, audible processing, parameters, state round trip."""
import os
import time

import numpy as np
import pytest

from dkpas.native_bridge import MIDI_NOTE_OFF, MIDI_NOTE_ON, AssetCache, NativeEngine, NativeGraph, is_available
from dkpas.plugins.host import PluginError, PluginHostProcess, PluginRegistry, host_exe, scan

from .r1_util import SR, sine, tone_amp

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTPLUG = os.path.join(MODULE, "native", "build", "dkpas_testplug.clap")
BLOCK = 256
pytestmark = pytest.mark.skipif(not is_available() or host_exe() is None or not os.path.isfile(TESTPLUG),
                                reason="PLATFORM: plugin host / test plugins not built")


def start(plugin_id, path=TESTPLUG, fmt="clap", tmp=None):
    return PluginHostProcess(fmt, path, plugin_id, SR, BLOCK, str(tmp), trusted=True)


def render_with(host, signal=None, frames=SR, midi=None, maps=(), autom=(), block=BLOCK, offline=True):
    """clips -> plugin -> master, rendered by the engine; returns (output (frames, 2), node latency, stats)."""
    assets = AssetCache()
    g = NativeGraph(SR, 2)
    try:
        if signal is not None:
            g.add_node("src", "clips", "", "in")
            g.add_clip("src", assets.get("s", np.vstack([signal, signal]), SR), 0, 0, len(signal))
            g.add_node("p", "plugin", "in", "master")
        else:
            g.add_node("p", "plugin", "", "master")
        g.plugin_attach("p", host.shm)
        for slot, pid, lo, hi in maps:
            g.plugin_map_param("p", slot, pid, lo, hi)
        for slot, pos, vals, shapes in autom:
            g.add_automation("p", slot, pos, vals, shapes)
        if midi:
            g.add_midi64("p", *zip(*midi))
        g.prepare()
        lat = g.latency()
        eng = NativeEngine(SR, 2, block)
        try:
            eng.open()
            assert eng.set_graph(g) == 0
            out, need = [], frames + lat
            while need > 0:
                n = min(block, need)
                out.append(eng.process_block(n).reshape(-1, 2).copy())
                need -= n
            stats = eng.plugin_stats("p")
            return np.concatenate(out)[lat:lat + frames], lat, stats
        finally:
            eng.shutdown()
    finally:
        if not g.transferred:
            g.destroy()
        assets.clear()


def test_gain_plugin_is_exact_and_its_automation_is_sample_accurate(tmp_path):
    h = start("org.dkp-os.test.gain", tmp=tmp_path)
    try:
        assert h.info["in"] == 2 and h.info["out"] == 2 and h.info["latency"] == 0
        params = {p["id"]: p for p in h.params()}
        assert params[1]["name"] == "gain" and params[1]["max"] == 4.0
        x = sine(440, SR, 0.4)
        h.set_param(1, 0.5)
        y, lat, (miss, chunks) = render_with(h, x)
        assert lat == 2 * BLOCK and miss == 0 and chunks > 0               # two chunks of pipeline latency, compensated
        assert np.max(np.abs(y[:, 0] - 0.5 * x)) < 1e-6                  # bit-exact gain, aligned to the timeline
        # node slot 0 -> plugin parameter 1; step automation 0.5 -> 2.0 at frame 24000 (not a chunk boundary)
        y, _lat, _s = render_with(h, x, maps=[(0, 1, 0.0, 4.0)],
                                  autom=[(0, [0, 24000], [0.5, 2.0], [1, 1])])
        assert np.max(np.abs(y[:24000, 0] - 0.5 * x[:24000])) < 1e-6
        assert np.max(np.abs(y[24000:, 0] - 2.0 * x[24000:])) < 1e-6
    finally:
        h.stop()


def test_plugin_latency_is_compensated(tmp_path):
    h = start("org.dkp-os.test.delay", tmp=tmp_path)
    try:
        assert h.info["latency"] == 100
        imp = np.zeros(SR // 4, np.float32)
        imp[5000] = 0.8
        y, lat, _s = render_with(h, imp, frames=SR // 4)
        assert lat == 2 * BLOCK + 100
        assert int(np.argmax(np.abs(y[:, 0]))) == 5000 and abs(y[5000, 0] - 0.8) < 1e-6   # on the timeline
    finally:
        h.stop()


def test_instrument_plugin_plays_midi_at_the_sample(tmp_path):
    h = start("org.dkp-os.test.sine", tmp=tmp_path)
    try:
        midi = [(1000, MIDI_NOTE_ON, 0, 69, 127), (SR // 2, MIDI_NOTE_OFF, 0, 69, 0)]
        y, _lat, _s = render_with(h, None, frames=SR, midi=midi)
        assert np.max(np.abs(y[:1000, 0])) == 0.0 and abs(y[1001, 0]) > 0.0     # starts at frame 1000
        assert abs(tone_amp(y[2000:SR // 2 - 1000, 0], 440.0) - 1.0) < 0.01
        assert np.max(np.abs(y[SR // 2 + 10:, 0])) == 0.0
    finally:
        h.stop()


def test_state_round_trip_restores_the_parameter(tmp_path):
    h = start("org.dkp-os.test.gain", tmp=tmp_path)
    try:
        h.set_param(1, 3.25)
        time.sleep(0.05)
        render_with(h, sine(100, 4800), frames=4800)                     # the change reaches the audio thread
        st = h.get_state()
    finally:
        h.stop()
    h2 = start("org.dkp-os.test.gain", tmp=tmp_path)
    try:
        h2.set_state(st)
        assert {p["id"]: p for p in h2.params()}[1]["value"] == pytest.approx(3.25)
        with pytest.raises(PluginError):
            h2.set_state("AAAA")                                          # wrong size: refused, not applied
    finally:
        h2.stop()


@pytest.mark.parametrize("fault", [1.0, 2.0], ids=["crash", "hang"])
def test_a_crashing_or_hanging_plugin_costs_only_silence(tmp_path, fault):
    h = start("org.dkp-os.test.gain", tmp=tmp_path)
    assets = AssetCache()
    g = NativeGraph(SR, 2)
    try:
        g.add_node("src", "clips", "", "in")
        long = sine(440, 4 * SR)                                         # longer than the 260 blocks rendered
        g.add_clip("src", assets.get("s", np.vstack([long, long]), SR), 0, 0, 4 * SR)
        g.add_node("p", "plugin", "in", "pbus")
        g.plugin_attach("p", h.shm)
        g.add_node("dry", "send", "in", "master")                       # a parallel path keeps sounding
        g.add_node("wet", "send", "pbus", "master")
        g.prepare()
        eng = NativeEngine(SR, 2, BLOCK)
        try:
            eng.open(); eng.set_graph(g); eng.start()
            for _ in range(20):
                eng.process_block(BLOCK)
            h.set_param(99, fault)                                        # the plugin crashes / hangs now
            t0 = time.perf_counter()
            for _ in range(200):
                eng.process_block(BLOCK)                                  # the audio path never waits for it
            took = time.perf_counter() - t0
            out = np.concatenate([eng.process_block(BLOCK) for _ in range(40)]).reshape(-1, 2)
            miss, _chunks = eng.plugin_stats("p")
            assert took < 2.0 and miss > 0
            assert tone_amp(out[:, 0], 440.0) > 0.4                       # dry path still there (wet silent)
            if fault == 1.0:
                deadline = time.time() + 5
                while h.alive and time.time() < deadline:
                    time.sleep(0.05)
                assert not h.alive                                         # only the plugin process died
        finally:
            eng.shutdown()
    finally:
        if not g.transferred:
            g.destroy()
        assets.clear()
        h.kill()


def test_scan_records_plugins_and_quarantines_failures(tmp_path):
    reg = PluginRegistry(str(tmp_path / "plugins.json"))
    bad = tmp_path / "broken.clap"
    bad.write_bytes(b"MZ not a plugin")
    res = reg.scan_paths([TESTPLUG, str(bad)])
    assert {"clap:org.dkp-os.test.gain", "clap:org.dkp-os.test.delay", "clap:org.dkp-os.test.sine"} <= set(res["found"])
    assert any(f["path"] == str(bad) for f in res["failed"])
    again = PluginRegistry(str(tmp_path / "plugins.json"))
    assert str(bad) in again.data["quarantine"] and again.find("clap:org.dkp-os.test.sine")["category"] == "instrument"
    assert scan(str(tmp_path / "x.dll"))["ok"] is False                   # unknown extension: never loaded


def test_untrusted_plugin_is_refused_outside_the_sandbox(tmp_path, monkeypatch):
    monkeypatch.delenv("DKP_MODULE_ID", raising=False)
    with pytest.raises(PluginError) as e:
        PluginHostProcess("clap", TESTPLUG, "org.dkp-os.test.gain", SR, BLOCK, str(tmp_path), trusted=False)
    assert e.value.code == "permission_denied"


# ---------------- third-party plugins (real, downloaded for local tests) ----------------
THIRD = os.environ.get("DKPAS_TEST_PLUGINS", "")


def _third(rel):
    p = os.path.join(THIRD, rel)
    if not THIRD or not os.path.exists(p):
        pytest.skip(f"PLATFORM: third-party plugin {rel} not provided (DKPAS_TEST_PLUGINS)")
    return p


@pytest.mark.parametrize("fmt,rel,pid", [
    ("clap", "airwindows/Airwindows Consolidated.clap", "com.airwindows.consolidated"),
    ("vst3", "airwindows/Airwindows Consolidated.vst3", "ABCDEF019182FAEB44746872616C4658"),
])
def test_third_party_effect_processes_audio_and_keeps_its_state(tmp_path, fmt, rel, pid):
    path = _third(rel)
    h = PluginHostProcess(fmt, path, pid, SR, BLOCK, str(tmp_path), trusted=True)
    try:
        params = h.params()
        assert len(params) > 0
        x = sine(1000, SR, 0.3)
        y, lat, (miss, _c) = render_with(h, x)
        assert miss == 0 and np.all(np.isfinite(y)) and np.max(np.abs(y)) > 0.01
        st = h.get_state()
        assert st
    finally:
        h.stop()
    h2 = PluginHostProcess(fmt, path, pid, SR, BLOCK, str(tmp_path), trusted=True)
    try:
        h2.set_state(st)
        y2, _l, _s = render_with(h2, x)
        assert np.max(np.abs(y2 - y)) < 1e-4                              # same state -> same sound
    finally:
        h2.stop()


@pytest.mark.parametrize("fmt,rel,pid", [
    ("clap", "surge/Surge XT.clap", "org.surge-synth-team.surge-xt"),
    ("vst3", "surge/Surge XT.vst3", "ABCDEF019182FAEB566D624153675854"),
])
def test_third_party_instrument_plays_midi(tmp_path, fmt, rel, pid):
    path = _third(rel)
    h = PluginHostProcess(fmt, path, pid, SR, BLOCK, str(tmp_path), trusted=True)
    try:
        assert h.info["category"] == "instrument" and h.info["out"] >= 2
        midi = [(2400, MIDI_NOTE_ON, 0, 60, 110), (SR, MIDI_NOTE_OFF, 0, 60, 0)]
        y, _lat, (miss, _c) = render_with(h, None, frames=int(1.5 * SR), midi=midi)
        assert miss == 0 and np.all(np.isfinite(y))
        assert np.sqrt(np.mean(y[4800:SR, 0] ** 2)) > 1e-3               # the note sounds
        assert np.max(np.abs(y[:2400, 0])) < 1e-4                          # silence before the note
    finally:
        h.stop()
