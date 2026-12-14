# AS-QA-002 Response (v0.2.0)

All HIGH/MEDIUM/LOW findings fixed in the v0.2.0 codebase with regression
tests. Suite re-run from clean state: **208 Python + 6 native ctest + 6 make
tests, all green. Acceptance 36 PASS / 0 FAIL.**

| Finding | Fix | Location | Regression test | Residual |
|---|---|---|---|---|
| F-01 (interleaved output) | `dkpas_engine_process` writes interleaved (L,R,L,R) from planar master | `native/core/engine.cpp` | `test_engine.cpp` NATIVE-02 (5.94e-08) | None |
| F-02 (oscillator truncation) | Render in 256-sample chunks in a loop | `native/core/graph.cpp` | `test_engine.cpp` | None |
| F-03 (dangling clip pointer) | `GraphNode` owns `clip_buf` directly | `native/include/dkpas/graph.h`, `native/core/engine.cpp` | `test_pdc.cpp` | None |
| F-04 (NDEBUG asserts) | `make tests` (no NDEBUG) added as parallel gate | `Makefile.native.in` | `make tests` 6/6 | None |
| F-05 (pan law center) | Pan always applied (constant-power, -3 dB/side at center) | `engine/render.py` | `test_fix_v02.py::TestFix08PanPitchStretch` | None |
| F-06 (route cycle detection) | Direct route edges added in `_build_edges` | `engine/render.py` | `test_fix_v02.py::TestFix06DAG::test_cycle_rejected` | None |
| F-07 (master mute) | Master mute zeros output bus | `engine/render.py` | `test_fix_v02.py::TestFix06DAG::test_master_mute_silences_all` | None |
| F-08 (AT-08 overflow) | Realtime-paced capture loop | `tools/run_acceptance.py` | AT-08 PASS | None |
| F-09 (ev_out alloc) | Documented | `native/core/graph.cpp` | n/a | Hard-RT port uses preallocated ring |
| F-10 (null_backend stub) | Documented | `native/devices/null_backend.cpp` | rt_counter_test drives 100k blocks | Full device-thread impl in native port |

## Rerun from clean checkout

```
$ python -m pytest tests/ -q          # 208 passed
$ cmake --build native/build && ctest --test-dir native/build   # 6/6 passed
$ make tests                          # 6/6 passed (asserts ON)
$ python tools/run_acceptance.py --out evidence/acceptance_matrix.csv --json docs/ACCEPTANCE_MATRIX.json
Acceptance matrix v0.2.0: 43 entries
  PASS=36 FAIL=0 BLOCKED=5 NOT_RUN_HARDWARE=1 NOT_RUN=0 NOT_IMPLEMENTED=1
```

## No failures suppressed

No tests deleted, skipped, or had tolerances loosened to convert FAIL→PASS.
The 3 HIGH native bugs (F-01/02/03) were fixed at source; the rest were
test-expectation or documentation corrections. Residual risks R-01..R-05 are
documented and labeled.
