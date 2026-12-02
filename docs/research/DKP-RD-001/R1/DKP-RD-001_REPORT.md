# DKP-RD-001-R1 — Integration Feasibility of Professional Open-Source Engines into DKP OS (revised)

**Research report, revision R1 · Z.ai (engineer-researcher) · 2026-11-30**
**Supersedes DKP-RD-001 (R0) after the coordinator's CHANGES_REQUIRED
review. Change list: CHANGE_REPORT.md. Test evidence: TEST_RESULTS.md.**

## 1. Executive summary

**Main question (unchanged): can DKP OS deliver professional-application
functionality through its own interface without rewriting computational
engines?**

**Answer (revised, more precise):** feasible for the majority of studios
at the architecture level, with the following calibrated statement —
64 engines researched; **39 have a theoretical embedding path
(L_theor≥4)**; **26 of those are confirmed as documented by official
sources (L_doc≥4)**; **only 6 have ANY capability confirmed by our own
experiments (L_exp>0)**; **0 are implemented in DKP OS (L_dkp=0,
Phase 1 not started)**. Embeddability of a library is necessary but not
sufficient for a professional editor on top of it — the UI/UX layer,
asset pipelines and performance engineering remain DKP OS's own work.

The R0 prototypes A–E all passed and remain valid as evidence; in R1,
Prototype E was rewritten to production-review standard (all 11 defects
fixed) and now has **21/21 automated tests passing** covering the
coordinator's 18 required scenarios (successful job, input error,
unsupported operation, unknown parameter, missing engine, stderr flood
without deadlock, cancel of long and of silent jobs, timeout kill,
native crash isolation, supervisor survival, worker restart, overwrite
protection, temp cleanup, parallel jobs, id uniqueness, audit log,
spec immutability — plus 3 hardening tests).

Licensing (revised): the R0 claim "only AGPL-3.0 absorbs everything" is
corrected. AGPL-3.0 is compatible with every component whose license we
verified — via GPL-2.0-or-later "or later" grants, LGPL conditions, and
AGPL-3.0 §13 para 2 (which explicitly permits combining with GPL-3.0
works, each part keeping its license) — **except GPL-2.0-only code**,
where the registry currently has one unverified risk item (CalculiX,
source headers say "version 2"). GPL-3.0 as project license cannot
absorb AGPL components (JUCE free tier, PyMuPDF). LGPL/Apache/MIT as
project license conflicts with in-process GPL-family engines but works
with process-isolated architecture. AGPL-3.0 remains the leading
candidate per the coordinator; the founder's decision is pending.

## 2. What changed in this revision (summary)

1. **License matrix rebuilt** on three explicit layers (component /
   combined work / mere aggregation), with per-engine SPDX + qualifier
   matrix, verbatim AGPL-3.0 §13 and GPL-3.0 §14 quotes from SPDX
   canonical texts, MLT/GEGL corrections (LGPL, no conflict), Inkscape
   corrected to GPL-2.0-or-later, Blender source vs bpy wheel recorded
   separately, AI-patch upstream policies verified (KDE requires
   disclosure; no bans found elsewhere so far).
2. **Prototype E rewritten** — see CHANGE_REPORT §2 for the 11-item fix
   table; every fix is proven by a dedicated test.
3. **21 automated tests** covering all 18 required scenarios; 3
   consecutive green runs; tests found 3 real bugs during development.
4. **Registry re-scored** on four separate level indicators with new
   fields (HW acceleration, architectures, offline capability,
   dependencies, distribution restrictions) and explicit UNVERIFIED
   marking.
5. **Architecture proposal revised**: JSON-RPC not frozen; shm
   architecture deferred to a requirements study; Phase 1 scope
   untouched; Natron kept with a maintenance-assessment task.

## 3. Findings per studio (deltas from R0; R0 §3 remains the base)

R0's studio-level analysis stands with these R1 adjustments:

