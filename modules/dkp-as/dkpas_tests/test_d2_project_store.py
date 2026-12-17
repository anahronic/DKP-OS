# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D2 / AS8R-02 (S-30): transactional Save / Save As / Open, safe asset paths, recovery after a kill.

Negative controls (supplier v0.7.0 behaviour, reproduced before the fix): Save As with overwrite deleted the
destination before copying (old project lost when a source was missing); Save As onto the current folder deleted
the project's own assets; assets were joined without containment and loaded from the cwd."""
import json
import os
import shutil
import subprocess
import sys
import textwrap

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application.project_store import (ProjectStore, StoreError, check_rel_path, recover, resolve)
from dkpas.application.studio_controller import ControllerError
from dkpas.formats import load_session, read_audio, save_session
from dkpas_tests.test_as7_integration import _project_with_clip

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_ROOT = os.path.dirname(HERE)


def _tree(path):
    """Relative file -> bytes of a folder (to prove a folder is byte-for-byte unchanged)."""
    out = {}
    for d, _dirs, files in os.walk(path):
        for f in files:
            full = os.path.join(d, f)
            out[os.path.relpath(full, path).replace(os.sep, "/")] = open(full, "rb").read()
    return out


def _ctrl(tmp_path, name="src"):
    bundle, sess = _project_with_clip(tmp_path / name, clip_ticks=480, tail=0.0)
    c = StudioController()
    c.open_project(bundle)
    return c, bundle


# ------------------------------------------------------------------ paths
@pytest.mark.parametrize("rel", ["../x.wav", "a/../../x.wav", "/etc/passwd", "C:/Windows/win.ini", "C:x.wav",
                                 "a//b.wav", "./a.wav", "assets/x.wav:stream", "assets/CON", "assets/nul.wav",
                                 "manifest.json", "backups/m.json", "journal.jsonl", "", "a\x00b", "assets/x. ",
                                 "file://host/x.wav", "\\\\server\\share\\x.wav"])
def test_unsafe_asset_paths_are_refused(rel):
    with pytest.raises(StoreError) as e:
        check_rel_path(rel)
    assert e.value.code == "unsafe_path"


def test_safe_paths_accepted():
    assert check_rel_path("assets/a1/take 1.wav") == "assets/a1/take 1.wav"
    assert check_rel_path("midi\\t1.mid") == "midi/t1.mid"


