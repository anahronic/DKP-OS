# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stages E/G (AT-24, AS8R-05): MIDI export. The exported Standard MIDI File holds what the engine plays: clips
placed on the timeline (one of them by sample position), a transposed clip, a muted clip left out, a note cut at its
clip's end, two tempo changes and a time signature. Proof by sound: the exported file, put back as the only MIDI clip
of each track, renders bit-exactly the same as the original project. Plus the structure (format 1, PPQ, conductor
track, track names), the module command, and refusals."""
import hashlib
import os

import numpy as np
import pytest

from dkpas.domain.model import (Asset, Clip, DeviceState, RenderSpec, Session, TempoEvent, TempoMap, TimeSignature,
                                Track, TRACK_INSTRUMENT, TRACK_MASTER)
from dkpas.formats import save_session
from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, parse_smf_file, write_smf_file
from dkpas.native_bridge import is_available

from .test_r1_engine import _render

SR = 48000
pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def _asset(bundle, aid, smf):
    rel = f"assets/{aid}.mid"
    write_smf_file(smf, os.path.join(bundle, rel))
    raw = open(os.path.join(bundle, rel), "rb").read()
    return Asset(id=aid, kind="midi", name=aid, rel_path=rel, sha256=hashlib.sha256(raw).hexdigest(),
                 size_bytes=len(raw))


def _synth(tid, name):
    return Track(id=tid, name=name, kind=TRACK_INSTRUMENT, instrument_device_id=f"i{tid}",
                 devices=[DeviceState(id=f"i{tid}", device_type="instrument:INST-SUB", name="Sub",
                                      params={"master_db": -12.0})])


def _project(tmp_path):
    bundle = str(tmp_path / "m.dkpas")
    os.makedirs(os.path.join(bundle, "assets"), exist_ok=True)
    tm = TempoMap(960, [TempoEvent(0, 120.0, TimeSignature(4, 4)), TempoEvent(3840, 90.0, TimeSignature(3, 4)),
                        TempoEvent(6720, 140.0, TimeSignature(3, 4))])
    s = Session(id="mx", name="MIDI export", sample_rate=SR, tempo_map=tm,
                render_spec=RenderSpec(sample_rate=SR, channels=2, tail_seconds=0.0))
    phrase = StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=[
        MidiEvent(0, "note_on", 0, 60, 100), MidiEvent(480, "note_off", 0, 60, 0),
        MidiEvent(480, "note_on", 0, 64, 90), MidiEvent(960, "cc", 0, 74, 40),
        MidiEvent(1200, "note_off", 0, 64, 0), MidiEvent(1440, "note_on", 0, 67, 80),
        MidiEvent(2400, "note_off", 0, 67, 0)])])          # the last note outlasts a 1920-tick clip: cut at its end
    s.assets = [_asset(bundle, "ph", phrase)]
    s.tracks = [Track(id="master", name="Master", kind=TRACK_MASTER), _synth("a", "Lead"), _synth("b", "Bass")]
    s.clips = [Clip(id="c1", track_id="a", start_tick=0, length_ticks=1920, kind="midi", midi_asset_id="ph"),
               Clip(id="c2", track_id="a", start_tick=3840, length_ticks=2880, kind="midi", midi_asset_id="ph",
                    pitch_semitones=5.0),                   # across the 90 BPM change, transposed
               Clip(id="c3", track_id="a", start_tick=1920, length_ticks=1920, kind="midi", midi_asset_id="ph",
                    muted=True),                            # muted: neither heard nor exported
               Clip(id="c4", track_id="b", start_tick=int(1.25 * SR), length_ticks=SR, timebase="sample",
                    kind="midi", midi_asset_id="ph", pitch_semitones=-24.0)]   # placed by sample position
    save_session(bundle, s, overwrite=True)
    return bundle, s


def test_exported_midi_renders_exactly_like_the_project(tmp_path):
    from dkpas.application.midi_export import export_midi
    from dkpas.application.project_store import load_asset
    bundle, s = _project(tmp_path)
    loader = lambda a: load_asset(bundle, a)                # noqa: E731
    out = str(tmp_path / "export.mid")
    res = export_midi(s, loader, out)
    assert res["tracks"] == ["Lead", "Bass"] and res["ppq"] == 960
    smf = parse_smf_file(out)
    assert smf.format == 1 and smf.division == 960 and len(smf.tracks) == 3
    cond = smf.tracks[0].events
    assert [(e.tick, round(float(e.text), 3)) for e in cond if e.kind == "tempo"] == [(0, 120.0), (3840, 90.0),
                                                                                       (6720, 140.0)]
    assert [(e.tick, e.data1, e.data2) for e in cond if e.kind == "time_sig"] == [(0, 4, 4), (3840, 3, 4), (6720, 3, 4)]
    lead = [(e.tick, e.kind, e.data1) for e in smf.tracks[1].events if e.kind in ("note_on", "note_off")]
    # c1 at 0 (the 67 cut at 1920), c2 at 3840 transposed +5; c3 (muted) absent
    assert lead[:6] == [(0, "note_on", 60), (480, "note_off", 60), (480, "note_on", 64), (1200, "note_off", 64),
                        (1440, "note_on", 67), (1920, "note_off", 67)]
    assert (3840, "note_on", 65) in lead and not any(t in range(1921, 3840) for t, _k, _n in lead)
    bass = [(e.tick, e.kind, e.data1) for e in smf.tracks[2].events if e.kind == "note_on"]
    assert bass[0] == (2400, "note_on", 36)                 # 1.25 s at 120 BPM = tick 2400, two octaves down
    # by sound: the exported file as each track's only clip renders bit-exactly like the original project
    ref = _render(s, bundle, frames=6 * SR)
    assert np.max(np.abs(ref)) > 0.01
    t2 = Session.from_dict(s.to_dict())
    rel = "assets/export.mid"
    import shutil
    shutil.copy2(out, os.path.join(bundle, rel))
    raw = open(os.path.join(bundle, rel), "rb").read()
    t2.assets.append(Asset(id="ex", kind="midi", name="export", rel_path=rel,
                           sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)))
    # per track: a clip that plays only that track's events (the exported file filtered to one track)
    clips = []
    for k, tid in enumerate(("a", "b")):
        one = StandardMidiFile(format=1, division=960, tracks=[smf.tracks[0], smf.tracks[k + 1]])
        relk = f"assets/export_{tid}.mid"
        write_smf_file(one, os.path.join(bundle, relk))
        rawk = open(os.path.join(bundle, relk), "rb").read()
        t2.assets.append(Asset(id=f"ex{tid}", kind="midi", name=tid, rel_path=relk,
                               sha256=hashlib.sha256(rawk).hexdigest(), size_bytes=len(rawk)))
        clips.append(Clip(id=f"x{tid}", track_id=tid, start_tick=0, length_ticks=20000, kind="midi",
                          midi_asset_id=f"ex{tid}"))
    t2.clips = clips
    got = _render(t2, bundle, frames=6 * SR)
    assert np.array_equal(got, ref), float(np.max(np.abs(got - ref)))


def test_controller_and_refusals(tmp_path):
    from dkpas.application import StudioController
    from dkpas.application.studio_controller import ControllerError
    bundle, _s = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        out = str(tmp_path / "c.mid")
        r = c.export_midi(out, ["b"])
        assert r["tracks"] == ["Bass"] and os.path.isfile(out)
        assert not [f for f in os.listdir(tmp_path) if f.endswith(".part")]
        with pytest.raises(ControllerError) as e:
            c.export_midi(str(tmp_path / "x.mid"), ["nope"])
        assert e.value.code == "not_found"
    finally:
        c.shutdown()
    empty = StudioController()
    try:
        from dkpas.application import project_ops as ops
        ops.new_project(empty, str(tmp_path / "e.dkpas"), "Empty")
        with pytest.raises(ControllerError) as e:
            empty.export_midi(str(tmp_path / "e.mid"))
        assert e.value.code == "invalid" and not os.path.exists(str(tmp_path / "e.mid"))
    finally:
        empty.shutdown()
