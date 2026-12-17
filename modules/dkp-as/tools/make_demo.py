# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end demo of DKP Audio Studio (DKP-DEV-011-R1; AT-32, AS4-17) through the product API.

    python modules/dkp-as/tools/make_demo.py --out DIR [--bars 16]

Builds a song with the studio's own controller and project operations (nothing generated outside the studio
except the source loop and the MIDI phrases a user would bring): a drum loop as an audio clip (imported, converted
from 44.1 kHz), a MIDI lead on the built-in synthesizer, a MIDI bass on the built-in synthesizer, effects on the
tracks (EQ, compressor, saturation, filter with automated cutoff), sends to a reverb and a tempo delay, volume and
pan automation, a mastering chain on the master (EQ, true-peak limiter). Then it saves the project, exports the
master (WAV 24-bit at the project rate and FLAC normalised to -14 LUFS with a -1 dBTP ceiling, with render
reports), reopens the saved project in a new controller and exports again: the reopened render must be
bit-identical (same SHA-256). Output: ``DIR/demo.dkpas``, ``DIR/demo_master.wav``, ``DIR/demo_master.flac`` (+
``.render.json``), ``DIR/demo_report.json``. Exit code 0 when the render is reproducible."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import numpy as np

MODULE = Path(__file__).resolve().parents[1]
if str(MODULE) not in sys.path:
    sys.path.insert(0, str(MODULE))

SR = 48000
BPM = 110.0


def _drum_loop(path: str, bars: int, sr: int = 44100) -> None:
    """A one-bar drum loop (kick, snare, hats) repeated, written at 44.1 kHz (the import converts it)."""
    import soundfile as sf
    beat = 60.0 / BPM
    n = int(round(bars * 4 * beat * sr))
    y = np.zeros(n)
    rng = np.random.default_rng(11)
    t = np.arange(int(0.25 * sr)) / sr
    kick = np.sin(2 * np.pi * (50 + 80 * np.exp(-t * 30)) * t) * np.exp(-t * 9)
    snare = rng.standard_normal(len(t)) * np.exp(-t * 22) * 0.5 + np.sin(2 * np.pi * 190 * t) * np.exp(-t * 18) * 0.3
    hat = rng.standard_normal(int(0.05 * sr)) * np.exp(-np.arange(int(0.05 * sr)) / sr * 90) * 0.2
    for b in range(bars * 4):
        s = int(b * beat * sr)
        if b % 2 == 0:
            y[s:s + len(kick)] += kick[: max(0, min(len(kick), n - s))]
        else:
            y[s:s + len(snare)] += snare[: max(0, min(len(snare), n - s))]
        for h in (0.0, 0.5):
            hs = int((b + h) * beat * sr)
            y[hs:hs + len(hat)] += hat[: max(0, min(len(hat), n - hs))]
    y = 0.6 * y / max(1e-9, np.max(np.abs(y)))
    sf.write(path, np.stack([y, y], axis=1), sr, subtype="PCM_24")


def _phrase(notes, length_ticks: int) -> bytes:
    from dkpas.midi.smf import MidiEvent, MidiTrack, StandardMidiFile, write_smf_bytes
    ev = []
    for tick, dur, key, vel in notes:
        ev += [MidiEvent(tick, "note_on", 0, key, vel), MidiEvent(tick + dur, "note_off", 0, key, 0)]
    ev.sort(key=lambda e: (e.tick, 0 if e.kind == "note_off" else 1))
    return write_smf_bytes(StandardMidiFile(format=1, division=960, tracks=[MidiTrack(events=ev)]))


