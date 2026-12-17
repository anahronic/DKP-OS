<!-- Сгенерировано из PROJECT_STATE.json командой `python tools/project_state.py render`. Не редактировать вручную. -->

# Реестр задач

Правила (идентификаторы, статусы, уровни проверки): [DEVELOPMENT_RULES.md](DEVELOPMENT_RULES.md). IMPLEMENTED ≠ ACCEPTED: реализованная задача ещё не проверена независимо и не принята.

| ID | Задача | Исполнитель | Приоритет | Статус | Зависит от |
|----|--------|-------------|-----------|--------|------------|
| [`DKP-DEV-000`](#dkp-dev-000) | Phase 0 — Architecture & Audit | Claude Code | HIGH | **ACCEPTED** | — |
| [`DKP-DEV-001`](#dkp-dev-001) | Phase 1 — Universal Foundation | Claude Code | HIGH | **ACCEPTED** | `DKP-DEV-000` |
| [`DKP-DEV-002`](#dkp-dev-002) | Phase 2 — Code Studio and AI Hub | Claude Code | HIGH | **IN_PROGRESS** | `DKP-DEV-001`, `DKP-QA-001`, `DKP-ARCH-001` |
| [`DKP-DEV-003`](#dkp-dev-003) | Phase 3 — Universal Media Reader | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-001`, `DKP-DEV-002` |
| [`DKP-DEV-004`](#dkp-dev-004) | Phase 4 — Professional Audio and Video (4A-4D) | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-003`, `DKP-RD-001` |
| [`DKP-DEV-005`](#dkp-dev-005) | Phase 5 — Graphics and Animation (5A-5C) | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-003` |
| [`DKP-DEV-006`](#dkp-dev-006) | Phase 6 — 3D, Engineering, Science, Data/Office, Web/System (6A-6E) | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-001` |
| [`DKP-DEV-007`](#dkp-dev-007) | Phase 7 — Unified Automation and Extensibility | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-002` |
| [`DKP-DEV-008`](#dkp-dev-008) | Phase 8 — Universal Runtime and Compatibility | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-001`, `DKP-DEV-002` |
| [`DKP-DEV-009`](#dkp-dev-009) | Phase 9 — DKP OS distribution (Linux-based) | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-008` |
| [`DKP-DEV-010`](#dkp-dev-010) | Phase 10 — Professional Feature Parity (continuous) | Claude Code | MEDIUM | **PROPOSED** | `DKP-DEV-001` |
| [`DKP-RD-001`](#dkp-rd-001) | Feasibility of integrating professional open-source engines | Z.ai | HIGH | **ACCEPTED** | — |
| [`DKP-ARCH-001`](#dkp-arch-001) | Architectural evaluation of Phase 0, Phase 1 and DKP-RD-001 | ChatGPT | HIGH | **CLOSED** | `DKP-DEV-000`, `DKP-DEV-001`, `DKP-RD-001` |
| [`DKP-QA-001`](#dkp-qa-001) | Independent audit of Phase 1 | ChatGPT | HIGH | **CLOSED** | `DKP-DEV-001` |
| [`DKP-LIC-001`](#dkp-lic-001) | Project license: AGPL-3.0-or-later | Claude Code | CRITICAL | **UNDER_REVIEW** | — |
| [`DKP-BUG-001`](#dkp-bug-001) | KL-004: password-protected PDF could not be opened (infinite prompt) | Claude Code | HIGH | **IMPLEMENTED** | — |
| [`DKP-BUG-002`](#dkp-bug-002) | KL-005: timers accessed a closed PDF after tab close | Claude Code | MEDIUM | **IMPLEMENTED** | — |
| [`DKP-BUG-003`](#dkp-bug-003) | KL-006 (security): editing a protected PDF and saving removed its password | Claude Code | CRITICAL | **IMPLEMENTED** | — |
| [`DKP-BUG-004`](#dkp-bug-004) | KL-007 (security): 'Save protected copy' later encrypted the original | Claude Code | HIGH | **IMPLEMENTED** | — |
| [`DKP-BUG-005`](#dkp-bug-005) | KL-001: RTL paragraph direction (w:bidi) lost in DOCX/ODT | Claude Code | MEDIUM | **UNDER_REVIEW** | `DKP-DEV-001` |
| [`DKP-BUG-006`](#dkp-bug-006) | KL-002: Word OMML equations dropped on DOCX import (partially fixed) | Claude Code | MEDIUM | **ACCEPTED** | — |
| [`DKP-BUG-007`](#dkp-bug-007) | KL-003: BOM-less UTF-16 Cyrillic text not detected | Claude Code | LOW | **ACCEPTED** | — |
| [`DKP-INFRA-001`](#dkp-infra-001) | Test infrastructure and CI | Claude Code | HIGH | **IMPLEMENTED** | — |
| [`DKP-INFRA-002`](#dkp-infra-002) | Stable / Development / Testing contours | Claude Code | HIGH | **IMPLEMENTED** | `DKP-INFRA-001` |
| [`DKP-INFRA-003`](#dkp-infra-003) | Server-side protection of main on GitHub; optional gh authentication | Founder | LOW | **CLOSED** | — |
| [`DKP-SEC-001`](#dkp-sec-001) | Network and telemetry audit of 1.4 | Claude Code | MEDIUM | **IMPLEMENTED** | — |
| [`DKP-DOC-001`](#dkp-doc-001) | Multi-agent governance infrastructure | Claude Code | HIGH | **IMPLEMENTED** | — |
| [`DKP-REL-001`](#dkp-rel-001) | Release v1.4.1 (Stable) | Claude Code | HIGH | **IMPLEMENTED** | `DKP-DEV-000` |
| [`DKP-BUG-008`](#dkp-bug-008) | KL-020: LaTeX preview rendered a closed PDF after tab close | Claude Code | MEDIUM | **UNDER_REVIEW** | — |
| [`DKP-DOC-002`](#dkp-doc-002) | Integrate the architect's master roadmap v1.0 | Claude Code | HIGH | **UNDER_REVIEW** | — |
| [`DKP-INFRA-004`](#dkp-infra-004) | Backup and disaster recovery (master roadmap §8) | Claude Code | HIGH | **UNDER_REVIEW** | — |
| [`DKP-INFRA-005`](#dkp-infra-005) | Test execution and publication integrity (coordinator ref: DKP-INFRA-001) | Claude Code | CRITICAL | **UNDER_REVIEW** | `DKP-INFRA-001` |
| [`DKP-DOC-003`](#dkp-doc-003) | Specifications archive: originals of founder and coordinator tasks | Claude Code | HIGH | **UNDER_REVIEW** | — |
| [`DKP-INFRA-006`](#dkp-infra-006) | Main branch protection beyond local hooks | Claude Code | HIGH | **UNDER_REVIEW** | `DKP-INFRA-005` |
| [`DKP-BUG-009`](#dkp-bug-009) | QA-001-001: unsafe predictable temporary files (core/safefile.py) | Claude Code | CRITICAL | **ACCEPTED** | `DKP-QA-001` |
| [`DKP-BUG-010`](#dkp-bug-010) | QA-001-002: fail-open caller permissions | Claude Code | HIGH | **ACCEPTED** | `DKP-QA-001` |
| [`DKP-BUG-011`](#dkp-bug-011) | QA-001-003: project manifest integrity not mandatory | Claude Code | MEDIUM | **ACCEPTED** | `DKP-QA-001` |
| [`DKP-BUG-012`](#dkp-bug-012) | QA-001-004: NaN/Infinity accepted by the schema validator | Claude Code | MEDIUM | **ACCEPTED** | `DKP-QA-001` |
| [`DKP-BUG-013`](#dkp-bug-013) | QA-001-005: shared mutable defaults and mutable command contracts | Claude Code | MEDIUM | **ACCEPTED** | `DKP-QA-001` |
| [`DKP-QA-002`](#dkp-qa-002) | Claude Code verification of research archive DKP-RD-001-R2 (Windows) | Claude Code | MEDIUM | **IMPLEMENTED** | `DKP-RD-001` |
| [`DKP-BUG-014`](#dkp-bug-014) | Autosave overwrote a DOCX with Word formulas (OMML) without confirmation | Claude Code | HIGH | **ACCEPTED** | `DKP-BUG-006` |
| [`DKP-ARCH-002`](#dkp-arch-002) | Preliminary architectural alignment of DKP-CE and DKP-ACE with DKP-OS | Claude Code | HIGH | **ACCEPTED** | `DKP-DEV-002` |
| [`DKP-ARCH-003`](#dkp-arch-003) | DKP-CE v0.2.0: updated architectural analysis, source artifact and open issues | Claude Code | HIGH | **ACCEPTED** | `DKP-ARCH-002` |
| [`DKP-BUG-015`](#dkp-bug-015) | A module could claim a DKP OS data namespace (modules, signing, sandbox, deps) | Claude Code | HIGH | **IMPLEMENTED** | `DKP-DEV-002` |
| [`DKP-BUG-016`](#dkp-bug-016) | Agent approval request could hang: the bridge missed the incoming-connection notification | Claude Code | HIGH | **IMPLEMENTED** | `DKP-DEV-002` |
| [`DKP-DEV-011`](#dkp-dev-011) | Unified product integration and stabilization (coordinator's DKP-DEV-003, S-30) | Claude Code | HIGH | **UNDER_REVIEW** | `DKP-DEV-002` |

## DKP-DEV-000

**Phase 0 — Architecture & Audit**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Audit of DKPReadEditor 1.4, Git/GitHub setup, test infrastructure and smoke tests, dependency and license audit, architecture docs and ADRs, roadmap, agent rules, CI, Stable/Development/Testing contours, multi-agent governance infrastructure.
* **Зависимости:** —
* **Критерии приёмки:** Spec amendment §9 items 1–18 done; Governance amendment §4, §5, §14 infrastructure in place; Full test suite green locally and in CI; Handoff to coordinator prepared
* **Компоненты:** `repository`, `tests/`, `docs/`, `tools/`, `dkpreadeditor/profile.py`, `dkpreadeditor/doctab.py`, `dkpreadeditor/mainwindow.py`
* **Коммиты:** `919c38a`, `391b7da`, `7dee1a2`, `d11f4e0`, `5cf3aad`, `bd646c4`, `5dd73fd`, `a6cb6e8`, `bba78d0`, `5bd98cd`, `b4a6314`, `c9c08d2`, `ee0877a`, `985f44c`
* **Тесты:** `tests/`
* **Результаты проверки:** Level 1: 136 tests (133 passed, 3 strict xfail = pre-existing KL-001..003), CI success on 985f44c. Level 3 pending (DKP-ARCH-001).
* **Известные ограничения:** Manual checklist (printing, TTS, drag&drop, signature dialogs) not performed — KL-014; License undecided — KL-015; phase-0-done tag predates governance infrastructure; see handoff for final commit

## DKP-DEV-001

**Phase 1 — Universal Foundation**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Modular core: event bus, command registry, format and handler registries, unified tab model, MainWindow split, contextual toolbars, command palette, platform layer, RTL/Hebrew, workspace prototype, AI-readiness (command schemas, permissions), PDF backend facade, full regression. Extended by the master roadmap v1.0: versioned resource model and project manifest, handler isolation, safe saving and state recovery (subtasks .16-.18).
* **Зависимости:** `DKP-DEV-000`
* **Критерии приёмки:** Gate 1 (MASTER_ROADMAP_GPT §4): existing handlers connect through the registry; a new test command/format is added without touching central dispatch; GUI uses commands; state saving and original tests verified; All 1.4.1 functions preserved (regression suite green); Release candidate and DKP-QA-001 audit package prepared; stable tag only after acceptance (ADR-0011)
* **Компоненты:** `dkpreadeditor/core/`, `dkpreadeditor/mainwindow.py`, `dkpreadeditor/studios/`
* **Коммиты:** `3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d`, `09df3f46eed63f52fcd9089484a565a720675f53`, `1b4209e93ad301487ac774c1c4594860a8ccedb4`
* **Тесты:** `tests/ (377: 375 passed, 2 strict xfail)`
* **Результаты проверки:** Level 1: verify.py full + CI Windows/Linux. Level 2 DKP-QA-001: iteration 1 on rc.1 -> CHANGES_REQUIRED, fixed in rc.2; coordinator reviewed the response, full re-audit not required (S-13 §3). Final check of CRITICAL/HIGH, regressions and Gate 1: docs/acceptance/PHASE_1_ACCEPTANCE.md. Founder: manual checklist done, main protection enabled. Final approval: merge of PR #1. Accepted: founder + coordinator, S-14 (docs/specifications/2026-12-02_PHASE-1-FINAL-ACCEPTANCE.md), D-048.
* **Известные ограничения:** Annotation tools, shared toolbar, history/autosave remain in MainWindow (KL-016); Document, LaTeX and book studios are thin adapters to 1.4 tabs; Manual checklist items needing a real screen not performed (PHASE_1_REPORT §4)

| Подзадача | Название | Статус |
|-----------|----------|--------|
| `DKP-DEV-001.01` | Event bus (core/events.py) | UNDER_REVIEW |
| `DKP-DEV-001.02` | Command registry (core/commands.py) | UNDER_REVIEW |
| `DKP-DEV-001.03` | Format registry with signature detection (core/formats.py) | UNDER_REVIEW |
| `DKP-DEV-001.04` | Handler registry; open_path via registry (core/handlers.py) | UNDER_REVIEW |
| `DKP-DEV-001.05` | Unified tab protocol (core/tabs.py) | UNDER_REVIEW |
| `DKP-DEV-001.06` | Commands for existing File/Edit/View/PDF actions | UNDER_REVIEW |
| `DKP-DEV-001.07` | Split MainWindow; PDF operations into studios/pdf | UNDER_REVIEW |
| `DKP-DEV-001.08` | Contextual toolbars declared by studios | UNDER_REVIEW |
| `DKP-DEV-001.09` | Command palette | UNDER_REVIEW |
| `DKP-DEV-001.10` | Platform layer (core/platform.py), Linux CI | UNDER_REVIEW |
| `DKP-DEV-001.11` | RTL and Hebrew: bidi in DOCX/ODT (KL-001), RTL UI | UNDER_REVIEW |
| `DKP-DEV-001.12` | Universal workspace prototype (docks, file tree, log, session restore) | UNDER_REVIEW |
| `DKP-DEV-001.13` | AI readiness: command JSON schemas, permission model, agent filter | UNDER_REVIEW |
| `DKP-DEV-001.14` | PDF backend facade, import pymupdf (KL-011) | UNDER_REVIEW |
| `DKP-DEV-001.15` | Full regression, docs, release tag, DKP-QA-001 package | UNDER_REVIEW |
| `DKP-DEV-001.16` | Versioned resource model and project manifest (minimal, schema-versioned) | UNDER_REVIEW |
| `DKP-DEV-001.17` | Handler isolation: a failing studio/handler cannot crash the shell | UNDER_REVIEW |
| `DKP-DEV-001.18` | Safe (atomic) saving audit for every writer; crash/state recovery checks | UNDER_REVIEW |
| `DKP-DEV-001.19` | Dikenocracy protocol documents: compatibility check and regression tests (Q-002) | UNDER_REVIEW |

## DKP-DEV-002

**Phase 2 — Code Studio and AI Hub**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IN_PROGRESS
* **Описание:** Specification S-11 §14–§27 (MASTER_ROADMAP v1.4 §4): IDE research and ADR, Code Studio MVP, terminal and Git, LSP/DAP, AI Provider Adapter, Claude Code and Codex via official interfaces, MCP over the Command Registry, agent security, self-development (Stable edits Development), coordination panel, professional IDE extensions. Order by S-13 §7 (D-047): code editor -> terminal -> Claude Code -> Codex -> Git/LSP/debugging -> self-development. Starts after the founder's final approval of Phase 1 (merge of PR #1).
* **Зависимости:** `DKP-DEV-001`, `DKP-QA-001`, `DKP-ARCH-001`
* **Критерии приёмки:** Functional completion S-13 §14; Gate 2 mandatory items (S-11 §27, MASTER_ROADMAP v1.5 §4); Full independent audit of Phase 2 after functional completion; Extended Gate 2 (S-25 §14) — ACCEPTED by the coordinator for b7543a4 (S-28 §0, D-087); Pre-release Gate 2R (S-28 §5) before 1.6.0
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** —

| Подзадача | Название | Статус |
|-----------|----------|--------|
| `DKP-DEV-002.01` | 2A IDE architecture research and editor ADR | IMPLEMENTED |
| `DKP-DEV-002.02` | 2B Code Studio MVP | IMPLEMENTED |
| `DKP-DEV-002.03` | 2C Terminal (ConPTY/PTY) and Git | IMPLEMENTED |
| `DKP-DEV-002.04` | 2D Language Intelligence (LSP; DAP design; Python debugging) | IMPLEMENTED |
| `DKP-DEV-002.05` | 2E AI Provider Adapter (vendor-neutral) | IMPLEMENTED |
| `DKP-DEV-002.06` | 2F Claude Code integration (official CLI/Agent SDK) | IMPLEMENTED |
| `DKP-DEV-002.07` | 2G OpenAI Codex integration (App Server/CLI/SDK) | IMPLEMENTED |
| `DKP-DEV-002.08` | 2H MCP over the Command Registry | IMPLEMENTED |
| `DKP-DEV-002.09` | 2I Agent security | IMPLEMENTED |
| `DKP-DEV-002.10` | 2J Self-development: Stable edits Development | IMPLEMENTED |
| `DKP-DEV-002.11` | 2K Development coordination panel (PROJECT_STATE) | IMPLEMENTED |
| `DKP-DEV-002.12` | 2L Professional IDE extensions (DAP, build, Jupyter, SSH...) | APPROVED |
| `DKP-DEV-002.13` | Intelligent AutoSave and crash recovery (S-15) | IMPLEMENTED |
| `DKP-DEV-002.14` | External changes of open files (coordinator decision D-051) | IMPLEMENTED |
| `DKP-DEV-002.15` | 2M Core contracts v1 (A1-A9, HostServices) | IMPLEMENTED |
| `DKP-DEV-002.16` | 2N Sandbox Manager (S-25 §5) | ACCEPTED |
| `DKP-DEV-002.17` | 2O DKP-ACE integration and completion (S-25 §6) | ACCEPTED |
| `DKP-DEV-002.18` | 2P DKP-CE integration and completion (S-25 §7) | ACCEPTED |
| `DKP-DEV-002.19` | 2Q DKP Court integration and completion (S-25 §8) | ACCEPTED |
| `DKP-DEV-002.20` | 2R-A Gate 2 decision recorded, checkpoint, DKP-GS provenance check | IMPLEMENTED |
| `DKP-DEV-002.21` | 2R-B Development workspace: open project folder shows terminal, Git, agent and a new code tab; About shows version, commit, channel | IMPLEMENTED |
| `DKP-DEV-002.22` | 2R-C External model profiles (provider and model registry, API adapters, custom model ID); local code agent frozen | IMPLEMENTED |
| `DKP-DEV-002.23` | 2R-D DKP Graphics Studio provenance, completion and integration | IN_PROGRESS |
| `DKP-DEV-002.24` | 2R-E End-to-end check, agent safety repeat series, Gate 2R, release candidate | IN_PROGRESS |

## DKP-DEV-003

**Phase 3 — Universal Media Reader**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010). Control requirements: S-11 §28, MASTER_ROADMAP v1.4 §5; backlog P3-01..P3-21: docs/research/DKP-RD-001/PHASE_3_BACKLOG.md.
* **Зависимости:** `DKP-DEV-001`, `DKP-DEV-002`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

| Подзадача | Название | Статус |
|-----------|----------|--------|
| `DKP-DEV-003.01` | Safe atomic no-clobber publication of engine results (base: core/safefile) | PROPOSED |
| `DKP-DEV-003.02` | Remove unsafe exists()+os.replace fallback (depends: DKP-DEV-003.01) | PROPOSED |
| `DKP-DEV-003.03` | Windows process-tree management (depends: DKP-DEV-003.05) | PROPOSED |
| `DKP-DEV-003.04` | Linux process-tree management (cgroup, pidfd) | PROPOSED |
| `DKP-DEV-003.05` | Windows Job Objects | PROPOSED |
| `DKP-DEV-003.06` | Worker-pool for native engines; isolate_risky on by default (depends: DKP-DEV-003.03, DKP-DEV-003.04) | PROPOSED |
| `DKP-DEV-003.07` | Deterministic cancellation tests | PROPOSED |
| `DKP-DEV-003.08` | Thread and process termination control (by tree) (depends: DKP-DEV-003.03, DKP-DEV-003.04) | PROPOSED |
| `DKP-DEV-003.09` | Stall watchdog (depends: DKP-DEV-003.08) | PROPOSED |
| `DKP-DEV-003.10` | Bounded logs and memory (per platform) | PROPOSED |
| `DKP-DEV-003.11` | Multi-file operation semantics (staging dir / intent log) (depends: DKP-DEV-003.01) | PROPOSED |
| `DKP-DEV-003.12` | Protection of source resources (depends: DKP-DEV-003.01) | PROPOSED |
| `DKP-DEV-003.13` | Shared memory research (depends: DKP-DEV-003.05) | PROPOSED |
| `DKP-DEV-003.14` | IPC / control transport (JSON-RPC candidate) | PROPOSED |
| `DKP-DEV-003.15` | CPU/GPU resource management (depends: DKP-DEV-003.06) | PROPOSED |
| `DKP-DEV-003.16` | Verification of actual FFmpeg builds (license flags, codecs) | PROPOSED |
| `DKP-DEV-003.17` | License compatibility of used engines (R1 UNVERIFIED list) | PROPOSED |
| `DKP-DEV-003.18` | Windows/Linux verification in CI; per-platform crash classification (depends: DKP-DEV-003.03, DKP-DEV-003.04) | PROPOSED |
| `DKP-DEV-003.19` | Upstream policies on AI-generated contributions | PROPOSED |

## DKP-DEV-004

**Phase 4 — Professional Audio and Video (4A-4D)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010).
* **Зависимости:** `DKP-DEV-003`, `DKP-RD-001`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

## DKP-DEV-005

**Phase 5 — Graphics and Animation (5A-5C)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010). S-28 (D-088): DKP Graphics Studio completion and functional integration moved to the pre-release stage 2R (DKP-DEV-002.23); Phase 5 remains for the professional extension of graphics features.
* **Зависимости:** `DKP-DEV-003`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

| Подзадача | Название | Статус |
|-----------|----------|--------|
| `DKP-DEV-005.01` | Natron research (P3-19) | PROPOSED |

## DKP-DEV-006

**Phase 6 — 3D, Engineering, Science, Data/Office, Web/System (6A-6E)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010).
* **Зависимости:** `DKP-DEV-001`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

| Подзадача | Название | Статус |
|-----------|----------|--------|
| `DKP-DEV-006.01` | CalculiX license clarification before Engineering Studio; RESTRICTED until then (P3-20) | PROPOSED |

## DKP-DEV-007

**Phase 7 — Unified Automation and Extensibility**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010).
* **Зависимости:** `DKP-DEV-002`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

## DKP-DEV-008

**Phase 8 — Universal Runtime and Compatibility**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010).
* **Зависимости:** `DKP-DEV-001`, `DKP-DEV-002`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

## DKP-DEV-009

**Phase 9 — DKP OS distribution (Linux-based)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010).
* **Зависимости:** `DKP-DEV-008`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

## DKP-DEV-010

**Phase 10 — Professional Feature Parity (continuous)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** PROPOSED
* **Описание:** Planned by the master roadmap (MASTER_ROADMAP_GPT.md §4). Detailed only after the previous phase; implementation requires founder approval (ADR-0011, D-010).
* **Зависимости:** `DKP-DEV-001`
* **Критерии приёмки:** Gate defined in MASTER_ROADMAP_GPT.md §4
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** —
* **Известные ограничения:** Not started; do not implement prematurely

## DKP-RD-001

**Feasibility of integrating professional open-source engines**

* **Исполнитель:** Z.ai · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Research of audio, video, raster/vector, animation, 3D, engineering and science engines, licensing and a universal engine adapter architecture. Task text: docs/research/DKP-RD-001/TASK.md.
* **Зависимости:** —
* **Критерии приёмки:** Deliverables listed in TASK.md §11
* **Компоненты:** `docs/research/DKP-RD-001/`
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** Accepted by the coordinator as completed research (S-11 §4, D-041); not acceptance of prototype code for production. Claude verification of R2 on Windows: DKP-QA-002.
* **Известные ограничения:** —

## DKP-ARCH-001

**Architectural evaluation of Phase 0, Phase 1 and DKP-RD-001**

* **Исполнитель:** ChatGPT · **Приоритет:** HIGH · **Статус:** CLOSED
* **Описание:** Level 3 acceptance of Phase 0 and Phase 1 results and of the engine research.
* **Зависимости:** `DKP-DEV-000`, `DKP-DEV-001`, `DKP-RD-001`
* **Критерии приёмки:** Acceptance recommendation and list of required changes
* **Компоненты:** —
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** Coordinator decision S-13 §3: prepare Phase 1 for merge into main and release v1.5.0 after the final check. Accepted: founder + coordinator, S-14 (docs/specifications/2026-12-02_PHASE-1-FINAL-ACCEPTANCE.md), D-048
* **Известные ограничения:** —

## DKP-QA-001

**Independent audit of Phase 1**

* **Исполнитель:** ChatGPT · **Приоритет:** HIGH · **Статус:** CLOSED
* **Описание:** Independent Level 2 verification of Phase 0 and Phase 1. Temporarily performed by ChatGPT (Z.ai unavailable, D-036). Iteration 1 (2026-12-01) on v1.5.0-rc.1: findings QA-001-001..005 (1 CRITICAL, 1 HIGH, 3 MEDIUM) plus KL-002/KL-003 — docs/reviews/DKP-QA-001/FINDINGS.md; developer response RESPONSE.md; candidate v1.5.0-rc.2 and package DKP-QA-001-R1.zip for re-check.
* **Зависимости:** `DKP-DEV-001`
* **Критерии приёмки:** Findings classified CRITICAL..INFO with reproduction
* **Компоненты:** `docs/reviews/DKP-QA-001/`
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** Iteration 1 by ChatGPT (D-036): CHANGES_REQUIRED; fixes in rc.2 reviewed by the coordinator; full re-audit not required, final check by Claude Code (S-13 §3, D-045): docs/acceptance/PHASE_1_ACCEPTANCE.md. Accepted: founder + coordinator, S-14 (docs/specifications/2026-12-02_PHASE-1-FINAL-ACCEPTANCE.md), D-048
* **Известные ограничения:** Auditor environment lacked PySide6/pyHanko: full 377-test run not reproduced independently in iteration 1

## DKP-LIC-001

**Project license: AGPL-3.0-or-later**

* **Исполнитель:** Claude Code · **Приоритет:** CRITICAL · **Статус:** UNDER_REVIEW
* **Описание:** Founder approved AGPL-3.0-or-later on 2026-12-01 (D-028). Implemented: official LICENSE text (gnu.org, SHA-256 checked), SPDX headers in all own source files, NOTICE, pyproject.toml metadata, legal notices in Help > About; README, MANIFESTO, ADR-0006, LICENSE_MATRIX updated.
* **Зависимости:** —
* **Критерии приёмки:** Founder decision recorded in DECISION_LOG and ADR 0006; LICENSE is the unmodified official text; every own source file carries the SPDX identifier; Third-party licenses unchanged; dependency compatibility documented
* **Компоненты:** `LICENSE`, `NOTICE`, `pyproject.toml`, `docs/architecture/adr/0006-project-license.md`, `docs/LICENSE_MATRIX.md`, `dkpreadeditor/utils.py`
* **Коммиты:** `bba78d0`
* **Тесты:** `tests/test_license.py`
* **Результаты проверки:** —
* **Известные ограничения:** Documentation license, DCO and trademark policy are still proposals (Q-004)

## DKP-BUG-001

**KL-004: password-protected PDF could not be opened (infinite prompt)**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** PyMuPDF 1.28 keeps needs_pass truthy after authenticate(); loop now breaks on success.
* **Зависимости:** —
* **Критерии приёмки:** Protected PDF opens after one correct password
* **Компоненты:** `dkpreadeditor/mainwindow.py`
* **Коммиты:** `7dee1a2`
* **Тесты:** `tests/test_pdf.py::test_password_protected_pdf_opens`, `tests/test_pdf.py::test_wrong_password_then_cancel`
* **Результаты проверки:** Level 1 passed
* **Известные ограничения:** —

## DKP-BUG-002

**KL-005: timers accessed a closed PDF after tab close**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** IMPLEMENTED
* **Описание:** DocumentTab.close_document() stops thumbnail and panel timers before closing.
* **Зависимости:** —
* **Критерии приёмки:** No exceptions in the Qt event loop after closing PDF tabs
* **Компоненты:** `dkpreadeditor/doctab.py`, `dkpreadeditor/mainwindow.py`
* **Коммиты:** `7dee1a2`
* **Тесты:** `tests/test_pdf.py`
* **Результаты проверки:** Level 1 passed
* **Известные ограничения:** —

## DKP-BUG-003

**KL-006 (security): editing a protected PDF and saving removed its password**

* **Исполнитель:** Claude Code · **Приоритет:** CRITICAL · **Статус:** IMPLEMENTED
* **Описание:** Undo snapshots used tobytes() without ENCRYPT_KEEP, stripping encryption from the open document.
* **Зависимости:** —
* **Критерии приёмки:** Encryption preserved after edit, undo/redo and save
* **Компоненты:** `dkpreadeditor/doctab.py`, `dkpreadeditor/mainwindow.py`
* **Коммиты:** `7dee1a2`
* **Тесты:** `tests/test_pdf.py::test_edit_keeps_encryption_on_save`, `tests/test_pdf.py::test_optimized_copy_keeps_encryption`
* **Результаты проверки:** Level 1 passed
* **Известные ограничения:** —

## DKP-BUG-004

**KL-007 (security): 'Save protected copy' later encrypted the original**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** Protected and optimized copies are written from a separate snapshot instance.
* **Зависимости:** —
* **Критерии приёмки:** Original stays unencrypted after creating a protected copy
* **Компоненты:** `dkpreadeditor/mainwindow.py`
* **Коммиты:** `7dee1a2`
* **Тесты:** `tests/test_pdf.py::test_protected_copy_does_not_encrypt_original`
* **Результаты проверки:** Level 1 passed
* **Известные ограничения:** —

## DKP-BUG-005

**KL-001: RTL paragraph direction (w:bidi) lost in DOCX/ODT**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** UNDER_REVIEW
* **Описание:** Scheduled in DKP-DEV-001.11.
* **Зависимости:** `DKP-DEV-001`
* **Критерии приёмки:** strict xfail test passes and xfail removed
* **Компоненты:** `dkpreadeditor/officeio.py`
* **Коммиты:** —
* **Тесты:** `tests/test_io_rich.py::test_docx_rtl_paragraph_direction_preserved`, `tests/test_io_rich.py::test_rtl_direction_roundtrip`
* **Результаты проверки:** Level 1: strict xfail turned into regression test; 6 RTL roundtrips
* **Известные ограничения:** —

## DKP-BUG-006

**KL-002: Word OMML equations dropped on DOCX import (partially fixed)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** ACCEPTED
* **Описание:** Formulas shown as linear text, counted, user warned, overwrite of the source DOCX needs confirmation (D-040). Full OMML round-trip is a separate task.
* **Зависимости:** —
* **Критерии приёмки:** strict xfail test passes
* **Компоненты:** `dkpreadeditor/officeio.py`
* **Коммиты:** `0e4c67c2560fc9aa51d875ea26c124c4da205c11`
* **Тесты:** `tests/test_kl002_kl003.py`, `tests/test_io_rich.py::test_docx_omml_equation_text_kept`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** KL-002 accepted as documented limitation (S-13 §3); OMML round-trip editing — Document Studio backlog (MASTER_ROADMAP §6)

## DKP-BUG-007

**KL-003: BOM-less UTF-16 Cyrillic text not detected**

* **Исполнитель:** Claude Code · **Приоритет:** LOW · **Статус:** ACCEPTED
* **Описание:** BOM-less UTF-16 detected via C0 high bytes + strict decode + plausibility; manual encoding choice kept (D-040).
* **Зависимости:** —
* **Критерии приёмки:** strict xfail test passes
* **Компоненты:** `dkpreadeditor/officeio.py`
* **Коммиты:** `0e4c67c2560fc9aa51d875ea26c124c4da205c11`
* **Тесты:** `tests/test_kl002_kl003.py`, `tests/test_io_text.py::test_utf16le_without_bom_cyrillic_detected`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** —

## DKP-INFRA-001

**Test infrastructure and CI**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** pytest + pytest-qt, isolated profile, synthetic samples, GitHub Actions (Windows), failure annotations, constraints.txt.
* **Зависимости:** —
* **Критерии приёмки:** CI green
* **Компоненты:** `tests/`, `.github/workflows/tests.yml`, `tools/ci_annotate.py`, `constraints.txt`
* **Коммиты:** `391b7da`, `d11f4e0`, `bd646c4`, `5dd73fd`, `a6cb6e8`
* **Тесты:** `tests/`
* **Результаты проверки:** CI success on b4a6314
* **Известные ограничения:** CI runs Windows only (Linux after DKP-DEV-001.10)

## DKP-INFRA-002

**Stable / Development / Testing contours**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** tools/contours.py (stdlib only), .stable worktree, isolated dev profile, launchers.
* **Зависимости:** `DKP-INFRA-001`
* **Критерии приёмки:** Stable runs v1.4.1 independent of working copy
* **Компоненты:** `tools/contours.py`, `DKPReadEditor.bat`, `DKPReadEditor-dev.bat`, `tools/make_shortcut.ps1`
* **Коммиты:** `5bd98cd`, `c9c08d2`
* **Тесты:** `tests/test_contours.py`
* **Результаты проверки:** Level 1 passed; Stable smoke-run offscreen OK
* **Известные ограничения:** Stable and Development share .venv — KL-010

## DKP-INFRA-003

**Server-side protection of main on GitHub; optional gh authentication**

* **Исполнитель:** Founder · **Приоритет:** LOW · **Статус:** CLOSED
* **Описание:** main is not protected on GitHub (public API, 2026-12-01). Ready-to-import rulesets are in .github/rulesets/ (no bypass actors). Only the repository owner can import them (Settings > Rules > Rulesets > Import). Optional: 'gh auth login' for PR automation. Agents must not extract tokens.
* **Зависимости:** —
* **Критерии приёмки:** python tools/verify.py protection reports server protection configured
* **Компоненты:** `.github/rulesets/`
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** 2026-12-02: founder imported the rulesets (verify.py protection: main protected; rules deletion, non_fast_forward, pull_request, required_status_checks) and authorised gh (account anahronic) with standing permission for standard admin operations; no bypass of protection or checks
* **Известные ограничения:** —

## DKP-SEC-001

**Network and telemetry audit of 1.4**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** IMPLEMENTED
* **Описание:** All network access is user-initiated (Tectonic download with consent, Tectonic packages, optional TSA). No telemetry.
* **Зависимости:** —
* **Критерии приёмки:** Documented in ADR 0009 and SECURITY_MODEL.md
* **Компоненты:** `docs/SECURITY_MODEL.md`
* **Коммиты:** `bba78d0`, `5bd98cd`
* **Тесты:** —
* **Результаты проверки:** Code review (grep of network APIs)
* **Известные ограничения:** —

## DKP-DOC-001

**Multi-agent governance infrastructure**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** docs/governance, architecture/adr with full ADR template, research/reviews/handoffs, PROJECT_STATE.json with generated summaries, task IDs in commits.
* **Зависимости:** —
* **Критерии приёмки:** Governance amendment §4, §5, §8, §10, §11, §14 satisfied; Generated docs in sync (tests/test_project_state.py)
* **Компоненты:** `docs/governance/`, `docs/architecture/`, `PROJECT_STATE.json`, `tools/project_state.py`
* **Коммиты:** `ee0877a`, `985f44c`
* **Тесты:** `tests/test_project_state.py`
* **Результаты проверки:** Level 1: tests/test_project_state.py, tests/test_handoff_package.py; CI success on 985f44c
* **Известные ограничения:** —

## DKP-REL-001

**Release v1.4.1 (Stable)**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** Tag v1.4.1 on b4a6314; Stable worktree installed.
* **Зависимости:** `DKP-DEV-000`
* **Критерии приёмки:** Full test suite and CI green
* **Компоненты:** —
* **Коммиты:** `b4a6314`
* **Тесты:** `tests/`
* **Результаты проверки:** CI success; manual checklist not performed
* **Известные ограничения:** No GitHub Release object (gh not authenticated); Tagged before the master roadmap rule 'stable tags only after acceptance' (ADR-0011): Level 1 only, acceptance pending

## DKP-BUG-008

**KL-020: LaTeX preview rendered a closed PDF after tab close**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** UNDER_REVIEW
* **Описание:** Pre-existing in 1.4 (same class as KL-005). Found in Phase 1 as an intermittent teardown error of the slow LaTeX test; commit 0a9fb4a was pushed while that run showed '1 error' and its message omitted it.
* **Зависимости:** —
* **Критерии приёмки:** Deterministic regression test passes
* **Компоненты:** `dkpreadeditor/latextab.py`
* **Коммиты:** —
* **Тесты:** `tests/test_latex.py::test_closing_tab_with_preview_does_not_touch_closed_pdf`
* **Результаты проверки:** Level 1: test failed before the fix, passes after; LaTeX tests repeated 3x
* **Известные ограничения:** —

## DKP-DOC-002

**Integrate the architect's master roadmap v1.0**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** UNDER_REVIEW
* **Описание:** MASTER_ROADMAP_GPT.md committed verbatim; MASTER_ROADMAP.md becomes the working edition with reconciliation, Phase 1 detail and roadmap change history; PROJECT_STATE schema v2; root docs.
* **Зависимости:** —
* **Критерии приёмки:** No previously approved requirement lost; History and rationale recorded
* **Компоненты:** `MASTER_ROADMAP.md`, `MASTER_ROADMAP_GPT.md`, `PROJECT_STATE.json`
* **Коммиты:** `c3de3b6`
* **Тесты:** `tests/test_project_state.py`
* **Результаты проверки:** —
* **Известные ограничения:** —

## DKP-INFRA-004

**Backup and disaster recovery (master roadmap §8)**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** UNDER_REVIEW
* **Описание:** tools/backup.py (git bundle --all, SHA-256, manifest, uncommitted patch, verify, restore test), RECOVERY.md (disaster recovery, AI context recovery, contours). Schedule and storage location await founder decision (Q-003).
* **Зависимости:** —
* **Критерии приёмки:** Backup created and verified; Restore from bundle tested: fsck, refs match, tests pass
* **Компоненты:** `tools/backup.py`, `RECOVERY.md`
* **Коммиты:** —
* **Тесты:** `tests/test_backup.py`
* **Результаты проверки:** Level 1: tests/test_backup.py (5); real repository: backup of 38be3fa (5 refs), SHA-256 and bundle verified, clone into a new directory, git fsck --full OK, all refs match the manifest, fast test scope passed inside the restored copy
* **Известные ограничения:** Cloud/offline copies are the founder's responsibility; no automatic upload

## DKP-INFRA-005

**Test execution and publication integrity (coordinator ref: DKP-INFRA-001)**

* **Исполнитель:** Claude Code · **Приоритет:** CRITICAL · **Статус:** UNDER_REVIEW
* **Описание:** Exit codes of critical commands are preserved (pipefail / tools); a test run counts as passed only if pytest exit code is 0 and the report has no failures, errors or unexpected passes; publication to main only for verified commits (pre-push hook + tools/verify.py); push verified via exit code and remote ref; handoff packages built from a commit with content secret scanning. ID differs from the coordinator's DKP-INFRA-001 because that ID is already used (D-024).
* **Зависимости:** `DKP-INFRA-001`
* **Критерии приёмки:** An artificially failing test blocks the publication procedure (automated test); Push result verified by exit code and ls-remote; Rules in AGENTS.md and DEVELOPMENT_RULES.md
* **Компоненты:** `tools/verify.py`, `.githooks/pre-push`, `tools/secret_scan.py`, `tools/make_handoff_package.py`
* **Коммиты:** —
* **Тесты:** `tests/test_verify.py`, `tests/test_secret_scan.py`, `tests/test_handoff_package.py`
* **Результаты проверки:** Level 1: 11 integrity tests incl. artificially failing test blocking publication, masked-pipeline trap, hook blocking direct push to main/force push/stable tag without acceptance; whole-repo content scan clean
* **Известные ограничения:** Server-side branch protection needs gh auth (DKP-INFRA-003)

## DKP-DOC-003

**Specifications archive: originals of founder and coordinator tasks**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** UNDER_REVIEW
* **Описание:** docs/specifications/ is the canonical place for original specifications, additions, tasks and founder decisions (D-031). INDEX.md lists each document with ID, author, date, version, status, links and SHA-256. Root files moved with git mv; texts from dialogue saved verbatim.
* **Зависимости:** —
* **Критерии приёмки:** Every original indexed and unchanged (SHA-256); No duplicate copies; Links to old paths updated
* **Компоненты:** `docs/specifications/`
* **Коммиты:** —
* **Тесты:** `tests/test_specifications.py`
* **Результаты проверки:** —
* **Известные ограничения:** Founder's local untracked copy 'DKP OS z.ai.md' remains in the working copy root; identical to docs/specifications/DKP-RD-001_ZAI_TASK.md

## DKP-INFRA-006

**Main branch protection beyond local hooks**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** UNDER_REVIEW
* **Описание:** Coordinator requirement 2026-12-01 §5 (D-032): verify.py publish to main requires an acceptance file (ACCEPTED) besides full verification and CI; GitHub rulesets for main and release tags (.github/rulesets/); 'verify.py protection' checks server-side rules via the public API. Activation on GitHub requires the owner (DKP-INFRA-003).
* **Зависимости:** `DKP-INFRA-005`
* **Критерии приёмки:** Publishing to main without acceptance is rejected (test); Rulesets require PR + CI on Windows and Linux, forbid deletion and force push, no bypass
* **Компоненты:** `tools/verify.py`, `.github/rulesets/`
* **Коммиты:** —
* **Тесты:** `tests/test_verify.py`
* **Результаты проверки:** —
* **Известные ограничения:** Server rules are inactive until the owner imports them (DKP-INFRA-003)

## DKP-BUG-009

**QA-001-001: unsafe predictable temporary files (core/safefile.py)**

* **Исполнитель:** Claude Code · **Приоритет:** CRITICAL · **Статус:** ACCEPTED
* **Описание:** Independent audit finding (CRITICAL), docs/reviews/DKP-QA-001/FINDINGS.md; fix and evidence in RESPONSE.md.
* **Зависимости:** `DKP-QA-001`
* **Критерии приёмки:** Reproduced before the fix, fixed, regression test; Re-check by the auditor (DKP-QA-001 iteration 2)
* **Компоненты:** `dkpreadeditor/core/safefile.py`, `dkpreadeditor/core/project.py`, `dkpreadeditor/officeio.py`, `dkpreadeditor/digsig.py`, `dkpreadeditor/doctab.py`, `dkpreadeditor/studios/pdf/signing.py`
* **Коммиты:** `ebafce7eb60a27eee5d51add5b9910bf4d04f2c1`
* **Тесты:** `tests/core/test_qa001.py`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** —

## DKP-BUG-010

**QA-001-002: fail-open caller permissions**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Independent audit finding (HIGH), docs/reviews/DKP-QA-001/FINDINGS.md; fix and evidence in RESPONSE.md.
* **Зависимости:** `DKP-QA-001`
* **Критерии приёмки:** Reproduced before the fix, fixed, regression test; Re-check by the auditor (DKP-QA-001 iteration 2)
* **Компоненты:** `dkpreadeditor/core/commands.py`, `dkpreadeditor/shell/commands_ui.py`, `dkpreadeditor/shell/palette.py`
* **Коммиты:** `ebafce7eb60a27eee5d51add5b9910bf4d04f2c1`
* **Тесты:** `tests/core/test_qa001.py`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** —

## DKP-BUG-011

**QA-001-003: project manifest integrity not mandatory**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** ACCEPTED
* **Описание:** Independent audit finding (MEDIUM), docs/reviews/DKP-QA-001/FINDINGS.md; fix and evidence in RESPONSE.md.
* **Зависимости:** `DKP-QA-001`
* **Критерии приёмки:** Reproduced before the fix, fixed, regression test; Re-check by the auditor (DKP-QA-001 iteration 2)
* **Компоненты:** `dkpreadeditor/core/project.py`
* **Коммиты:** `7662639994e67657c9f48afc81c5ae56e0b20180`
* **Тесты:** `tests/core/test_qa001.py`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** —

## DKP-BUG-012

**QA-001-004: NaN/Infinity accepted by the schema validator**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** ACCEPTED
* **Описание:** Independent audit finding (MEDIUM), docs/reviews/DKP-QA-001/FINDINGS.md; fix and evidence in RESPONSE.md.
* **Зависимости:** `DKP-QA-001`
* **Критерии приёмки:** Reproduced before the fix, fixed, regression test; Re-check by the auditor (DKP-QA-001 iteration 2)
* **Компоненты:** `dkpreadeditor/core/schema.py`
* **Коммиты:** `7662639994e67657c9f48afc81c5ae56e0b20180`
* **Тесты:** `tests/core/test_qa001.py`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** —

## DKP-BUG-013

**QA-001-005: shared mutable defaults and mutable command contracts**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** ACCEPTED
* **Описание:** Independent audit finding (MEDIUM), docs/reviews/DKP-QA-001/FINDINGS.md; fix and evidence in RESPONSE.md.
* **Зависимости:** `DKP-QA-001`
* **Критерии приёмки:** Reproduced before the fix, fixed, regression test; Re-check by the auditor (DKP-QA-001 iteration 2)
* **Компоненты:** `dkpreadeditor/core/schema.py`, `dkpreadeditor/core/commands.py`, `dkpreadeditor/core/permissions.py`
* **Коммиты:** `7662639994e67657c9f48afc81c5ae56e0b20180`
* **Тесты:** `tests/core/test_qa001.py`
* **Результаты проверки:** Coordinator reviewed RESPONSE.md (S-13 §3); final check docs/acceptance/PHASE_1_ACCEPTANCE.md
* **Известные ограничения:** —

## DKP-QA-002

**Claude Code verification of research archive DKP-RD-001-R2 (Windows)**

* **Исполнитель:** Claude Code · **Приоритет:** MEDIUM · **Статус:** IMPLEMENTED
* **Описание:** S-11 §5: static archive checks, code review before execution, isolated Windows run of the Prototype E v3 suite, RD-R2-001..006; result docs/research/DKP-RD-001/CLAUDE_R2_VERIFICATION.md. Lower priority than candidate fixes (S-12 §10).
* **Зависимости:** `DKP-RD-001`
* **Критерии приёмки:** CLAUDE_R2_VERIFICATION.md with hashes, runs, RD-R2 checks, recommendations
* **Компоненты:** `docs/research/DKP-RD-001/`
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** CLAUDE_R2_VERIFICATION.md: Windows 53/72 (native), 65/72 (PYTHONUTF8=1 experiment); RD-R2-001/002/003/005/006 confirmed, RD-R2-004 no leftovers; CR2-001..008
* **Известные ограничения:** Main DKP OS code is not changed by this task

## DKP-BUG-014

**Autosave overwrote a DOCX with Word formulas (OMML) without confirmation**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Found in the Phase 1 final check (S-13 §3, KL-002 condition). Autosave (on by default, every 5 s) called TextDocTab._write directly, bypassing the confirmation in TextDocTab.save: one keystroke in a DOCX with formulas replaced them with linear text in the original file. Fix: autosave skips documents with OMML formulas (the banner says so); explicit Save asks; after Save As into a new file autosave works.
* **Зависимости:** `DKP-BUG-006`
* **Критерии приёмки:** Reproduced before the fix (autosave_tab returned True and rewrote the file); Regression test
* **Компоненты:** `dkpreadeditor/mainwindow.py`, `dkpreadeditor/texttab.py`
* **Коммиты:** `1b4209e93ad301487ac774c1c4594860a8ccedb4`
* **Тесты:** `tests/test_kl002_kl003.py::test_kl002_autosave_never_overwrites_formulas`
* **Результаты проверки:** Level 1: verify.py full on 1b4209e passed; CI Windows+Linux success; Accepted: founder + coordinator, S-14 (docs/specifications/2026-12-02_PHASE-1-FINAL-ACCEPTANCE.md), D-048
* **Известные ограничения:** —

## DKP-ARCH-002

**Preliminary architectural alignment of DKP-CE and DKP-ACE with DKP-OS**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Coordinator task S-18. Static analysis of the DKP-CE v0.1.0 implementation from Z.ai (untrusted code, not executed or installed) and of the DKP-CE and DKP-ACE roadmaps against MASTER_ROADMAP and the DKP-OS code. Contracts for 17 core services with contract test IDs; integration matrix; CE and ACE integration plans; roadmap changes A/B/C; requirements for Z.ai. Nothing integrated; MASTER_ROADMAP unchanged until the coordinator decides (D-058).
* **Зависимости:** `DKP-DEV-002`
* **Критерии приёмки:** Seven documents of S-18 §5 in docs/architecture/integration/; Each significant contract has a verifiable compatibility criterion and a future contract test ID; DKP-OS remains fully functional without DKP-CE and DKP-ACE; Coordinator decision on ROADMAP_ADJUSTMENTS (A1-A9)
* **Компоненты:** `docs/architecture/integration/DKP_CE_ARCHITECTURE_REVIEW.md`, `docs/architecture/integration/DKP_CORE_CONTRACTS.md`, `docs/architecture/integration/DKP_INTEGRATION_MATRIX.md`, `docs/architecture/integration/DKP_CE_INTEGRATION_PLAN.md`, `docs/architecture/integration/DKP_ACE_INTEGRATION_PLAN.md`, `docs/architecture/integration/ROADMAP_ADJUSTMENTS.md`, `docs/architecture/integration/ZAI_COMPATIBILITY_REQUIREMENTS.md`
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** Static analysis only (S-18 §1). S-19 (D-061): HostServices and 2M approved. S-21 (D-062): D1-D6 approved (D4 with the coordinator's correction, applied to all documents), HostServices and the 17-service split approved as the basis; contracts not frozen until contract tests pass. Accepted: coordinator, S-21
* **Известные ограничения:** Contract tests CT-* are specified, not implemented (category A after approval); DKP-CE archive was not executed; runtime findings require the isolated check CE-I2

## DKP-ARCH-003

**DKP-CE v0.2.0: updated architectural analysis, source artifact and open issues**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** ACCEPTED
* **Описание:** Coordinator decision S-19. Static diff analysis of DKP-CE v0.2.0 against v0.1.0 and its impact on HostServices, core contracts, integration matrix and plan, security model, skill exchange and Community Hub; v0.2.0 fixed as an immutable artifact outside the working copy; register of open issues (CE-F01..F24, coordinator audit notes, CLAUDE_PENDING_TASKS). CE work is transferred to Claude; integration after the main roadmap and the owner's decision.
* **Зависимости:** `DKP-ARCH-002`
* **Критерии приёмки:** Changes v0.1.0 -> v0.2.0 analysed without repeating the full review; All earlier security findings stay open until a test confirms the fix; Archive, documentation, checksum and open issue list stored separately from DKP-OS source code; Coordinator review
* **Компоненты:** `docs/architecture/integration/DKP_CE_V020_DELTA_REVIEW.md`, `docs/architecture/integration/DKP_CE_SOURCE_ARTIFACTS.md`, `docs/architecture/integration/DKP_CE_OPEN_ISSUES.md`, `docs/architecture/integration/DKP_CORE_CONTRACTS.md`, `docs/architecture/integration/DKP_INTEGRATION_MATRIX.md`, `docs/architecture/integration/DKP_CE_INTEGRATION_PLAN.md`, `docs/specifications/2026-12-02_DKP-CE_v0.2.0_CLAUDE_PENDING_TASKS.md`
* **Коммиты:** —
* **Тесты:** —
* **Результаты проверки:** Static analysis only. S-21: package DKP-ARCH-003.zip verified by the coordinator (14 files match FILE_MANIFEST.json); artifact v0.2.0 stays frozen; CE-F01..F24 kept in the open issue register. Accepted: coordinator, S-21
* **Известные ограничения:** PostgreSQL and Dockerfile.hub not verified: requires the isolated check CE-I2

## DKP-BUG-015

**A module could claim a DKP OS data namespace (modules, signing, sandbox, deps)**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** Found in the extended Gate 2 evidence review. HOST_NAMESPACES listed only part of the namespaces the core uses: a manifest with namespaces.data = modules, signing, sandbox or deps passed check_manifest, and the module's storage port pointed at the host directory (module state with grants, trusted publishers, sandbox sessions, dependency records). An untrusted module could grant itself permissions at the next start. Fix: every namespace the core opens is reserved; a static test compares HOST_NAMESPACES with data_dir() calls of the core.
* **Зависимости:** `DKP-DEV-002`
* **Критерии приёмки:** Manifests claiming a core namespace are rejected; Static test: every data_dir literal of the core is reserved; Host namespaces cannot be erased through StorageService.erase
* **Компоненты:** `dkpreadeditor/core/storage.py`
* **Коммиты:** `d6ed764d458a641cfeca1e052f5d4f01700d3f8b`
* **Тесты:** `tests/contracts/test_ct_storage.py::test_every_core_namespace_is_reserved_for_the_host`, `tests/contracts/test_ct_host.py::test_bad_manifests_are_rejected`
* **Результаты проверки:** Level 1: verify.py full on d6ed764 passed (1591 passed, 9 skipped PLATFORM); published; CI Windows+Linux
* **Известные ограничения:** —

## DKP-BUG-016

**Agent approval request could hang: the bridge missed the incoming-connection notification**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** IMPLEMENTED
* **Описание:** Root cause of the Linux CI timeout on b172fa7 (test_unsaved_editor_changes_block_auto_approval) and of the full-suite failure of test_ws05 on Windows: the MCP approval server connected to the ApprovalBridge port (accepted by the OS), but Qt never emitted QTcpServer.newConnection, and the bridge's own QTimer did not fire either, so the request never reached the agent panel and the turn waited until stopped. Found with diagnostics (panel state, journal) and bridge traces in suite order; the failure is sensitive to Qt event-loop state (extra probes made it pass). Why Qt stopped delivering these notifications is not established. Fix: the bridge accepts and reads connections in its own thread (select) and hands complete requests to the GUI through a queued signal; Qt socket notifiers and timers are no longer involved.
* **Зависимости:** `DKP-DEV-002`
* **Критерии приёмки:** Approval request reaches the panel even if the Qt connection notification is lost; Agent safety test repeat series (S-28 §5) on Windows and Linux
* **Компоненты:** `dkpreadeditor/agents/bridge.py`
* **Коммиты:** `4202ee599982baad2458e9b193aef1d675c3591d`
* **Тесты:** `tests/test_agents.py::test_bridge_does_not_depend_on_a_single_socket_notification`, `tests/test_devspace.py::test_ws05_two_projects_do_not_share_terminal_git_agent_or_tab`
* **Результаты проверки:** regression test (requests arrive while the event loop excludes socket notifiers) fails with the previous bridge and passes; suite-order reproduction (tests/contracts, core, scenarios, test_[a-d]*) failed 5 of 5 times before and passes after
* **Известные ограничения:** Root cause inside the Qt socket notification is not established

## DKP-DEV-011

**Unified product integration and stabilization (coordinator's DKP-DEV-003, S-30)**

* **Исполнитель:** Claude Code · **Приоритет:** HIGH · **Статус:** UNDER_REVIEW
* **Описание:** S-30/S-31: one working DKP-OS application with Code Studio, DKP-ACE services, DKP-CE, DKP Court, Graphics Studio and Audio Studio; stages A..H; unified gates U01..U26; Gate 2R (GS-01..10) closes inside stage C; release candidate 1.6.0-rc.1 only if all mandatory software gates pass; final report docs/acceptance/DKP-DEV-011_FINAL_REPORT.txt. Local code agent stays frozen.
* **Зависимости:** `DKP-DEV-002`
* **Критерии приёмки:** S-30 §9.1 U01..U26; S-28 Gate 2R (WS, AI, GS); Audio DEV-001..007 AT/AS criteria
* **Компоненты:** `modules/dkp-graphics`, `tools/vendor_import.py`, `modules/dkp-as`, `requirements-audio.txt`, `dkpreadeditor/shell/audio_panel.py`, `dkpreadeditor/core/audio_broker.py`, `dkpreadeditor/native/audio_broker`
* **Коммиты:** —
* **Тесты:** `modules/dkp-graphics/dkpgraphics_tests`, `tests/test_graphics_studio.py`, `tests/test_vendor_import.py`, `modules/dkp-as/dkpas_tests`, `tests/test_audio_studio.py`, `tests/test_audio_panel.py`, `tests/test_audio_plugins_sandbox.py`, `tests/test_audio_live.py`, `tests/test_audio_broker.py`, `tests/test_audio_panel_dpi.py`, `tests/test_audio_broker_tamper.py`, `tests/test_safefile_inside.py`, `tests/test_module_error_codes.py`, `tests/test_audio_service_sweep.py`, `tests/test_audit2_dkp.py`, `tests/test_audio_physical.py`
* **Результаты проверки:** —
* **Известные ограничения:** —

| Подзадача | Название | Статус |
|-----------|----------|--------|
| `DKP-DEV-011.01` | Stage A: Supplier archives, provenance, backup | IMPLEMENTED |
| `DKP-DEV-011.02` | Stage B: Targeted check of Phase 2/2R (IDE, external models, Git trust, BUG-015, Court key, backups) | IMPLEMENTED |
| `DKP-DEV-011.03` | Stage C: Graphics Studio GS-01..10, Gate 2R checkpoint | IMPLEMENTED |
| `DKP-DEV-011.04` | Stage D: Audio Studio AS8R-01..09 (P0), D10..D13 | IMPLEMENTED |
| `DKP-DEV-011.05` | Stage E: Targeted stabilization of ACE, CE, Court and earlier modules | IMPLEMENTED |
| `DKP-DEV-011.06` | Stage F: Unified product shell | IMPLEMENTED |
| `DKP-DEV-011.07` | Stage G: Final verification and self red-team | IMPLEMENTED |
| `DKP-DEV-011.08` | Stage H: Release candidate 1.6.0-rc.1, PR, final TXT report | UNDER_REVIEW |
| `DKP-DEV-011.09` | R1 (coordinator decision DKP-DEV-011-R1): Audio Studio completed — stages A..G, audit, rc | UNDER_REVIEW |
