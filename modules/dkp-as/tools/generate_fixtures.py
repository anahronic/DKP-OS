# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate deterministic test fixtures (CC0) for DKP-AS.

Produces:
  - sine_440_48k_2s.wav        — clean 440 Hz sine, 2 s, 48 kHz, 24-bit
  - sine_1000_48k_1s.wav       — 1 kHz reference
  - impulse_48k.wav            — single-sample impulse at t=0
  - white_noise_48k_2s.wav     — seeded white noise
  - pink_noise_48k_2s.wav      — seeded pink-ish noise
  - hum_50hz_48k_2s.wav        — 50 Hz + harmonics hum on noise
  - clicks_48k_2s.wav          — isolated impulses (de-click target)
  - clipped_48k_2s.wav         — hard-clipped sine (de-clip target)
  - stereo_sweep_48k_4s.wav    — linear sine sweep 20..20000 Hz
  - midi_scale.mid             — C major scale, 120 BPM, PPQ 960
  - midi_roundtrip.mid         — notes + CC + sustain + pitch bend + tempo
  - fixtures_manifest.json     — seed, duration, sha256, license per fixture

All fixtures are CC0 (public domain dedication) — generated synthetically
by this script, no third-party audio assets.
"""

from __future__ import annotations

import json
import math
import os
import sys

import numpy as np
import soundfile as sf

HERE = os.path.dirname(os.path.abspath(__file__))
FIX_DIR = os.path.join(HERE, "..", "fixtures")
FIX_DIR = os.path.abspath(FIX_DIR)
os.makedirs(FIX_DIR, exist_ok=True)

SR = 48000
SEED = 20261208

manifest = []


def save(name: str, samples: np.ndarray, sr: int = SR, bit_depth: int = 24,
         fmt: str = "WAV", desc: str = "") -> str:
    path = os.path.join(FIX_DIR, name)
    if samples.ndim == 1:
        samples = np.stack([samples, samples], axis=0)
    inter = np.ascontiguousarray(samples.T)
    subtype = "PCM_24" if bit_depth == 24 else ("PCM_16" if bit_depth == 16 else "FLOAT")
    sf.write(path, inter, sr, subtype=subtype, format=fmt)
    import hashlib
    with open(path, "rb") as f:
        sha = hashlib.sha256(f.read()).hexdigest()
    manifest.append({
        "name": name, "path": f"fixtures/{name}", "sample_rate": sr,
        "channels": samples.shape[0], "frames": samples.shape[1],
        "duration_seconds": samples.shape[1] / sr, "bit_depth": bit_depth,
        "sha256": sha, "license": "CC0-1.0", "seed": SEED,
        "generator": "tools/generate_fixtures.py", "description": desc,
    })
    return path


rng = np.random.default_rng(SEED)

# 1. sines
t = np.arange(int(2 * SR)) / SR
sine440 = 0.5 * np.sin(2 * math.pi * 440 * t)
save("sine_440_48k_2s.wav", sine440, desc="clean 440 Hz sine, -6 dBFS, 2s")

t1 = np.arange(int(1 * SR)) / SR
sine1k = 0.5 * np.sin(2 * math.pi * 1000 * t1)
save("sine_1000_48k_1s.wav", sine1k, desc="1 kHz reference sine, 1s")

# 2. impulse
imp = np.zeros(int(0.5 * SR), dtype=np.float64)
imp[0] = 1.0
save("impulse_48k.wav", imp, desc="single-sample impulse at t=0")

# 3. white noise
white = rng.uniform(-1, 1, int(2 * SR)) * 0.5
save("white_noise_48k_2s.wav", white, desc="seeded white noise, -6 dBFS rms-ish")

# 4. pink noise (Voss-McCartney)
rows = 16
n = int(2 * SR)
pink = np.zeros(n)
vals = rng.uniform(-1, 1, rows)
for i in range(n):
    idx = rng.integers(0, rows)
    vals[idx] = rng.uniform(-1, 1)
    pink[i] = vals.sum() / rows
pink = pink / max(np.abs(pink).max(), 1e-9) * 0.5
save("pink_noise_48k_2s.wav", pink, desc="seeded pink-ish noise")

# 5. hum (50 Hz + harmonics) on noise background
bg = rng.uniform(-1, 1, n) * 0.05
hum = np.zeros(n)
for h in range(1, 11):
    hum += (1.0 / h) * np.sin(2 * math.pi * 50 * h * np.arange(n) / SR)
hum = hum / max(np.abs(hum).max(), 1e-9) * 0.4
save("hum_50hz_48k_2s.wav", bg + hum, desc="50 Hz + 9 harmonics hum on low noise floor")

# 6. clicks (isolated impulses)
clicks = bg.copy()
click_positions = [int(0.3 * SR), int(0.8 * SR), int(1.2 * SR), int(1.7 * SR)]
for cp in click_positions:
    clicks[cp] = 0.95
save("clicks_48k_2s.wav", clicks, desc="isolated impulse clicks on noise (de-click target)")

# 7. clipped sine
clip_sine = np.sin(2 * math.pi * 220 * np.arange(int(2 * SR)) / SR) * 1.3
clip_sine = np.clip(clip_sine, -0.8, 0.8)
save("clipped_48k_2s.wav", clip_sine, desc="hard-clipped sine (de-clip target)")

# 8. stereo sine sweep 20..20000 Hz
n4 = int(4 * SR)
sweep = 0.5 * np.sin(2 * math.pi * np.geomspace(20, 20000, n4) * np.arange(n4) / SR)
sweep_stereo = np.stack([sweep, sweep * 0.9], axis=0)
save("stereo_sweep_48k_4s.wav", sweep_stereo, desc="log sine sweep 20..20kHz, 4s, stereo")


# ---- MIDI fixtures ----
def write_midi(name: str, smf_bytes: bytes, desc: str) -> None:
    path = os.path.join(FIX_DIR, name)
    with open(path, "wb") as f:
        f.write(smf_bytes)
    import hashlib
    sha = hashlib.sha256(smf_bytes).hexdigest()
    manifest.append({
        "name": name, "path": f"fixtures/{name}", "sample_rate": None,
        "channels": None, "frames": None, "duration_seconds": None,
        "bit_depth": None, "sha256": sha, "license": "CC0-1.0", "seed": SEED,
        "generator": "tools/generate_fixtures.py", "description": desc,
    })


sys.path.insert(0, os.path.abspath(os.path.join(HERE, "..", "src")))
from dkpas.midi import (
    StandardMidiFile, MidiTrack, MidiEvent, notes_to_events, write_smf_bytes,
)

# C major scale, 120 BPM, PPQ 960 — each note is an eighth (480 ticks)
scale_notes = [60, 62, 64, 65, 67, 69, 71, 72]
scale = []
tick = 0
for n in scale_notes:
    scale.append((tick, 480, 0, n, 100))
    tick += 480
tr = MidiTrack(name="scale")
tr.events = notes_to_events(scale)
tr.add(MidiEvent(tick, "eot"))
tr.events.insert(0, MidiEvent(0, "tempo", 0, 0, 0, 0x51, "120.0"))
tr.sort()
smf = StandardMidiFile(format=1, division=960, tracks=[tr])
write_midi("midi_scale.mid", write_smf_bytes(smf), "C major scale, 120 BPM, eighth notes")

# roundtrip fixture: notes + CC + sustain + pitch bend + tempo change
tr2 = MidiTrack(name="roundtrip")
evs = notes_to_events([
    (0, 480, 0, 60, 100), (480, 480, 0, 64, 100), (960, 960, 0, 67, 100),
])
tr2.events = evs
tr2.add(MidiEvent(0, "tempo", 0, 0, 0, 0x51, "120.0"))
tr2.add(MidiEvent(960, "tempo", 0, 0, 0, 0x51, "140.0"))
tr2.add(MidiEvent(0, "cc", 0, 1, 64))      # mod wheel
tr2.add(MidiEvent(240, "cc", 0, 64, 127))  # sustain down
tr2.add(MidiEvent(720, "cc", 0, 64, 0))    # sustain up
tr2.add(MidiEvent(480, "pitch", 0, 0, 64)) # pitch bend up
tr2.add(MidiEvent(720, "pitch", 0, 0, 32))
tr2.add(MidiEvent(960, "pitch", 0, 64, 64))# centre
tr2.add(MidiEvent(1920, "eot"))
tr2.sort()
smf2 = StandardMidiFile(format=1, division=960, tracks=[tr2])
write_midi("midi_roundtrip.mid", write_smf_bytes(smf2),
           "notes + CC + sustain + pitch bend + tempo change")

# write manifest
with open(os.path.join(FIX_DIR, "fixtures_manifest.json"), "w", encoding="utf-8") as f:
    json.dump({"license": "CC0-1.0", "seed": SEED, "fixtures": manifest}, f, indent=2)

print(f"Generated {len(manifest)} fixtures in {FIX_DIR}")
for m in manifest:
    print(f"  {m['name']:32s} sha={m['sha256'][:16]}")
