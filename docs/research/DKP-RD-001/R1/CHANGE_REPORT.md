# CHANGE_REPORT — DKP-RD-001 → DKP-RD-001-R1

**Response to the coordinator's CHANGES_REQUIRED review, 2026-11-30.**
Archives: `DKP-RD-001.zip` (R0, superseded) → `DKP-RD-001-R1.zip` (this).

## 1. License matrix (review §1)

| Review requirement | Correction delivered |
|---|---|
| Remove "AGPL-3.0 automatically compatible with everything" | Claim replaced by the three-layer model (component / combined work / mere aggregation) and a qualifier matrix; AGPL-3.0's actual absorbing power stated precisely (all verified components except GPL-2.0-only code; only CalculiX carries that risk, unverified) |
| Distinguish component license / combined work / joint distribution | LICENSE_COMPATIBILITY.md §1: Layer A/B/C with obligations per layer |
| GPL-2.0-only vs or-later vs GPL-3.0-only vs or-later | §2 matrix per verified engine; GPL-3.0 §14 and AGPL-3.0 §13 quoted verbatim from SPDX canonical texts (archived) |
| Re-check GPL-3.0 ↔ AGPL-3.0 compatibility per official texts | AGPL-3.0 §13 para 2 quoted: combining with GPL-3.0 works into a single combined work is permitted, parts keep their licenses; reverse direction NOT permitted |
| Fix MLT/GEGL contradiction | MLT = LGPL-2.1 (COPYING verified), GEGL core = LGPL-3.0 (COPYING.LESSER) vs GEGL plugins = GPL-3.0-or-later (separate COPYING) — library vs plugin modules separated, "conflict" claim withdrawn |
| Per-engine SPDX / version / license URL / integration method / distribution & modification obligations / patent restrictions / unverified | ENGINE_REGISTRY.xlsx columns "License (verified)", "License source", "Distribution restrictions" + LICENSE_COMPATIBILITY.md §4 obligations table; 58 raw license files archived in `license_data/` with VERIFICATION_LOG.md |
| Don't mix library/app/additional-module licenses | Blender source (GPL-2.0-or-later, blender.org) vs bpy wheel (GPL-3.0, PyPI metadata) now separate entries; GEGL core/plugins split; libmpv default-GPL vs LGPL-build split |
| Re-check AI-patch upstream rules | KDE policy found and archived (disclosure of AI tools in MRs mandatory; no tool as copyright holder); FFmpeg/Godot/KiCad/Inkscape: no AI clause found; Blender/GIMP UNVERIFIED (unreachable). R0's "no bans" claim corrected |
| AGPL-3.0 candidate status | Stated as candidate, decision reserved to the founder — no final decision implied anywhere |

New license findings this iteration: Inkscape = GPL-2.0-or-later
(correcting R0's "GPL-3.0"); CalculiX headers = "version 2" (GPL-2.0-only
risk, flag); gmsh = GPLv2+ with exception (PyPI); libmpv dual GPL-2.0+ /
LGPL-2.1+ build (Copyright file).

## 2. Prototype E fixes (review §2 — all 11 items)

| # | Defect | Fix (prototype_e_v2.py) | Test proving it |
|---|---|---|---|
| 1 | stderr not drained → possible deadlock | dedicated `_drain` reader threads for both pipes | test_stderr_flood_no_deadlock (200k lines) |
| 2 | cancel depends on stdout lines | watcher loop with heartbeat polls CancelEvent; no stdout dependency | test_cancel_silent_process |
| 3 | no reliable kill of hung process | SIGTERM → grace → SIGKILL escalation to the process group; timeout watchdog | test_timeout_kills_hung_process |
| 4 | job id collisions | UUID4 ids; uniqueness asserted under concurrency | test_job_id_uniqueness (20 jobs) |
| 5 | `-y` allows overwrite | `-y` removed; overwrite refused at validation; existing file untouched | test_existing_output_protected |
| 6 | ffmpeg fake capabilities | capabilities = {probe, transcode} only | test_missing_engine + registry code |
| 7 | opencv fake capabilities | capabilities = {raster} only (face_detect/optical_flow removed) | registry code |
| 8 | try/except ≠ native crash protection | documented limitation; crash-prone engines routed to worker subprocesses by policy; crash test uses real `os.abort()` worker | test_child_process_crash + supervisor survival |
| 9 | cancel test passed on state ok | test asserts state == "cancelled" strictly | test_cancel_long_operation |
| 10 | failure test wasn't real isolation | dedicated worker subprocess aborting natively; supervisor keeps serving | test_supervisor_survives_worker_crash, test_worker_restart_after_crash |
| 11 | JobSpec not immutable | `@dataclass(frozen=True)` + tuple fields; mutation raises | test_jobspec_immutable |

