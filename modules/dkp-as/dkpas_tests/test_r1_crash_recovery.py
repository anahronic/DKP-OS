# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage G, AT-12: the process killed (TerminateProcess / SIGKILL — not an exception) while saving, while saving
as, while recording and while autosaving; autosave of a changed idle project within its interval.

Required: after every kill the project opens and is a valid project (either the previous or the new version, every
asset verified); a recording cut off by the kill is found on open with exactly the complete frames present in its
file and restored as a take with a repaired header; an autosave newer than the project is offered and restores the
session before the crash; a damaged autosave is reported and never loaded; the autosave thread never touches the
audio callback (it runs while the transport plays) and writes a changed project within the interval."""
import json
import os
import random
import subprocess
import sys
import time

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.application.autosave import autosave_path
from dkpas.application.project_store import ProjectStore
from dkpas.application.studio_controller import DEV_DUPLEX, DeviceConfig
from dkpas.native_bridge import is_available

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
FAKE_A = DeviceConfig.test("fakeA", mode=DEV_DUPLEX)

CHILD = r'''
import os, sys, time
sys.path.insert(0, sys.argv[1])
from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.application.studio_controller import DEV_DUPLEX, DeviceConfig
mode, bundle = sys.argv[2], sys.argv[3]
c = StudioController()
c.open_project(bundle)
tid = next(t.id for t in c.session.tracks if t.kind == "audio")
if mode == "save":
    i = 0
    print("ready", flush=True)
    while True:
        ops.set_track(c, tid, name=f"n{i}")
        c.save_project()
        i += 1
elif mode == "saveas":
    dest = sys.argv[4]
    i = 0
    print("ready", flush=True)
    while True:
        ops.set_track(c, tid, name=f"s{i}")
        c.save_project_as(dest, overwrite=True)
        c.open_project(bundle)
        i += 1
elif mode == "record":
    c.set_record_armed(tid, True)
    c.start_recording(None, DeviceConfig.test("fakeA", mode=DEV_DUPLEX))
    c.start_autosave(0.5)
    print("ready", flush=True)
    time.sleep(3600)
elif mode == "autosave":
    c.start_autosave(0.5)
    ops.set_track(c, tid, name="edited before the crash", gain_db=-7.5)
    while not os.path.isfile(os.path.join(bundle, "autosave", "autosave.json")):
        time.sleep(0.05)
    print("ready", flush=True)
    time.sleep(3600)
'''


def _project(tmp_path, seconds=1.0):
    import soundfile as sf
    c = StudioController()
    try:
        bundle = str(tmp_path / "crash.dkpas")
        ops.new_project(c, bundle, "Crash")
        tid = ops.add_track(c, "audio")["track_id"]
        src = str(tmp_path / "src.wav")
        t = np.arange(int(48000 * seconds)) / 48000.0
        sf.write(src, np.stack([0.3 * np.sin(2 * np.pi * 440 * t)] * 2, axis=1), 48000, subtype="PCM_24")
        ops.import_audio(c, src, tid)
        c.save_project()
    finally:
        c.shutdown()
    return bundle, tid


def _child(tmp_path, *args):
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    p = subprocess.Popen([sys.executable, str(script), MODULE, *args], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    line = p.stdout.readline()
    if line.strip() != "ready":
        p.kill()
        raise AssertionError(f"child did not start: {line!r} {p.stderr.read()[-2000:]}")
    return p


def _valid(bundle):
    session, root, issues = ProjectStore.open(bundle)
    assert issues == [], [i.to_dict() for i in issues]
    return session


def test_kill_while_saving_keeps_a_valid_project(tmp_path):
    bundle, tid = _project(tmp_path)
    rnd = random.Random(7)
    names = set()
    for _ in range(12):
        p = _child(tmp_path, "save", bundle)
        time.sleep(rnd.uniform(0.05, 0.6))
        p.kill()
        p.wait(10)
        s = _valid(bundle)
        names.add(s.track(tid).name)
    assert len(names) > 1                                   # saves really happened between the kills


def test_kill_while_saving_as_keeps_the_old_or_the_new_project(tmp_path):
    bundle, tid = _project(tmp_path, seconds=30.0)          # ~8.6 MB asset: the copy takes a while
    dest = str(tmp_path / "copy.dkpas")
    rnd = random.Random(11)
    seen = set()
    for _ in range(10):
        p = _child(tmp_path, "saveas", bundle, dest)
        time.sleep(rnd.uniform(0.02, 1.0))
        p.kill()
        p.wait(10)
        _valid(bundle)                                      # the source is never touched
        txn = os.path.join(str(tmp_path), ".copy.dkpas.dkpas-txn.json")
        if os.path.exists(dest) or os.path.exists(txn):
            seen.add(_valid(dest).track(tid).name)           # open completes or rolls back an interrupted commit
        assert not os.path.exists(txn)
    assert seen, "no Save As completed between the kills"


def test_kill_while_recording_finds_the_exact_partial_take(tmp_path):
    import soundfile as sf
    bundle, tid = _project(tmp_path)
    p = _child(tmp_path, "record", bundle)
    time.sleep(1.5)
    p.kill()
    p.wait(10)
    c = StudioController()
    try:
        r = c.open_project(bundle)
        takes = r["recovery"]["takes"]
        assert len(takes) == 1, r["recovery"]
        t = takes[0]
        wav = os.path.join(bundle, t["rel_path"])
        size = os.path.getsize(os.path.join(bundle, t["file"]))       # the capture's .tmp (no final rename)
        assert t["frames"] == (size - 44) // (2 * 3) and t["frames"] > 0.5 * 48000   # exactly what is in the file
        assert t["track_id"] == tid and t["start_frame"] >= 0                       # exact start noted
        res = c.restore_take(t["rel_path"])
        assert res["frames"] == t["frames"] and res["exact_start"]
        y, sr = sf.read(wav, always_2d=True)                 # the header is consistent again
        assert sr == 48000 and len(y) == t["frames"] and np.max(np.abs(y)) > 0.01
        clip = next(x for x in c.session.clips if x.id == res["clip_id"])
        assert clip.track_id == tid and clip.length_ticks == t["frames"]
        c.save_project()
        assert not os.path.exists(wav + ".rec.json")
        assert c.undo() and not any(x.id == res["clip_id"] for x in c.session.clips)
    finally:
        c.shutdown()                                        # a normal stop autosaves the unsaved undo (audit R1-3)
    c2 = StudioController()
    try:
        r2 = c2.open_project(bundle)
        assert r2["recovery"]["takes"] == [] and r2["recovery"]["autosave"]     # the take is saved, the undo autosaved
        c2.restore_autosave()
        assert not any(x.id == res["clip_id"] for x in c2.session.clips)
        c2.save_project()
    finally:
        c2.shutdown()
    c3 = StudioController()
    try:
        assert "recovery" not in c3.open_project(bundle)    # everything saved: nothing left to recover
    finally:
        c3.shutdown()


def test_kill_after_autosave_restores_the_session_before_the_crash(tmp_path):
    bundle, tid = _project(tmp_path)
    p = _child(tmp_path, "autosave", bundle)
    p.kill()
    p.wait(10)
    c = StudioController()
    try:
        r = c.open_project(bundle)
        assert c.session.track(tid).name != "edited before the crash"          # the project file is unchanged
        a = r["recovery"]["autosave"]
        assert a["revision"] > c.session.revision - 10 and a["clips"] == 1
        c.restore_autosave()
        assert c.session.track(tid).name == "edited before the crash" and c.session.track(tid).gain_db == -7.5
        assert c.dirty and c.asset_issues == []
        c.save_project()
        assert not os.path.exists(autosave_path(bundle))
    finally:
        c.shutdown()
    c2 = StudioController()
    try:
        r2 = c2.open_project(bundle)
        assert "recovery" not in r2 and c2.session.track(tid).name == "edited before the crash"
    finally:
        c2.shutdown()


def test_damaged_autosave_is_reported_not_loaded_and_discard_works(tmp_path):
    bundle, tid = _project(tmp_path)
    os.makedirs(os.path.dirname(autosave_path(bundle)), exist_ok=True)
    with open(autosave_path(bundle), "wb") as f:
        f.write(b'{"format": "dkpas-autosave", "version": 1, "session": {"tracks": "not a list"}}')
    c = StudioController()
    try:
        r = c.open_project(bundle)
        assert r["recovery"]["autosave"]["damaged"] is True
        with pytest.raises(Exception):
            c.restore_autosave()
        c.discard_autosave()
        assert not os.path.exists(autosave_path(bundle))
    finally:
        c.shutdown()


def test_autosave_interval_dirty_only_and_never_in_the_audio_path(tmp_path):
    bundle, tid = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        c.play(FAKE_A)                                      # the transport runs while autosave works
        c.start_autosave(1.0)
        time.sleep(1.6)
        assert not os.path.exists(autosave_path(bundle))   # unchanged project: nothing written
        ops.set_track(c, tid, gain_db=-3.0)
        t0 = time.monotonic()
        while not os.path.exists(autosave_path(bundle)) and time.monotonic() - t0 < 5.0:
            time.sleep(0.05)
        took = time.monotonic() - t0
        assert os.path.exists(autosave_path(bundle)) and took <= 1.0 + 1.5     # within the interval (+ a tick)
        payload = json.load(open(autosave_path(bundle), encoding="utf-8"))
        assert payload["revision"] == c.session.revision
        m1 = os.path.getmtime(autosave_path(bundle))
        time.sleep(2.5)
        assert os.path.getmtime(autosave_path(bundle)) == m1                     # idle: not rewritten
        st = c.status()
        assert st["state"] == "playing"
        c.save_project()
        assert not os.path.exists(autosave_path(bundle)) and not c.dirty
        assert c.autosave_error is None
    finally:
        c.shutdown()
    assert c._autosave_thread is None


def test_autosave_keeps_in_memory_midi(tmp_path):
    from dkpas.domain.model import Asset, Clip
    from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
    bundle, _tid = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        inst = ops.add_track(c, "instrument")["track_id"]
        data = write_smf_bytes(StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=[
            MidiEvent(0, "note_on", 0, 60, 100), MidiEvent(960, "note_off", 0, 60, 0)])]))
        import hashlib
        a = Asset(id="mem", kind="midi", name="mem", rel_path="assets/mem.mid",
                  sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
        setattr(a, "_smf_bytes", data)
        from dkpas.domain.undo import Command

        def ap(s, a=a):
            s.assets.append(a)
            s.clips.append(Clip(id="mc", track_id=inst, start_tick=0, length_ticks=960, kind="midi",
                                midi_asset_id="mem"))

        def un(s):
            s.assets = [x for x in s.assets if x.id != "mem"]
            s.clips = [x for x in s.clips if x.id != "mc"]
        c.execute_edit(Command("piano roll", ap, un))
        assert c.autosave_now() is not None
    finally:
        c.shutdown()                                        # the autosave stays for the next open
    c2 = StudioController()
    try:
        c2.open_project(bundle)
        c2.restore_autosave()
        mem = next(x for x in c2.session.assets if x.id == "mem")
        assert getattr(mem, "_smf_bytes", None) == data
        c2.save_project()                                    # the in-memory MIDI is written into the project
        assert os.path.isfile(os.path.join(bundle, "assets", "mem.mid"))
    finally:
        c2.shutdown()


def test_an_autosave_older_than_the_saved_project_is_dropped(tmp_path):
    import shutil
    bundle, tid = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        ops.set_track(c, tid, name="autosaved")
        assert c.autosave_now() is not None
        shutil.copy2(autosave_path(bundle), str(tmp_path / "old_autosave.json"))
        ops.set_track(c, tid, name="saved later")
        c.save_project()                                     # removes the autosave ...
    finally:
        c.shutdown()
    shutil.copy2(str(tmp_path / "old_autosave.json"), autosave_path(bundle))   # ... a crash came before that
    c2 = StudioController()
    try:
        r = c2.open_project(bundle)
        assert "recovery" not in r and c2.session.track(tid).name == "saved later"
        assert not os.path.exists(autosave_path(bundle))
    finally:
        c2.shutdown()


def test_every_window_of_an_interrupted_save_opens(tmp_path, monkeypatch):
    """The kill windows of save_session, reproduced exactly: (1) journal appended, manifest not yet replaced —
    roll forward from the fsynced temporary manifest; (2) the same without the temporary file — the previous
    committed manifest stays; (3) a journal line cut off mid-write — ignored; (4) the lock of a writer that was
    killed — taken over at once (a live writer's lock is respected)."""
    from dkpas.formats import project_io as pio
    bundle, tid = _project(tmp_path)
    s0, _r, _i = ProjectStore.open(bundle)
    s1 = s0.__class__.from_dict(s0.to_dict())
    s1.track(tid).name = "interrupted"

    class Killed(BaseException):
        pass

    def die(*_a, **_k):
        raise Killed()
    real_replace = os.replace
    monkeypatch.setattr(pio.os, "replace", die)            # the process "dies" right before the replace
    with pytest.raises(Killed):
        pio.save_session(bundle, s1, overwrite=True)
    monkeypatch.setattr(pio.os, "replace", real_replace)
    assert _valid(bundle).track(tid).name == "interrupted"  # (1) rolled forward
    s2 = s1.__class__.from_dict(s1.to_dict())
    s2.track(tid).name = "lost"
    monkeypatch.setattr(pio.os, "replace", die)
    with pytest.raises(Killed):
        pio.save_session(bundle, s2, overwrite=True)
    monkeypatch.setattr(pio.os, "replace", real_replace)
    os.remove(os.path.join(bundle, pio.MANIFEST_NAME + ".tmp"))
    assert _valid(bundle).track(tid).name == "interrupted"  # (2) the previous committed revision
    with open(os.path.join(bundle, pio.JOURNAL_NAME), "a", encoding="utf-8") as f:
        f.write('{"rev": 99, "sha256": "ab')                  # (3) a torn append
    assert _valid(bundle).track(tid).name == "interrupted"
    # (4) a lock left by a killed writer (its PID no longer exists) is taken over; a live writer's is not
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    with open(os.path.join(bundle, pio.LOCK_NAME), "w") as f:
        f.write(f"{dead.pid}\n")
    assert pio.acquire_lock(bundle)
    pio.release_lock(bundle)
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        with open(os.path.join(bundle, pio.LOCK_NAME), "w") as f:
            f.write(f"{live.pid}\n")
        assert not pio.acquire_lock(bundle)
    finally:
        live.kill()
        live.wait()
        os.remove(os.path.join(bundle, pio.LOCK_NAME))
