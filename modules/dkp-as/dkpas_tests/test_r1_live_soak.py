# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1 stage E (AS3-08, AS4-10, AT-29): long synthetic Live run in real time on the engine's null clock — random clip
and scene launches with random quantisation, stops, back to arrangement, tempo changes, live fader moves over an
automated track, mapped controller notes, plugin parameter changes, panics, performance captures. Every transition
sample is checked against its quantisation grid; xruns, dropped events, memory (RSS of the studio and of the plugin
host) and orphan processes are recorded. Memory (AT-28): growth is measured after the warm-up — the undo history is a
documented bounded cache (``UndoStack.limit`` snapshots), so the warm-up ends when it is full (and not before a third
of the run or 10 minutes); the growth from the start is reported as well. On request only (``DKPAS_LIVE_SOAK_MINUTES``); the report goes to
``docs/acceptance/evidence/live_soak_<minutes>min.json`` (no audio, metrics only). This is the synthetic run of the
specification; the physical hardware runs are separate (tests/test_audio_physical.py)."""
import json
import os
import random
import time

import numpy as np
import pytest

from dkpas.application import StudioController
from dkpas.application.live_service import EngineTempo, LiveError
from dkpas.application.studio_controller import DeviceConfig, DEV_DUPLEX
from dkpas.domain.model import (AutomationLane, AutomationPoint, DeviceState, LiveMapping, QUANTIZATION, Scene,
                                Track, TRACK_AUDIO, TRACK_INSTRUMENT)
from dkpas.native_bridge import is_available
from dkpas.plugins.host import host_exe

from .test_r1_live import LiveProj, ramp

MINUTES = float(os.environ.get("DKPAS_LIVE_SOAK_MINUTES", "0") or 0)
MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(MODULE))
TESTPLUG = os.path.join(MODULE, "native", "build", "dkpas_testplug.clap")
pytestmark = pytest.mark.skipif(MINUTES <= 0 or not is_available(),
                                reason="PLATFORM: long Live run on request (DKPAS_LIVE_SOAK_MINUTES)")


def _project():
    p = LiveProj()
    plugin = host_exe() is not None and os.path.isfile(TESTPLUG)
    for k in range(4):
        devs = []
        if k == 0 and plugin:
            devs = [DeviceState(id="pg", device_type="clap", name="Gain", plugin_id="clap:org.dkp-os.test.gain",
                                plugin_path=TESTPLUG, params={"p1": 1.0})]
        p.track(f"a{k}", TRACK_AUDIO, devices=devs)
    p.track("m", TRACK_INSTRUMENT)
    p.s.track("a1").automation.append(AutomationLane("volume", [AutomationPoint(0, 0.0), AutomationPoint(960 * 64, -12.0),
                                                                 AutomationPoint(960 * 128, 0.0)]))
    p.s.scenes = [Scene(f"s{i}", f"S{i}", tempo=(None if i % 3 else 100.0 + 10 * i)) for i in range(8)]
    rng = np.random.default_rng(7)
    for k in range(4):
        for sc in range(8):
            if (k + sc) % 3 == 2:
                continue
            n = int(rng.integers(12000, 90000))
            sig = (0.1 * np.sin(np.arange(n) * (0.01 + 0.002 * k + 0.001 * sc))).astype(np.float32)
            p.slot(f"a{k}", sc, take_id=p.audio(f"x{k}_{sc}", sig), loop=bool(sc % 4 != 3),
                   loop_start=int(n // 4), loop_end=int(n), start=int(n // 8),
                   follow_action=("next" if sc == 5 else "none"), follow_after=(8.0 if sc == 5 else 0.0))
    for sc in range(0, 8, 2):
        aid = p.midi(f"mm{sc}", [(0, 240, 60 + sc, 90), (480, 240, 64 + sc, 90), (960, None, 67 + sc, 90)], 1920)
        p.slot("m", sc, kind="midi", midi_asset_id=aid, length=1920, loop=True, loop_start=480, loop_end=1920)
    p.s.live_mappings = [LiveMapping(f"note:0:{36 + i}", "scene", None, i) for i in range(8)]
    return p, plugin


def _proc_tree_rss():
    import psutil
    me = psutil.Process(os.getpid())
    out = {"studio": me.memory_info().rss / 2 ** 20, "children": 0.0, "n_children": 0}
    for c in me.children(recursive=True):
        try:
            out["children"] += c.memory_info().rss / 2 ** 20
            out["n_children"] += 1
        except psutil.Error:
            pass
    return out


def test_live_soak_real_time():
    import psutil
    p, plugin = _project()
    ctrl = StudioController(session=p.s, asset_loader=p.loader)
    ctrl.trusted_plugins = {TESTPLUG}
    random.seed(1234)
    quants = ["none", "1/16", "1/8", "1/4", "1/2", "1 bar", "2 bars"]
    commands = {}                               # seq -> (kind, quant value, position when sent)
    transitions, grid_errors, errors = [], [], []
    samples = []
    report = {"minutes": MINUTES, "plugin": plugin, "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    t0 = time.monotonic()
    next_sample = t0
    actions = 0
    captures = 0
    n_events = 0
    tempo_changes = 0
    try:
        ctrl.play(DeviceConfig.test("fakeA", DEV_DUPLEX))          # null clock in real time (test driver)
        eng = ctrl._engine
        while time.monotonic() - t0 < MINUTES * 60:
            r = random.random()
            q = random.choice(quants)
            try:
                if r < 0.35:
                    k, sc = random.randrange(4), random.randrange(8)
                    if ctrl.live.slot(f"a{k}", sc):
                        res = ctrl.live.launch(f"a{k}", sc, q)
                        commands[res["seq"]] = ("launch", QUANTIZATION[q], int(eng.poll_meter()[2]))
                elif r < 0.50:
                    res = ctrl.live.launch_scene(random.randrange(8), q)
                    commands[res["seq"]] = ("scene", QUANTIZATION[q], int(eng.poll_meter()[2]))
                elif r < 0.58:
                    ctrl.live.launch("m", random.randrange(0, 8, 2), q)
                elif r < 0.66:
                    ctrl.live.stop(f"a{random.randrange(4)}", q)
                elif r < 0.70:
                    ctrl.live.back_to_arrangement()
                elif r < 0.74:
                    ctrl.live.set_tempo(random.choice([90.0, 110.0, 120.0, 128.0, 140.0]), "1 bar")
                elif r < 0.84:
                    ctrl.set_gain(f"a{random.randrange(4)}", random.uniform(-12.0, 0.0))
                elif r < 0.92:
                    note = 36 + random.randrange(8)
                    ctrl.live.handle_midi(1, 0, note, 100)
                    ctrl.live.handle_midi(0, 0, note, 0)
                elif r < 0.96 and plugin:
                    ctrl.set_plugin_param("pg", 1, random.uniform(0.2, 2.0))
                elif r < 0.97:
                    ctrl.live.panic()
                elif r < 0.985:
                    if ctrl.live._capture is None:
                        ctrl.live.capture_start()
                    else:
                        res = ctrl.live.capture_stop()
                        captures += 1
                        if res.get("revision"):
                            ctrl.undo()          # keep the project size bounded over an hour
                actions += 1
            except LiveError as e:
                if e.code not in ("busy",):
                    errors.append(f"{e.code}: {e.message}")
            for _ in range(random.randint(2, 10)):
                time.sleep(0.1)
                st = ctrl.live.poll()
                for ev in st["events"]:
                    n_events += 1
                    if ev["kind"] == "tempo":
                        tempo_changes += 1
                    elif ev["kind"] == "started" and ev["seq"] in commands:
                        # only what is checked is kept (the test must not be what grows)
                        transitions.append((ev["sample"], ev["seq"]))
            if time.monotonic() >= next_sample:
                next_sample += 10.0
                m = eng.get_metrics()
                row = {"t": round(time.monotonic() - t0, 1), **_proc_tree_rss(), "undo": ctrl.stack.depth(),
                       "callbacks": int(m["callbacks"]), "deadline_misses": int(m["deadline_misses"]),
                       "p99_us": round(float(m["p99_us"]), 1), "position": int(eng.poll_meter()[2]),
                       "events_dropped": eng.live_stats()[0], "midi_dropped": eng.live_stats()[1]}
                samples.append(row)
        if ctrl.live._capture is not None:
            ctrl.live.capture_stop()
        ctrl.live.poll()
        tempo = EngineTempo(ctrl.session)
        for sample, seq in transitions:
            kind, qv, sent_at = commands[seq]
            # on the grid of its quantisation, within the specified +-1 sample (tempo segments rebuilt from ticks
            # can move a later boundary by one sample of rounding)
            if qv != 0.0 and abs(tempo.next_boundary(sample - 1, qv) - sample) > 1:
                grid_errors.append({"sample": sample, "seq": seq, "grid": tempo.next_boundary(sample - 1, qv)})
            if sample < sent_at:
                grid_errors.append({"sample": sample, "seq": seq, "why": "before the command"})
        last = samples[-1] if samples else {}
        k = max(1, len(samples) // 10)
        st_rss = [s["studio"] for s in samples]
        floor = min(600.0, MINUTES * 60 / 3)
        full = next((r["t"] for r in samples if r["undo"] >= ctrl.stack.limit), None)
        warm = max(full if full is not None else floor, floor)
        post = [r["studio"] for r in samples if r["t"] >= warm]
        kp = max(1, len(post) // 10)
        report["warmup_end_s"] = warm
        report["undo_full_at_s"] = full
        report["studio_rss_after_warmup_mb"] = round(float(np.mean(post[:kp])), 1) if post else None
        report["studio_rss_end_mb"] = round(float(np.mean(post[-kp:])), 1) if post else None
        report["studio_rss_growth_after_warmup_pct"] = round(
            100 * (np.mean(post[-kp:]) - np.mean(post[:kp])) / np.mean(post[:kp]), 2) if len(post) >= 3 else None
        ch_rss = [s["children"] for s in samples]
        report.update({
            "elapsed_s": round(time.monotonic() - t0, 1), "actions": actions, "captures": captures,
            "events": n_events, "started_checked": len(transitions), "tempo_changes": tempo_changes,
            "tempo_map_events": len(ctrl.session.tempo_map.events), "undo_depth": ctrl.stack.depth(),
            "grid_errors": grid_errors[:20], "errors": errors[:20], "n_errors": len(errors),
            "callbacks": last.get("callbacks"), "deadline_misses": last.get("deadline_misses"),
            "events_dropped": last.get("events_dropped"), "midi_dropped": last.get("midi_dropped"),
            "studio_rss_growth_from_start_pct": round(100 * (np.mean(st_rss[-k:]) - np.mean(st_rss[:k])) /
                                                      np.mean(st_rss[:k]), 2) if st_rss else None,
            "children_rss_growth_pct": round(100 * (np.mean(ch_rss[-k:]) - np.mean(ch_rss[:k])) /
                                             max(1e-9, np.mean(ch_rss[:k])), 2) if ch_rss and np.mean(ch_rss[:k]) else None,
            "samples": samples[:: max(1, len(samples) // 60)]})
    finally:
        ctrl.stop()
        ctrl.shutdown()
    time.sleep(1.0)
    me = psutil.Process(os.getpid())
    report["orphans_after_shutdown"] = [c.name() for c in me.children(recursive=True)]
    out = os.path.join(REPO, "docs", "acceptance", "evidence", f"live_soak_{int(MINUTES)}min.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False, indent=1))
    assert report["grid_errors"] == [] and report["n_errors"] == 0
    assert report["events_dropped"] == 0 and report["midi_dropped"] == 0
    assert report["started_checked"] > 10 and report["orphans_after_shutdown"] == []
    assert report["deadline_misses"] <= max(1, report["callbacks"] // 10000)     # <= 0.01 % of the blocks
    g = report["studio_rss_growth_after_warmup_pct"]
    assert g is not None and g < 10.0, (g, report["warmup_end_s"])
