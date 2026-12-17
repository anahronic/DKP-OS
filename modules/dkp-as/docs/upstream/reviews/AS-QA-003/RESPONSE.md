# AS-QA-003 Response (v0.3.0)

All 16 input defect groups addressed. Suite re-run from clean: **212 Python + 9
native ctest + VST3 host PASS.** 15 of 16 CLOSED, 1 PARTIAL (timeline drag-trim).

| Finding | Fix | Location | Regression test | Residual |
|---|---|---|---|---|
| 01 (GUI→native) | ctypes bridge; GUI transport drives NativeEngine | `native_bridge.py`, `gui/app.py` | `test_gui_native_session` (bridge unplug) | None |
| 02 (alloc in callback) | preallocate all; fixed arrays | `graph.cpp` prepare | `rt_instrumented_test` NEGATIVE | NF-01 (deferred retire) |
| 03 (RT instrumentation) | operator new/delete + malloc --wrap | `rt_guard.cpp` | `rt_instrumented_test` POSITIVE | NF-05 (dlopen coverage) |
| 04 (graph wiring) | real in_bus/edges; no silent master | `graph.cpp` | `test_graph_wiring` | None |
| 05 (PDC) | algo vs creative latency; path PDC at master | `graph.cpp` | `test_pdc` | None |
| 06 (lifecycle) | full states; seek resets DSP; input monitor | `engine.cpp` | `test_metrics` | None |
| 07 (metrics) | monotonic p50/p95/p99; paced null | `engine.cpp` | `test_metrics` | None |
| 08 (MIDI polyphony) | fixed Voice array; NoteOff release | `graph.cpp` | `test_midi_polyphony` | None |
| 09 (ABI safety) | null checks; bounded; 64-bit; ASan clean | `engine.cpp` | ASan run | None |
| 10 (real plugin) | VST3 DkpasGain (MIT SDK) + dlopen host | `dkpas_gain.cpp`, `host.cpp` | `PLG-REAL-01` | Worker bounded |
| 11 (GUI wiring) | Stop/piano/mute wired; persistent MIDI | `gui/app.py` | `test_gui_native_session` | drag-trim PARTIAL |
| 12 (stale render) | `_last_render` removed; current revision | `gui/app.py` | `test_export_uses_current_revision` | None |
| 13 (acceptance honesty) | AT-08=60s; honest AT-22; real AT-05/17 | `run_acceptance.py` | matrix | None |
| 14 (CMake) | SHARED .so; ALSA/JACK stubs; CHECK macro | `CMakeLists.txt`, `check.h` | ctest Release | None |
| 15 (clean ZIP) | exclude ELF/.so/.deb/build; magic-bytes scan | `tools/package` | package scan | None |
| 16 (host baseline) | real DKP-OS commit c8a488a; 17-service map | `HOST_BASELINE.json` | source-verified | sandbox NOT_RUN |

## Rerun from clean

```
$ python -m pytest tests/ -q          # 212 passed
$ cmake --build native/build && ctest --test-dir native/build   # 9/9 passed
$ ./native/plugins/vst3/build/kpas_vst3_host .../kpas_again.so  # PLG-REAL-01 PASS
$ python tools/run_acceptance.py --out evidence/acceptance_matrix.csv --json docs/ACCEPTANCE_MATRIX.json
```

## No failures suppressed

No tests deleted/skipped/loosened. The 60s AT-08 is real (not 1s). VST3 is a
real MIT-SDK plugin (not TST-*). 7 residual risks (R-01..R-07) honestly marked
BLOCKED/NOT_RUN/NOT_IMPLEMENTED. Status: UNDER_REVIEW (coordinator assigns ACCEPTED).
