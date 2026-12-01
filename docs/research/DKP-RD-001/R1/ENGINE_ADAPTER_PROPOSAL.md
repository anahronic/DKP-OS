# Universal Engine Adapter — Architecture Proposal (R1 revision)

**DKP-RD-001-R1 / Status: proposal, revised after coordinator review.**
**Accepted directions (per R1 review): Universal Engine Adapter, Engine
Supervisor, Capability Registry, native audio engine, Python outside the
realtime signal path, dedicated Blender worker, versioned validated
operation templates, explicit cancellation semantics, isolation of
potentially unstable native components.**

Changes vs R0 (this revision):
- JSON-RPC: **candidate only — NOT frozen** until practical requirements
  emerge from Phase 1/2 usage. Transport schema work is deferred, not
  scheduled.
- Shared memory: **no final architecture proposed**; a requirements study
  on Windows (named shared memory) and Linux (memfd) is a prerequisite.
  The R0 transport matrix is kept as *hypotheses*, not decisions.
- Phase 1 scope: **unchanged** — nothing from later phases is pulled in.
- Prototype E was rewritten (E v2) implementing the supervisor mechanics
  below; 21/21 automated tests pass (see TEST_RESULTS.md).
- Natron stays in the research registry with a maintenance-activity
  assessment task, not excluded.

## 1. Core design

```
DKP Core (Python/Qt)
   │  registered commands (single execution mechanism for GUI/hotkeys/scripts/AI)
   ▼
Engine Supervisor  ── validation · job queue · audit · cancel · timeout
   │
   ├── In-process adapters (proven-safe libs: pillow, opencv, numpy)
   ├── Supervised process adapters (ffmpeg, melt, kicad-cli, soffice)
   └── Worker-process adapters (bpy: crash-prone, interpreter-pinned)
             ▲
Engine Registry / Capability Registry (versions, health, L_exp evidence)
```

### 1.1 Contracts (implemented in Prototype E v2, tested)

- **JobSpec — immutable** (`@dataclass(frozen=True)`, tuple inputs/outputs;
  test `test_jobspec_immutable`). Mutation attempts raise.
- **Validation before execution**: operation must exist; every parameter
  checked against a typed schema; unknown parameters are REJECTED
  (`test_unknown_parameter`); outputs must not already exist — overwrite
  refused (`test_existing_output_protected`).
- **UUID4 job ids**, uniqueness enforced and tested under concurrency
  (`test_job_id_uniqueness`, 20 parallel jobs).
- **Staged outputs + atomic publish**: engines write to
  `<name>.dkp-tmp`; on success only, `os.replace()` publishes atomically.
  Cancelled/failed/crashed jobs never publish (`test_ffmpeg_cancel_discards_partial`,
  `test_temp_cleanup_on_error/cancel`).
- **JobRecord audit trail**: state (ok/error/cancelled/timeout/crashed/
  rejected), engine, duration, error tail, published outputs — JSON
  serializable (`test_audit_log`).

### 1.2 Process supervision (the R1 review's items 1-3, 8)

- **stderr drained on a dedicated reader thread** alongside stdout —
  the 200k-line stderr flood test proves no deadlock (`test_stderr_flood_no_deadlock`).
- **Cancellation is watcher-driven**: a supervisor-side loop with
  heartbeat polls a CancelEvent; it does NOT depend on the engine
  emitting stdout lines. A silent, hung process is still cancelled
  (`test_cancel_silent_process`).
- **Kill escalation**: SIGTERM to the process group → grace period
  (policy-configurable) → SIGKILL → state re-check. Hung processes are
  terminated by the timeout watchdog (`test_timeout_kills_hung_process`).
- **Crash isolation is real**: the crash test uses a worker subprocess
  that calls `os.abort()` (native SIGABRT, not a Python exception). The
  supervisor records state=crashed and keeps serving
  (`test_child_process_crash`, `test_supervisor_survives_worker_crash`,
  `test_worker_restart_after_crash`).
- Python exception handling is acknowledged as NOT crash protection for
  in-process native libs: risky engines (bpy) are routed to worker
  processes by policy, exactly because `try/except` cannot catch a
  native abort.

### 1.3 Honest capabilities

Adapters declare only what they implement (R1 items 6-7):
- ffmpeg adapter: `probe`, `transcode` (raster/compose removed).
- opencv adapter: `raster` (face_detect/optical_flow removed until
  implemented).
- The Capability Registry is the single source of truth; the Supervisor
  refuses operations no engine declares (`test_missing_engine`).

## 2. Cancellation semantics map (measured/verified)

