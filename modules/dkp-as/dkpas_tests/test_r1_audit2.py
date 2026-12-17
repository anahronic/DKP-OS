# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Repeated independent audit DKP-DEV-011-R1-2, findings in the studio.

H1: a crafted Save-As record next to a project deletes or renames nothing (it named "." — the studio folder).
M1: the studio applies no edit whose result its own project reader refuses; a crafted recording note is refused.
M2: a damaged or foreign autosave is kept aside (bounded), never replaced by the next autosave.
M3: a take's note stays until the project is saved; discarding or postponing the autosave offers the take again.
M4: autosave writes are serialized — a later write never loses to an older snapshot.
L6: a file system without file locks is reported as such, not as "locked by another writer".
Also: the graph compiler trusts the decoded audio, not the asset record's frame count (found by fuzzing)."""
import errno
import json
import os
import sys
import threading
import time

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.application import autosave as AS
from dkpas.application.project_store import ProjectStore, StoreError
from dkpas.application.studio_controller import ControllerError, DEV_DUPLEX, DeviceConfig
from dkpas.native_bridge import is_available

native = pytest.mark.skipif(not is_available(), reason="PLATFORM: native lib not built")
FAKE_A = DeviceConfig.test("fakeA", mode=DEV_DUPLEX)


def _project(folder, name="Song"):
    import soundfile as sf
    c = StudioController()
    try:
        bundle = str(folder / f"{name}.dkpas")
        ops.new_project(c, bundle, name)
        tid = ops.add_track(c, "audio")["track_id"]
        src = str(folder / f"{name}.wav")
        sf.write(src, np.zeros((4800, 2)), 48000, subtype="PCM_24")
        clip = ops.import_audio(c, src, tid)["clip_id"]
        c.save_project()
    finally:
        c.shutdown()
    return bundle, tid, clip


def _link_dir(target, link):
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


# ------------------------------------------------------------------ H1
@pytest.mark.parametrize("field,value", [("staging", "."), ("staging", ""), ("staging", ".."),
                                         ("staging", "Album.dkpas"), ("staging", "keep.txt"),
                                         ("staging", ".Album.staging-0123abcd.dkpas"), ("backup", "Album.dkpas"),
                                         ("backup", "."), ("dest", "Album.dkpas")])
def test_a_crafted_save_as_record_deletes_or_renames_nothing(tmp_path, field, value):
    studio = tmp_path / "studio"
    studio.mkdir()
    song, _t, _c = _project(studio, "Song")
    album, _t2, _c2 = _project(studio, "Album")
    (studio / "keep.txt").write_text("user file")
    (studio / ".Album.staging-0123abcd.dkpas").mkdir()
    record = {"dest": "Song.dkpas", "staging": ".Song.staging-0123abcd.dkpas", "backup": ".Song.backup-89abcdef.dkpas"}
    record[field] = value
    (studio / ".Song.dkpas.dkpas-txn.json").write_text(json.dumps(record))
    with pytest.raises(StoreError) as e:
        ProjectStore.open(song)
    assert e.value.code == "invalid_project" and "nothing was changed" in str(e.value)
    assert os.path.isfile(os.path.join(album, "manifest.json")) and (studio / "keep.txt").is_file()
    assert os.path.isfile(os.path.join(song, "manifest.json"))
    assert (studio / ".Album.staging-0123abcd.dkpas").is_dir()
    assert sorted(p.name for p in studio.iterdir() if p.name.endswith(".dkpas")) == \
        [".Album.staging-0123abcd.dkpas", "Album.dkpas", "Song.dkpas"]


def test_a_working_folder_that_is_a_link_is_not_followed(tmp_path):
    studio = tmp_path / "studio"
    studio.mkdir()
    song, _t, _c = _project(studio, "Song")
    precious = tmp_path / "precious"
    precious.mkdir()
    (precious / "data.txt").write_text("keep")
    _link_dir(precious, studio / ".Song.staging-0123abcd.dkpas")
    (studio / ".Song.dkpas.dkpas-txn.json").write_text(json.dumps(
        {"dest": "Song.dkpas", "staging": ".Song.staging-0123abcd.dkpas", "backup": ".Song.backup-89abcdef.dkpas"}))
    with pytest.raises(StoreError):
        ProjectStore.open(song)
    assert (precious / "data.txt").read_text() == "keep"


def test_a_genuine_interrupted_save_as_still_recovers(tmp_path):
    studio = tmp_path / "studio"
    studio.mkdir()
    song, _t, _c = _project(studio, "Song")
    (studio / ".Song.staging-0123abcd.dkpas").mkdir()                       # our own unfinished copy
    (studio / ".Song.dkpas.dkpas-txn.json").write_text(json.dumps(
        {"dest": "Song.dkpas", "staging": ".Song.staging-0123abcd.dkpas", "backup": ".Song.backup-89abcdef.dkpas"}))
    ProjectStore.open(song)
    assert not (studio / ".Song.staging-0123abcd.dkpas").exists()
    assert not (studio / ".Song.dkpas.dkpas-txn.json").exists()


