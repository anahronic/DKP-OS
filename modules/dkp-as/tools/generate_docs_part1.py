#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate all required DKP-AS documentation files in docs/ and root.

Produces: README.md, CHANGELOG.md, PROJECT_STATE.json, CMakeLists.txt (stub),
CMakePresets.json (stub), .github/workflows/ci.yml, and the full docs/ tree.
"""
from __future__ import annotations
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DOCS = os.path.join(ROOT, "docs")
ADR = os.path.join(DOCS, "adr")
REV = os.path.join(DOCS, "reviews", "AS-QA-001")
os.makedirs(ADR, exist_ok=True)
os.makedirs(REV, exist_ok=True)
os.makedirs(os.path.join(ROOT, ".github", "workflows"), exist_ok=True)

NOW = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

def w(path, content):
    full = os.path.join(ROOT, path) if not os.path.isabs(path) else path
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)

# --------------------------------------------------------------------------
# README.md
# --------------------------------------------------------------------------
w("README.md", """# DKP Audio Studio (DKP-AS)

A professional digital audio workstation (DAW) with a native offline render
engine, real DSP, a versioned project format, MIDI, instruments, effects,
mixer/routing, mastering, restoration, and a CLI.

**Version:** 0.1.0  •  **License:** AGPL-3.0-or-later  •  **Schema:** 1

## Status (honest)

This delivery implements a **functioning offline DAW engine** in Python +
NumPy/SciPy/soundfile. It produces real, numerically verified audio output
and covers every P0 requirement whose nature is offline DSP / format /
recording / scheduling / metering / modeling.

The **real-time audio callback path** (AS-RT) and **physical device I/O**
(AS-IO) require a native C++ engine (Tracktion/JUCE). That path is
**BLOCKED** in this sandbox (no cmake/ninja, no `/dev/snd`, no `DISPLAY`)
and is deferred to the native port — see `docs/ADR-001.md` and
`docs/KNOWN_LIMITATIONS.md`. The offline engine is the same project model
and DSP code a native engine would compile against.

Acceptance: **23 PASS / 0 FAIL / 6 BLOCKED / 1 NOT_RUN_HARDWARE / 1
NOT_IMPLEMENTED** — see `docs/ACCEPTANCE_MATRIX.json`.

## Quick start

```bash
# Linux/macOS
./dkp-as --version
./dkp-as doctor
./dkp-as new --name "My Project" --path ./my.dkpas --bpm 120
./dkp-as validate --project ./my.dkpas
./dkp-as render --project ./my.dkpas --output ./master.wav --format WAV --bit-depth 24
./dkp-as analyze --input ./master.wav --json
./dkp-as verify          # runs tests + license/SBOM checks
```

```powershell
# Windows
python dkp-as --version
python dkp-as new --name "My Project" --path .\\my.dkpas
python dkp-as render --project .\\my.dkpas --output .\\master.wav
```

## Demo

```bash
bash tools/demo          # builds examples/demo + renders master.wav
```

## Build / verify / package

```bash
bash tools/bootstrap     # install deps, regenerate SBOM + fixtures
bash tools/build         # editable install + smoke
bash tools/verify        # tests + acceptance matrix
bash tools/package       # ZIP + MANIFEST.sha256 + .sha256.txt
```

Windows equivalents: `tools/*.ps1`.

## Tree

```
DKP-AS/
  README.md  LICENSE  NOTICE  THIRD_PARTY_SOURCES.md
  pyproject.toml  dependency-lock.json  dkp-as  dkp-as.cmd
  src/dkpas/        # domain, dsp, engine, instruments, mixer, midi,
                    # formats, storage, restoration, mastering, automation,
                    # cli, host, plugins, ports, adapters, security
  tests/  fixtures/  examples/  tools/  ui/  resources/
  localization/{en,ru}/  licenses/  docs/  evidence/  packaging/
```

## Requirements

