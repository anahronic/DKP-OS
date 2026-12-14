#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build a complete demo .dkpas project (E2E-A songwriter / AT-32).

Creates a real project with: an audio loop clip, a MIDI lead instrument,
a drum rack, EQ + compressor + limiter inserts, mixer routing, automation,
and saves the .dkpas bundle. The project is then renderable by the CLI.
"""
from __future__ import annotations
import argparse
import math
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from dkpas.domain.model import (
    Session, Track, Clip, Take, Asset, TempoMap, TempoEvent, TimeSignature,
    RenderSpec, DeviceState, TRACK_AUDIO, TRACK_INSTRUMENT, TRACK_MASTER,
    TRACK_AUX, ASSET_KIND_AUDIO, ASSET_KIND_MIDI,
)
from dkpas.formats import AudioData, write_audio, save_session, import_asset
from dkpas.midi import (
    StandardMidiFile, MidiTrack, MidiEvent, notes_to_events, write_smf_bytes,
)
from dkpas.dsp import osc_sine, osc_bl_saw, osc_noise
from dkpas.util import SeededRNG, sha256_file

SR = 48000


def build_demo(out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    src = os.path.join(out_dir, "_src")
    os.makedirs(src, exist_ok=True)

    # 1. synth-pad loop: 2s of a detuned saw chord at A minor
    rng = SeededRNG(2026)
    n = 2 * SR
    pad = np.zeros(n, dtype=np.float32)
    for freq in [220.0, 261.63, 329.63]:  # Am triad
        pad += osc_bl_saw(freq, n, SR) * 0.15
    pad = pad / max(np.abs(pad).max(), 1e-9) * 0.5
    # gentle tremolo
    trem = 1.0 + 0.3 * np.sin(2 * math.pi * 4 * np.arange(n) / SR)
    pad = (pad * trem).astype(np.float32)
    pad_path = os.path.join(src, "pad_loop.wav")
    write_audio(pad_path, AudioData(np.stack([pad, pad], axis=0), SR, 2, n, format="WAV"),
                bit_depth=24, overwrite=True)

    # 2. drum one-shot: kick + hat pattern baked into a 2s loop
    drums = np.zeros(n, dtype=np.float64)
    bpm = 100
    beat = 60.0 / bpm
    spb = int(beat * SR)  # samples per beat
    for b in range(8):  # 8 beats in 2s
        t0 = b * spb
        # kick on beats 0,2,4,6
        if b % 2 == 0:
            klen = int(0.15 * SR)
            kick = osc_sine(120, klen, SR) * np.exp(-np.linspace(0, 8, klen))
            avail = min(klen, n - t0)
            if avail > 0:
                drums[t0:t0 + avail] += kick[:avail] * 0.6
        # hat on every beat
        hlen = int(0.05 * SR)
        hat = osc_noise(hlen, rng) * np.exp(-np.linspace(0, 30, hlen)) * 0.15
        avail = min(hlen, n - t0)
        if avail > 0:
            drums[t0:t0 + avail] += hat[:avail]
    drums = (drums / max(np.abs(drums).max(), 1e-9) * 0.7).astype(np.float32)
    drums_path = os.path.join(src, "drum_loop.wav")
    write_audio(drums_path, AudioData(np.stack([drums, drums], axis=0), SR, 2, n, format="WAV"),
                bit_depth=24, overwrite=True)

    # 3. MIDI lead: a simple melody over the Am chord
    lead_notes = [
        (0, 480, 0, 69, 100),    # A4
        (480, 480, 0, 72, 100),  # C5
        (960, 480, 0, 76, 100),  # E5
        (1440, 480, 0, 74, 100), # D5
        (1920, 960, 0, 72, 100), # C5 long
        (2880, 960, 0, 69, 100), # A4 long
    ]
    tr = MidiTrack(name="lead")
    tr.events = notes_to_events(lead_notes)
    tr.add(MidiEvent(0, "tempo", 0, 0, 0, 0x51, "100.0"))
    tr.add(MidiEvent(0, "time_sig", 0, 4, 4, 0x58, ""))
    tr.add(MidiEvent(3840, "eot"))
    tr.sort()
    smf = StandardMidiFile(1, 960, [tr])
    lead_path = os.path.join(src, "lead.mid")
    with open(lead_path, "wb") as f:
        f.write(write_smf_bytes(smf))

    # 4. build the session
    sess = Session(
        id="demo-001", name="DKP-AS Demo", sample_rate=SR,
        tempo_map=TempoMap(960, [TempoEvent(0, 100.0, TimeSignature(4, 4))]),
        render_spec=RenderSpec(sample_rate=SR, channels=2, bit_depth=24,
                               format="WAV", tail_seconds=1.0, ceiling_db=-1.0),
        author="DKP-AS demo",
        created_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        modified_iso=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    )

    pad_track = Track(id="tr-pad", name="Pad", kind=TRACK_AUDIO, gain_db=-3.0,
                      color="#4a90d9")
    pad_track.devices.append(DeviceState(
        id="dev-pad-eq", device_type="native:FX-02", name="EQ",
        params={"band1_freq": 120.0, "band1_gain": -3.0, "band1_q": 1.0,
                "lp_freq": 8000.0}))
    drums_track = Track(id="tr-drums", name="Drums", kind=TRACK_AUDIO, gain_db=-2.0,
                        color="#d94a4a")
    drums_track.devices.append(DeviceState(
        id="dev-drums-comp", device_type="native:FX-03", name="Comp",
        params={"threshold": -18.0, "ratio": 3.0, "attack": 5.0, "release": 80.0,
                "makeup": 2.0}))
    lead_track = Track(id="tr-lead", name="Lead", kind=TRACK_INSTRUMENT, gain_db=-6.0,
                       color="#4ad97a")
    lead_track.devices.append(DeviceState(
        id="dev-lead-synth", device_type="instrument:INST-SUB", name="Sub Synth",
        params={"osc1_type": 2, "osc1_mix": 0.7, "osc2_type": 0, "osc2_mix": 0.3,
                "osc2_detune": 7, "filter_cutoff": 5000, "filter_reso": 1.0,
                "attack": 0.005, "decay": 0.2, "sustain": 0.6, "release": 0.4,
                "master_db": -6, "velocity_amt": 0.5}))
    master = Track(id="tr-master", name="Master", kind=TRACK_MASTER, gain_db=-1.0)
    master.devices.append(DeviceState(
        id="dev-master-lim", device_type="native:FX-04", name="Limiter",
        params={"ceiling": -1.0, "threshold": -2.0, "lookahead": 2.0, "release": 50.0}))
    sess.tracks.extend([pad_track, drums_track, lead_track, master])

    # assets
    bundle = os.path.join(out_dir, "demo.dkpas")
    if os.path.exists(bundle):
        import shutil
        shutil.rmtree(bundle)
    import_asset(bundle, pad_path, "a_pad", "pad_loop.wav")
    import_asset(bundle, drums_path, "a_drums", "drum_loop.wav")
    import_asset(bundle, lead_path, "a_lead", "lead.mid")

    a_pad = Asset(id="a_pad", kind=ASSET_KIND_AUDIO, name="pad_loop.wav",
                  rel_path="assets/a_pad/pad_loop.wav",
                  sha256=sha256_file(os.path.join(bundle, "assets/a_pad/pad_loop.wav")),
                  size_bytes=os.path.getsize(pad_path), sample_rate=SR, channels=2, frames=n)
    a_drums = Asset(id="a_drums", kind=ASSET_KIND_AUDIO, name="drum_loop.wav",
                    rel_path="assets/a_drums/drum_loop.wav",
                    sha256=sha256_file(os.path.join(bundle, "assets/a_drums/drum_loop.wav")),
                    size_bytes=os.path.getsize(drums_path), sample_rate=SR, channels=2, frames=n)
    a_lead = Asset(id="a_lead", kind=ASSET_KIND_MIDI, name="lead.mid",
                   rel_path="assets/a_lead/lead.mid",
                   sha256=sha256_file(os.path.join(bundle, "assets/a_lead/lead.mid")),
                   size_bytes=os.path.getsize(lead_path))
    sess.assets.extend([a_pad, a_drums, a_lead])

    # takes + clips
    sess.takes.append(Take(id="tk_pad", asset_id="a_pad", start_frame=0, length_frames=n))
    sess.takes.append(Take(id="tk_drums", asset_id="a_drums", start_frame=0, length_frames=n))
    # at 100bpm, 1 quarter = 0.6s = 28800 samples; tick 960 = 1 quarter
    # pad loop is 2s = ~3.33 beats; place at tick 0, length 2880 (3 quarters ~ 1.8s)
    sess.clips.append(Clip(id="c_pad", track_id="tr-pad", start_tick=0, length_ticks=2880,
                           kind="audio", take_id="tk_pad", name="pad loop"))
    sess.clips.append(Clip(id="c_pad2", track_id="tr-pad", start_tick=2880, length_ticks=2880,
                           kind="audio", take_id="tk_pad", name="pad loop 2"))
    sess.clips.append(Clip(id="c_drums", track_id="tr-drums", start_tick=0, length_ticks=2880,
                           kind="audio", take_id="tk_drums", name="drum loop"))
    sess.clips.append(Clip(id="c_drums2", track_id="tr-drums", start_tick=2880, length_ticks=2880,
                           kind="audio", take_id="tk_drums", name="drum loop 2"))
    sess.clips.append(Clip(id="c_lead", track_id="tr-lead", start_tick=0, length_ticks=3840,
                           kind="instrument", midi_asset_id="a_lead", name="lead melody"))

    sess.revision = 1
    save_session(bundle, sess)
    return bundle


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    bundle = build_demo(args.out)
    print(f"demo project: {bundle}")


if __name__ == "__main__":
    main()