Additional per review §2: parameter validation with typed schemas
(unknown params rejected); temp outputs `.dkp-tmp` + atomic `os.replace`
publish on success only; cancelled jobs never publish partial output
(all tested — see TEST_RESULTS.md).

## 3. Automated tests (review §3)

All 18 required scenarios implemented + 3 hardening tests = 21 tests.
**21/21 PASS, verified over 3 consecutive runs.** Destructive experiments
are confined to pytest tmp_path. Test list and verbatim output:
TEST_RESULTS.md. The tests found 3 real bugs during development
(schema mismatch, `.dkp-tmp` breaking ffmpeg format detection, policy
vs params misplacement) — fixed, documented.

## 4. Engine registry (review §4)

| Requirement | Delivered |
|---|---|
| Split integration level into 4 indicators | L_theor / L_doc / L_exp / L_dkp as separate columns, all 64 engines re-scored; Methodology sheet defines each level |
| Don't mix indicators | Summary sheet counts them separately; explicit note that R0's "41 at L4-5" was theoretical classification (now: 39 with L_theor≥4; only 6 engines have L_exp>0 from our experiments; L_dkp=0 everywhere — Phase 1 not started) |
| Embeddability ≠ editor feasibility | Column "Evidence / experiment reference" states exactly what was proven (e.g. bpy: scene+render+export proven, NOT a 3D editor) |
| Missing original-task fields | Added: HW acceleration, Architectures, Offline capable (автономность), Dependencies, Distribution restrictions |
| UNVERIFIED marking | Literal "UNVERIFIED" strings throughout; Methodology sheet explains |

## 5. Architecture (review §5)

- Accepted directions restated as accepted (adapter, supervisor,
  capability registry, native audio, Python out of signal path, Blender
  worker, validated templates, cancel semantics, isolation).
- JSON-RPC: candidate only, explicitly NOT frozen; deferred until
  practical requirements. (R0's "freeze schema in Phase 2" removed.)
- Shared memory: no final architecture proposed; R0 transport matrix
  demoted to hypotheses; Windows/Linux requirements study is the
  prerequisite.
- Phase 1 scope unchanged, nothing pulled forward; full media-engine
  integration stays Phase 3+.
- Natron: kept in the registry with a maintenance-assessment task; not
  excluded.

## 6. Not done / out of scope (per review constraints)

- No changes to the main DKP OS repository.
- No interference with Claude Code's current work.
- MLT/GIMP/ImageMagick/GPU experiments remain unexecuted here (sandbox
  limits: no root, no GPU) — scenarios stand from R0 for the Windows
  machine.
- Facts vs hypotheses vs experiment results are separated throughout:
  registry L_exp columns and evidence references (facts from our
  experiments), L_doc (documented facts), L_theor (hypothesis),
  UNVERIFIED (open).

## 7. File map of DKP-RD-001-R1.zip

```
DKP-RD-001_REPORT.md          updated main report (R1)
LICENSE_COMPATIBILITY.md      corrected license matrix (§1 of review)
ENGINE_REGISTRY.xlsx          64 engines, 4-level split + new fields
ENGINE_INTEGRATION_MATRIX.csv machine-readable registry
ENGINE_ADAPTER_PROPOSAL.md    revised architecture proposal
TEST_RESULTS.md               21/21 test evidence
CHANGE_REPORT.md              this file
HANDOFF.md                    updated handoff
ENGINE_PROTOTYPES/
  prototype_e_v2.py           corrected adapter (R1 §2)
  test_prototype_e_v2.py      21 automated tests (R1 §3)
  (R0 prototypes A-D kept unchanged: results/reports from R0)
license_data/                 58 archived license texts + VERIFICATION_LOG.md
```
