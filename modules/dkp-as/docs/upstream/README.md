> **DKP OS: исторический документ поставщика (DKP-AS v0.7.0, Z.ai).** Папка `docs/upstream/` хранит поставку как она была принята — это не текущее состояние и не доказательство. Его прогонщик приёмки (`tools/run_acceptance.py`, `tools/verify`, `tools/verify.ps1`, `tools/validate_evidence.py`) с подменами критериев удалён (DKP-DEV-011-R1). Текущее состояние: `docs/ACCEPTANCE_CATALOG.md` (строится `tools/build_catalog.py`), доказательства — `docs/acceptance/evidence/` в корне DKP OS; проверка — `tools/verify.py` DKP OS.

# DKP Audio Studio (DKP-AS)

A professional digital audio workstation (DAW) with a native offline render
engine, real DSP, a versioned project format, MIDI, instruments, effects,
mixer/routing, mastering, restoration, a CLI, and a Qt6 desktop shell that
drives the **native C++ runtime** through a single application controller.

**Version:** 0.7.0  •  **License:** AGPL-3.0-or-later  •  **Schema:** 2

## Status (honest, v0.7.0)

This delivery closes the "component test PASS, product function FAIL" gap
identified by the coordinator (DEV-007): GUI, CLI and the DKP-OS host adapter
all route through one `StudioController` (`src/dkpas/application/`), so the Qt
button and the C++ engine are now the same path. The native C++20 engine builds
cleanly SDK-free and SDK-enabled (no forced compile flags); the capture I/O
path checks every `fwrite`/`fseek`/`fclose` and no longer reports a truncated
WAV as success (coordinator `probe_capture_io` GREEN).

Acceptance matrix `ACCEPTANCE_MATRIX/4.0` (AS7-01..18 + carried AT/AS3..AS6):
**11 PASS / 3 PARTIAL / 1 NOT_RUN / 3 NOT_IMPLEMENTED** for the AS7 set — see
`docs/ACCEPTANCE_MATRIX.json`. Honest gaps: VST3 graph-node + broker + CLAP
(NOT_IMPLEMENTED, standalone VST3 only), 30m/60m long runs (NOT_RUN), Windows
(NOT_RUN, no runner), real DKP-OS SandboxManager isolated run (BLOCKED).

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

## Native build (the production RT engine)

```bash
# 1. fetch pinned, SHA-verified third-party (miniaudio / vst3sdk / clap)
bash tools/bootstrap_third_party
# 2. build the native core (SDK-free works without miniaudio; SDK-enabled with it)
cmake -S native -B native/build -DCMAKE_BUILD_TYPE=Release
cmake --build native/build -j
# 3. run the native tests + the coordinator capture-I/O probe
(cd native/build && ctest)
python input_v0.7.0/qa/probe_capture_io.py native/build/libdkpas_engine.so
```

## GUI

```bash
QT_QPA_PLATFORM=offscreen python -m dkpas.gui   # headless / CI
python -m dkpas.gui                              # desktop
```
Play/Stop/Record/Export and the mixer all go through `StudioController`; the
default device is the explicit `fakeA` test driver (440 Hz) so a headless run
still observes a real stream — select a physical device via Audio Settings.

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