# ------------------------------------------------------------------ M1
def test_an_edit_the_reader_would_refuse_is_not_applied(tmp_path):
    bundle, tid, clip = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        ops.set_track(c, tid, name="first")
        c.undo()                                                            # a redo is waiting
        before = (c.session.revision, [x.start_tick for x in c.session.clips])
        with pytest.raises(ControllerError) as e:
            ops.move_clip(c, clip, 1e9)                                     # beyond 2^40 ticks
        assert e.value.code == "invalid"
        assert (c.session.revision, [x.start_tick for x in c.session.clips]) == before
        assert c.redo() and c.session.track(tid).name == "first"            # the redo survived the refusal
        with pytest.raises(ControllerError) as e:
            c.live_set_slot(tid, 1, {"clip_id": clip, "follow_after": 5e6})
        assert e.value.code == "invalid"
        c.live_set_slot(tid, 1, {"clip_id": clip, "follow_after": 4.0})
        c.save_project()
        ProjectStore.open(bundle)                                           # what the studio saved, it opens
    finally:
        c.shutdown()


@pytest.mark.parametrize("note", [{"channels": 1000}, {"sample_rate": 10 ** 12}, {"position": -5},
                                  {"track_id": ["x"]}, {"channels": 2.5}, {"scene": 300}])
def test_a_crafted_recording_note_is_refused(tmp_path, note):
    bundle, tid, _clip = _project(tmp_path)
    rec = os.path.join(bundle, "assets", "rec")
    os.makedirs(rec, exist_ok=True)
    with open(os.path.join(rec, "t.wav"), "wb") as f:
        f.write(b"RIFF" + b"\0" * 40 + b"\0" * 6000)
    base = {"track_id": tid, "sample_rate": 48000, "channels": 2, "start_frame": 0, "position": 0}
    base.update(note)
    with open(os.path.join(rec, "t.wav.rec.json"), "w") as f:
        json.dump(base, f)
    c = StudioController()
    try:
        r = c.open_project(bundle)
        takes = r["recovery"]["takes"]
        assert len(takes) == 1 and "error" in takes[0], takes
        with pytest.raises(ControllerError):
            c.restore_take("assets/rec/t.wav")
    finally:
        c.shutdown()


# ------------------------------------------------------------------ M2
def test_damaged_and_foreign_autosaves_are_kept_aside_and_bounded(tmp_path):
    bundle, tid, _clip = _project(tmp_path)
    other, _t, _c = _project(tmp_path, "Other")
    c = StudioController()
    try:
        c.open_project(other)
        ops.set_track(c, _t, name="other project")
        c.autosave_now()
    finally:
        c.stop_autosave()
    foreign = open(AS.autosave_path(other), "rb").read()
    for i in range(7):
        os.makedirs(os.path.dirname(AS.autosave_path(bundle)), exist_ok=True)
        with open(AS.autosave_path(bundle), "wb") as f:
            f.write(foreign if i == 0 else b"{damaged %d" % i)
        c = StudioController()
        try:
            r = c.open_project(bundle)
            a = r["recovery"]["autosave"]
            assert a["damaged"] and a["kept_as"].startswith("autosave/" + ("foreign-" if i == 0 else "damaged-"))
            ops.set_track(c, tid, gain_db=-float(i + 1))
            assert c.autosave_now() is not None
        finally:
            c.shutdown()
        os.remove(AS.autosave_path(bundle))
        time.sleep(1.05)                                                    # a new name per second
    kept = [n for n in os.listdir(os.path.dirname(AS.autosave_path(bundle))) if n != "autosave.json"]
    assert len(kept) == AS.KEEP_ASIDE, kept
    assert not any(n.startswith("foreign-") for n in kept)                  # the oldest went


# ------------------------------------------------------------------ M3
@native
@pytest.mark.parametrize("decision", ["discard", "keep"])
def test_a_take_held_only_by_a_dropped_autosave_is_offered_again(tmp_path, decision):
    bundle, tid, _clip = _project(tmp_path)
    c = StudioController()
    c.open_project(bundle)
    c.set_record_armed(tid, True)
    c.start_recording(None, FAKE_A)
    time.sleep(0.6)
    r = c.stop_recording()
    assert c.autosave_now() is not None
    c.stop_autosave()                                                       # the process "crashes" here
    take_rel = os.path.relpath(r["path"], bundle).replace(os.sep, "/")
    assert os.path.exists(r["path"] + ".rec.json")                          # the note outlives the autosave
    c2 = StudioController()
    try:
        r2 = c2.open_project(bundle)
        assert r2["recovery"]["autosave"] and r2["recovery"]["takes"] == []  # the autosave holds the take
        if decision == "discard":
            c2.discard_autosave()
        else:
            kept = c2.keep_autosave_aside()
            assert kept.startswith("autosave/kept-") and os.path.isfile(os.path.join(bundle, kept))
        takes = c2.recovery()["takes"]
        assert [t["rel_path"] for t in takes] == [take_rel], takes          # offered again, not orphaned
        c2.restore_take(take_rel)
        c2.save_project()
        assert not os.path.exists(r["path"] + ".rec.json")
    finally:
        c2.shutdown()


