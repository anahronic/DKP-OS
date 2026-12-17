# HANDOFF (v0.2.0)

## What this is

DKP-AS v0.2.0: a functioning DAW with a **native C++20 audio core** (cmake
build, C ABI, graph, PDC, MIDI, RT instrumentation), a **PySide6 Qt6 desktop
GUI** (offscreen-tested), the v0.1.0 Python offline reference (corrected),
plugin worker protocol, live grid, and `.dkpas` v2 format. **208 Python
tests + 6 native ctest + 6 make tests, all green. Acceptance: 36 PASS / 0
FAIL / 5 BLOCKED / 1 NOT_RUN_HARDWARE / 1 NOT_IMPLEMENTED.**

## What it is NOT

A full Tracktion/JUCE-based DAW with native VST3 hosting and physical device
I/O. Those are BLOCKED: VST3 SDK build deferred (PLG-01), physical soak needs
hardware (AT-06/28/NATIVE-04), no `/dev/snd` (AT-07). See KNOWN_LIMITATIONS
+ CLAUDE_PENDING_TASKS.

## Safe evaluation (isolated workspace, no DKP-OS modification)

1. Extract `DKP-AS_IMPLEMENTATION_v0.2.0.zip` to an isolated dir (NOT in DKP-OS).
2. Verify ZIP SHA-256 against `DKP-AS_IMPLEMENTATION_v0.2.0.sha256.txt`.
3. `cd DKP-AS && source dkpas-env.sh` (sets up cmake/ninja/PySide6/EGL paths;
   `tools/bootstrap` regenerates them with pinned versions if absent).
4. `bash tools/verify` — runs pytest + native ctest + acceptance.
5. `bash tools/demo` — renders `examples/demo/master.wav` (Python engine).
6. `./native/build/dkpas_native_render native_demo.wav 440 48000` — native render.
7. `python -m pytest tests/` — 208 should pass.
8. `cmake --build native/build && ctest --test-dir native/build` — 6 native tests.
9. Read `docs/ACCEPTANCE_MATRIX.json` for per-AT status.

## Review order

1. `docs/ADR-004.md` (env recovery + native core decision)
2. `docs/ENVIRONMENT_RECOVERY.md` (what was recovered vs v0.1.0)
3. `docs/FIX_REPORT.md` (FIX-01..16, before/after)
4. `docs/ACCEPTANCE_MATRIX.json` (36 PASS / 0 FAIL)
5. `docs/reviews/AS-QA-002/{FINDINGS,RESPONSE}.md` (red-team)
6. `docs/KNOWN_LIMITATIONS.md` + `docs/CLAUDE_PENDING_TASKS.md`
7. `native/` (C++ core) + `src/dkpas/gui/` (Qt app)
8. Run `tools/verify` + `tools/demo` + native tests yourself.

## Version / migration

- Schema v2 (v1→v2 migration additive: clip.timebase, scenes, stretch/pitch).
- API version `0.2.0` (C ABI `DKPAS_API_VERSION 0x00020000`).
- Host baseline HOST_BASELINE_UNVERIFIED (A1 in CLAUDE_PENDING_TASKS).
- Rollback: `.dkpas` backups/ + journal.

## Known issues (carry forward)

- `docs/reviews/AS-QA-002/FINDINGS.md` (10 findings, all HIGH/MED/LOW fixed).
- `docs/KNOWN_LIMITATIONS.md` (BLOCKED items + approximations).

## Transfer

- ZIP + SHA-256 file are the deliverable.
- Source browsable in `src/dkpas/` (Python) + `native/` (C++) + `ui/` (HTML viewer).
- No DKP-OS modification, no ACCEPTED self-assignment.
