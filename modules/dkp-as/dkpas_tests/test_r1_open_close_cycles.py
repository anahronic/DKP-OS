# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""AT-28 (second part): no leaked worker or device handles after 20 open/close cycles. Each cycle opens a project
with an audio clip, a CLAP plugin and a Live slot, plays it on the real-time test device, launches the slot, records
an autosave, exports, then closes (shutdown). Required after 20 cycles: no plugin host process left, the thread
count and the OS handle count back to what they were after the first cycle (small tolerance for interpreter
caches), and the process memory not growing from cycle to cycle beyond noise."""
import os
import threading
import time

import numpy as np
import pytest

from dkpas.native_bridge import is_available
from dkpas.plugins.host import host_exe

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTPLUG = os.path.join(MODULE, "native", "build", "dkpas_testplug.clap")
pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def _handles(proc):
    return proc.num_handles() if os.name == "nt" else proc.num_fds()


def test_twenty_open_close_cycles_leak_nothing(tmp_path, monkeypatch):
    psutil = pytest.importorskip("psutil")
    import soundfile as sf
    from dkpas.application import StudioController
    from dkpas.application import project_ops as ops
    from dkpas.application.studio_controller import DEV_DUPLEX, DeviceConfig
    monkeypatch.setenv("DKP_MODULE_STATE", str(tmp_path / "state"))
    plugin = host_exe() is not None and os.path.isfile(TESTPLUG)
    bundle = str(tmp_path / "cyc.dkpas")
    c = StudioController()
    try:
        ops.new_project(c, bundle, "Cycles")
        tid = ops.add_track(c, "audio")["track_id"]
        src = str(tmp_path / "t.wav")
        t = np.arange(48000) / 48000.0
        sf.write(src, np.stack([0.2 * np.sin(2 * np.pi * 330 * t)] * 2, axis=1), 48000, subtype="FLOAT")
        clip = ops.import_audio(c, src, tid)["clip_id"]
        if plugin:
            ops.scan_plugins(c, [TESTPLUG])
            ops.add_plugin(c, tid, "clap:org.dkp-os.test.gain")
        c.live_set_slot(tid, 0, {"clip_id": clip, "loop": True})
        c.save_project()
    finally:
        c.shutdown()
    me = psutil.Process()
    rows = []
    for i in range(20):
        c = StudioController()
        c.trusted_plugins = {TESTPLUG}
        try:
            c.open_project(bundle)
            c.start_autosave(0.5)
            c.play(DeviceConfig.test("fakeA", DEV_DUPLEX))
            c.live.launch(tid, 0, "none")
            time.sleep(0.3)
            c.live.poll()
            ops.set_track(c, tid, gain_db=-float(i % 6))
            c.autosave_now()
            c.stop()
            c.export(str(tmp_path / "out.wav"))
        finally:
            c.shutdown()
        time.sleep(0.2)
        rows.append({"threads": threading.active_count(), "handles": _handles(me),
                     "children": len(me.children(recursive=True)), "rss": me.memory_info().rss / 2 ** 20})
    first, last = rows[0], rows[-1]
    print("\nAT-28 open/close:", rows[0], rows[9], rows[-1])
    assert all(r["children"] == 0 for r in rows), rows                # no plugin host or other worker left
    assert last["threads"] <= first["threads"] + 1, rows
    assert last["handles"] <= first["handles"] + 40, (first, last)     # no handle growing with the cycles
    assert last["rss"] - rows[4]["rss"] < 25.0, (rows[4], last)        # memory flat after a few cycles
