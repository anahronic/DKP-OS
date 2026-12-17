# IMPLEMENTATION NOTE — Gate 7A (clean build)

Date: 2026-12-10. Spec: DKP-AS-DEV-007 §1 (AS7-01).

## 1. Requirement
A clean SDK-free source archive must build with NO manual external compile flags. The coordinator's
independent `as7-build.log` showed `device_backend.cpp:80 'sin' is not a member of 'std'` and
`:81 'M_PI' was not declared`. The diagnostic build only compiled with
`-DCMAKE_CXX_FLAGS='-include cmath'` — a workaround applied to the build command, not the source.

## 2. Existing classes / actually-called methods
`native/devices/device_backend.cpp` — the dispatcher implementing the `dkpas/device.h` C ABI.
Two backends in one TU: `null` (synthetic monotonic-paced driver thread) and `miniaudio` (real
native device, gated by `__has_include("miniaudio.h")`). `null_driver_thread()` (line 71) is the
function that failed: it synthesizes a fake-device sine input with `std::sin(d->synth_phase)` and
advances the phase with `2.0 * M_PI * fake_freq / d->sr`.

## 3. Data / thread flow
`dkpas_device_start` spawns `null_driver_thread`, which loops calling
`dkpas_engine_process(d->engine, inbuf, outbuf, d->bs, 0, nullptr)` at the engine's cadence. The
fake input is generated per-block on the driver thread (NOT the RT callback). Phase accumulation is
pure FP; no shared state mutation beyond `synth_phase` (driver-local) and the telemetry atomics.

## 4. Ownership / state invariants
`dkpas_device_s` is heap-allocated by `dkpas_device_open`, freed by `dkpas_device_close`. The thread
is joined in `stop`/`close`. No change to ownership.

## 5. Solution + alternatives
**Cause**: the TU had no `#include <cmath>`. Every OTHER TU that uses `std::sin`/`M_PI`
(`gain.cpp`, `oscillator.cpp`, `filter.cpp`, `mixer.cpp`, `graph.cpp`, `engine.cpp`, `wav_writer.cpp`,
`dsp.h`, all test TUs) already includes `<cmath>` — verified by `grep -rn` across `native/`. Only
`device_backend.cpp` relied on a transitive include that is absent in a clean SDK-free build.

**Fix applied** (minimal, at the point of failure — "do not rewrite working components"):
- added `#include <cmath>` (for `std::sin`);
- added `#include <numbers>` and replaced `2.0 * M_PI` with `std::numbers::pi_v<double>` (C++20 —
  `CMAKE_CXX_STANDARD=20` is already set). `M_PI` is a non-standard POSIX/GNU macro, undefined under
  strict conformance / MSVC without `_USE_MATH_DEFINES`; the standard `<numbers>` constant is the
  portable choice and demonstrates the recommended practice at the failure point.

**Alternatives considered**: migrating all ~15 TUs that still use `M_PI` to `std::numbers` — rejected
as unnecessary churn of working, tested components (the spec's own rule "Не переписывай работающие
компоненты без необходимости"). The invariant is "clean archive builds with no forced flags", which
the single-file fix satisfies. Adding a `DKPAS_SDK_ENABLED` CMake option — rejected: the
SDK-free/SDK-enabled split is ALREADY cleanly handled by `EXISTS ${DKPAS_TP}/miniaudio.h` +
`__has_include`, so both configurations build from the same source with no flag toggling.

## 6. RED test (baseline / old version)
`qa/as7-build.log`: clean `cmake --build` of the UNMODIFIED v0.6.0 archive FAILS at
`device_backend.cpp` (2 errors), `gmake: *** Error 2`. Reproduced independently by the coordinator.

## 7. GREEN test (after fix) + negative control
- **SDK-free, Release, no forced include**: `cmake -S native -B build` + `cmake --build` → 0 errors,
  `libdkpas_engine.so` linked. CTest 17/17 PASS (21.49 s).
- **SDK-enabled, Release** (miniaudio fetched+SHA-verified by `tools/bootstrap_third_party`):
  `device_backend.cpp` compiles WITH miniaudio code (`DKPAS_HAVE_MINIAUDIO`), `.so` links with
  `ma_*` symbols. CTest 17/17 PASS.
- **SDK-free, Debug**: build + CTest 17/17 PASS.
- **Negative control**: `probe_capture_io.py` against the rebuilt `.so` STILL reports
  `FAIL: success reported for truncated WAV` (RED) — this is the AS7-10 capture I/O defect, expected
  on the 7A checkpoint and deliberately deferred to Gate 7F. It proves the build fix did NOT
  accidentally mask the capture bug and that the probe runs against the freshly built library.

## Verified public reference
C++20 `<numbers>`: https://en.cppreference.com/w/cpp/numeric/constants — `std::numbers::pi_v<double>`
is a constexpr variable template available since C++20.