def build(out: Path, bars: int = 16) -> dict:
    from dkpas.application import StudioController
    from dkpas.application import project_ops as ops
    from dkpas.domain.model import Asset, AutomationLane, AutomationPoint, Clip, DeviceState, Route
    from dkpas.domain.undo import Command
    out.mkdir(parents=True, exist_ok=True)
    bundle = str(out / "demo.dkpas")
    if os.path.exists(bundle):
        raise SystemExit(f"{bundle} exists — choose an empty folder")
    os.environ.setdefault("DKP_MODULE_STATE", tempfile.mkdtemp(prefix="dkpas-demo-"))
    bar = 4 * 960
    c = StudioController()
    try:
        ops.new_project(c, bundle, "DKP Audio Studio demo", sample_rate=SR, bpm=BPM)
        drums = ops.add_track(c, "audio", "Drums")["track_id"]
        lead = ops.add_track(c, "instrument", "Lead")["track_id"]
        bass = ops.add_track(c, "instrument", "Bass")["track_id"]
        src = str(Path(tempfile.mkdtemp(prefix="dkpas-demo-src-")) / "drum_loop_44k.wav")
        _drum_loop(src, bars)
        ops.import_audio(c, src, drums)
        lead_notes = [(b * bar + k * 480, 420, key, 96) for b in range(bars)
                      for k, key in enumerate((72, 76, 79, 76, 74, 77, 81, 77))]
        bass_notes = [(b * bar, bar - 240, key, 110) for b, key in zip(range(bars), [36, 36, 41, 43] * bars)]
        assets, clips = [], []
        for name, tid, notes in (("lead", lead, lead_notes), ("bass", bass, bass_notes)):
            data = _phrase(notes, bars * bar)
            a = Asset(id=f"mid-{name}", kind="midi", name=f"{name}.mid", rel_path=f"assets/midi/{name}.mid",
                      sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
            setattr(a, "_smf_bytes", data)
            assets.append(a)
            clips.append(Clip(id=f"clip-{name}", track_id=tid, start_tick=0, length_ticks=bars * bar, kind="midi",
                              midi_asset_id=a.id))

        def place(s, assets=assets, clips=clips):
            s.assets.extend(assets)
            s.clips.extend(clips)

        def unplace(s):
            s.assets = [x for x in s.assets if not x.id.startswith("mid-")]
            s.clips = [x for x in s.clips if x.id not in ("clip-lead", "clip-bass")]
        c.execute_edit(Command("MIDI phrases", place, unplace))

        def mix(s):
            m = s.track("master")
            m.devices = [DeviceState(id="m-eq", device_type="native:FX-02", name="Master EQ",
                                     params={"band1_gain": 1.0, "band4_gain": 1.5}),
                         DeviceState(id="m-lim", device_type="native:FX-04", name="Limiter",
                                     params={"ceiling": -1.0, "true_peak": 1.0})]
            d = s.track(drums)
            d.gain_db = -4.0
            d.devices = [DeviceState(id="d-eq", device_type="native:FX-02", name="EQ", params={"band1_gain": 2.0}),
                         DeviceState(id="d-comp", device_type="native:FX-03", name="Comp",
                                     params={"threshold": -18.0, "ratio": 4.0})]
            ld = s.track(lead)
            ld.gain_db = -10.0
            ld.devices = [x for x in ld.devices if x.device_type.startswith("instrument:")] + [
                DeviceState(id="l-flt", device_type="native:FX-10", name="Filter", params={"cutoff": 1200.0}),
                DeviceState(id="l-cho", device_type="native:FX-09", name="Chorus", params={"rate": 0.8})]
            ld.automation = [AutomationLane("dev.l-flt.cutoff", [AutomationPoint(0, 600.0),
                                                                 AutomationPoint(bars * bar // 2, 6000.0),
                                                                 AutomationPoint(bars * bar, 900.0)]),
                             AutomationLane("pan", [AutomationPoint(0, -0.4), AutomationPoint(bars * bar, 0.4)])]
            bs = s.track(bass)
            bs.gain_db = -9.0
            bs.devices = [x for x in bs.devices if x.device_type.startswith("instrument:")] + [
                DeviceState(id="b-sat", device_type="native:FX-08", name="Saturation", params={"drive": 6.0})]
            bs.automation = [AutomationLane("volume", [AutomationPoint(0, -30.0), AutomationPoint(2 * bar, 0.0)])]
            from dkpas.domain.model import Track, TRACK_AUX
            s.tracks.append(Track(id="rv", name="Reverb", kind=TRACK_AUX, devices=[
                DeviceState(id="rv-fx", device_type="native:FX-07", name="Reverb", params={"decay": 2.4})]))
            s.tracks.append(Track(id="dl", name="Delay", kind=TRACK_AUX, devices=[
                DeviceState(id="dl-fx", device_type="native:FX-06", name="Delay",
                            params={"time_ms": 60000.0 / BPM * 0.75})]))
            s.routes.extend([Route(id="s-lead-rv", src_track_id=lead, dst_track_id="rv", kind="post_fader", gain=0.35),
                             Route(id="s-lead-dl", src_track_id=lead, dst_track_id="dl", kind="post_fader", gain=0.2),
                             Route(id="s-drums-rv", src_track_id=drums, dst_track_id="rv", kind="post_fader",
                                   gain=0.12)])
            s.track(lead).sends = ["s-lead-rv", "s-lead-dl"]
            s.track(drums).sends = ["s-drums-rv"]

        import copy
        before = copy.deepcopy(c.session)

        def unmix(s, before=before):
            s.tracks, s.routes = copy.deepcopy(before.tracks), copy.deepcopy(before.routes)
        c.execute_edit(Command("mix", mix, unmix))
        c.save_project()
        r1 = c.export(str(out / "demo_master.wav"))
        spec = copy.deepcopy(c.session.render_spec)
        spec.format, spec.bit_depth, spec.normalize_to_lufs, spec.ceiling_db = "FLAC", 24, -14.0, -1.0
        r2 = c.export(str(out / "demo_master.flac"), spec)
    finally:
        c.shutdown()
    # reopen the saved project and render again: the same bytes
    c2 = StudioController()
    try:
        c2.open_project(bundle)
        again = c2.export(str(out / "_reopened.wav"))
    finally:
        c2.shutdown()
    reproducible = again.sha256 == r1.sha256
    os.remove(str(out / "_reopened.wav"))
    rep = {"project": "demo.dkpas", "bars": bars, "bpm": BPM, "sample_rate": SR,
           "tracks": ["Drums (audio clip, imported 44.1 -> 48 kHz)", "Lead (MIDI, built-in synth, filter automation)",
                      "Bass (MIDI, built-in synth, volume automation)", "Reverb (send)", "Delay (send)",
                      "Master (EQ, true-peak limiter)"],
           "wav": {"file": "demo_master.wav", "sha256": r1.sha256, "frames": r1.frames,
                   "loudness": (r1.report or {}).get("loudness")},
           "flac": {"file": "demo_master.flac", "sha256": r2.sha256, "frames": r2.frames,
                    "loudness": (r2.report or {}).get("loudness")},
           "reopened_sha256": again.sha256, "reproducible": reproducible}
    (out / "demo_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return rep


def main(argv=None) -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--bars", type=int, default=16)
    a = ap.parse_args(argv)
    rep = build(Path(a.out), a.bars)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0 if rep["reproducible"] else 1


if __name__ == "__main__":
    sys.exit(main())
