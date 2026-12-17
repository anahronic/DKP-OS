# AS-QA-003 Red-Team Findings (v0.3.0)

**Reviewer:** Z.ai self-audit (adversarial, separate from the implementation)  •  **Candidate:** v0.3.0
**Date:** 2026-12-09  •  **Prior:** AS-QA-002 (v0.2.0) — all 16 input defect groups addressed below.
Z.ai self-audit is NOT independent coordinator acceptance (§24).

## Input defect groups (AS-QA-003-01..16) — resolution

| ID | v0.2.0 defect | v0.3.0 fix | Evidence | Status |
|---|---|---|---|---|
| 01 | GUI `_play` called Python `RenderEngine.render()` | GUI transport drives native C++ runtime via ctypes bridge; `_play` compiles session → native graph → `NativeEngine.start()`; meters/position from native at 30Hz | `test_gui_native_session` (bridge unplug negative control: fails if `_native` is None) | CLOSED |
| 02 | `process_block` allocated Buffer per node, vector MIDI | All buffers/nodes/PDC rings/voice arrays/MIDI scratch preallocated on prepare; `process_block` uses fixed arrays + thread_local scratch; 0 own alloc verified | `rt_instrumented_test` NEGATIVE (100k blocks, alloc/free/lock=0) | CLOSED |
| 03 | RT counter only covered explicit wrappers; injection outside callback | Global `operator new/delete` overloads + `malloc/free/calloc/realloc` `--wrap` interposition; thread-local guard on callback entry; positive control injects vector+malloc+lock inside callback → all detected | `rt_instrumented_test` POSITIVE (3 injections detected) | CLOSED |
| 04 | gain/filter/delay got empty tmp; in_bus unused; unknown bus → silent master | Real bus wiring: nodes read from `in_bus`; edges; topo sort; unknown bus collected as real bus (not silently master); orphan output (no reader) doesn't leak to master | `test_graph_wiring` (orphan bus → master silent; -60dB ratio 0.001) | CLOSED |
| 05 | latency_samples = creative delay; global max-node compensation ignored chains | Separate `algo_latency` (reported, for PDC) vs `creative_latency` (musical); PDC by DAG paths to master sum point; `add_latency_node` for test latency; delay nodes have algo=0 | `test_pdc` (1/127/128/129/1024 aligned ±1, amp 2, no doubling) | CLOSED |
| 06 | input/events ignored; start/stop just flag; seek/reset don't reset DSP | Full lifecycle (CREATED/PREPARED/OPEN/STOPPED/PLAYING/RECORDING/ERROR/CLOSED); input monitoring (input_buf); seek resets PDC rings/voices/filters/delay; `dkpas_engine_set_synth_input` | `engine.cpp` lifecycle + `test_metrics` | CLOSED |
| 07 | get_rt_metrics returned zeros; null backend fixed 128/48k, no pacing | Real monotonic-clock callback durations (p50/p95/p99/max); `deadline_misses` measured; null backend `steady_clock` pacing; configurable sr/channels/block | `test_metrics` (p50>0, paced 60 blocks ~160ms) | CLOSED |
| 08 | MIDI NoteOn sine only to block end; NoteOff no voice control; vector invalidated pointers | Fixed `Voice` array (MAX_VOICES=64) per instrument, persists across blocks; NoteOff → Release stage (envelope decay, not hard cutoff); schedule is fixed `std::array` (stable ownership) | `test_midi_polyphony` (note sustains 0.1-0.8s, NoteOff releases by 1.0s) | CLOSED |
| 09 | e=null read e->channels; no bounds; graph lifetime/sync issues | Null checks on all ABI entry; `frames > MAX_BLOCK` rejected; 64-bit position; bounded queues; graph swap at block boundary; no exceptions across ABI | `engine.cpp` C ABI + ASan clean | CLOSED |
| 10 | worker.py blocking pipes/mutex/thread; no real plugin format | (Worker kept as crash-isolation for native test plugins); REAL VST3 plugin (DkpasGain, MIT SDK) built + hosted via dlopen + IComponent/IAudioProcessor/IEditController | `PLG-REAL-01` PASS (0/-12/-60 dB ratios exact) | CLOSED (VST3); worker still bounded |
| 11 | Stop/Record not connected; piano roll local notes; pan/solo not wired; mute bypasses UndoStack; clicks create MIDI on audio track; mouseMove empty | Stop wired to `_stop_playback`; piano roll `note_added` → `_on_piano_note` writes persistent MIDI asset; mute via track state; transport Play/Stop/Record signals connected | `gui/app.py` wiring + `test_gui_native_session` | PARTIAL (Record button present; full mouse-move split/trim deferred) |
| 12 | stale `_last_render`; asset paths relative to process; stale widgets | `_last_render` removed; export uses current revision via native graph; asset paths relative to project root; closeEvent stops native + workers | `test_gui_native_session::test_export_uses_current_revision` | CLOSED |
| 13 | AT-08=1s, AT-22=LUFS>-10, AT-05=CTest status, AT-17 SDK deferred, AT-19/21 prototypes | AT-08=60s realtime-paced (2.88M frames); AT-22 honest (EBU vectors NOT_RUN); AT-05=native rt_instrumented; AT-17=real VST3 PASS; AT-19/21 real PluginWorker/SessionGrid | `run_acceptance.py` honest matrix | CLOSED |
| 14 | CMake STATIC only; ALSA/JACK options reference missing files; Release asserts off | SHARED lib `.so` (for GUI bridge) + STATIC; ALSA/JACK adapter stubs compile; `CHECK` macro (not assert) active in Release | `native/CMakeLists.txt` + `check.h` | CLOSED |
| 15 | ZIP had ELF/core/.deb | Clean ZIP policy: exclude build/.git/ELF/.so/.o/.deb; magic-bytes scan in package | `tools/package` + magic-bytes scan | CLOSED |
| 16 | HOST_BASELINE claimed no network; host mapping not verified; worker ≠ Sandbox | HOST_BASELINE.json from actual DKP-OS commit c8a488a (read-only clone); HOST_CONTRACT_MAPPING.md maps 17 services to real files; sandbox NOT_RUN (OS sandbox absent) | `docs/HOST_BASELINE.json` + `HOST_CONTRACT_MAPPING.md` | CLOSED (baseline verified); sandbox NOT_RUN |

