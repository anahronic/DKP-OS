# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage D, AS7-15 / AS4-13: 100 fault cycles of a real plugin worker process (the locally built CLAP test
plugin; every other cycle a crash — the process aborts — or a hang — its audio thread never returns).

Each cycle goes through the production path (``PluginManager`` + ``LivePlugins``, one host process per device,
the engine's ``plugin`` node on the mapped file): start the plugin, swap a graph with it in, hear it, inject the
fault, keep processing blocks in real time, let the watchdog report it (a crash by the process exit, a hang by the
heartbeat standing still for ``HANG_SECONDS`` — the hung process is stopped), restart. Measured and required:

* recovery — fault to the plugin heard again — under 5 s in every cycle;
* the audio callback (the test device fakeA: a real-time clock, the same callback as a sound card) never waits for
  the plugin: deadline misses within the 0.01 % soak budget and no callback near 50 ms (a wait would be 250 ms+);
* nothing leaks: every old host process has ended, no reader thread is left, the mapped files of old instances are
  gone, the control IPC stays bounded (events capped, no reply kept after a timed-out call).
"""
import os
import threading
import time

import numpy as np
import pytest

from dkpas.application.plugin_service import LivePlugins
from dkpas.domain.model import DeviceState
from dkpas.native_bridge import AssetCache, NativeEngine, NativeGraph, is_available
from dkpas.plugins.host import HANG_SECONDS, MAX_EVENTS, PluginError, PluginManager, host_exe

from .r1_util import SR, sine

MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTPLUG = os.path.join(MODULE, "native", "build", "dkpas_testplug.clap")
BLOCK = 256
CYCLES = 100
pytestmark = pytest.mark.skipif(not is_available() or host_exe() is None or not os.path.isfile(TESTPLUG),
                                reason="PLATFORM: plugin host / test plugins not built")


def _graph(assets, shm):
    g = NativeGraph(SR, 2)
    long = sine(440, 8 * SR, 0.5)
    g.add_node("src", "clips", "", "in")
    g.add_clip("src", assets.get("s", np.vstack([long, long]), SR), 0, 0, 8 * SR)
    g.add_node("p", "plugin", "in", "master")
    g.plugin_attach("p", shm)
    g.prepare()
    return g


# 100 real cycles take about two minutes on an idle machine (each recovery is measured, up to 5 s allowed): the run
# limit of the suite (120 s) is too short for it and killed the whole run under load — its own limit, not a looser
# criterion
@pytest.mark.timeout(600)
def test_100_crash_and_hang_cycles_recover_fast_and_leak_nothing(tmp_path):
    work = tmp_path / "w"
    reports = []
    mgr = PluginManager(str(work), trusted={TESTPLUG}, on_crash=lambda dev, why: reports.append((dev, why)))
    prov = LivePlugins(mgr)
    dev = DeviceState(id="g", device_type="clap", name="DKP Test Gain", plugin_id="clap:org.dkp-os.test.gain",
                      plugin_path=TESTPLUG)
    threads0 = threading.active_count()
    assets = AssetCache()
    eng = NativeEngine(SR, 2, BLOCK)
    recover, detect, hosts, worst = [], [], [], [0.0]

    def heard(deadline):
        """The device callback runs the engine in real time; the master meter shows the plugin's output."""
        while time.perf_counter() < deadline:
            worst[0] = max(worst[0], eng.get_metrics()["max_us"])
            if eng.poll_meter()[0] > -20.0:
                return True
            time.sleep(0.01)
        return False

    try:
        eng.open()
        shm, _ = prov.attach(dev, SR, BLOCK)
        g = _graph(assets, shm)
        assert eng.set_graph(g) == 0
        eng.set_loop(0, 8 * SR)                             # the 8 s tone loops for the whole run
        eng.start()
        eng._open_device("fakeA")                           # test device: a real-time clock, no sound card
        assert heard(time.perf_counter() + 5.0)
        m0 = eng.get_metrics()
        for i in range(CYCLES):
            m = mgr.instances["g"]
            hosts.append(m.host)
            fault = 1.0 if i % 2 == 0 else 2.0
            t0 = time.perf_counter()
            m.host.set_param(99, fault)                     # crash / hang on the next processed chunk
            while m.crashed is None and time.perf_counter() - t0 < 10.0:
                worst[0] = max(worst[0], eng.get_metrics()["max_us"])
                time.sleep(0.01)
            assert m.crashed is not None, f"cycle {i}: the fault was not reported"
            detect.append(time.perf_counter() - t0)
            assert not m.host.alive                         # a hung host was stopped, a crashed one ended
            prov.restart("g")                               # the user (or the panel) restarts the plugin
            shm, _ = prov.attach(dev, SR, BLOCK)
            g = _graph(assets, shm)
            assert eng.set_graph(g) == 0                    # graph swap while the device runs
            assert heard(t0 + 5.0), f"cycle {i}: not recovered within 5 s ({'crash' if fault == 1 else 'hang'})"
            recover.append(time.perf_counter() - t0)
        m1 = eng.get_metrics()
    finally:
        eng.shutdown()
        assets.clear()
    last = mgr.instances["g"].host
    mgr.close()
    deadline = time.time() + 5
    while threading.active_count() > threads0 and time.time() < deadline:
        time.sleep(0.05)
    hangs, crashes = detect[1::2], detect[0::2]
    callbacks = m1["callbacks"] - m0["callbacks"]
    misses = m1["deadline_misses"] - m0["deadline_misses"]
    print(f"\nAS7-15: {CYCLES} cycles; detection crash max {max(crashes):.2f} s, hang max {max(hangs):.2f} s; "
          f"recovery max {max(recover):.2f} s; device callbacks {callbacks}, deadline misses {misses}, "
          f"longest callback seen {worst[0] / 1e3:.2f} ms")
    if os.environ.get("DKPAS_WRITE_EVIDENCE") == "1":      # an explicit evidence run; normal runs leave the tree clean
        import json
        import platform
        out = os.path.join(os.path.dirname(os.path.dirname(MODULE)), "docs", "acceptance", "evidence",
                           "plugin_fault_cycles.json")
        rep = {"criterion": "AS7-15 / AS4-13", "plugin": "dkpas_testplug.clap org.dkp-os.test.gain (local build)",
               "device": "fakeA (test device, real-time clock)", "platform": platform.platform(),
               "cycles": CYCLES, "crashes": len(crashes), "hangs": len(hangs), "hang_seconds": HANG_SECONDS,
               "detect_crash_max_s": round(max(crashes), 3), "detect_hang_max_s": round(max(hangs), 3),
               "recovery_max_s": round(max(recover), 3), "recovery_median_s": round(float(np.median(recover)), 3),
               "callbacks": int(callbacks), "deadline_misses": int(misses),
               "longest_callback_ms": round(worst[0] / 1e3, 3), "reports": len(reports),
               "processes_left": sum(h.alive for h in hosts + [last]),
               "shm_files_left": len([f for f in os.listdir(work) if f.endswith(".shm")])}
        with open(out, "w", encoding="utf-8", newline="\n") as f:
            json.dump(rep, f, ensure_ascii=False, indent=1)
            f.write("\n")
    assert len(recover) == CYCLES and max(recover) < 5.0
    assert len(reports) == CYCLES and all(d == "g" for d, _ in reports)
    assert sum("stopped responding" in why for _, why in reports) == CYCLES // 2
    assert max(hangs) >= HANG_SECONDS and max(hangs) < HANG_SECONDS + 1.5
    # the callback never waits for the plugin: misses within the soak budget (OS jitter), none near a wait
    assert callbacks > 0 and misses <= max(2, callbacks // 10000), (callbacks, misses)
    assert worst[0] < 50_000.0
    assert all(not h.alive for h in hosts + [last])                      # no process left
    assert threading.active_count() <= threads0                          # no reader / watchdog thread left
    assert not [f for f in os.listdir(work) if f.endswith(".shm")]       # no mapped file left
    for h in hosts:
        assert len(h.events) <= MAX_EVENTS and not h._replies and not h._waiting


def test_a_late_reply_is_dropped_and_events_are_bounded(tmp_path):
    from dkpas.plugins.host import PluginHostProcess
    h = PluginHostProcess("clap", TESTPLUG, "org.dkp-os.test.gain", SR, BLOCK, str(tmp_path), trusted=True)
    try:
        for k in range(MAX_EVENTS * 3):
            h.events.append({"event": "test", "k": k})
        assert len(h.events) == MAX_EVENTS and h.events[-1]["k"] == MAX_EVENTS * 3 - 1
        with pytest.raises(PluginError):
            h.call("no_such_command", timeout=5.0)          # refused: the reply is consumed, nothing kept
        assert not h._replies and not h._waiting
        h._waiting.discard(10 ** 9)
        assert h.params()                                   # the instance keeps answering
    finally:
        h.kill()
