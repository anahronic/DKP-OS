# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""D6 / AS8R-06 (S-30): recording into the project.

Supplier v0.7.0: interleaved samples were counted as frames (a stereo take was twice too long in the model), the
clip always started at 0, the armed track was picked at stop time, the file could be anywhere, an overflow
dropped single samples (L/R shifted for the rest of the file) and was hidden, Stop left the capture flags stale.
Here: the take's facts are fixed at start, frames are complete frames checked against the WAV header (stdlib
``wave``), the clip sits at the real start frame, overflow is a typed error, Stop finishes the take."""
import os
import time
import wave

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application.studio_controller import DEV_DUPLEX, ControllerError, DeviceConfig
from dkpas.formats import load_session
from dkpas.native_bridge import is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
FAKE_A = DeviceConfig.test("fakeA", mode=DEV_DUPLEX)


def _armed(tmp_path):
    from dkpas_tests.test_as7_integration import _project_with_clip
    bundle, _ = _project_with_clip(tmp_path)
    c = StudioController()
    c.open_project(bundle)
    c.set_record_armed("t1", True)
    return c, bundle


def test_take_frames_start_and_file_are_correct(tmp_path):
    c, bundle = _armed(tmp_path)
    info = c.start_recording(None, FAKE_A)
    assert info["destination"].startswith(os.path.join(bundle, "assets", "rec"))
    time.sleep(0.4)
    res = c.stop_recording()
    with wave.open(res["path"], "rb") as w:                       # independent reader
        n, ch, sr, sw = w.getnframes(), w.getnchannels(), w.getframerate(), w.getsampwidth()
        raw = w.readframes(n)
    assert (ch, sr, sw) == (2, 48000, 3) and n == res["frames"] > 0.2 * 48000
    assert os.path.getsize(res["path"]) == 44 + n * ch * 3
    b = np.frombuffer(raw, np.uint8).reshape(-1, 3)
    v = (b[:, 0].astype(np.int32) | (b[:, 1].astype(np.int32) << 8) | (b[:, 2].astype(np.int32) << 16))
    v = np.where(v >= 1 << 23, v - (1 << 24), v).reshape(-1, 2) / float(1 << 23)
    assert np.allclose(v[:, 0], v[:, 1])                          # fakeA is identical on both channels: no shift
    spec = np.abs(np.fft.rfft(v[:, 0] * np.hanning(len(v))))
    assert abs(np.argmax(spec) * 48000 / len(v) - 440) < 5        # the 440 Hz test signal
    s = c.session
    asset = next(a for a in s.assets if a.id == res["asset_id"])
    take = next(t for t in s.takes if t.id == res["take_id"])
    clip = next(x for x in s.clips if x.id == res["clip_id"])
    assert asset.frames == take.length_frames == clip.length_ticks == n          # frames, not samples
    assert clip.timebase == "sample" and clip.start_tick == res["start_frame"] >= 0
    assert clip.track_id == "t1" and asset.rel_path.startswith("assets/rec/")
    c.save_project()                                              # the take is part of the saved project
    s2, _ = load_session(bundle)
    assert any(a.id == asset.id for a in s2.assets)
    assert StudioController().open_project(bundle)["asset_issues"] == []
    assert c.undo() and not any(a.id == asset.id for a in c.session.assets)
    assert c.redo() and any(a.id == asset.id for a in c.session.assets)
    c.shutdown()


def test_record_refusals_before_start(tmp_path):
    c, bundle = _armed(tmp_path)
    with pytest.raises(ControllerError) as e:
        c.start_recording(str(tmp_path / "outside.wav"), FAKE_A)  # outside the project
    assert e.value.code == "unsafe_path"
    from dkpas.domain.model import TRACK_AUDIO, Track
    from dkpas.domain.undo import cmd_add_track
    c.execute_edit(cmd_add_track(Track(id="t2", name="B", kind=TRACK_AUDIO, record_armed=True)))
    with pytest.raises(ControllerError) as e:
        c.start_recording(None, FAKE_A)                           # two armed tracks
    assert e.value.code == "unsupported"
    fresh = StudioController()                                    # never saved
    fresh.session.tracks.append(Track(id="t9", name="X", kind=TRACK_AUDIO, record_armed=True))
    with pytest.raises(ControllerError) as e:
        fresh.start_recording(None, FAKE_A)
    assert e.value.code == "state"
    assert not c._capturing and not fresh._capturing
    c.shutdown()


def test_overflow_is_a_typed_error_and_nothing_is_committed(tmp_path, monkeypatch):
    c, bundle = _armed(tmp_path)
    before = (len(c.session.assets), len(c.session.takes), len(c.session.clips))
    c.start_recording(None, FAKE_A)
    time.sleep(0.2)
    eng = c._engine
    real = type(eng).capture_info
    monkeypatch.setattr(type(eng), "capture_info", lambda self: (lambda r: (r[0], r[1], 1234, r[3]))(real(self)))
    with pytest.raises(ControllerError) as e:
        c.stop_recording()
    assert e.value.code == "overflow" and "1234" in str(e.value)
    assert (len(c.session.assets), len(c.session.takes), len(c.session.clips)) == before
    rec = os.path.join(bundle, "assets", "rec")
    assert [f for f in os.listdir(rec) if f.endswith(".incomplete.wav")] and not c._capturing
    c.shutdown()


def test_stop_while_recording_finishes_the_take(tmp_path):
    c, bundle = _armed(tmp_path)
    c.start_recording(None, FAKE_A)
    time.sleep(0.2)
    st = c.stop()                                                 # transport Stop, not the Record toggle
    assert st["recording"]["frames"] > 0 and not c._capturing and c._capture_path is None
    with pytest.raises(ControllerError) as e:
        c.stop_recording()
    assert e.value.code == "state"
    c.shutdown()
