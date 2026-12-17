# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AS4-07 / AS7-03: level meters of every track and of the master while the transport plays on the real-time test
device. A full-scale-relative tone on two tracks: the post-fader peak of each track follows its fader (-6 dB and
-12 dB, panned to the centre with the -3 dB pan law), a muted track reads silence, the master shows the sum; a fader
move is seen on the meter without a graph rebuild."""
import math
import os
import time

import numpy as np
import pytest

from dkpas.native_bridge import is_available

pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")
LAW = 20 * math.log10(math.cos(math.pi / 4))           # -3.01 dB at the centre


def _wait(c, cond, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        m = c.track_meters()
        if cond(m):
            return m
        time.sleep(0.05)
    return c.track_meters()


def test_track_and_master_meters_follow_the_faders(tmp_path, monkeypatch):
    import soundfile as sf
    from dkpas.application import StudioController
    from dkpas.application import project_ops as ops
    from dkpas.application.studio_controller import DEV_DUPLEX, DeviceConfig
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    c = StudioController()
    try:
        ops.new_project(c, str(tmp_path / "m.dkpas"), "Meters")
        src = str(tmp_path / "t.wav")
        t = np.arange(10 * 48000) / 48000.0
        sf.write(src, np.stack([0.5 * np.sin(2 * np.pi * 997 * t)] * 2, axis=1), 48000, subtype="FLOAT")
        a = ops.add_track(c, "audio")["track_id"]
        b = ops.add_track(c, "audio")["track_id"]
        q = ops.add_track(c, "audio")["track_id"]
        for tid in (a, b, q):
            ops.import_audio(c, src, tid)
        ops.set_track(c, a, gain_db=-6.0)
        ops.set_track(c, b, gain_db=-12.0)
        ops.set_track(c, q, muted=True)
        assert c.track_meters() == {}                   # no engine yet: nothing to read
        c.play(DeviceConfig.test("fakeA", DEV_DUPLEX))
        m = _wait(c, lambda m: m.get(a, {}).get("peak_db") is not None and m.get(b, {}).get("peak_db") is not None)
        src_db = 20 * math.log10(0.5)
        assert abs(m[a]["peak_db"] - (src_db - 6.0 + LAW)) < 0.3, m[a]
        assert abs(m[b]["peak_db"] - (src_db - 12.0 + LAW)) < 0.3, m[b]
        assert m[a]["rms_db"] < m[a]["peak_db"] and abs(m[a]["peak_l_db"] - m[a]["peak_r_db"]) < 0.1
        assert m[q]["peak_db"] is None                   # muted: digital silence
        assert "master" in m and m["master"]["peak_db"] > m[a]["peak_db"]
        rev_graph = c._graph_topology
        ops.set_track(c, a, gain_db=-18.0)               # a fader move: live parameter, no rebuild
        m2 = _wait(c, lambda m: m.get(a, {}).get("peak_db") is not None
                   and m[a]["peak_db"] < src_db - 15.0 + LAW)
        assert abs(m2[a]["peak_db"] - (src_db - 18.0 + LAW)) < 0.3 and c._graph_topology == rev_graph
    finally:
        c.shutdown()