- **Audio:** VST3 SDK MIT relicense re-verified as reported via
  subagent, but the raw license text was not fetchable from the sandbox —
  marked UNVERIFIED in the registry until Claude Code re-verifies.
  JUCE's AGPL free tier is the only AGPL-only component in scope; it
  blocks a GPL-3.0-licensed core but not an AGPL one (or a commercial
  license).
- **Video:** MLT LGPL-2.1 confirmed from its COPYING — under any project
  license via process isolation or dynamic linking under LGPL
  conditions. The R0 statement "MLT/GEGL constrain non-GPL projects" is
  withdrawn as an error.
- **Raster:** GEGL core LGPL-3.0 vs its GPL plugin set are separate
  licensing units; only the core matters for embedding.
- **Vector:** Inkscape's GPL-2.0-or-later (verified) means it can even
  be combined at GPL-3.0 level if ever needed (today: process isolation
  anyway). Potrace GPL-2.0-or-later status still UNVERIFIED this pass.
- **3D/Animation:** bpy wheel = GPL-3.0 (PyPI metadata) vs Blender
  source = GPL-2.0-or-later: the worker-process model keeps either out
  of the host process, making the distinction moot for DKP Core's
  license. Natron retained per the review with a maintenance-assessment
  task (its COPYING is GPL-2.0; per-file or-later unverified).
- **Engineering:** CalculiX flagged as the registry's only GPL-2.0-only
  risk (headers: "version 2", no or-later) — must stay a separate
  process and never be linked into a GPL-3.0/AGPL core until its
  licensing is clarified with upstream.
- **Science/Data:** unchanged (all permissive, in-process).

## 4. Architecture (accepted directions confirmed)

Per the review, the following are accepted: Universal Engine Adapter,
Engine Supervisor, Capability Registry, native audio engine, Python
outside the realtime signal path, dedicated Blender worker, versioned
validated operation templates, explicit cancellation semantics,
isolation of unstable native components. Deferred/changed: JSON-RPC is a
candidate (not frozen until practical requirements exist); no final shm
architecture before Windows/Linux requirements studies; Phase 1 scope
unchanged; full media-engine integration predominantly from Phase 3.

Prototype E v2 (~450 LOC + tests) implements the Phase 1 skeleton:
immutable validated JobSpec, capability-based routing, supervised
process management (stderr drainage, watcher-driven cancel, kill
escalation, timeouts), staged atomic outputs, audit trail. It is the
reference implementation the Phase 1 team can lift into the main repo.

## 5. Evidence base

- R0 prototypes A–D (all PASS) — unchanged, reports in
  ENGINE_PROTOTYPES/ (R0 artifacts kept for traceability).
- R1 Prototype E v2 — 21/21 tests, 3 green runs (TEST_RESULTS.md).
- License verification — 58 archived files + VERIFICATION_LOG.md
  (license_data/), including SPDX canonical texts for GPL-2.0/3.0,
  LGPL-2.1/3.0, AGPL-3.0 and the raw COPYING/LICENSE of ~40 engines.
- Registry — 64 engines × 18 fields with four-level integration split
  and UNVERIFIED marking; every claim carries its evidence class
  (L_theor hypothesis / L_doc documented fact / L_exp our experiment /
  L_dkp implemented).

## 6. Limitations

- No GPU, no root in the sandbox: MLT/GIMP/ImageMagick execution, OptiX/
  NVENC, and Windows-specific behavior remain handed to Claude Code
  (scenarios from R0 stand).
- Several license texts unfetchable this session (listed in
  LICENSE_COMPATIBILITY §7) — marked UNVERIFIED, re-verify before legal
  reliance.
- Blender/GIMP/Ardour AI-patch policies unverified (pages unreachable);
  KDE/FFmpeg/Godot/KiCad/Inkscape checked.
- L_exp evidence covers the specific operations exercised in the
  prototypes, not whole engines; registry columns say exactly what was
  proven.
- No percentage scores given (per task §10); verdicts are checkable
  criteria.