def _make_dir_link(link, target):
    """Symbolic link (POSIX) or junction (Windows, no privilege needed) to a folder."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_links_inside_the_project_are_refused(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.wav").write_bytes(b"x" * 10)
    root = tmp_path / "p.dkpas"
    (root / "assets").mkdir(parents=True)
    _make_dir_link(root / "assets" / "ext", outside)
    with pytest.raises(StoreError) as e:
        resolve(str(root), "assets/ext/secret.wav")
    assert e.value.code == "unsafe_path"


# ------------------------------------------------------------------ open
def test_open_with_external_asset_path_refused_and_old_project_kept(tmp_path):
    c, bundle = _ctrl(tmp_path)
    evil_bundle, sess = _project_with_clip(tmp_path / "evil", clip_ticks=480, tail=0.0)
    sess.assets[0].rel_path = "../../outside.wav"
    save_session(evil_bundle, sess, overwrite=True)
    before = (c.session.id, c.project_root, c.session.revision)
    with pytest.raises(ControllerError) as e:
        c.open_project(evil_bundle)
    assert e.value.code == "unsafe_path"
    assert (c.session.id, c.project_root, c.session.revision) == before


def test_open_bad_manifest_leaves_current_project(tmp_path):
    c, bundle = _ctrl(tmp_path)
    bad = tmp_path / "bad.dkpas"
    bad.mkdir()
    (bad / "manifest.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ControllerError) as e:
        c.open_project(str(bad))
    assert e.value.code == "invalid_project" and c.project_root == bundle
    not_project = tmp_path / "plain"
    not_project.mkdir()
    with pytest.raises(ControllerError) as e:
        c.open_project(str(not_project))
    assert e.value.code == "not_a_project"


def test_missing_or_changed_asset_is_a_typed_error_before_play_render_save(tmp_path):
    bundle, _sess = _project_with_clip(tmp_path / "p", clip_ticks=480, tail=0.0)
    wav = os.path.join(bundle, "assets", "sine", "s.wav")
    data = bytearray(open(wav, "rb").read())
    data[-10] ^= 0xFF                                    # same size, different content
    open(wav, "wb").write(bytes(data))
    c = StudioController()
    info = c.open_project(bundle)
    assert [i["problem"] for i in info["asset_issues"]] == ["hash"]
    for action in (lambda: c.export(str(tmp_path / "o.wav")), lambda: c.save_project(),
                   lambda: c.save_project_as(str(tmp_path / "x.dkpas"))):
        with pytest.raises(ControllerError) as e:
            action()
        assert e.value.code == "missing_asset"
    assert not os.path.exists(tmp_path / "o.wav") and not os.path.exists(tmp_path / "x.dkpas")
    os.remove(wav)
    info = StudioController().open_project(bundle)
    assert [i["problem"] for i in info["asset_issues"]] == ["missing"]


def test_no_cwd_fallback_for_assets(tmp_path, monkeypatch):
    bundle, sess = _project_with_clip(tmp_path / "p", clip_ticks=480, tail=0.0)
    monkeypatch.chdir(bundle)                            # the file exists relative to the cwd …
    c = StudioController(sess, project_root=None)        # … but the session has no project folder
    with pytest.raises(ControllerError) as e:
        c.export(str(tmp_path / "o.wav"))
    assert e.value.code == "missing_asset"


def test_file_replaced_after_snapshot_is_detected(tmp_path):
    c, bundle = _ctrl(tmp_path)
    snap, loader = c.snapshot()
    other, _ = _project_with_clip(tmp_path / "other", clip_ticks=480, tail=0.0)
    c.open_project(other)                                # project switch during an export
    wav = os.path.join(bundle, "assets", "sine", "s.wav")
    assert read_audio(wav) is not None
    assert loader(snap.assets[0]) is not None            # still the snapshot's folder, verified
    data = bytearray(open(wav, "rb").read())
    data[-4] ^= 0x01
    open(wav, "wb").write(bytes(data))
    with pytest.raises(ControllerError) as e:
        loader(snap.assets[0])
    assert e.value.code == "hash_mismatch"


# ------------------------------------------------------------------ save
def test_save_in_place_keeps_assets_and_writes_manifest(tmp_path):
    c, bundle = _ctrl(tmp_path)
    assets_before = {k: v for k, v in _tree(bundle).items() if k.startswith("assets/")}
    c.set_gain("t1", -6.0)
    assert c.dirty
    assert c.save_project() == bundle and not c.dirty
    after = _tree(bundle)
    assert {k: v for k, v in after.items() if k.startswith("assets/")} == assets_before
    assert load_session(bundle)[0].track("t1").gain_db == -6.0
    # Save As onto the current folder is an in-place save, never "delete then copy" (supplier lost the assets)
    assert c.save_project_as(bundle, overwrite=True) == bundle
    assert {k: v for k, v in _tree(bundle).items() if k.startswith("assets/")} == assets_before


def test_save_as_existing_destination_requires_confirmation_and_a_project(tmp_path):
    c, bundle = _ctrl(tmp_path)
    folder = tmp_path / "docs.dkpas"
    folder.mkdir()
    (folder / "letter.txt").write_text("user data", encoding="utf-8")
    snapshot = _tree(folder)
    with pytest.raises(ControllerError) as e:
        c.save_project_as(str(folder))
    assert e.value.code == "exists"
    with pytest.raises(ControllerError) as e:
        c.save_project_as(str(folder), overwrite=True)    # not a project: never replaced, even if confirmed
    assert e.value.code == "not_a_project" and _tree(folder) == snapshot
    other, _ = _project_with_clip(tmp_path / "old", clip_ticks=960, tail=0.0)
    old_tree = _tree(other)
    c.set_gain("t1", -3.0)
    assert c.save_project_as(other, overwrite=True) == other
    assert load_session(other)[0].track("t1").gain_db == -3.0
    kept = [p for p in os.listdir(os.path.dirname(other)) if ".replaced-" in p]
    assert len(kept) == 1                                 # the previous project is kept, not deleted
    assert _tree(os.path.join(os.path.dirname(other), kept[0])) == old_tree
    assert c.project_root == other and c.last_save.replaced_backup


def test_save_as_failures_leave_destination_and_no_staging(tmp_path, monkeypatch):
    c, bundle = _ctrl(tmp_path)
    other, _ = _project_with_clip(tmp_path / "old", clip_ticks=960, tail=0.0)
    old_tree = _tree(other)
    parent = os.path.dirname(other)
    # 1) source asset changed after open -> hash mismatch while copying
    wav = os.path.join(bundle, "assets", "sine", "s.wav")
    original = open(wav, "rb").read()
    data = bytearray(original)
    data[-6] ^= 0x10
    open(wav, "wb").write(bytes(data))
    with pytest.raises(ControllerError) as e:
        c.save_project_as(other, overwrite=True)
    assert e.value.code == "hash_mismatch"
    open(wav, "wb").write(original)
    # 2) source missing (supplier: the destination was already deleted at this point)
    os.rename(wav, wav + ".moved")
    with pytest.raises(ControllerError) as e:
        c.save_project_as(other, overwrite=True)
    assert e.value.code == "missing_asset"
    os.rename(wav + ".moved", wav)
    # 3) disk full during the copy
    from dkpas.application import project_store as PS

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(PS, "_copy_verified", full)
    with pytest.raises(ControllerError) as e:
        c.save_project_as(other, overwrite=True)
    assert e.value.code == "io"
    monkeypatch.undo()
    # 4) the final rename fails -> the old project is renamed back
    real_replace = os.replace
    calls = []

    def flaky(a, b):
        calls.append((a, b))
        if len(calls) == 3:          # 1: manifest in staging, 2: old project aside, 3: staging -> destination
            raise PermissionError(13, "in use")
        return real_replace(a, b)
    monkeypatch.setattr(PS.os, "replace", flaky)
    with pytest.raises(ControllerError) as e:
        c.save_project_as(other, overwrite=True)
    assert e.value.code == "io"
    monkeypatch.undo()
    assert _tree(other) == old_tree
    leftovers = [p for p in os.listdir(parent) if p.startswith(".") or ".replaced-" in p]
    assert leftovers == [], leftovers
    assert c.project_root == bundle


def test_in_memory_midi_is_written_with_real_hash(tmp_path):
    from dkpas.domain.model import Asset
    from dkpas.midi import MidiEvent, MidiTrack, StandardMidiFile, notes_to_events, write_smf_bytes
    c, bundle = _ctrl(tmp_path)
    evs = notes_to_events([(0, 480, 0, 60, 100)]) + [MidiEvent(960, "eot")]
    smf = StandardMidiFile(1, 960, [MidiTrack(name="t", events=evs)])
    raw = write_smf_bytes(smf)
    a = Asset(id="m1", kind="midi", name="t.mid", rel_path="midi/t1.mid", sha256="0" * 64, size_bytes=len(raw))
    a._smf_bytes = raw
    c.session.assets.append(a)
    dest = str(tmp_path / "with_midi.dkpas")
    c.save_project_as(dest)
    on_disk = open(os.path.join(dest, "midi", "t1.mid"), "rb").read()
    assert on_disk == raw
    s2, _ = load_session(dest)
    m = next(x for x in s2.assets if x.id == "m1")
    import hashlib
    assert m.sha256 == hashlib.sha256(raw).hexdigest() and m.size_bytes == len(raw)
    assert StudioController().open_project(dest)["asset_issues"] == []


# ------------------------------------------------------------------ crash recovery
_KILL = textwrap.dedent("""
    import os, sys
    sys.path.insert(0, sys.argv[1])
    from dkpas.application import project_store as PS
    from dkpas.formats import load_session
    sess, _ = load_session(sys.argv[2])
    real = os.replace
    n = [0]
    def dying(a, b):
        n[0] += 1
        if n[0] == int(sys.argv[4]):
            os._exit(9)                                   # killed in the middle of the commit
        return real(a, b)
    PS.os.replace = dying
    PS.ProjectStore.save(sess, sys.argv[2], sys.argv[3], replace=True)
