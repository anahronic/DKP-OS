# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-11: at least 100 sequential edits across timeline, MIDI and mixer through the product operations (the ones
the DKP OS panel calls), interleaved with undo and redo. Required: after every undo/redo the project equals the
recorded state of that point (canonical project content, revision numbers excluded); undoing everything returns
the initial project, redoing everything the final one; the source files of the project keep their SHA-256 and the
saved project reopens to the same content."""
import hashlib
import json
import os
import random

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application import project_ops as ops


def _canon(session) -> str:
    d = session.to_dict()
    d.pop("revision", None)
    return json.dumps(d, sort_keys=True)


def _hashes(bundle):
    out = {}
    for dp, _dirs, files in os.walk(os.path.join(bundle, "assets")):
        for f in files:
            p = os.path.join(dp, f)
            out[os.path.relpath(p, bundle)] = hashlib.sha256(open(p, "rb").read()).hexdigest()
    return out


def test_hundred_edits_with_undo_and_redo_restore_every_state(tmp_path, monkeypatch):
    import soundfile as sf
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    c = StudioController()
    try:
        bundle = str(tmp_path / "u.dkpas")
        ops.new_project(c, bundle, "Undo")
        aud = ops.add_track(c, "audio")["track_id"]
        inst = ops.add_track(c, "instrument")["track_id"]
        src = str(tmp_path / "s.wav")
        sf.write(src, np.stack([0.2 * np.sin(np.arange(48000) * 0.05)] * 2, axis=1), 48000, subtype="PCM_24")
        clip = ops.import_audio(c, src, aud)["clip_id"]
        c.save_project()
        sources = _hashes(bundle)
        rnd = random.Random(5)
        states = [_canon(c.session)]
        midi_clip = None
        edits = 0
        while edits < 110:
            k = rnd.randrange(9)
            if k == 0:
                ops.set_track(c, aud, gain_db=round(rnd.uniform(-24, 6), 2))
            elif k == 1:
                ops.set_track(c, rnd.choice([aud, inst]), pan=round(rnd.uniform(-1, 1), 2))
            elif k == 2:
                ops.set_track(c, aud, muted=rnd.random() < 0.5)
            elif k == 3:
                ops.set_track(c, inst, solo=rnd.random() < 0.5)
            elif k == 4:
                notes = [[rnd.randrange(0, 3840, 240), 240 * rnd.randint(1, 4), rnd.randint(40, 90), rnd.randint(30, 127)]
                         for _ in range(rnd.randint(1, 12))]
                midi_clip = ops.set_midi_clip(c, inst, notes, 3840, clip_id=midi_clip)["clip_id"]
            elif k == 5:
                pts = sorted([[rnd.randrange(0, 7680), round(rnd.uniform(-40, 0), 1)] for _ in range(rnd.randint(0, 5))])
                ops.set_automation(c, aud, "volume", pts)
            elif k == 6:                                                   # timeline: move, split, trim, delete
                from dkpas.application.render_plan import clip_frame_span
                cids = [x.id for x in c.session.clips if x.track_id == aud]
                cid = rnd.choice(cids)
                a, b = clip_frame_span(next(x for x in c.session.clips if x.id == cid), c.session)
                op = rnd.randrange(4)
                if op == 0 or b - a < 4800:
                    ops.move_clip(c, cid, round(rnd.uniform(0, 3), 3))
                elif op == 1:
                    ops.split_clip(c, cid, (a + (b - a) // 2) / 48000)
                elif op == 2:
                    ops.trim_clip(c, cid, start_s=(a + 960) / 48000)
                elif len(cids) > 1:
                    ops.delete_clip(c, cid)
                else:
                    ops.trim_clip(c, cid, end_s=(b - 960) / 48000)
            elif k == 7:
                ops.set_track(c, inst, name=f"Keys {rnd.randrange(1000)}")
            else:
                ops.add_track(c, rnd.choice(["audio", "instrument", "aux"]))
            edits += 1
            states.append(_canon(c.session))
            if rnd.random() < 0.25 and len(states) > 2:                    # undo a few, check, redo them back
                n = rnd.randint(1, min(5, len(states) - 1))
                for i in range(1, n + 1):
                    assert c.undo()
                    assert _canon(c.session) == states[-1 - i], f"undo {i} after edit {edits}"
                for i in range(n - 1, -1, -1):
                    assert c.redo()
                    assert _canon(c.session) == states[-1 - i], f"redo to {i} after edit {edits}"
        assert edits >= 100
        depth = min(len(states) - 1, c.stack.limit)
        for i in range(1, depth + 1):                                       # all the way back ...
            assert c.undo()
            assert _canon(c.session) == states[-1 - i]
        for i in range(depth - 1, -1, -1):                                   # ... and forward again
            assert c.redo()
            assert _canon(c.session) == states[-1 - i]
        final = _canon(c.session)
        c.save_project()
    finally:
        c.shutdown()
    assert {k: v for k, v in _hashes(bundle).items() if k in sources} == sources     # the sources are untouched
    c2 = StudioController()
    try:
        c2.open_project(bundle)
        a, b = json.loads(_canon(c2.session)), json.loads(final)
        for d in (a, b):                                                    # sizes/hashes of saved in-memory MIDI
            for asset in d.get("assets", []):
                asset.pop("sha256", None)
                asset.pop("size_bytes", None)
        assert a == b
    finally:
        c2.shutdown()