# ------------------------------------------------------------------ M4
def test_a_later_autosave_never_loses_to_an_older_snapshot(tmp_path, monkeypatch):
    bundle, tid, _clip = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        ops.set_track(c, tid, name="older")
        real = AS.write_autosave
        slow_rev = c.session.revision

        def slow(root, snap, saved):
            if snap.revision == slow_rev:
                time.sleep(0.6)                                             # the periodic write is slow (a disk)
            return real(root, snap, saved)
        monkeypatch.setattr(AS, "write_autosave", slow)
        t = threading.Thread(target=c.autosave_now)
        t.start()
        time.sleep(0.1)
        ops.set_track(c, tid, name="newer")                                 # an edit while the old write runs
        c.autosave_now()                                                    # e.g. the final autosave of a stop
        t.join()
        assert AS.read_autosave(bundle)["session"].track(tid).name == "newer"
    finally:
        monkeypatch.undo()
        c.shutdown()


# ------------------------------------------------------------------ L6
def test_a_file_system_without_locks_is_reported_as_such(tmp_path, monkeypatch):
    from dkpas.formats import project_io as pio
    bundle, _tid, _clip = _project(tmp_path)

    def no_locks(*a, **k):
        raise OSError(errno.ENOLCK, "No locks available")
    if os.name == "nt":
        import msvcrt
        monkeypatch.setattr(msvcrt, "locking", no_locks)
    else:
        import fcntl
        monkeypatch.setattr(fcntl, "flock", no_locks)
    t0 = time.monotonic()
    with pytest.raises(pio.LockUnsupported) as e:
        pio.acquire_lock(bundle)
    assert time.monotonic() - t0 < 1.0 and "does not support file locks" in str(e.value)


@pytest.mark.skipif(sys.platform != "win32", reason="PLATFORM: Windows has no O_NOFOLLOW (POSIX: test_r1_audit_lock)")
def test_a_lock_file_that_is_a_junction_is_refused(tmp_path):
    from dkpas.formats import project_io as pio
    bundle, _tid, _clip = _project(tmp_path)
    target = tmp_path / "elsewhere"
    target.mkdir()
    lock = os.path.join(bundle, pio.LOCK_NAME)
    if os.path.exists(lock):
        os.remove(lock)
    _link_dir(target, lock)
    with pytest.raises(pio.ProjectIOError):
        pio.acquire_lock(bundle)
    assert os.listdir(target) == []


# ------------------------------------------------------------------ the compiler and the asset record
@native
def test_the_compiler_trusts_the_decoded_audio_not_the_record(tmp_path):
    from dkpas.application.session_compiler import compile_session
    bundle, tid, clip = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        snap, loader = c.snapshot()
        snap.assets[0].frames = 10 ** 9                                     # a record longer than its file
        compile_session(snap, loader).destroy()
        snap.takes[0].start_frame = 10 ** 6                                 # a take beyond the file: nothing to play
        compile_session(snap, loader).destroy()
    finally:
        c.shutdown()


@native
def test_a_live_midi_slot_beyond_the_engine_limit_is_a_typed_refusal(tmp_path):
    """Found by the command-sequence fuzzer (methodology 3): a MIDI clip of 1.4 million beats put into a Live cell
    reached the engine, which refused it untyped. The cell refuses it; a project that carries one compiles to a typed
    error."""
    from dkpas.application.session_compiler import CompileError, compile_session
    bundle, tid, _clip = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        inst = ops.add_track(c, "instrument")["track_id"]
        long_clip = ops.set_midi_clip(c, inst, [[0, 240, 60, 100]], 1_365_511_818)["clip_id"]
        with pytest.raises(ControllerError) as e:
            c.live_set_slot(inst, 7, {"clip_id": long_clip})
        assert e.value.code == "invalid"
        ok_clip = ops.set_midi_clip(c, inst, [[0, 240, 60, 100]], 3840)["clip_id"]
        c.live_set_slot(inst, 7, {"clip_id": ok_clip})
        snap, loader = c.snapshot()
        snap.slots[0].length = 1_365_511_818                              # as a crafted project would carry it
        with pytest.raises(CompileError) as e:
            compile_session(snap, loader).destroy()
        assert e.value.code == "invalid"
    finally:
        c.shutdown()
