# CLAUDE_PENDING_TASKS (v0.2.0)

## A) Physical tests / validation on the owner's machine

| ID | Task | Why incomplete | Steps | Expected evidence |
|---|---|---|---|---|
| A1 | Verify host baseline | No clone of DKP-OS | Clone https://github.com/anahronic/DKP-OS read-only, record SHA, reconcile contracts | HOST_BASELINE.json with real SHA |
| A2 | Physical loopback RTL (AT-07) | No /dev/snd | Run native ALSA/JACK/WASAPI adapter on USB interface; 48k/128; measure RTL | RTL <= 15 ms |
| A3 | 30/60-min soak (AT-06/AT-28/NATIVE-04) | No audio device / reference hw | Run native RT 30/60 min on reference x64 | p99 <= 1.867 ms, 0 xruns, RSS <10% |
| A4 | EBU R128 reference vectors (AT-22) | No fixture download | Download EBU test signals; run measure_loudness; compare | LUFS ±0.2 LU |
| A5 | Reference hardware benchmarks (B1/B2/B3) | No reference hw | Native render + RT on reference machine | >= 2x realtime; p99 <= 1.867 ms |

## B) Optimization / DKP-OS integration

| ID | Task | Notes |
|---|---|---|
| B1 | VST3/CLAP/LV2 native host (PLG-01) | GitHub reachable (vst3sdk HEAD 3cdf9ca, MIT). Build SDK + real VST3 test plugin. Worker protocol + native test plugins already exercise lifecycle. |
| B2 | Tracktion/JUCE port (optional) | C++20 core delivers RT API now; JUCE port replaces DSP impl, keeps C ABI + project format. |
| B3 | Replace native `ev_out` per-block alloc with preallocated ring | F-09 residual; hard-RT cleanliness. |
| B4 | Full null_backend callback thread | `dkpas_null_backend_run` is a stub; implement realtime-paced monotonic-clock driver. |
| B5 | Device adapters (ALSA/JACK/WASAPI) | System libs present (compilable); implement + test on hardware. |
| B6 | Qt desktop/DPI + keyboard nav | Offscreen tests PASS; manual desktop/DPI 100/150/200% + keyboard flow. |
| B7 | Qt version compat with DKP-OS | After A1. |

## C) Residual unsupported functionality blocking readiness

| ID | Task | Status |
|---|---|---|
| C1 | VST3/CLAP/LV2 native hosting | BLOCKED (SDK build) — PLG-01 |
| C2 | 30/60-min physical soak | BLOCKED (hardware) — AT-06/AT-28/NATIVE-04 |
| C3 | Physical device I/O | NOT_RUN_HARDWARE (no /dev/snd) — AT-07 |
| C4 | Official EBU R128 vectors | NOT_RUN (no fixture) — AT-22 |
| C5 | CLAP/LV2/SF2/SFZ/DAWproject/video/comping/warp | NOT_IMPLEMENTED (P1) — AT-30 |
| C6 | Host baseline verification | HOST_BASELINE_UNVERIFIED (A1) |

## Not "ordinary integration"

The native RT core, Qt GUI, plugin worker, and live grid are IMPLEMENTED
(PASS). BLOCKED items are environment-blocked (hardware / VST3 SDK build),
not missing implementation. No ACCEPTED self-assigned.
