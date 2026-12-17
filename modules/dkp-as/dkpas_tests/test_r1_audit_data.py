# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Independent audit DKP-DEV-011-R1, findings 2, 3, 7 and 8 — unsaved work is never lost.

2: after a recovery decision (restore, discard, a damaged autosave) autosave keeps running; restoring replaces the
   autosave atomically instead of deleting the only copy on disk first.
3: a normal stop (closing DKP OS, disabling the subsystem, a change of its permissions) finishes an active recording
   — normal or Live slot — into the project and writes the final autosave; a take's crash note stays until a saved
   project or an autosave holds the take.
7: one project's session is never written as another project's autosave (the swap is atomic for the autosave
   thread; an autosave whose session belongs to another project is not offered).
8: a recording cannot start while a Live slot records (refused before the device or the engine is touched)."""
import json
import os
import threading
import time

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.application.autosave import autosave_path, read_autosave
from dkpas.application.studio_controller import ControllerError, DEV_DUPLEX, DeviceConfig
from dkpas.native_bridge import is_available

# audit 2: only the tests that record need the native engine (the file used to be skipped as a whole without it)
native = pytest.mark.skipif(not is_available(), reason="PLATFORM: native lib not built")
FAKE_A = DeviceConfig.test("fakeA", mode=DEV_DUPLEX)


def _project(tmp_path, name="p"):
    import soundfile as sf
    c = StudioController()
    try:
        bundle = str(tmp_path / f"{name}.dkpas")
        ops.new_project(c, bundle, name)
        tid = ops.add_track(c, "audio")["track_id"]
        src = str(tmp_path / f"{name}.wav")
        sf.write(src, np.zeros((4800, 2)), 48000, subtype="PCM_24")
        ops.import_audio(c, src, tid)
        c.save_project()
    finally:
        c.shutdown()
    return bundle, tid


def _crash_with_autosave(bundle, tid, name="before the crash"):
    """A controller that edits, autosaves and is abandoned without shutdown (the process 'crashes')."""
    c = StudioController()
    c.open_project(bundle)
    ops.set_track(c, tid, name=name)
    assert c.autosave_now() is not None
    c.stop_autosave()
    return c


def test_autosave_keeps_running_after_restore_discard_and_a_damaged_file(tmp_path):
    bundle, tid = _project(tmp_path)
    _crash_with_autosave(bundle, tid)
    c = StudioController()
    try:
        c.open_project(bundle)
        assert c.autosave_now() is None                      # a usable autosave waits for the user: not overwritten
        c.restore_autosave()
        a = read_autosave(bundle)                            # replaced atomically, never deleted first
        assert a and not a.get("damaged") and a["session"].track(tid).name == "before the crash"
        ops.set_track(c, tid, name="after the restore")
        assert c.autosave_now() is not None                  # autosave runs again
        assert read_autosave(bundle)["session"].track(tid).name == "after the restore"
    finally:
        c.shutdown()
    # discard: the user's decision; afterwards autosave runs
    c = StudioController()
    try:
        c.open_project(bundle)
        c.discard_autosave()
        ops.set_track(c, tid, gain_db=-2.0)
        assert c.autosave_now() is not None
    finally:
        c.shutdown()
    # a damaged autosave is reported and kept aside (audit 2, M2: never replaced by the next autosave)
    with open(autosave_path(bundle), "wb") as f:
        f.write(b"{not json")
    c = StudioController()
    try:
        r = c.open_project(bundle)
        kept = r["recovery"]["autosave"]["kept_as"]
        assert r["recovery"]["autosave"]["damaged"] and kept.startswith("autosave/damaged-")
        ops.set_track(c, tid, gain_db=-4.0)
        assert c.autosave_now() is not None and not read_autosave(bundle).get("damaged")
        assert open(os.path.join(bundle, kept), "rb").read() == b"{not json"
    finally:
        c.shutdown()


@native
def test_a_normal_stop_keeps_an_active_recording_and_unsaved_edits(tmp_path):
    bundle, tid = _project(tmp_path)
    c = StudioController()
    c.open_project(bundle)
    c.set_record_armed(tid, True)
    ops.set_track(c, tid, name="edited, not saved")
    c.start_recording(None, FAKE_A)
    time.sleep(0.8)
    c.shutdown()                                             # e.g. a permission change restarts the subsystem
    rec = os.path.join(bundle, "assets", "rec")
    wav = [f for f in os.listdir(rec) if f.endswith(".wav")]
    assert len(wav) == 1
    c2 = StudioController()
    try:
        r = c2.open_project(bundle)
        assert r["recovery"]["autosave"] and r["recovery"]["takes"] == []   # the autosave holds the take already
        c2.restore_autosave()
        assert c2.session.track(tid).name == "edited, not saved"
        assert any(a.rel_path == "assets/rec/" + wav[0] for a in c2.session.assets)
        c2.save_project()
        assert not any(f.endswith(".rec.json") for f in os.listdir(rec))   # the note goes once the take is saved
    finally:
        c2.shutdown()


@native
def test_a_take_note_stays_until_the_take_is_persisted(tmp_path):
    bundle, tid = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        c.set_record_armed(tid, True)
        c.start_recording(None, FAKE_A)
        time.sleep(0.5)
        r = c.stop_recording()
        assert os.path.exists(r["path"] + ".rec.json")       # only in memory: a crash now must not lose it
        c.autosave_now()
        # audit 2, M3: an autosave can still be discarded or damaged — the note stays until the project is saved
        assert os.path.exists(r["path"] + ".rec.json")
        c.save_project()
        assert not os.path.exists(r["path"] + ".rec.json")   # the saved project holds it
    finally:
        c.shutdown()


@native
def test_a_normal_stop_finishes_a_live_slot_recording(tmp_path):
    bundle, tid = _project(tmp_path)
    c = StudioController()
    c.open_project(bundle)
    c.play(FAKE_A)
    c.live.record_slot(tid, 3, "none")
    time.sleep(1.0)
    c.live.poll()
    c.shutdown()
    c2 = StudioController()
    try:
        r = c2.open_project(bundle)
        assert r["recovery"]["autosave"]
        c2.restore_autosave()
        slot = next(s for s in c2.session.slots if s.track_id == tid and s.scene == 3)
        take = next(t for t in c2.session.takes if t.id == slot.take_id)
        assert take.length_frames > 0.5 * 48000
    finally:
        c2.shutdown()


@native
def test_a_crashed_live_slot_recording_is_found_and_restored(tmp_path):
    import subprocess
    import sys
    bundle, tid = _project(tmp_path)
    script = tmp_path / "child.py"
    script.write_text(
        "import sys, time\nsys.path.insert(0, sys.argv[1])\n"
        "from dkpas.application import StudioController\n"
        "from dkpas.application.studio_controller import DEV_DUPLEX, DeviceConfig\n"
        "c = StudioController()\nc.open_project(sys.argv[2])\nc.play(DeviceConfig.test('fakeA', mode=DEV_DUPLEX))\n"
        "c.live.record_slot(sys.argv[3], 2, 'none')\nprint('ready', flush=True)\ntime.sleep(3600)\n", encoding="utf-8")
    module = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    p = subprocess.Popen([sys.executable, str(script), module, bundle, tid], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "ready"
    time.sleep(1.2)
    p.kill()
    p.wait(10)
    c = StudioController()
    try:
        r = c.open_project(bundle)
        takes = r["recovery"]["takes"]
        assert len(takes) == 1 and takes[0]["frames"] > 0.5 * 48000
        res = c.restore_take(takes[0]["rel_path"])
        assert res["frames"] == takes[0]["frames"]
    finally:
        c.shutdown()


def test_an_autosave_is_never_written_into_another_project(tmp_path):
    a, ta = _project(tmp_path, "a")
    b, tb = _project(tmp_path, "b")
    c = StudioController()
    try:
        c.start_autosave(0.5)
        c.autosave_interval = 0.01                          # as often as the thread can
        stop = time.monotonic() + 3.0
        k = 0
        while time.monotonic() < stop:                       # switch between two changed projects again and again
            bundle, tid = (a, ta) if k % 2 == 0 else (b, tb)
            c.open_project(bundle)
            if c.recovery():
                c.discard_autosave()
            ops.set_track(c, tid, name=f"edit {k}")
            time.sleep(0.02)
            k += 1
        c.stop_autosave()
    finally:
        c.shutdown()
    for bundle in (a, b):
        sid = json.load(open(os.path.join(bundle, "manifest.json"), encoding="utf-8"))["session"]["id"]
        auto = read_autosave(bundle)
        assert auto is None or auto.get("damaged") or auto["session"].id == sid
    # and an autosave holding another project's session is not offered
    import shutil
    os.makedirs(os.path.dirname(autosave_path(a)), exist_ok=True)
    c = StudioController()
    try:
        c.open_project(b)
        ops.set_track(c, tb, name="b's edit")
        c.autosave_now()
    finally:
        c.shutdown()
    shutil.copy2(autosave_path(b), autosave_path(a))
    c = StudioController()
    try:
        r = c.open_project(a)
        assert r["recovery"]["autosave"]["damaged"] and "another project" in r["recovery"]["autosave"]["error"]
        with pytest.raises(ControllerError):
            c.restore_autosave()
    finally:
        c.shutdown()


@native
def test_recording_is_refused_while_a_live_slot_records(tmp_path):
    bundle, tid = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        c.set_record_armed(tid, True)
        c.play(FAKE_A)
        c.live.record_slot(tid, 1, "none")
        eng = c._engine
        with pytest.raises(ControllerError) as e:
            c.start_recording(None, FAKE_A)
        assert e.value.code == "state" and "slot" in str(e.value)
        assert c._engine is eng and eng._playing                   # nothing was touched
        time.sleep(0.6)
        c.live.record_slot_stop("none")
        for _ in range(50):
            c.live.poll()
            if not c.live.recording_slot():
                break
            time.sleep(0.05)
        assert any(s.scene == 1 and s.track_id == tid for s in c.session.slots)   # the slot take was committed
        # and the other way round: a slot recording cannot start during a recording
        c.stop()
        c.start_recording(None, FAKE_A)
        from dkpas.application.live_service import LiveError
        with pytest.raises(LiveError):
            c.live.record_slot(tid, 4, "none")
        time.sleep(0.4)
        c.stop_recording()
    finally:
        c.shutdown()
