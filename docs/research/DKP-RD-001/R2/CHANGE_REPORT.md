# CHANGE_REPORT — DKP-RD-001-R1 → DKP-RD-001-R2

**Response to the coordinator's R2 review (independent verification
run: 20 passed / 1 failed). 2026-11-30.**
**Archives: DKP-RD-001-R1.zip (superseded) → DKP-RD-001-R2.zip (this).**
Research part: ACCEPTED as basis for subsequent design. Prototype:
CHANGES_REQUIRED → addressed in this revision.

Result summary: **72/72 automated tests pass (3 consecutive runs)**; the
review's 4 confirmed bugs are fixed with per-bug reproduction scripts;
all 12 source remarks addressed (fixed or explicitly documented as
limitations); R2 decisions (license, phases, CalculiX, Natron,
commercial analysis) applied to all documents and the registry.

## 0. R2 decisions applied (review §1)

| Decision | Where applied |
|---|---|
| Project license = **AGPL-3.0-or-later** (founder-approved) | LICENSE_COMPATIBILITY.md §1 rewritten around the decided license; ENGINE_REGISTRY.xlsx new column "License vs AGPL-3.0-or-later core (R2 verdict)" (64 engines); per-dependency and per-distribution verification kept as a separate obligation, NOT auto-cleared by the project license |
| CalculiX: no direct integration into AGPL core until GPL-2.0-only is clarified; separate process is an architecture option, NOT an automatic licensing solution | Registry verdict "RESTRICTED" with exactly that wording; LICENSE_COMPATIBILITY §6; HANDOFF question for coordinator |
| Natron: stays in research registry; detailed research moved to Phase 5 | Registry "Phase / integration plan" = Phase 5 (maintenance-activity assessment); removed from any Phase 3 dependency discussion |
| Prototype E: NOT integrated into Phase 1; prototype is for Phase 3 | ENGINE_ADAPTER_PROPOSAL.md "Phasing" (Phase 1 = registry/supervisor skeleton built by the main team is separate; our prototype is a Phase 3 seeding artifact); HANDOFF §"для Claude Code" |
| Commercial license ANALYSIS allowed; purchases and mandatory paid dependencies NOT authorized | LICENSE_COMPATIBILITY §5 (analysis-only table for JUCE/Tracktion/Rubber Band/Potrace); registry verdicts marked "commercial analysis allowed" |
| Phase 1 status: FINAL STAGE (not "not started") | Corrected in DKP-RD-001_REPORT.md, ENGINE_ADAPTER_PROPOSAL.md, ENGINE_REGISTRY.xlsx Methodology sheet |

## 1. Independent test failure (review §2)

| Item | Status |
|---|---|
| `test_ffmpeg_cancel_discards_partial` failed on coordinator hardware (ffmpeg finished before sleep(1.2) elapsed) | **FIXED — deterministically** |
| Cause | test relied on wall-clock timing relative to encode speed |
| Fix | (a) TEST worker gained a `gate` op: emits `DKP-EVENT gate` then blocks on a file — the cancel test waits for the gate EVENT before cancelling, so cancel provably arrives mid-job on any hardware; (b) the real-ffmpeg test now syncs on ffmpeg's first `progress` event (encode provably started) before cancelling; no fixed sleeps on the critical path |
| Tests | TestDeterministicCancel::test_cancel_during_gated_job, test_ffmpeg_cancel_discards_partial_deterministic |
| Result | PASS (72/72 × 3 runs); same suite previously failed on the coordinator's hardware — the sync points are event-driven, not timing-driven |
| Remaining limitations | the gate mechanism is test-infrastructure only (A11); ffmpeg cancel still needs a real encode, so the test needs ffmpeg on PATH |
| Cancel-after-success semantics | **ADDED** — test_no_retroactive_cancel_after_success: a finished job never becomes cancelled; if a fast worker published before a preset cancel flag, state stays ok; cancel arriving before publish discards staged output (test_cancel_before_publish_still_wins_race). Both orderings deterministic via gate |

## 2. Confirmed bugs (review §3)

### RD-R1-001 — Race condition on publish (CRITICAL)

