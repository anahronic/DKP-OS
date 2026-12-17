# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage D, VST 3 without third-party code: the locally built VST 3 test bundle (dkpas_testplug.vst3, VST 3 SDK,
MIT) through the same plugin host process and engine node as CLAP — on every platform and in CI.

Scan of the bundle (three classes, the instrument recognised), exact gain and sample-accurate automation of a
normalised VST 3 parameter, latency reported by the plugin compensated (PDC), an instrument playing MIDI at the
sample, component state round trip, a crashing and a hanging plugin costing only silence, and the plugin in a project
(saved, reopened, exported) — the VST 3 counterparts of the CLAP tests in test_r1_plugins.py."""
import os
import time

import numpy as np
import pytest

from dkpas.native_bridge import MIDI_NOTE_OFF, MIDI_NOTE_ON, is_available
from dkpas.plugins.host import PluginError, PluginHostProcess, PluginManager, PluginRegistry, host_exe, scan

from .r1_util import SR, sine, tone_amp
from .test_r1_plugins import BLOCK, render_with

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE = os.path.join(MODULE, "native", "build", "dkpas_testplug.vst3")
pytestmark = pytest.mark.skipif(not is_available() or host_exe() is None or not os.path.isdir(BUNDLE),
                                reason="PLATFORM: plugin host / VST 3 test bundle not built")


@pytest.fixture(scope="module")
def ids():
    res = scan(BUNDLE)
    assert res["ok"], res
    return {p["name"]: p for p in res["plugins"]}


def start(ids, name, tmp):
    return PluginHostProcess("vst3", BUNDLE, ids[name]["id"], SR, BLOCK, str(tmp), trusted=True)


def test_scan_finds_the_three_classes(ids, tmp_path):
    assert set(ids) == {"DKP Test Gain VST3", "DKP Test Delay VST3", "DKP Test Sine VST3"}
    assert ids["DKP Test Sine VST3"]["category"] == "instrument"
    assert ids["DKP Test Gain VST3"]["category"] == "effect" and ids["DKP Test Gain VST3"]["vendor"] == "DKP OS"
    reg = PluginRegistry(str(tmp_path / "plugins.json"))
    found = reg.scan_paths([os.path.dirname(BUNDLE)])["found"]          # a folder: the bundle is found inside it
    assert {f"vst3:{p['id']}" for p in ids.values()} <= set(found)


def test_gain_is_exact_and_normalised_automation_is_sample_accurate(ids, tmp_path):
    h = start(ids, "DKP Test Gain VST3", tmp_path)
    try:
        assert h.info["in"] == 2 and h.info["out"] == 2 and h.info["latency"] == 0
        params = {p["id"]: p for p in h.params()}
        assert params[1]["name"] == "Gain" and (params[1]["min"], params[1]["max"]) == (0.0, 1.0)
        assert 99 in params and params[99]["hidden"]
        x = sine(440, SR, 0.4)
        h.set_param(1, 0.125)                                           # normalised 0.125 = x0.5
        y, lat, (miss, chunks) = render_with(h, x)
        assert lat == 2 * BLOCK and miss == 0 and chunks > 0
        assert np.max(np.abs(y[:, 0] - 0.5 * x)) < 1e-6
        y, _lat, _s = render_with(h, x, maps=[(0, 1, 0.0, 1.0)], autom=[(0, [0, 24000], [0.125, 0.5], [1, 1])])
        assert np.max(np.abs(y[:24000, 0] - 0.5 * x[:24000])) < 1e-6   # x0.5 up to frame 24000 (not a boundary)
        assert np.max(np.abs(y[24000:, 0] - 2.0 * x[24000:])) < 1e-6   # x2 from exactly that frame
    finally:
        h.stop()


def test_reported_latency_is_compensated(ids, tmp_path):
    h = start(ids, "DKP Test Delay VST3", tmp_path)
    try:
        assert h.info["latency"] == 100
        imp = np.zeros(SR // 4, np.float32)
        imp[5000] = 0.8
        y, lat, _s = render_with(h, imp, frames=SR // 4)
        assert lat == 2 * BLOCK + 100
        assert int(np.argmax(np.abs(y[:, 0]))) == 5000 and abs(y[5000, 0] - 0.8) < 1e-6
    finally:
        h.stop()


def test_instrument_plays_midi_at_the_sample(ids, tmp_path):
    h = start(ids, "DKP Test Sine VST3", tmp_path)
    try:
        assert h.info["in"] == 0 and h.info["category"] == "instrument"
        midi = [(1000, MIDI_NOTE_ON, 0, 69, 127), (SR // 2, MIDI_NOTE_OFF, 0, 69, 0)]
        y, _lat, _s = render_with(h, None, frames=SR, midi=midi)
        assert np.max(np.abs(y[:1000, 0])) == 0.0 and abs(y[1001, 0]) > 0.0
        assert abs(tone_amp(y[2000:SR // 2 - 1000, 0], 440.0) - 1.0) < 0.01
        assert np.max(np.abs(y[SR // 2 + 10:, 0])) == 0.0
    finally:
        h.stop()


def test_state_round_trip(ids, tmp_path):
    h = start(ids, "DKP Test Gain VST3", tmp_path)
    try:
        h.set_param(1, 0.8125)                                          # x3.25
        time.sleep(0.05)
        render_with(h, sine(100, 4800), frames=4800)
        st = h.get_state()
    finally:
        h.stop()
    h2 = start(ids, "DKP Test Gain VST3", tmp_path)
    try:
        h2.set_state(st)
        assert {p["id"]: p for p in h2.params()}[1]["value"] == pytest.approx(0.8125)
        x = sine(440, SR // 2, 0.2)
        y, _l, _s = render_with(h2, x, frames=SR // 2)
        assert np.max(np.abs(y[:, 0] - 3.25 * x)) < 1e-6                 # the restored state is what the audio uses
        with pytest.raises(PluginError):
            h2.set_state("AAAA")                                         # malformed: refused
    finally:
        h2.stop()


@pytest.mark.parametrize("fault", [0.5, 1.0], ids=["crash", "hang"])
def test_a_crashing_or_hanging_vst3_plugin_is_reported_and_costs_only_silence(ids, tmp_path, fault):
    reports = []
    mgr = PluginManager(str(tmp_path / "w"), trusted={BUNDLE}, on_crash=lambda d, why: reports.append(why))
    try:
        m = mgr.ensure("g", "vst3", BUNDLE, ids["DKP Test Gain VST3"]["id"], SR, BLOCK)
        x = sine(440, SR, 0.4)
        y, _lat, (miss, _c) = render_with(m.host, x, frames=SR // 4)
        assert miss == 0 and np.max(np.abs(y)) > 0.3
        m.host.set_param(99, fault)
        t0 = time.time()
        y, _lat, (miss, _c) = render_with(m.host, x, frames=SR // 2)   # offline: bounded wait, then silence
        assert miss > 0 and time.time() - t0 < 5.0
        deadline = time.time() + 6.0
        while m.crashed is None and time.time() < deadline:
            time.sleep(0.05)
        assert m.crashed is not None and not m.host.alive and len(reports) == 1
        if fault == 1.0:
            assert "stopped responding" in reports[0]
    finally:
        mgr.close()


def test_vst3_plugin_in_a_project_saved_reopened_and_exported(ids, tmp_path):
    from dkpas.application import StudioController
    from dkpas.application import project_ops as ops
    import soundfile as sf
    os.environ["DKP_MODULE_STATE"] = str(tmp_path / "state")
    try:
        c = StudioController()
        c.trusted_plugins = {BUNDLE}
        try:
            bundle = str(tmp_path / "v.dkpas")
            ops.new_project(c, bundle, "VST3")
            tid = ops.add_track(c, "audio")["track_id"]
            src = str(tmp_path / "t.wav")
            sf.write(src, np.stack([sine(440, SR, 0.4)] * 2, axis=1), SR, subtype="FLOAT")
            ops.import_audio(c, src, tid)
            # exactly the trusted bundle: a recursive scan of the build folder may find another copy of the same plugin
            # (the CI build has one), registered at a path the user did not trust
            ops.scan_plugins(c, [BUNDLE])
            key = f"vst3:{ids['DKP Test Gain VST3']['id']}"
            dev = ops.add_plugin(c, tid, key)["device_id"]
            c.set_plugin_param(dev, 1, 0.125)                           # x0.5, stored in the project
            c.save_project()
        finally:
            c.shutdown()
        c2 = StudioController()
        c2.trusted_plugins = {BUNDLE}
        try:
            c2.open_project(bundle)
            out = str(tmp_path / "out.wav")
            c2.export(out)
            y, _sr = sf.read(out, always_2d=True)
            seg = y[SR // 4:3 * SR // 4, 0]
            assert abs(tone_amp(seg, 440.0) - 0.4 * 0.5 * np.cos(np.pi / 4)) < 1e-3     # plugin x0.5, pan law
        finally:
            c2.shutdown()
    finally:
        os.environ.pop("DKP_MODULE_STATE", None)