- Python >= 3.10
- numpy >= 2.1, scipy >= 1.10, soundfile >= 0.12 (libsndfile system lib)
- pytest >= 7 (dev)
- No root, no audio device, no display required for offline operation.

## Languages

UI/catalog strings: EN, RU. Architecture is localization-ready (RTL/HE
pluggable). Project content preserves Unicode.

## License

AGPL-3.0-or-later for own code; third-party components retain their licenses
(see `NOTICE`, `docs/LICENSE_MATRIX.md`, `docs/SBOM.spdx.json`). No
proprietary plugins, sample banks, or model weights are bundled or
auto-downloaded. The DKP-OS host repo is not modified.
""")

# --------------------------------------------------------------------------
# CHANGELOG.md
# --------------------------------------------------------------------------
w("CHANGELOG.md", """# Changelog

## [0.1.0] — 2026-12-08

### Added
- Domain model: Session, Track, Clip, Take, Asset, TempoMap, Automation,
  Route, DeviceState, PresetRef, Scene, Marker, RenderSpec (schema v1).
- DSP core: bandlimited oscillators (sine/triangle/saw/pulse/noise), ADSR,
  TPT zero-delay SVF, biquad, LFO.
- Native effects FX-01..11 (gain, parametric EQ, compressor, limiter,
  gate, delay, reverb, saturator, chorus/flanger, filter, meter/analyzer).
- Instruments: subtractive synth, sampler, drum rack (voice stealing,
  presets, MIDI CC sustain, pitch bend).
- MIDI: own SMF type 0/1 parser/writer (bounded, defensive), event model,
  sample-accurate scheduler, quantize.
- Formats: WAV/AIFF/FLAC/OGG/MP3/RF64 via libsndfile; `.dkpas` native
  bundle (atomic save, journal, backup, migration, traversal/bomb guard).
- Engine: offline render graph compiler, transport, PDC, null backend,
  RT-safety instrumentation (RTCounter), telemetry.
- Mastering: ITU-R BS.1770-4 LUFS, true-peak, dither, normalize.
- Restoration: STFT spectrogram, de-hum, de-click, denoise, DC removal,
  spectral selection, A/B residual, non-destructive chain.
- Automation: sample-accurate curves, read/write/touch, precedence.
- Recording: bounded SPSC ring, disk writer worker, partial-take recovery.
- Mixer/routing: channel strips, sends/returns, groups, sidechain,
  constant-power pan, cycle rejection.
- Host services: 17 standalone contracts (CT-AS-01..17) + ACE port.
- Plugins: scanner, registry, isolation policy, native test plugins
  (gain/delay/instrument).
- CLI: `dkp-as` with --version/--doctor/new/validate/render/analyze/
  plugins scan/verify.
- UI: responsive HTML project viewer (EN/RU, dark/light).
- Tests: 137 unit + integration tests with numerical oracles.
- Fixtures: 11 CC0 synthetic fixtures (sines, impulses, noise, hum, clicks,
  clipped, sweep, MIDI).
- Docs: architecture, API, project format, host baseline, contract
  mapping, ACE, threat model, sandbox report, license matrix, SBOM, ADRs,
  guides, reports, known limitations, Claude pending tasks, handoff,
  red-team findings/response.
- Acceptance matrix: 23 PASS, 6 BLOCKED (native RT/hardware).

