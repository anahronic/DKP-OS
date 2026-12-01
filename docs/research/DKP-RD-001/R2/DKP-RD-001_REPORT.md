# DKP-RD-001-R2 — Integration Feasibility of Professional Open-Source Engines into DKP OS (2nd revision)

**Research report, revision R2 · Z.ai (engineer-researcher) · 2026-11-30**
**Supersedes DKP-RD-001-R1. Research part: ACCEPTED by the coordinator
as the basis for subsequent design. Prototype part: was CHANGES_REQUIRED
→ corrected in this revision (72/72 tests).**

## 1. Executive summary

**Main question (unchanged): can DKP OS deliver professional-application
functionality through its own interface without rewriting computational
engines?**

**Answer (unchanged in substance, now with R2 decisions applied):**
feasible at the architecture level. 64 engines researched; four separate
integration indicators (theoretical 39 ≥L4, documented 26 ≥L4,
experimentally confirmed 6, implemented in DKP OS 0 — the prototype is
not integrated and is designated a Phase 3 artifact). The project
license is now DECIDED: **AGPL-3.0-or-later**; per-dependency checks
show 63 engines OK to link/aggregate, 1 RESTRICTED (CalculiX,
potential GPL-2.0-only, subprocess rule pending upstream
clarification), 9 entries carrying explicit re-verify obligations
(FFmpeg build flags, libmpv build choice, GEGL units, dual-license
choices, and the R1 UNVERIFIED list).

**Prototype E v3** (this revision): all four coordinator-confirmed bugs
fixed (publish race CRITICAL, deep immutability HIGH, OpenCV save HIGH,
resize schema MEDIUM), all twelve source remarks fixed or explicitly
documented as limitations, and the flaky cancel test eliminated
structurally (event-driven sync points instead of sleeps). **72/72
automated tests pass in 3 consecutive runs (~24 s each)**, including
deterministic cancel semantics and the no-retroactive-cancel rule. The
prototype is NOT production-ready and NOT part of Phase 1; integration
requires a separate coordinator decision.

**Phase status (corrected):** Phase 1 (core/UI foundations) is in its
final stage. Media-engine integration remains predominantly Phase 3+.

## 2. What this revision contains

1. **Bug fixes with proof**: RD-R1-001 no-clobber atomic publication
   (os.link, per-job staged names, all-or-nothing rollback; the
   coordinator's exact attack now ends in "collision" with the user file
   intact — reproducible via repro_rd_r1_001.py, which also demonstrates
   the v2 bug for comparison); RD-R1-002 deep immutability; RD-R1-003
   OpenCV imencode save; RD-R1-004 resize schema + arity contracts.
2. **Source remarks A01-A12**: kill-tree (POSIX verified, Windows
   documented-unverified), bounded capture (300k-line flood < 60 MB),
   callback guard, policy validation, real stall watchdog, risky-engine
   refusal policy, test/production registry separation, honest
   capabilities.
3. **Deterministic testing infrastructure**: gate worker; no timing
   assumptions in cancel/timeout/stall tests.
4. **R2 decisions applied everywhere**: AGPL-3.0-or-later framing of the
   license map; CalculiX RESTRICTED (subprocess ≠ licensing solution);
   Natron → Phase 5; Prototype E → Phase 3; commercial analysis allowed
   (no purchases); Phase 1 = final stage.
5. **Honesty section**: 4 development-time bugs the new tests caught in
   v3 itself (documented in TEST_RESULTS.md); environment limitations
   (Windows unverified; sandbox has no GPU/root).

## 3. Registry snapshot (R2)

64 engines × 20 fields. Key columns: four integration levels kept
separate; new "License vs AGPL-3.0-or-later core (R2 verdict)" and
"Phase / integration plan (R2)". Verdict distribution: 63 OK (of which
10 with explicit conditions/verify notes), 1 RESTRICTED (CalculiX).
Experimental evidence (L_exp>0): ffmpeg (CLI level 2), bpy (module
hosting 4), pillow (4), opencv (4), plus the adapter layer itself.
R1's engine-level analysis, license verifications (58 archived texts,
SPDX-canonical quotes of AGPL-3.0 §13 and GPL-3.0 §14) and studio
deltas carry over unchanged (see R1 report §3 and this archive's
LICENSE_COMPATIBILITY.md §6).

## 4. Architecture (accepted directions + R2 mechanisms)

Accepted (coordinator): Universal Engine Adapter, Engine Supervisor,
Capability Registry, native audio engine, Python outside the realtime
signal path, dedicated Blender worker, versioned validated operation
templates, explicit cancellation semantics, isolation of unstable native
components. R2 additions now implemented and tested in the prototype:
no-clobber atomic publication; deeply immutable validated JobSpec;
registry-owned schema/contract tables; bounded capture; stall watchdog;
risky-engine refusal policy. Deferred unchanged: JSON-RPC (candidate,
requirements first), shared memory (Windows/Linux study first), worker
pool (Phase 3), scheduler/resource/GPU managers (Phase 3/4/5+).

## 5. Evidence base and limitations

- 72/72 tests, 3 runs, Linux sandbox (Debian 13, Python 3.12.16,
  ffmpeg 7.1.5, Pillow 11.3.0, OpenCV 4.13.0).
- 4 per-bug reproduction scripts with before/after comparison (v2 kept
  in the archive for that purpose).
- Windows: code paths exist but are UNVERIFIED — no Windows
  compatibility is claimed; verification is a Windows-machine task.
- No GPU/root in the sandbox: R0 scenarios for melt/GIMP/ImageMagick/
  OptiX/NVENC remain with Claude Code (unchanged since R1).
- Facts vs hypotheses vs experiments are separated: registry L_exp/L_doc
  (facts), L_theor (hypothesis), UNVERIFIED markings, and this report's
  claims link to TEST_RESULTS/CHANGE_REPORT entries.

## 6. Compliance with the R2 scope guard

This revision fixed the identified defects, verified the key
architectural mechanisms, and removed unverified claims. It did not
build a production subsystem, did not touch Phase 1, did not modify the
main GitHub repository, and did not start implementing professional
studios.
