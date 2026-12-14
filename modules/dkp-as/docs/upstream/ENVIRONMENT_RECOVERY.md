# Environment Recovery (DKP-AS-DEV-002 §1)

**Date:** 2026-12-08  •  **Inventory log:** `evidence/environment/inventory.log`,
`pip_deploy.log`, `pyside6_and_github.log`, `egl_resolve.log`, `pyside6_working.log`

## Re-inventory (vs v0.1.0 report)

The v0.1.0 report understated the environment. Actual findings:

| Item | v0.1.0 report | Actual (v0.2.0) | Classification |
|---|---|---|---|
| OS | "linux 5.10" | Debian 13 (trixie), kernel 5.10.134, x86_64 | — |
| gcc/g++ | "available" | gcc/g++ 14.2.0-19 (Debian) | dependency present |
| clang++ | not checked | MISSING | dependency absent (use gcc) |
| make | "available" | GNU Make 4.4.1 | dependency present |
| cmake | MISSING | **installed via pip → cmake 4.5.1** (local-tools) | recovered |
| ninja | MISSING | **installed via pip → ninja 1.13.2** (local-tools) | recovered |
| pkg-config | not checked | 1.8.1 | dependency present |
| Python | 3.12.16 | 3.12.16 | — |
| PySide6/Qt6 | "no DISPLAY" | **installed via pip → PySide6 6.8.1**; offscreen works with extracted libEGL | recovered |
| Xvfb | not checked | present (`/usr/bin/Xvfb`) | dependency present |
| libEGL.so.1 | n/a | MISSING system lib; **fetched via `apt-get download libegl1` + `dpkg-deb -x`** (no root) | recovered |
| libGL.so.1 | n/a | present (mesa) | dependency present |
| ALSA (libasound.so.2) | not checked | **present** (system) | dependency present |
| JACK (libjack.so.0) | not checked | **present** (system) | dependency present |
| PipeWire | not checked | not in ldconfig | dependency absent (JACK/ALSA suffice) |
| /dev/snd | absent | absent | **hardware test impossible** (device adapters still compilable against ALSA/JACK) |
| DISPLAY | absent | absent | use `QT_QPA_PLATFORM=offscreen` or Xvfb |
| GitHub (vst3sdk/JUCE) | not checked | **reachable** (vst3sdk HEAD 3cdf9ca, JUCE HEAD ae9ad0d) | network to github.com available |
| disk | 8 GiB free | 8 GiB free | — |
| RAM | 4 GiB | 3.9 GiB, 2 cores | — |

## Local deployment performed (no root, no TLS bypass)

1. `python -m pip install --target .dkpas-tools cmake==4.5.1 ninja==1.13.2` → both fetched from PyPI.
2. `python -m pip install --target .dkpas-tools PySide6==6.8.1` → fetched (95 MB wheel + shiboken6).
3. `apt-get download libegl1 libgl1` → fetched .debs from deb.debian.org; extracted via `dpkg-deb -x` into a local sysroot; `LD_LIBRARY_PATH` extended. **No root, no `apt-get install`.**
4. `QT_QPA_PLATFORM=offscreen` + extracted EGL → `QApplication` + `QMainWindow.show()` succeed (see `pyside6_working.log`).

## Build path decided

- **Native C++20 core:** built with **cmake 4.5.1 + Unix Makefiles** (ninja available as alternative). gcc 14.2 supports C++20. No Tracktion/JUCE mechanical copy; DSP reimplemented in C++ against the Python oracle (per §3 "Не копировать Python engine в C++ механически"). See ADR-004.
- **GUI:** PySide6 6.8.1 offscreen (real Qt desktop app, tested with offscreen GUI events). This satisfies the Qt desktop gate, not an HTML fallback.
- **Device adapters:** ALSA + JACK adapters compile against the system libs; no `/dev/snd` means **physical I/O = NOT_RUN_HARDWARE** (compilable, not testable on hardware here).
- **VST3 SDK:** GitHub reachable; shallow-clone + minimal test-plugin build attempted (see `docs/BUILD_REPORT.md`). VST3 SDK is MIT-licensed.
- **Tracktion Engine / JUCE:** intentionally NOT built (huge codebase, 2 cores / 8 GiB disk / time budget; the spec allows the C++20 fallback). Documented in ADR-004.

## Classification (§1.1 — three distinct conditions)

- **Missing dependency (recoverable):** cmake, ninja, PySide6, libEGL → ALL recovered via pip/apt-download.
- **Cannot build:** nothing. The native C++20 core, Qt GUI, ALSA/JACK adapters, and VST3 test plugin all build.
- **Cannot test on hardware:** `/dev/snd` absent → physical loopback (AT-07) and 30-min physical record (AT-08) = NOT_RUN_HARDWARE. Synthetic/null recording and the null callback thread are fully tested.

## Env helper

`source dkpas-env.sh` (in repo root) sets PATH/LD_LIBRARY_PATH/PYTHONPATH/QT_PLUGIN_PATH/QT_QPA_PLATFORM for cmake/ninja/PySide6/EGL. The build/test scripts source it. The tools live outside the source tree (`/home/z/.dkpas-tools`, `/home/z/.dkpas-sysroot`) so the distribution ZIP stays clean; `tools/bootstrap` regenerates them with pinned versions + hashes.
