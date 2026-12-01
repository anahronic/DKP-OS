# Universal Engine Adapter — Architecture Proposal (R2 revision)

**DKP-RD-001-R2 / Status: proposal, 2nd revision after the coordinator's
R2 review. Research prototype only — NOT production code, NOT part of
Phase 1, NOT ready for integration without a separate coordinator
decision.**

R2 decisions applied: Prototype E is a **Phase 3 seeding artifact**
(NOT integrated into Phase 1); Phase 1 (core/UI foundations, main team)
is in its **final stage**; JSON-RPC remains a candidate (not frozen);
no final shared-memory architecture before Windows/Linux requirements
studies; Natron research deferred to Phase 5; CalculiX subprocess rule.

## 1. What changed in this revision (mechanism level)

The R2 review confirmed four bugs in the R1 prototype (RD-R1-001..004)
and twelve source remarks (A01-A12). All are fixed in Prototype E v3 and
verified by **72 automated tests (3 consecutive green runs)**. The
architecture below describes the corrected mechanisms; per-issue detail
is in CHANGE_REPORT.md, evidence in TEST_RESULTS.md.

### 1.1 Publication semantics (RD-R1-001, A08, A09) — the core change

```
engine writes -> <output>.<jobid>.dkp-tmp   (per-job unique staged name)
success     -> os.link(staged, final)        (atomic no-clobber)
              EEXIST -> collision -> error, rollback earlier links
              all links made -> unlink staged names -> state ok
cancel/timeout/stall/crash/error -> discard staged -> terminal state
```

- The submit-time exists() check is UX only; the race-safe guarantee is
  the link(2)-based publish: if ANY other process (user, callback,
  parallel job) created the final name first, publication fails and
  nothing is overwritten.
- Publication is the LAST critical section; cancel before it wins
  (result discarded, state cancelled), publish completed = job ok
  (no retroactive cancellation). Both orderings covered by deterministic
  tests.
- Multi-output jobs publish all-or-nothing with rollback.

### 1.2 Job specification (RD-R1-002, A12)

JobSpec is deeply immutable: recursive freeze (dict→MappingProxyType,
list→tuple), constructor copies caller data, JSON round-trip. Validation
covers operation existence, per-op parameter schemas, arity contracts
(n_inputs/n_outputs), semantic rules (resize requires size), and policy
ranges — all at submit time, before any engine runs.

### 1.3 Supervision (A01-A06)

- Pipes drained on dedicated reader threads with **bounded capture**
  (counters + 128 KB tail per stream; flood of 300k lines: no deadlock,
  < 60 MB RSS growth).
- Cancellation is watcher-driven (heartbeat loop on a CancelEvent), not
  stdout-driven; works on silent processes.
- Kill escalation SIGTERM → grace → SIGKILL to the process **group**
  (POSIX, children in a new session — tree-kill verified); Windows
  branch uses terminate/kill and is **UNVERIFIED** (Job Objects needed
  for tree semantics — documented, not claimed).
- **Stall watchdog** (stall_timeout_s): an engine that produced output
  and then went silent while alive is killed with state "stalled".
- Progress callback exceptions are recorded, never fatal.
- OpenCV-class engines carry a `risky` flag; supervisors with
  isolate_risky=True refuse them in-process (worker pool is Phase 3 —
  honest refusal instead of a pretend pool).

### 1.4 Deterministic testability (review §2)

The TEST worker (separate from the production registry, A11) provides a
`gate` operation: an event-announced, file-released sync point. This
makes cancel/timeout/stall tests hardware-independent — the R1 flaky
test class is structurally eliminated.

## 2. Components and phasing (R2 decisions)

| Component | Status |
|---|---|
| Engine Registry + Capability Registry + schema/contract tables | implemented in prototype v3 (registry-owned tables; production/test separation) |
| Engine Supervisor (validation, routing, audit, cancel, timeout, stall, bounded capture) | implemented in prototype v3, 72 tests |
| No-clobber atomic publication | implemented + verified (POSIX) |
| Worker process pool for risky engines (bpy, opencv-in-prod) | **Phase 3** (isolation today = refusal policy) |
| JSON-RPC transport | candidate only — requirements assessment Phase 2, NOT frozen |
| Shared memory transport | no final architecture; Windows (named shm/Job Objects) + Linux (memfd) requirements study first |
| Job scheduler / resource manager / GPU manager | Phase 3/4/5+ (unchanged) |
| Phase 1 (core/UI foundations, main team) | final stage — this proposal does NOT touch it |
| Natron detailed research | Phase 5 |

## 3. Cancellation semantics map (updated with v3 evidence)

| Engine path | Mechanism | Partial output after cancel | Evidence |
|---|---|---|---|
| ffmpeg transcode (supervised) | watcher cancel → SIGTERM/grace/SIGKILL group | staged file discarded, never published | deterministic test (progress-event sync) |
| gate worker (test) | watcher cancel while provably mid-job | none published | deterministic test (gate-event sync) |
| silent hung process | watcher cancel, no stdout needed | none | test |
| stalled engine | stall watchdog kill | none, state "stalled" | test |
| risky in-process engine (opencv) | cooperative check between steps + cancel-before-publish | staged discarded | tests |
| bpy worker (Phase 3 design) | cooperative between ops; render not interruptible mid-frame | in-memory only | design, to verify in Phase 3 |

Guarantee enforced by the supervisor regardless of engine behavior:
**cancel never publishes partial output as a completed job; a completed
job is never retroactively cancelled.**

## 4. Open questions (unchanged plus R2 items)

1. Worker-pool design for bpy/opencv as the Phase 3 target (prototype v3
   provides the supervision contracts the pool must satisfy).
2. JSON-RPC requirements assessment scope for Phase 2.
3. Windows named-shm + Job Objects spike (Claude Code) — prerequisite
   for any shm/tree-kill architecture decision.
4. CalculiX licensing clarification with upstream (subprocess is an
   architecture option, not a licensing solution — the actual
   integration shape must be confirmed as mere aggregation).