| Engine path | Mechanism | Partial output after cancel | Evidence |
|---|---|---|---|
| ffmpeg transcode (supervised) | SIGTERM → grace → SIGKILL; staged file discarded | staged MP4 finalized by ffmpeg but **never published** | Prototype E v2 tests |
| slow worker (no engine) | same supervision | none published | `test_cancel_long_operation` |
| silent hung process | watcher cancel (no stdout needed) | none | `test_cancel_silent_process` |
| bpy worker (planned) | cooperative check between ops; render not interruptible mid-frame | in-memory partial state only | design; to verify in Phase 3 |
| melt (planned) | terminate | hypothesis: unplayable partial (moov missing) — VERIFY | scenario C-2 for Claude Code |

Design rule kept: the adapter declares `cancel_semantics:
graceful_finalizes | kill_discards | cooperative`; the UI shows whether
cancel preserves work. NEW (R1): the supervisor additionally guarantees
"cancel never publishes partial output as a completed job", regardless of
engine behavior — enforced by the staged-publish mechanism, not by trust
in the engine.

## 3. Versioned validated operation templates

Kept from R0 with the R1 emphasis: every adapter ships command templates
validated per engine version range; the supervisor refuses unvalidated
shapes. Two concrete validation artifacts from this research:
- ffmpeg 7.1.5: `trim`+`xfade` in one filter graph fails (rc 234) while
  input-level `-ss/-t` works (Prototype C, R0).
- ffmpeg staged outputs need explicit `-f mp4` because the `.dkp-tmp`
  suffix breaks container autodetection (Prototype E v2 development).
Template registry = testable; each template has a smoke test like the
21 in TEST_RESULTS.md.

## 4. Components (R0 §2.2 table, revised)

| Component | Status per R1 review |
|---|---|
| Engine Registry | Phase 1 (basis: E v2 `EngineRegistry`) |
| Capability Registry | Phase 1 (basis: `OP_SCHEMAS` + adapter capabilities) |
| Engine Adapter ABC | Phase 1 (implemented in E v2) |
| Engine Supervisor | Phase 1 (implemented: validation, routing, audit, cancel, timeout) |
| Process isolation / worker pool | Phase 3 (crash-isolation proven in tests; pooling not built) |
| JSON-RPC transport | **Candidate only — deferred until practical requirements; do not freeze** |
| Shared memory transport | **No final architecture; requires Windows+Linux requirements study first** (R0 matrix = hypotheses) |
| Job scheduler | Phase 3 |
| Resource manager | Phase 4 |
| GPU manager | Phase 5+ |
| Event bus | Phase 1 (progress callbacks in E v2; bus abstraction later) |
| Cancellation semantics | Phase 1 (implemented + tested) |
| Error recovery / restart | Phase 3 (restart-after-crash behavior already observed in tests) |
| Version negotiation | Phase 3 (bpy 5.0.1→5.3 Python-pin change is the case study) |
| Capability negotiation | Phase 4+ |

Full media-engine integration remains predominantly a Phase 3+ activity,
as the coordinator's plan states; Phase 1 stays limited to the registry/
supervisor skeleton with ffmpeg as the first adapter.

## 5. Audio path principle (unchanged, accepted)

Python issues control only; the signal path runs in native engines
(PipeWire graph on Linux; PortAudio/WASAPI + CLAP/VST3 hosting on
Windows). The DKP audio host is a native process; adapters talk
control-plane to it.

## 6. Natron (registry policy change per R1 review)

Natron remains in ENGINE_REGISTRY with L_doc=3 and a maintenance-risk
note (last stable 2022-11-26). Task for the coordinator/backlog:
"Natron maintenance-activity assessment" (commit frequency, fork health,
RB-2.6 rollout) before any dependency decision. It is not excluded on
the dormancy assumption alone.

## 7. Phasing (unchanged scope)

- **Phase 1:** Engine Registry + Capability Registry + Adapter ABC +
  Supervisor skeleton + audit — implemented as Prototype E v2 (~450 LOC
  + 21 tests) and ready to seed the main repo's Phase 1 work when the
  team decides.
- **Phase 2:** CLI adapters (ffmpeg full, LibreOffice headless,
  kicad-cli); JSON-RPC requirements assessment (not schema freeze).
- **Phase 3:** worker pool, error recovery, version negotiation; shm
  requirements study (Windows named-shm spike + Linux memfd) feeding a
  transport proposal.
- **Phase 4+:** GPU manager, capability negotiation, audio host.

## 8. Open questions (revised)

1. Confirm the worker-process model for bpy as the Phase 3 design target
   (E v2 demonstrates the supervision mechanics; bpy itself was proven in
   Prototype B/R0).
2. For the JSON-RPC assessment in Phase 2: what surfaces need remote
   control (AI agents? distributed renders?) — requirements first.
3. Windows named-shm spike assignment (Claude Code) — prerequisite for
   any shm architecture decision.
