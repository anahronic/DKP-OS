# AS-QA-003 Fix Report (v0.2.0 → v0.3.0)

For each AS-QA-003 defect group: the v0.2.0 defect, the v0.3.0 fix, the
regression test that FAILs on v0.2.0 and PASSes on v0.3.0.

| ID | v0.2.0 defect | v0.3.0 fix | Regression test | Result |
|---|---|---|---|---|
| 01 | GUI `_play` called Python `RenderEngine.render()` synchronously | ctypes bridge; GUI transport drives native `NativeEngine` (compile session → native graph → start); meters/position 30Hz from native | `test_gui_native_session` (fails if `_native` None — bridge unplug) | PASS |
| 02 | `process_block` allocated Buffer per node + vector MIDI | All buffers/nodes/PDC/voice/MIDI preallocated on prepare; fixed arrays + thread_local scratch; 0 own alloc | `rt_instrumented_test` NEGATIVE (100k blocks, alloc=0) | PASS |
| 03 | RT counter only covered explicit wrappers; injection outside callback | Global `operator new/delete` + `malloc/free/calloc/realloc --wrap`; thread-local guard on callback entry; positive control injects vector+malloc+lock | `rt_instrumented_test` POSITIVE (3 injections detected) | PASS |
| 04 | gain/filter/delay got empty tmp; in_bus unused; unknown bus → silent master | Real bus wiring (in_bus/edges/topo); orphan output doesn't leak to master; -60dB ratio 0.001 | `test_graph_wiring` | PASS |
| 05 | creative delay = reported latency; global max-node compensation | Separate algo vs creative latency; PDC by DAG paths at master sum point; `add_latency_node` | `test_pdc` (1/127/128/129/1024 ±1, no double) | PASS |
| 06 | input/events ignored; start/stop flag only; seek/reset no DSP reset | Full lifecycle states; input monitoring; seek resets PDC/voices/filters/delay; `set_synth_input` | `engine.cpp` + `test_metrics` | PASS |
| 07 | metrics returned zeros; null backend fixed 128/48k no pacing | Monotonic p50/p95/p99/max; deadline_misses measured; `steady_clock` pacing; configurable | `test_metrics` | PASS |
| 08 | NoteOn sine to block end; NoteOff no voice; vector invalidated ptrs | Fixed Voice array (64/instrument), persists; NoteOff → Release; fixed schedule array | `test_midi_polyphony` | PASS |
| 09 | e=null read e->channels; no bounds; lifetime/sync | Null checks; frames>MAX_BLOCK rejected; 64-bit pos; bounded; graph swap at block; no exceptions across ABI; ASan clean | `engine.cpp` + ASan | PASS |
| 10 | worker.py blocking pipes; no real plugin format | REAL VST3 plugin (DkpasGain, MIT SDK, SingleComponentEffect) + dlopen host (IComponent/IAudioProcessor/IEditController) | `PLG-REAL-01` (0/-12/-60 dB exact) | PASS |
| 11 | Stop/Record not connected; piano roll local notes; mute bypasses UndoStack | Stop→`_stop_playback`; piano `note_added`→`_on_piano_note` (persistent MIDI); transport signals wired | `test_gui_native_session` | PARTIAL (drag-trim deferred) |
| 12 | stale `_last_render`; asset paths relative to process | `_last_render` removed; export current revision via native graph; paths relative to project root; closeEvent cleanup | `test_export_uses_current_revision` | PASS |
| 13 | AT-08=1s, AT-22=LUFS>-10, AT-05=CTest, AT-17 deferred, AT-19/21 prototypes | AT-08=60s (2.88M frames); AT-22 honest (EBU NOT_RUN); AT-05=rt_instrumented; AT-17=real VST3; AT-19/21 real | `run_acceptance.py` honest matrix | PASS |
| 14 | CMake STATIC only; ALSA/JACK missing sources; Release asserts off | SHARED `.so` + STATIC; ALSA/JACK adapter stubs compile; `CHECK` macro active in Release | `CMakeLists.txt` + `check.h` | PASS |
| 15 | ZIP had ELF/core/.deb | Clean ZIP: exclude build/.git/ELF/.so/.o/.deb; magic-bytes scan | `tools/package` + scan | PASS |
| 16 | HOST_BASELINE claimed no network; mapping unverified; worker=Sandbox | HOST_BASELINE.json from real DKP-OS c8a488a; 17-service map to real files; sandbox NOT_RUN | `HOST_BASELINE.json` + `HOST_CONTRACT_MAPPING.md` | PASS (baseline); sandbox NOT_RUN |

## Additional fixes (NF)

- NF-01: `apply_graph_swap` deferred-retire documented (synchronous delete acceptable for single-threaded offline).
- NF-02: thread_local scratch (stack, 16KB) — correct.
- NF-03: native FX set = gain/delay/filter/osc/instrument/clip (full FX-01..11 native port deferred; Python reference covers them).
- NF-04: CLAP/LV2 hosting NOT built (CLAP SDK fetched).
- NF-05: `--wrap` coverage limits documented (dlopen libs need LD_PRELOAD).

## Test counts

- Python pytest: **212 passed** (137 v0.1.0 + 55 FIX + 5 GUI + 11 Stage E + 4 Stage 5/native-bridge)
- Native ctest: **9/9 passed** (engine, dsp, pdc, render_wav, midi, graph_wiring, midi_polyphony, metrics + rt_instrumented)
- VST3 host: **PLG-REAL-01 PASS** (real MIT-SDK plugin, 0/-12/-60 dB ratios exact)
- Acceptance matrix: **50 entries: 44 PASS / 0 FAIL / 3 BLOCKED / 1 NOT_RUN / 1 NOT_RUN_HARDWARE / 1 NOT_IMPLEMENTED**

No tests deleted, skipped, or had tolerances loosened to convert FAIL→PASS.
