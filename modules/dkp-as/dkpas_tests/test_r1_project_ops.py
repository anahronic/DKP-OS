# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage G, project operations of the DKP OS panel (application/project_ops.py): a new project (no overwrite),
tracks (add, mix, rename; every change undoable), audio import with conversion to the project rate (exact length,
the tone kept to the passband specification, the asset hash of the written file, the source untouched, no partial
file on failure, undo), the project saved and reopened with the imported clip, export of the imported audio, plugin
scan of given folders and the standard folders (``DKPAS_PLUGIN_DIRS``), a plugin inserted on a track (an instrument
only on an instrument track; undo)."""
import hashlib
import os

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.native_bridge import is_available

from .r1_util import tone_amp

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTPLUG = os.path.join(MODULE, "native", "build", "dkpas_testplug.clap")


@pytest.fixture
def ctrl(tmp_path, monkeypatch):
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    c = StudioController()
    yield c
    c.shutdown()


def _tone(path, sr, seconds=2.0, freq=440.0, amp=0.3, channels=2, subtype="PCM_24"):
    import soundfile as sf
    t = np.arange(int(sr * seconds)) / float(sr)
    x = amp * np.sin(2 * np.pi * freq * t)
    sf.write(str(path), np.stack([x] * channels, axis=1), sr, subtype=subtype)
    return str(path)


def test_new_project_tracks_and_undo(ctrl, tmp_path):
    bundle = str(tmp_path / "p.dkpas")
    ops.new_project(ctrl, bundle, "New one", sample_rate=48000, bpm=100.0)
    st = ops.state(ctrl)
    assert st["name"] == "New one" and st["sample_rate"] == 48000 and st["tempo"][0]["bpm"] == 100.0
    assert [t["kind"] for t in st["tracks"]] == ["master"] and not st["can_undo"]
    with pytest.raises(ops.OpsError) as e:
        ops.new_project(ctrl, bundle, "again")
    assert e.value.code == "exists"
    with pytest.raises(ops.OpsError) as e:
        ops.new_project(ctrl, str(tmp_path / "q.dkpas"), "rate", sample_rate=22050)
    assert e.value.code == "invalid" and not os.path.exists(str(tmp_path / "q.dkpas"))
    a = ops.add_track(ctrl, "audio")["track_id"]
    i = ops.add_track(ctrl, "instrument", "Keys")["track_id"]
    x = ops.add_track(ctrl, "aux")["track_id"]
    assert len({a, i, x}) == 3
    with pytest.raises(ops.OpsError):
        ops.add_track(ctrl, "master")
    st = ops.state(ctrl)
    inst = next(t for t in st["tracks"] if t["id"] == i)
    assert inst["name"] == "Keys" and inst["devices"] and inst["devices"][0]["type"].startswith("instrument:")
    ops.set_track(ctrl, a, gain_db=-6.0, pan=0.25, muted=True, name="Vocal")
    t = next(t for t in ops.state(ctrl)["tracks"] if t["id"] == a)
    assert (t["gain_db"], t["pan"], t["muted"], t["name"]) == (-6.0, 0.25, True, "Vocal")
    for bad in ({"gain_db": 30.0}, {"pan": 1.5}):
        with pytest.raises(ops.OpsError) as e:
            ops.set_track(ctrl, a, **bad)
        assert e.value.code == "invalid"
    with pytest.raises(ops.OpsError) as e:
        ops.set_track(ctrl, "nope", gain_db=0.0)
    assert e.value.code == "not_found"
    assert ctrl.undo()                                      # the rename
    assert next(t for t in ops.state(ctrl)["tracks"] if t["id"] == a)["name"] != "Vocal"
    for _ in range(3):                                      # muted, pan, gain
        assert ctrl.undo()
    t = next(t for t in ops.state(ctrl)["tracks"] if t["id"] == a)
    assert (t["gain_db"], t["pan"], t["muted"]) == (0.0, 0.0, False)


@pytest.mark.skipif(not is_available(), reason="native lib not built")
def test_import_converts_rate_and_survives_reopen_and_export(ctrl, tmp_path):
    import soundfile as sf
    bundle = str(tmp_path / "imp.dkpas")
    ops.new_project(ctrl, bundle, "Import", sample_rate=48000)
    tid = ops.add_track(ctrl, "audio")["track_id"]
    src = _tone(tmp_path / "in44.wav", 44100)
    before = hashlib.sha256(open(src, "rb").read()).hexdigest()
    r = ops.import_audio(ctrl, src, tid, start_s=0.5)
    assert r["converted_from"] == 44100 and r["frames"] == 96000          # 2 s at 48 kHz, exactly
    assert hashlib.sha256(open(src, "rb").read()).hexdigest() == before   # the source is only read
    s = ctrl.session
    asset = next(a for a in s.assets if a.id == r["asset_id"])
    path = os.path.join(bundle, asset.rel_path)
    raw = open(path, "rb").read()
    assert asset.sha256 == hashlib.sha256(raw).hexdigest() and asset.size_bytes == len(raw)
    assert not [f for f in os.listdir(os.path.dirname(path)) if f.endswith(".part")]
    y, sr = sf.read(path, dtype="float64", always_2d=True)
    assert sr == 48000 and y.shape == (96000, 2)
    mid = y[24000:72000, 0]                                 # 1 s = 440 whole cycles
    assert abs(20 * np.log10(tone_amp(mid, 440.0, 48000) / 0.3)) < 0.01
    fit = tone_amp(mid, 440.0, 48000)
    k = np.arange(len(mid))
    c = np.sum(mid * np.cos(2 * np.pi * 440 * (k + 24000) / 48000)) * 2 / len(mid)
    sn = np.sum(mid * np.sin(2 * np.pi * 440 * (k + 24000) / 48000)) * 2 / len(mid)
    resid = mid - (c * np.cos(2 * np.pi * 440 * (k + 24000) / 48000) + sn * np.sin(2 * np.pi * 440 * (k + 24000) / 48000))
    assert np.sqrt(np.mean(resid ** 2)) < fit * 1e-4                      # < -80 dB of anything that is not the tone
    clip = next(c for c in ops.state(ctrl)["clips"] if c["id"] == r["clip_id"])
    assert clip["start_s"] == 0.5 and clip["length_s"] == 2.0
    # saved and reopened: the clip and its verified asset come back
    ctrl.save_project()
    c2 = StudioController()
    try:
        c2.open_project(bundle)
        assert any(c.id == r["clip_id"] for c in c2.session.clips)
        out = str(tmp_path / "out.wav")
        c2.export(out)
        z, zsr = sf.read(out, dtype="float64", always_2d=True)
        seg = z[int(0.75 * zsr):int(1.75 * zsr), 0]
        assert abs(20 * np.log10(tone_amp(seg, 440.0, zsr) / (0.3 * np.cos(np.pi / 4)))) < 0.05   # pan law -3 dB
        assert np.max(np.abs(z[:int(0.49 * zsr)])) < 1e-6                                          # silence before
    finally:
        c2.shutdown()
    # undo removes the clip; the copied asset stays a file of the project folder only
    assert ctrl.undo()
    assert not any(c.id == r["clip_id"] for c in ctrl.session.clips)


def test_import_refusals_leave_nothing(ctrl, tmp_path):
    with pytest.raises(ops.OpsError) as e:
        ops.import_audio(ctrl, _tone(tmp_path / "a.wav", 48000), "x")
    assert e.value.code == "state"                          # no project yet
    bundle = str(tmp_path / "r.dkpas")
    ops.new_project(ctrl, bundle, "Refusals")
    aud = ops.add_track(ctrl, "audio")["track_id"]
    inst = ops.add_track(ctrl, "instrument")["track_id"]
    with pytest.raises(ops.OpsError) as e:
        ops.import_audio(ctrl, _tone(tmp_path / "b.wav", 48000), inst)
    assert e.value.code == "invalid"
    bad = tmp_path / "not_audio.wav"
    bad.write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunk" + os.urandom(64))
    with pytest.raises(ops.OpsError) as e:
        ops.import_audio(ctrl, str(bad), aud)
    assert e.value.code == "invalid"
    with pytest.raises(ops.OpsError) as e:
        ops.import_audio(ctrl, _tone(tmp_path / "six.wav", 48000, channels=6), aud)
    assert e.value.code == "invalid"
    imp = os.path.join(bundle, "assets", "import")
    assert not os.path.isdir(imp) or not os.listdir(imp)
    assert not ops.state(ctrl)["clips"]


def test_standard_plugin_dirs_honour_the_granted_folders(tmp_path, monkeypatch):
    a, b = tmp_path / "clap", tmp_path / "vst3"
    a.mkdir()
    b.mkdir()
    monkeypatch.setenv("DKPAS_PLUGIN_DIRS", os.pathsep.join([str(a), str(b), str(tmp_path / "missing"), str(a)]))
    dirs = ops.standard_plugin_dirs()
    assert dirs.count(str(a)) == 1 and str(b) in dirs and str(tmp_path / "missing") not in dirs


@pytest.mark.skipif(not os.path.isfile(TESTPLUG), reason="PLATFORM: test plugins not built")
def test_scan_and_insert_plugins(ctrl, tmp_path, monkeypatch):
    from dkpas.plugins.host import host_exe
    if host_exe() is None:
        pytest.skip("PLATFORM: plugin host not built")
    ops.new_project(ctrl, str(tmp_path / "pl.dkpas"), "Plugins")
    aud = ops.add_track(ctrl, "audio")["track_id"]
    inst = ops.add_track(ctrl, "instrument")["track_id"]
    folder = tmp_path / "plugins"
    folder.mkdir()
    import shutil
    shutil.copy2(TESTPLUG, folder / "dkpas_testplug.clap")
    monkeypatch.setenv("DKPAS_PLUGIN_DIRS", str(folder))
    res = ops.scan_plugins(ctrl)                            # the standard folders, the granted one included
    assert str(folder) in res["dirs"]
    keys = {p["key"]: p for p in ops.list_plugins(ctrl)["plugins"]}
    assert "clap:org.dkp-os.test.gain" in keys and "clap:org.dkp-os.test.sine" in keys
    assert keys["clap:org.dkp-os.test.sine"]["instrument"] and not keys["clap:org.dkp-os.test.gain"]["instrument"]
    with pytest.raises(ops.OpsError) as e:
        ops.add_plugin(ctrl, aud, "clap:org.dkp-os.test.sine")          # an instrument on an audio track
    assert e.value.code == "invalid"
    with pytest.raises(ops.OpsError) as e:
        ops.add_plugin(ctrl, aud, "clap:org.example.unknown")
    assert e.value.code == "not_found"
    d = ops.add_plugin(ctrl, aud, "clap:org.dkp-os.test.gain")["device_id"]
    s = ops.add_plugin(ctrl, inst, "clap:org.dkp-os.test.sine")["device_id"]
    st = ops.state(ctrl)
    assert any(x["id"] == d and x["type"] == "clap" for x in next(t for t in st["tracks"] if t["id"] == aud)["devices"])
    assert ctrl.session.track(inst).instrument_device_id == s
    assert ctrl.undo()                                      # the instrument plugin goes, the track as it was
    assert ctrl.session.track(inst).instrument_device_id != s
    assert not any(x.id == s for x in ctrl.session.track(inst).devices)
    # a later scan of the same folder finds the same plugins (registry kept in the module state folder)
    again = ops.scan_plugins(ctrl, [str(folder)])
    assert set(again["found"]) >= {"clap:org.dkp-os.test.gain", "clap:org.dkp-os.test.sine"}
    assert os.path.isfile(os.path.join(str(tmp_path / "state"), "plugin-streams", "plugins.json"))


def test_midi_clip_and_automation_operations(ctrl, tmp_path):
    from dkpas.application.project_store import ProjectStore
    bundle = str(tmp_path / "ed.dkpas")
    ops.new_project(ctrl, bundle, "Edit")
    inst = ops.add_track(ctrl, "instrument")["track_id"]
    aud = ops.add_track(ctrl, "audio")["track_id"]
    notes = [[0, 480, 60, 100], [480, 480, 64, 90], [960, 960, 67, 80]]
    r = ops.set_midi_clip(ctrl, inst, notes, 3840)
    got = ops.get_midi_clip(ctrl, r["clip_id"])
    assert got["notes"] == notes and got["length_ticks"] == 3840 and got["track_id"] == inst
    ops.set_midi_clip(ctrl, inst, [[0, 240, 72, 127]], 1920, clip_id=r["clip_id"])          # replace in place
    assert ops.get_midi_clip(ctrl, r["clip_id"])["notes"] == [[0, 240, 72, 127]]
    assert sum(1 for c in ctrl.session.clips if c.id == r["clip_id"]) == 1
    for bad in ([[0, 0, 60, 100]], [[0, 10, 200, 100]], [[0, 10, 60, 0]], [[4000, 10, 60, 90]], "x"):
        with pytest.raises(ops.OpsError) as e:
            ops.set_midi_clip(ctrl, inst, bad, 3840)
        assert e.value.code == "invalid"
    with pytest.raises(ops.OpsError):
        ops.set_midi_clip(ctrl, aud, notes, 3840)                                      # not an instrument track
    assert ctrl.undo()                                                                  # back to the first notes
    assert ops.get_midi_clip(ctrl, r["clip_id"])["notes"] == notes
    params = ops.get_automation(ctrl, inst)["params"]
    assert {"volume", "pan", "mute"} <= set(params)
    ops.set_automation(ctrl, inst, "volume", [[0, -30.0], [3840, 0.0, "linear"]])
    ops.set_automation(ctrl, inst, "pan", [[0, -1.0, "step"], [1920, 1.0, "step"]])
    lanes = ops.get_automation(ctrl, inst)["lanes"]
    assert lanes["volume"] == [[0, -30.0, "linear"], [3840, 0.0, "linear"]] and lanes["pan"][1] == [1920, 1.0, "step"]
    for param, pts in (("volume", [[0, 50.0]]), ("pan", [[0, 2.0]]), ("dev.nope.cutoff", [[0, 1.0]]),
                       ("volume", [[-5, 0.0]]), ("volume", [[0, 0.0, "cubic"]])):
        with pytest.raises(ops.OpsError):
            ops.set_automation(ctrl, inst, param, pts)
    ops.set_automation(ctrl, inst, "pan", [])                                          # empty removes the lane
    assert "pan" not in ops.get_automation(ctrl, inst)["lanes"]
    ctrl.save_project()                                                                 # in-memory MIDI is written
    s, _root, issues = ProjectStore.open(bundle)
    assert issues == [] and any(l.param_id == "volume" for l in s.track(inst).automation)
    assert any(c.id == r["clip_id"] and c.midi_asset_id for c in s.clips)


@pytest.mark.skipif(not is_available(), reason="native lib not built")
def test_timeline_edits_split_trim_move_delete(ctrl, tmp_path):
    """A split clip plays exactly what the whole clip played (audio and MIDI); trim keeps the audio at its place on
    the timeline (the source offset moves); move and delete are undoable; refusals are typed."""
    import soundfile as sf
    from dkpas.application.render_plan import clip_frame_span
    bundle = str(tmp_path / "tl.dkpas")
    ops.new_project(ctrl, bundle, "Timeline")
    aud = ops.add_track(ctrl, "audio")["track_id"]
    inst = ops.add_track(ctrl, "instrument")["track_id"]
    src = str(tmp_path / "r.wav")
    ramp = (np.arange(48000) / 48000.0 * 0.5).astype(np.float32)
    sf.write(src, np.stack([ramp, ramp], axis=1), 48000, subtype="FLOAT")
    clip = ops.import_audio(ctrl, src, aud, start_s=0.25)["clip_id"]
    mclip = ops.set_midi_clip(ctrl, inst, [[0, 1920, 60, 100], [1920, 1920, 64, 100]], 3840,
                              start_tick=7680)["clip_id"]                  # 4 .. 6 s, after the audio
    ctrl.save_project()

    def render():
        out = str(tmp_path / "x.wav")
        ctrl.export(out)
        y, _ = sf.read(out, always_2d=True)
        return y
    ref = render()
    r = ops.split_clip(ctrl, clip, 0.75)
    rm = ops.split_clip(ctrl, mclip, 5.0)                     # between the two notes (120 BPM)
    assert len([x for x in ctrl.session.clips if x.track_id == aud]) == 2
    assert np.max(np.abs(render() - ref)) < 1e-6              # the split is inaudible
    ops.trim_clip(ctrl, r["right_clip_id"], start_s=1.0)      # the right part now starts at 1.0 s
    y = render()
    right = next(x for x in ctrl.session.clips if x.id == r["right_clip_id"])
    assert clip_frame_span(right, ctrl.session)[0] == 48000
    assert np.max(np.abs(y[48000:60000] - ref[48000:60000])) < 1e-6   # same samples at the same place
    assert np.max(np.abs(y[36000:48000, 0])) < 1e-6         # the trimmed gap 0.75 .. 1.0 s is silent
    ops.move_clip(ctrl, clip, 2.0)
    assert clip_frame_span(next(x for x in ctrl.session.clips if x.id == clip), ctrl.session)[0] == 96000
    ops.delete_clip(ctrl, rm["right_clip_id"])
    assert not any(x.id == rm["right_clip_id"] for x in ctrl.session.clips)
    for _ in range(5):
        assert ctrl.undo()
    assert np.max(np.abs(render() - ref)) < 1e-6              # all undone: the original sound
    for bad in (lambda: ops.split_clip(ctrl, clip, 0.1), lambda: ops.trim_clip(ctrl, clip, start_s=5.0),
                lambda: ops.move_clip(ctrl, clip, -1.0), lambda: ops.move_clip(ctrl, clip, 1.0, track_id=inst),
                lambda: ops.delete_clip(ctrl, "nope")):
        with pytest.raises(ops.OpsError):
            bad()
