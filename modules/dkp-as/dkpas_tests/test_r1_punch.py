# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-04 (punch): recording with a punch range on the real-time test device. The whole pass is kept in the take's
file; the clip is exactly the punch range — it starts at punch-in on the timeline (sample timebase) and is
punch-out − punch-in frames long, and it plays the file's frames recorded at those timeline samples (the test
device's sine continues across the cut). A punch range the recording never reached is a typed error, the file is
kept aside, nothing is committed."""
import os
import time

import numpy as np
import pytest

from dkpas.native_bridge import is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def test_punch_take_is_exactly_the_range(tmp_path):
    import soundfile as sf
    from dkpas.application.studio_controller import ControllerError, DEV_DUPLEX, DeviceConfig
    from dkpas_tests.test_d6_capture import _armed
    c, bundle = _armed(tmp_path)
    try:
        pin, pout = 14400, 33600                                   # 0.3 s .. 0.7 s
        c.start_recording(None, DeviceConfig.test("fakeA", mode=DEV_DUPLEX), punch=(pin, pout))
        time.sleep(1.2)
        r = c.stop_recording()
        clip = next(x for x in c.session.clips if x.id == r["clip_id"])
        take = next(x for x in c.session.takes if x.id == r["take_id"])
        assert r["start_frame"] <= pin and r["start_frame"] + r["frames"] >= pout
        assert clip.start_tick == pin and clip.length_ticks == pout - pin and clip.timebase == "sample"
        assert take.start_frame == pin - r["start_frame"] and take.length_frames == pout - pin
        y, sr = sf.read(r["path"], always_2d=True)
        assert len(y) == r["frames"]                               # the whole pass is in the file
        part = y[take.start_frame: take.start_frame + take.length_frames, 0]
        w = 2 * np.pi * 440.0 / sr
        resid = part[2:] - 2 * np.cos(w) * part[1:-1] + part[:-2]
        assert np.max(np.abs(part)) > 0.3 and np.max(np.abs(resid)) < 1e-4
        # a punch range the next pass never reaches: refused, the file kept aside
        late = r["start_frame"] + 10 * 48000
        c.start_recording(None, DeviceConfig.test("fakeA", mode=DEV_DUPLEX), punch=(late, late + 4800))
        time.sleep(0.3)
        n_clips = len(c.session.clips)
        with pytest.raises(ControllerError) as e:
            c.stop_recording()
        assert e.value.code == "invalid" and len(c.session.clips) == n_clips
        rec = os.path.join(bundle, "assets", "rec")
        aside = [f for f in os.listdir(rec) if f.endswith(".outside-punch.wav")]
        assert len(aside) == 1
        notes = [f for f in os.listdir(rec) if f.endswith(".rec.json")]
        # the refused pass has no note; the committed take keeps its note until a save or autosave holds it (R1-3)
        assert notes == [os.path.basename(r["path"]) + ".rec.json"]
        c.save_project()
        assert not any(f.endswith(".rec.json") for f in os.listdir(rec))
    finally:
        c.shutdown()