""")


# os.replace calls of a Save As over a project: 1 — manifest inside staging, 2 — old project aside,
# 3 — staging -> destination. The process dies before the numbered call.
@pytest.mark.parametrize("kill_at,expect", [(3, "rolled_forward"), (2, "cleaned")])
def test_kill_during_commit_is_recovered_on_open(tmp_path, kill_at, expect):
    src, _ = _project_with_clip(tmp_path / "src", clip_ticks=480, tail=0.0)
    s, _m = load_session(src)
    s.track("t1").gain_db = -9.0
    save_session(src, s, overwrite=True)
    dest, _ = _project_with_clip(tmp_path / "dst", clip_ticks=960, tail=0.0)
    old_tree = _tree(dest)
    script = tmp_path / "kill.py"
    script.write_text(_KILL, encoding="utf-8")
    r = subprocess.run([sys.executable, str(script), MODULE_ROOT, src, dest, str(kill_at)], timeout=120)
    assert r.returncode == 9
    assert os.path.isfile(os.path.join(os.path.dirname(dest), "." + os.path.basename(dest) + ".dkpas-txn.json"))
    assert recover(dest) == expect
    sess, root, issues = ProjectStore.open(dest)
    assert issues == []
    parent = os.path.dirname(dest)
    if expect == "rolled_forward":                          # killed after the old project was moved aside
        assert sess.track("t1").gain_db == -9.0
        kept = [p for p in os.listdir(parent) if ".replaced-" in p]
        assert len(kept) == 1 and _tree(os.path.join(parent, kept[0])) == old_tree
    else:                                                   # killed before anything was renamed
        assert _tree(dest) == old_tree
    assert not [p for p in os.listdir(parent) if p.startswith(".")]


def test_incomplete_staging_rolls_back_to_old_project(tmp_path):
    dest, _ = _project_with_clip(tmp_path / "dst", clip_ticks=960, tail=0.0)
    old_tree = _tree(dest)
    parent, name = os.path.split(dest)
    stem = name[: -len(".dkpas")]                           # the names the studio makes (audit 2, H1: only those)
    backup = os.path.join(parent, f".{stem}.backup-deadbeef.dkpas")
    staging = os.path.join(parent, f".{stem}.staging-deadbeef.dkpas")
    os.replace(dest, backup)                                # state after a kill: old moved aside, copy unfinished
    os.mkdir(staging)
    open(os.path.join(staging, "manifest.json"), "w").write("{")
    with open(os.path.join(parent, f".{name}.dkpas-txn.json"), "w") as f:
        json.dump({"dest": name, "staging": os.path.basename(staging), "backup": os.path.basename(backup)}, f)
    s, root, issues = ProjectStore.open(dest)               # open runs the recovery
    assert _tree(dest) == old_tree and issues == []
    assert not [p for p in os.listdir(parent) if p.startswith(".")]


# ------------------------------------------------------------------ GUI
@pytest.fixture
def gui(qapp, monkeypatch):
    from PySide6 import QtWidgets
    from dkpas.gui import MainWindow
    asked = []
    answers = {"value": QtWidgets.QMessageBox.StandardButton.No}

    def question(*a, **k):
        asked.append(a[2] if len(a) > 2 else "")
        return answers["value"]
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", question)
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: asked.append("warning:" + str(a[2])))
    w = MainWindow()
    yield w, asked, answers
    w._ctrl.shutdown()
    w.deleteLater()


@pytest.fixture(scope="module")
def qapp():
    from PySide6 import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)


def test_gui_open_uses_folder_picker_and_failed_open_keeps_project(gui, tmp_path, monkeypatch):
    from PySide6 import QtWidgets
    w, asked, answers = gui
    good, _ = _project_with_clip(tmp_path / "g", clip_ticks=480, tail=0.0)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory", lambda *a, **k: good)
    assert w._file_open() is True and w._ctrl.project_root == good and w.session is w._ctrl.session
    bad = tmp_path / "bad.dkpas"
    bad.mkdir()
    (bad / "manifest.json").write_text("{", encoding="utf-8")
    monkeypatch.setattr(QtWidgets.QFileDialog, "getExistingDirectory", lambda *a, **k: str(bad))
    sid = w.session.id
    assert w._file_open() is False and w._ctrl.project_root == good and w.session.id == sid
    assert any(str(x).startswith("warning:") for x in asked)


def test_gui_save_in_place_and_save_as_needs_confirmation(gui, tmp_path, monkeypatch):
    from PySide6 import QtWidgets
    w, asked, answers = gui
    good, _ = _project_with_clip(tmp_path / "g", clip_ticks=480, tail=0.0)
    assert w.open_project_path(good)
    w._ctrl.set_gain("t1", -2.0)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                        lambda *a, **k: pytest.fail("Save must not ask for a path for an opened project"))
    assert w._file_save() is True and load_session(good)[0].track("t1").gain_db == -2.0
    other, _ = _project_with_clip(tmp_path / "o", clip_ticks=960, tail=0.0)
    old_tree = _tree(other)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *a, **k: (other, ""))
    answers["value"] = QtWidgets.QMessageBox.StandardButton.No
    assert w._file_save_as() is False and _tree(other) == old_tree      # declined: nothing replaced
    answers["value"] = QtWidgets.QMessageBox.StandardButton.Yes
    assert w._file_save_as() is True and load_session(other)[0].track("t1").gain_db == -2.0


def test_gui_open_asks_before_discarding_unsaved_changes(gui, tmp_path):
    from PySide6 import QtWidgets
    w, asked, answers = gui
    a, _ = _project_with_clip(tmp_path / "a", clip_ticks=480, tail=0.0)
    b, _ = _project_with_clip(tmp_path / "b", clip_ticks=480, tail=0.0)
    assert w.open_project_path(a)
    w._ctrl.set_gain("t1", -1.0)
    answers["value"] = QtWidgets.QMessageBox.StandardButton.No
    assert w.open_project_path(b) is False and w._ctrl.project_root == a
    answers["value"] = QtWidgets.QMessageBox.StandardButton.Yes
    assert w.open_project_path(b) is True and w._ctrl.project_root == b