| Field | Value |
|---|---|
| Status | FIXED |
| Cause | v2 checked output existence only at submit time, then `os.replace(staged, final)` — anything created in between was overwritten; adapter returned ok |
| Fix | no-clobber atomic publication: per-job staged names `<name>.<jobid>.dkp-tmp` (parallel jobs never share temps); publish = `os.link(staged, final)` which fails with EEXIST whenever the target name exists (file, symlink — link is not followed); multi-output publish is all-or-nothing with rollback of earlier links; staged names removed after publish (link keeps the inode); submit-time exists() check retained only as early UX rejection, explicitly not the protection |
| Tests | TestNoClobberPublish (7 tests): coordinator's exact attack via progress callback (user file intact, state=error "collision"); symlink target protection; hardlink/inode semantics; source file never modified; two parallel jobs same output path (exactly one ok, both temps cleaned); multi-output rollback; per-job temp uniqueness |
| Result | repro_rd_r1_001.py prints v2 OVERWROTE (bug reproduced) vs v3 REFUSED; all 7 tests PASS |
| Remaining limitations | Windows: os.link works on NTFS regular files; a fallback for link-less filesystems exists but is UNVERIFIED on Windows (documented in code and TEST_RESULTS) — full Windows verification is a task for the Windows machine |

### RD-R1-002 — JobSpec not deeply immutable (HIGH)

| Field | Value |
|---|---|
| Status | FIXED |
| Cause | frozen dataclass froze only the top level; nested dicts/lists stayed mutable |
| Fix | constructor deep-copies and recursively freezes: dicts → MappingProxyType, lists → tuples; any nested mutation raises TypeError; caller's original dicts can be mutated freely afterwards without affecting the spec; to_json serializes via a proxy-aware unfreeze |
| Tests | TestDeepImmutability (5 tests: nested dict, nested list, original-dict isolation, post-submit mutation, JSON round-trip) |
| Result | repro_rd_r1_002.py: every mutation blocked, isolation holds, serialization ok; 5/5 PASS |
| Remaining limitations | attribute-level freeze is dataclass-standard; values that are inherently mutable objects (e.g. a custom object passed as a param value) are frozen only if dict/list/tuple — documented; validation schemas constrain param types to scalars/lists anyway |

### RD-R1-003 — OpenCV adapter cannot save (HIGH)

| Field | Value |
|---|---|
| Status | FIXED |
| Cause | cv2.imwrite cannot pick a codec for the staged `<name>.<jobid>.dkp-tmp` path (no known extension) and fails silently |
| Fix | encode via cv2.imencode('.png', img) and write the bytes to the staged path directly (extension-independent); empty-buffer check added |
| Tests | TestOpenCVAdapter (4 tests): grayscale end-to-end (output loadable by cv2 itself); blur+resize pipeline with exact dimensions; bad input → "could not read" error, no output; concurrent-creation attack on the OpenCV path → collision, not overwrite |
| Result | repro_rd_r1_003.py: v3 SAVED correctly; 4/4 PASS. (v2 comparison is in the R1 archive history: the save was broken exactly as the coordinator reported) |
| Remaining limitations | output is always PNG in the prototype (the contract kind column says image); other formats are Phase 3 template work |

### RD-R1-004 — resize rejected by schema (MEDIUM)

| Field | Value |
|---|---|
| Status | FIXED |
| Cause | OP_SCHEMAS lacked the `size` parameter that both raster adapters implemented |
| Fix | `size` added to the raster schema (pair of positive ints), semantically required when `ops` contains "resize"; unknown raster steps rejected with the list of implemented steps; schemas now live ON the registry so production and test tables cannot diverge |
| Tests | TestResizeSchema (11 tests): resize success on BOTH pillow and opencv (exact 32×16 output); missing size rejected; invalid sizes rejected ([0,10], [10,-3], [10], "32x16", [10.5,3], [4,2,1]); unknown step rejected |
| Result | repro_rd_r1_004.py: all positive/negative cases correct; 11/11 PASS |
| Remaining limitations | none known for the implemented step set (blur, grayscale, resize) |

## 3. Source remarks A01–A12 (review §4)

