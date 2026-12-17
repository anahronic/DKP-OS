# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit R1-13: nothing grows without bound. Replacing a MIDI clip drops the replaced notes (undo brings them back);
shared-memory files of plugin instances left by a killed module process are removed when the next one starts."""
import os
import uuid

import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops
from dkpas.application import studio_controller as sc
from dkpas.plugins.host import sweep_stale_streams


def _midi_assets(c):
    return [a.id for a in c.session.assets if a.kind == "midi"]


def test_replacing_a_midi_clip_keeps_one_asset_and_undo_restores_the_old_one(tmp_path):
    c = StudioController()
    try:
        ops.new_project(c, str(tmp_path / "m.dkpas"), "m")
        tid = ops.add_track(c, "instrument", "Keys")["track_id"]
        r = ops.set_midi_clip(c, tid, [[0, 240, 60, 100]], 960)
        first = r["asset_id"]
        for i in range(20):                                    # the panel saves the grid after every change
            r = ops.set_midi_clip(c, tid, [[0, 240, 60 + i % 12, 100]], 960, clip_id=r["clip_id"])
        assert _midi_assets(c) == [r["asset_id"]]
        assert c.undo()
        assert len(_midi_assets(c)) == 1 and ops.get_midi_clip(c, r["clip_id"])["notes"][0][2] == 60 + 18 % 12
        for _ in range(19):
            assert c.undo()
        assert _midi_assets(c) == [first] and ops.get_midi_clip(c, r["clip_id"])["notes"] == [[0, 240, 60, 100]]
        while c.redo():
            pass
        assert _midi_assets(c) == [r["asset_id"]]
        c.save_project()
        mids = os.listdir(os.path.join(c.project_root, "assets", "midi"))
        assert len(mids) == 1, mids                             # no orphan .mid in the saved project
    finally:
        c.shutdown()


def test_an_asset_another_clip_still_uses_is_kept(tmp_path):
    import copy
    c = StudioController()
    try:
        ops.new_project(c, str(tmp_path / "m.dkpas"), "m")
        tid = ops.add_track(c, "instrument", "Keys")["track_id"]
        r = ops.set_midi_clip(c, tid, [[0, 240, 60, 100]], 960)
        twin = copy.deepcopy(next(x for x in c.session.clips if x.id == r["clip_id"]))
        twin.id, twin.start_tick = "cl-twin", 3840
        c.session.clips.append(twin)                            # a second clip on the same notes
        r2 = ops.set_midi_clip(c, tid, [[0, 240, 64, 100]], 960, clip_id=r["clip_id"])
        assert set(_midi_assets(c)) == {r["asset_id"], r2["asset_id"]}
    finally:
        c.shutdown()


def test_stale_plugin_streams_are_swept_and_nothing_else(tmp_path):
    d = tmp_path / "plugin-streams"
    d.mkdir()
    stale = [d / f"plugin-{uuid.uuid4().hex}.shm" for _ in range(3)]
    for p in stale:
        p.write_bytes(b"\0" * 4096)
    keep = [d / "plugins.json", d / "plugin-x.shm", d / "notes.txt"]
    for p in keep:
        p.write_bytes(b"{}")
    (d / f"plugin-{uuid.uuid4().hex}.shm.dir").mkdir()
    assert sweep_stale_streams(str(d)) == 3
    assert not any(p.exists() for p in stale) and all(p.exists() for p in keep)


def test_a_module_process_sweeps_its_own_folder_once_before_the_first_plugin(tmp_path, monkeypatch):
    state = tmp_path / "state"
    (state / "plugin-streams").mkdir(parents=True)
    stale = state / "plugin-streams" / f"plugin-{uuid.uuid4().hex}.shm"
    stale.write_bytes(b"\0" * 4096)
    monkeypatch.setenv("DKP_MODULE_STATE", str(state))
    monkeypatch.setattr(sc, "_STREAMS_SWEPT", False)
    c = StudioController()
    try:
        assert c._plugin_workdir() == str(state / "plugin-streams")
        assert not stale.exists()
        again = state / "plugin-streams" / f"plugin-{uuid.uuid4().hex}.shm"
        again.write_bytes(b"\0")                                # a live instance of this process: never swept
        c._plugin_workdir()
        assert again.exists()
    finally:
        c.shutdown()


def test_outside_a_module_the_shared_temporary_folder_is_never_swept(tmp_path, monkeypatch):
    monkeypatch.delenv("DKP_MODULE_STATE", raising=False)
    monkeypatch.setattr(sc, "_STREAMS_SWEPT", False)
    called = []
    import dkpas.plugins.host as host
    monkeypatch.setattr(host, "sweep_stale_streams", lambda d: called.append(d) or 0)
    c = StudioController()
    try:
        c._plugin_workdir()
        assert called == []                                     # other processes may use it at the same time
    finally:
        c.shutdown()