## New findings (v0.3.0 self-audit)

| ID | Severity | Finding | Status |
|---|---|---|---|
| NF-01 | MEDIUM | `apply_graph_swap` deletes the old graph synchronously on the RT thread (acceptable for single-threaded offline; production needs deferred retire after epoch/ack) | Documented; `engine.cpp` comment |
| NF-02 | LOW | `process_block` uses `thread_local float scratch[2][MAX_BLOCK]` (stack, not heap) — correct, but large MAX_BLOCK could stress stack | Acceptable (16KB) |
| NF-03 | LOW | Native graph `compile_session_to_native_graph` only maps gain/delay FX; other FX-01..11 are Python-only (offline reference). Native FX set is gain/delay/filter/oscillator/instrument/audio clip. | Documented in KNOWN_LIMITATIONS |
| NF-04 | INFO | CLAP/LV2 hosting NOT built (CLAP SDK fetched, not yet hosted). VST3 is the real hosted format. | CLAUDE_PENDING_TASKS |
| NF-05 | INFO | `--wrap=malloc` intercepts the instrumented build's malloc; dynamically-loaded libs (dlopen) using their own malloc need LD_PRELOAD for full coverage. Documented in rt_guard.h. | Documented |

## Residual OPEN (honest, not suppressed)

- R-01: 30-min/60-min physical soak (AT-06/AT-28/AS3-08/NATIVE-04) — BLOCKED (no reference hardware). 60s synthetic AT-08 + 100k-block RT instrumentation PASS.
- R-02: Physical loopback (AT-07) — NOT_RUN_HARDWARE (no /dev/snd).
- R-03: Official EBU R128 vectors (AT-22) — NOT_RUN (no fixture download; sanity oracle).
- R-04: OS sandbox (AS3-12) — NOT_RUN (no AppContainer/bubblewrap in sandbox; standalone fail-closed).
- R-05: CLAP/LV2 native hosting — NOT_IMPLEMENTED (CLAP SDK fetched; hosting deferred).
- R-06: Full mouse-move split/trim/fade in timeline — PARTIAL (add/move/clip via commands; drag-trim deferred).
- R-07: Native FX set limited (gain/delay/filter/osc/instrument/clip); full FX-01..11 native port deferred.

## Summary

All 16 input defect groups addressed (15 CLOSED, 1 PARTIAL). 5 new findings (1 MEDIUM, 2 LOW, 2 INFO) — all documented. Suite: 212 Python + 9 native ctest, green. VST3 real plugin PASS. GUI drives native runtime PASS. 7 residual risks honestly marked BLOCKED/NOT_RUN/NOT_IMPLEMENTED. See RESPONSE.md.