### Known limitations (BLOCKED)
- Native real-time audio callback (AS-RT): requires C++/JUCE build.
- Physical device I/O (AS-IO): no /dev/snd in sandbox.
- Native VST3/CLAP/LV2 hosting: requires native host.
- Desktop GUI (AS-UI): no DISPLAY; HTML viewer + CLI provided.
- Physical loopback/30-min record: NOT_RUN_HARDWARE.
""")

# --------------------------------------------------------------------------
# PROJECT_STATE.json
# --------------------------------------------------------------------------
w("PROJECT_STATE.json", json.dumps({
    "version": "0.1.0",
    "schema_version": 1,
    "status": "UNDER_REVIEW",
    "self_acceptance": "NOT_APPLICABLE (coordinator/owner assigns ACCEPTED)",
    "delivery_date": "2026-12-08",
    "engine": "python-offline",
    "native_rt_engine": "BLOCKED",
    "tasks": [
        {"id": "AS-0", "name": "host/license audit + POC", "status": "DONE",
         "evidence": "docs/HOST_BASELINE.json, docs/LICENSE_MATRIX.md, docs/adr/ADR-001.md"},
        {"id": "AS-1", "name": "native engine + transport + project + CLI + minimal UI",
         "status": "DONE (offline)", "evidence": "src/dkpas/engine, tests/test_engine.py"},
        {"id": "AS-2", "name": "recording + timeline + MIDI + instruments + mixer + undo",
         "status": "DONE (offline)", "evidence": "tests/ (137 pass)"},
        {"id": "AS-3", "name": "native FX + VST3 + automation + plugin isolation",
         "status": "PARTIAL: FX+automation DONE; VST3/CLAP/LV2 BLOCKED (native)"},
        {"id": "AS-4", "name": "live + restoration + mastering + formats + video",
         "status": "PARTIAL: restoration+mastering+formats DONE; live RT + video BLOCKED"},
        {"id": "AS-5", "name": "complete GUI + localization + contract harness + cross-platform",
         "status": "PARTIAL: HTML viewer + CLI + 17-contract harness DONE; native Qt GUI BLOCKED"},
    ],
    "acceptance_summary": {"PASS": 23, "FAIL": 0, "BLOCKED": 6,
                           "NOT_RUN_HARDWARE": 1, "NOT_IMPLEMENTED": 1},
    "tests": {"count": 137, "status": "passing"},
}, indent=2))

# --------------------------------------------------------------------------
# CMakeLists.txt (stub — Python project; native port would replace this)
# --------------------------------------------------------------------------
w("CMakeLists.txt", """# CMakeLists.txt — DKP Audio Studio
#
# NOTE: DKP-AS v0.1.0 is a pure-Python offline engine (no native compilation
# needed; see pyproject.toml). This CMakeLists is a stub that documents the
# intended native port structure (Tracktion/JUCE C++ engine + Qt GUI). The
# native port is BLOCKED in this sandbox (no cmake/ninja, no JUCE) — see
# docs/adr/ADR-001.md. When the native port is built, this file is replaced
# with the real build graph.

cmake_minimum_required(VERSION 3.20)
project(DKPAudioStudio VERSION 0.1.0 LANGUAGES CXX)

# Intended native targets (not built in this delivery):
# add_subdirectory(native/engine)   # Tracktion/JUCE RT engine (C++20)
# add_subdirectory(native/host)     # VST3/CLAP/LV2 host
# add_subdirectory(native/gui)      # Qt6/PySide6 GUI

message(STATUS "DKP-AS v0.1.0: Python offline engine. Native C++ targets are")
message(STATUS "documented in docs/adr/ADR-001.md and deferred to the native port.")
""")

w("CMakePresets.json", json.dumps({
    "version": 3,
    "note": "Stub. Native C++ build not active in v0.1.0 (Python offline engine).",
    "configurePresets": [
        {"name": "offline-python", "description": "No CMake configure needed; use pip install -e ."},
    ],
}, indent=2))

# --------------------------------------------------------------------------
# CI workflow
# --------------------------------------------------------------------------
w(".github/workflows/ci.yml", """name: DKP-AS CI
on: [push, pull_request]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.12" }
      - name: Install deps
        run: pip install -e . pytest
      - name: Tests
        run: pytest tests/ -q --junitxml=evidence/test_report.junit.xml
      - name: Verify
        run: ./dkp-as verify
      - name: Acceptance
        run: python tools/run_acceptance.py --out evidence/acceptance_matrix.csv --json docs/ACCEPTANCE_MATRIX.json
      - uses: actions/upload-artifact@v4
        with: { name: evidence, path: evidence/ }
""")

print("Root docs written.")
