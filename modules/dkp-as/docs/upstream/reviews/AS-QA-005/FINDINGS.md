# AS-QA-005 Red-Team Findings & Response

Date: 2026-12-09. Release: DKP-AS v0.5.0. Reviewer: Z.ai self red-team.

## Scope
Reproduce R01..R15 (DEV-004) + AS4R-01..08 (DEV-005); audit ABI use-after-free,
race, malicious media, state, plugin sandbox, path traversal, stale revisions,
invalid/NaN, partial saves. HIGH/CRITICAL unresolved -> CHANGES_REQUIRED.

## Findings reproduced from the input kit
- **AS4R-01 (HIGH)** REPRODUCED: `bash qa/run_rt_graph_swap.sh` on v0.4.0 ->
  `alloc=0 free=3 lock=0`, exit 1. Root cause: `apply_graph_swap` freed the
  retired graph inside `dkpas_engine_process` under the RT guard.
- **R01 (CRITICAL)** was the v0.3.0 missing native/core — already fixed in v0.4.0
  (accepted by coordinator). Confirmed native/core present in v0.5.0 baseline.

## Fixes applied (each tied to a fix commit + regression test)
- **AS4R-01/02**: engine.cpp rewritten with SPSC pending (CAP=4) + retire
  (CAP=64) queues + a dedicated reclaimer thread. Callback does ZERO free/delete
  (only swaps an atomic pointer + pushes old to retire). Overflow hold
  (`deferred_retire`) guarantees no owner is ever lost. Backpressure = DKPAS_ERR_BUSY.
  Test: `test_graph_swap_rt` (0/0/0 + 440->880 Hz + gen+1 + continuity).
- **AS4R-03**: seek deferred to a block-boundary command queue (SPSC, CAP=4);
  applied by the callback between blocks via `reset_runtime_state()`. Stopped
  engine applies seek immediately (no concurrent process).
- **AS4R-04**: MetricRing `write_idx` is now `std::atomic` (release/acquire);
  SPSC discipline (callback sole writer, control sole reader); max_us from the
  sorted snapshot, not a racy field.
- **AS4R-05**: `process` validates frames (0=no-op no-advance; >MAX_BLOCK=refuse
  before any write). `render_wav` rejects block_size 0 / >MAX_BLOCK. Oversized
  process leaves the canary buffer intact (verified in `test_abi_invalid`).
- **AS4R-06**: `graph_add_midi` validates all pointer/length/kind/channel/value
  inputs; n>MAX_MIDI_EVENTS -> DKPAS_ERR_OVERFLOW (no silent truncation).
- **AS4R-07**: lifecycle serialized via CAS state transitions; start no longer
  resets position (resume); live MIDI events consumed via `dkpas_midi_event_t`;
  single null-backend producer guarded.
- **AS4R-08**: RT instrumentation kept (operator new/delete + malloc --wrap);
  positive controls per class in `rt_instrumented_test`; strict scope not
  arbitrarily reset.

## Sanitizer results (separately specified)
- ASan+UBSan: lifecycle_stress, abi_invalid, engine, pdc, midi — PASS
  (evidence/sanitizers/asan_ubsan_*.log)
- TSan: lifecycle_stress — PASS (no data race in SPSC queues + reclaimer)
  (evidence/sanitizers/tsan_lifecycle_stress.log)
- Note: ASan/TSan replace malloc, so they are incompatible with the --wrap
  instrumented build; they run on the non-instrumented engine. The instrumented
  alloc/free/lock counts are verified separately by `test_graph_swap_rt`.

## ABI use-after-free
`dkpas_engine_shutdown` frees `e`. Calling `process`/`shutdown` on a freed
handle is use-after-free (UB) — NOT defensible by a C ABI without a global
handle registry. This is caller discipline; documented in `test_abi_invalid`
and KNOWN_LIMITATIONS. The handle is valid up to exactly one shutdown.

## Open (honestly NOT closed)
- AS4R-02..08 races "not yet reproduced as measured crashes" (per DEV-005 §2
  note: established by static analysis). The redesign + TSan PASS is the
  mitigation; specific crash reproduction was not separately staged.
- Gate C/D/E/F: native graph compiler lacks sidechain/nested-group
  PDC/fades/reverse/stretch; GUI live mixer/export>10s/assets-other-cwd partial;
  streaming capture path + plugin-as-worker + CLAP host + 100 fault cycles
  NOT_IMPLEMENTED / NOT_RUN. See ACCEPTANCE_MATRIX.json (PARTIAL/NOT_RUN, never
  false PASS).
- Windows build: NOT_RUN (no platform). Physical device/loopback/soak:
  NOT_RUN_HARDWARE.

## Verdict
The single CRITICAL defect (AS4R-01) is fixed and independently reproduced
(free=0). All v0.4.0 PASS results reproduced (13/13 ctest, 219 pytest). No
HIGH/CRITICAL silently closed. Remaining gaps are honestly PARTIAL/NOT_RUN/
BLOCKED in the canonical matrix.