| # | Remark | Status | Fix / documentation | Test | Result |
|---|---|---|---|---|---|
| A01 | os.killpg on Windows not caught | FIXED (code) / UNVERIFIED (Windows) | kill helpers branch on os.name; Windows uses proc.terminate()/kill() | TestKillTree::test_windows_helpers_absent_on_posix (no-op on exited proc) | PASS on Linux; Windows path NOT claimed |
| A02 | process-tree termination | FIXED (POSIX) / DOCUMENTED (Windows) | children start in a new session; killpg reaches the tree; Windows tree-kill needs Job Objects — documented limitation, not implemented, not claimed | TestKillTree::test_kill_tree_terminates_group (grandchild killed, pgrep finds nothing) | PASS on Linux |
| A03 | unbounded stdout/stderr memory | FIXED | streaming line handlers + bounded tail (cap 128 KB per stream) + counters + truncated flag | TestBoundedCapture (300k lines: no deadlock, tail ≤ 300 KB, RSS growth < 60 MB) | PASS |
| A04 | progress-callback exceptions | FIXED | per-call guard; errors recorded in JobRecord.callback_errors; supervision never dies | TestCallbackGuard (2 tests: in-process + process engine) | PASS |
| A05 | policy/timeout/heartbeat/grace validation | FIXED | full policy validation at submit (types, ranges, unknown keys) | TestPolicyValidation (9 tests) | PASS |
| A06 | stall watchdog was `pass` | FIXED | stall_timeout_s (renamed from progress_timeout_s) really fires: engine that produced output then went silent while alive → killed, state "stalled"; off by default | TestStallWatchdog (2 tests: fires / off-by-default) | PASS |
| A07 | isolation of risky native components | PARTIALLY FIXED + DOCUMENTED | adapters carry `risky` flag (opencv, future bpy); supervisor policy isolate_risky=True REFUSES in-process execution of risky engines with explicit "worker pool is Phase 3" message; honest refusal instead of a pretend worker pool | TestRiskyIsolation (3 tests) | PASS; real worker pool = Phase 3 (documented, not claimed) |
| A08 | cancel just before publish | FIXED | cancel checked immediately before the publish critical section: if set → discard staged, state cancelled; once publish runs it completes all-or-nothing and the job stays ok (no retro-cancel) | test_cancel_before_publish_still_wins_race, test_no_retroactive_cancel_after_success | PASS (deterministic via gate) |
| A09 | multi-output partial failure | FIXED | all-or-nothing publish with rollback of earlier links on any collision | test_multi_output_rollback_on_collision | PASS |
| A10 | capabilities == tested operations | FIXED | adapter.capabilities list exactly the operations with passing tests (ffmpeg: probe/transcode; pillow+opencv: raster); registry refuses everything else | TestRiskyIsolation::test_default_supervisor_has_no_test_ops + missing-engine tests | PASS |
| A11 | test ops separated from production registry | FIXED | schemas/contracts live on the EngineRegistry; production registry built from production tables only; test ops (gate/crash/hang/silent_hang/stderr_flood/stall/ok) only in make_test_registry() | test_default_supervisor_has_no_test_ops (all 7 test ops rejected in production) | PASS |
| A12 | schema/handler contract for inputs/outputs | FIXED | OP_CONTRACTS (n_inputs, n_outputs) validated at submit; per-op output kinds declared | TestContracts (3 tests: wrong input arity, wrong output arity, probe-without-input) | PASS |

**Windows compatibility statement (per review):** POSIX behavior is
verified; Windows code paths exist but are UNVERIFIED. We do NOT claim
Windows compatibility. Windows verification (pytest run + Job Objects
tree-kill evaluation) is listed in HANDOFF for the Windows machine.

## 4. Scope guard (review §5)

This revision fixes the identified defects, verifies the key
architectural mechanisms, and removes unverified claims. It does NOT:
build a production subsystem (worker pool, scheduler, GPU manager remain
Phase 3+ designs), touch Phase 1, modify the main GitHub repository, or
start implementing professional studios. The prototype remains a
research artifact pending the coordinator's separate integration
decision.

## 5. Documents updated (review §6)

- TEST_RESULTS.md — new (72/72, per-bug test mapping, dev-time bugs
  found, environment limitations)
- CHANGE_REPORT.md — this file (per-issue: id/status/cause/fix/test/
  result/limitations)
- HANDOFF.md — rewritten for R2 decisions and remaining tasks
- ENGINE_ADAPTER_PROPOSAL.md — cancel-semantics update (no-clobber
  publish, retro-cancel policy), phasing per R2 decisions
- LICENSE_COMPATIBILITY.md — rewritten around decided AGPL-3.0-or-later;
  per-dependency verification obligations; commercial-analysis-only rule
- ENGINE_REGISTRY.xlsx / ENGINE_INTEGRATION_MATRIX.csv — 2 new columns
  (AGPL-core verdict, Phase plan), Phase 1 = final stage correction,
  Natron→Phase 5, CalculiX RESTRICTED
- DKP-RD-001_REPORT.md — executive summary updated to R2 state
- REPRODUCE.md — new (test + per-bug reproduction instructions)
- R1 results and the fix history are preserved (R1 archive untouched;
  v2 prototype kept inside this archive's ENGINE_PROTOTYPES for the
  before/after comparison in repro_rd_r1_001.py)

## 6. Not production-ready (review §7)

The research prototype is NOT ready for production integration without a
separate coordinator decision. Evidence quality: 72/72 green on Linux in
this sandbox, 3 consecutive runs; deterministic cancel semantics;
documented limitations: Windows unverified, worker pool not built,
risky-engine isolation implemented as refusal, single-machine sandbox.
