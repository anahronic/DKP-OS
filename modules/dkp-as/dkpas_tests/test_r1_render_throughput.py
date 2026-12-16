# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""R1, AT-29 (B2): offline render throughput of a representative project — 8 audio tracks (EQ, compressor,
saturation on half of them, volume automation), 4 instrument tracks (synth playing chords, filter, chorus), two
send effects (reverb, tempo delay) and a mastering chain (EQ, true-peak limiter) — through the product export
(controller.export: snapshot, native engine offline, streaming writer, loudness and QC of the result).

Required: at least 2x real time on this machine, exactly the planned number of frames, no missing frame; the
report states the complexity (tracks, devices, sends), the wall time, the ratio and the process memory. With
``DKPAS_WRITE_EVIDENCE=1`` it is written to docs/acceptance/evidence/render_throughput.json."""
import hashlib
import json
import os
import platform
import time

import numpy as np
import pytest

from dkpas.domain.model import (Asset, AutomationLane, AutomationPoint, Clip, DeviceState, RenderSpec, Route, Session,
                                Take, Track, TRACK_AUDIO, TRACK_AUX, TRACK_INSTRUMENT, TRACK_MASTER)
from dkpas.formats import save_session
from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_file
from dkpas.native_bridge import is_available

SR = 48000
SECONDS = 30
MODULE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
pytestmark = pytest.mark.skipif(not is_available(), reason="native lib not built")


def _project(tmp_path):
    import soundfile as sf
    bundle = str(tmp_path / "bench.dkpas")
    os.makedirs(os.path.join(bundle, "assets"), exist_ok=True)
    s = Session(id="bench", name="Throughput", sample_rate=SR,
                render_spec=RenderSpec(sample_rate=SR, channels=2, tail_seconds=2.0))
    rng = np.random.default_rng(3)
    t = np.arange(SECONDS * SR) / SR
    for k in range(2):
        x = 0.2 * np.sin(2 * np.pi * (110 + 55 * k) * t) + 0.05 * rng.standard_normal(len(t))
        rel = f"assets/a{k}.wav"
        sf.write(os.path.join(bundle, rel), np.stack([x, np.roll(x, 37)], axis=1), SR, subtype="PCM_24")
        raw = open(os.path.join(bundle, rel), "rb").read()
        s.assets.append(Asset(id=f"a{k}", kind="audio", name=f"a{k}", rel_path=rel,
                              sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw), sample_rate=SR,
                              channels=2, frames=len(t), bit_depth=24))
        s.takes.append(Take(id=f"k{k}", asset_id=f"a{k}", start_frame=0, length_frames=len(t)))
    ev = []
    for bar in range(SECONDS // 2):
        for n, note in enumerate((60, 64, 67, 71)):
            ev += [MidiEvent(bar * 1920 + n * 40, "note_on", 0, note - 12 * (bar % 2), 90),
                   MidiEvent(bar * 1920 + 1800, "note_off", 0, note - 12 * (bar % 2), 0)]
    mf = StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=sorted(ev, key=lambda e: e.tick))])
    write_smf_file(mf, os.path.join(bundle, "assets", "chords.mid"))
    raw = open(os.path.join(bundle, "assets", "chords.mid"), "rb").read()
    s.assets.append(Asset(id="mid", kind="midi", name="chords", rel_path="assets/chords.mid",
                          sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw)))
    tracks = [Track(id="master", name="Master", kind=TRACK_MASTER, devices=[
        DeviceState(id="meq", device_type="native:FX-02", name="EQ", params={"band2_gain": 1.5}),
        DeviceState(id="mlim", device_type="native:FX-04", name="Limiter", params={"ceiling": -1.0, "true_peak": 1.0})]),
        Track(id="rv", name="Reverb", kind=TRACK_AUX,
              devices=[DeviceState(id="rvb", device_type="native:FX-07", name="Verb", params={"decay": 2.2})]),
        Track(id="dl", name="Delay", kind=TRACK_AUX,
              devices=[DeviceState(id="dly", device_type="native:FX-06", name="Delay", params={"time_ms": 375.0})])]
    routes, clips = [], []
    for i in range(8):
        devs = [DeviceState(id=f"eq{i}", device_type="native:FX-02", name="EQ", params={"band1_gain": -2.0}),
                DeviceState(id=f"cp{i}", device_type="native:FX-03", name="Comp", params={"threshold": -18.0})]
        if i % 2:
            devs.append(DeviceState(id=f"st{i}", device_type="native:FX-08", name="Sat", params={"drive": 4.0}))
        tr = Track(id=f"au{i}", name=f"Audio {i}", kind=TRACK_AUDIO, gain_db=-9.0, pan=(i - 3.5) / 4, devices=devs)
        if i < 4:
            tr.automation.append(AutomationLane("volume", [AutomationPoint(0, -12.0), AutomationPoint(19200, -6.0),
                                                           AutomationPoint(38400, -9.0)]))
        routes += [Route(id=f"s{i}", src_track_id=tr.id, dst_track_id="rv", kind="post_fader", gain=0.3),
                   Route(id=f"d{i}", src_track_id=tr.id, dst_track_id="dl", kind="post_fader", gain=0.15)]
        tr.sends = [f"s{i}", f"d{i}"]
        tracks.append(tr)
        clips.append(Clip(id=f"c{i}", track_id=tr.id, start_tick=0, length_ticks=SECONDS * SR, timebase="sample",
                          kind="audio", take_id=f"k{i % 2}"))
    for i in range(4):
        tracks.append(Track(id=f"in{i}", name=f"Synth {i}", kind=TRACK_INSTRUMENT, instrument_device_id=f"sub{i}",
                            gain_db=-12.0, devices=[
                                DeviceState(id=f"sub{i}", device_type="instrument:INST-SUB", name="Sub",
                                            params={"filter_cutoff": 1800.0 + 400 * i}),
                                DeviceState(id=f"fl{i}", device_type="native:FX-10", name="Filter",
                                            params={"cutoff": 4000.0}),
                                DeviceState(id=f"ch{i}", device_type="native:FX-09", name="Chorus",
                                            params={"rate": 0.7})]))
        clips.append(Clip(id=f"m{i}", track_id=f"in{i}", start_tick=0, length_ticks=SECONDS * 2 * 960, kind="midi",
                          midi_asset_id="mid", pitch_semitones=float(12 * (i - 1))))
    s.tracks, s.routes, s.clips = tracks, routes, clips
    save_session(bundle, s, overwrite=True)
    return bundle, s


def test_offline_render_is_at_least_twice_real_time(tmp_path):
    import soundfile as sf
    from dkpas.application import StudioController
    bundle, s = _project(tmp_path)
    c = StudioController()
    try:
        c.open_project(bundle)
        out = str(tmp_path / "bench.wav")
        t0 = time.perf_counter()
        res = c.export(out)
        wall = time.perf_counter() - t0
    finally:
        c.shutdown()
    expected = res.plan.total_frames
    info = sf.info(out)
    y, _sr = sf.read(out, always_2d=True)
    duration = expected / SR
    ratio = duration / wall
    rss = None
    try:
        import psutil
        rss = round(psutil.Process().memory_info().rss / 2 ** 20, 1)
    except ImportError:
        pass
    devices = sum(len(t.devices) for t in s.tracks)
    report = {"criterion": "AT-29 (B2)", "platform": platform.platform(), "processor": platform.processor(),
              "cpu_count": os.cpu_count(), "audio_tracks": 8, "instrument_tracks": 4, "aux_tracks": 2,
              "devices": devices, "sends": len(s.routes), "automation_lanes": 4, "project_seconds": SECONDS,
              "rendered_frames": int(res.frames), "planned_frames": int(expected), "wall_s": round(wall, 3),
              "real_time_ratio": round(ratio, 2), "process_rss_mb": rss, "engine": res.engine}
    print("\nAT-29:", json.dumps(report))
    if os.environ.get("DKPAS_WRITE_EVIDENCE") == "1":
        path = os.path.join(os.path.dirname(os.path.dirname(MODULE)), "docs", "acceptance", "evidence",
                            "render_throughput.json")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(report, f, ensure_ascii=False, indent=1)
            f.write("\n")
    assert res.engine == "native" and res.frames == expected == info.frames == len(y)   # no missing frame
    assert np.all(np.isfinite(y)) and np.max(np.abs(y)) > 0.05
    assert ratio >= 2.0, report
