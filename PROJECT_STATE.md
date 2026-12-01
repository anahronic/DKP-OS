<!-- Сгенерировано из PROJECT_STATE.json командой `python tools/project_state.py render`. Не редактировать вручную. -->

# Состояние проекта DKP OS

**Обновлено:** 2026-12-01 · **Версия:** 1.5.0rc2 · **Стабильный тег:** `v1.4.1` (b4a6314, 2026-11-30) — Level 1 only; Level 2/3 and founder acceptance pending (ADR-0011)

**Текущий этап:** Phase 1 — Universal Foundation — задача `DKP-DEV-001`, ветка `phase-1-foundation`.
Предыдущий: `DKP-DEV-000` — **UNDER_REVIEW** (передача: [docs/handoffs/DKP-DEV-000_HANDOFF.md](docs/handoffs/DKP-DEV-000_HANDOFF.md)).

**Следующее действие:** Await DKP-QA-001 re-check of v1.5.0-rc.2 (09df3f4, package DKP-QA-001-R1.zip) and DKP-ARCH-001. Founder: import .github/rulesets (docs/acceptance/MAIN_BRANCH_PROTECTION.md), paste PR #1 description, manual checklist docs/acceptance/MANUAL_ACCEPTANCE_CHECKLIST.md, Q-004 proposal. No merge into main, no stable tag, no Phase 2/3 without founder approval.

**Baseline:** `919c38a924e8522b1c3af16be878c2cddff850f1` · **Последний проверенный коммит:** `09df3f46eed63f52fcd9089484a565a720675f53`

Миссия — [MANIFESTO.md](MANIFESTO.md). Долгосрочный план — [MASTER_ROADMAP_GPT.md](docs/specifications/MASTER_ROADMAP_GPT.md) v1.0; рабочая редакция — [MASTER_ROADMAP.md](MASTER_ROADMAP.md) v1.4. Все задачи — [docs/governance/TASK_REGISTRY.md](docs/governance/TASK_REGISTRY.md). Восстановление — [RECOVERY.md](RECOVERY.md). Источник данных — `PROJECT_STATE.json`.

## Последний прогон тестов

* Локально (2026-12-01, коммит `09df3f46eed63f52fcd9089484a565a720675f53`, Windows 10 22H2, Python 3.12.10, PySide6 6.11.2, PyMuPDF 1.28.2 (local, full scope incl. network)): всего **455**, прошло **450**, упало **0**, xfail **0**, пропущено **5**.
* CI: `success` на `09df3f4` (windows-latest + ubuntu-latest, not network).

## Активные задачи

| ID | Задача | Исполнитель | Приоритет | Статус |
|----|--------|-------------|-----------|--------|
| `DKP-DEV-000` | Phase 0 — Architecture & Audit | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-DEV-001` | Phase 1 — Universal Foundation | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-DEV-002` | Phase 2 — Code Studio and AI Hub | Claude Code | HIGH | **BLOCKED** |
| `DKP-DEV-003` | Phase 3 — Universal Media Reader | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-004` | Phase 4 — Professional Audio and Video (4A-4D) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-005` | Phase 5 — Graphics and Animation (5A-5C) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-006` | Phase 6 — 3D, Engineering, Science, Data/Office, Web/System (6A-6E) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-007` | Phase 7 — Unified Automation and Extensibility | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-008` | Phase 8 — Universal Runtime and Compatibility | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-009` | Phase 9 — DKP OS distribution (Linux-based) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-010` | Phase 10 — Professional Feature Parity (continuous) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-ARCH-001` | Architectural evaluation of Phase 0, Phase 1 and DKP-RD-001 | ChatGPT | HIGH | **ASSIGNED** |
| `DKP-QA-001` | Independent audit of Phase 1 | ChatGPT | HIGH | **IN_PROGRESS** |
| `DKP-LIC-001` | Project license: AGPL-3.0-or-later | Claude Code | CRITICAL | **UNDER_REVIEW** |
| `DKP-BUG-001` | KL-004: password-protected PDF could not be opened (infinite prompt) | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-002` | KL-005: timers accessed a closed PDF after tab close | Claude Code | MEDIUM | **IMPLEMENTED** |
| `DKP-BUG-003` | KL-006 (security): editing a protected PDF and saving removed its password | Claude Code | CRITICAL | **IMPLEMENTED** |
| `DKP-BUG-004` | KL-007 (security): 'Save protected copy' later encrypted the original | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-005` | KL-001: RTL paragraph direction (w:bidi) lost in DOCX/ODT | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-BUG-006` | KL-002: Word OMML equations dropped on DOCX import (partially fixed) | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-BUG-007` | KL-003: BOM-less UTF-16 Cyrillic text not detected | Claude Code | LOW | **UNDER_REVIEW** |
| `DKP-INFRA-001` | Test infrastructure and CI | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-INFRA-002` | Stable / Development / Testing contours | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-INFRA-003` | Server-side protection of main on GitHub; optional gh authentication | Founder | LOW | **BLOCKED** |
| `DKP-SEC-001` | Network and telemetry audit of 1.4 | Claude Code | MEDIUM | **IMPLEMENTED** |
| `DKP-DOC-001` | Multi-agent governance infrastructure | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-REL-001` | Release v1.4.1 (Stable) | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-008` | KL-020: LaTeX preview rendered a closed PDF after tab close | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-DOC-002` | Integrate the architect's master roadmap v1.0 | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-INFRA-004` | Backup and disaster recovery (master roadmap §8) | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-INFRA-005` | Test execution and publication integrity (coordinator ref: DKP-INFRA-001) | Claude Code | CRITICAL | **UNDER_REVIEW** |
| `DKP-DOC-003` | Specifications archive: originals of founder and coordinator tasks | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-INFRA-006` | Main branch protection beyond local hooks | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-BUG-009` | QA-001-001: unsafe predictable temporary files (core/safefile.py) | Claude Code | CRITICAL | **UNDER_REVIEW** |
| `DKP-BUG-010` | QA-001-002: fail-open caller permissions | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-BUG-011` | QA-001-003: project manifest integrity not mandatory | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-BUG-012` | QA-001-004: NaN/Infinity accepted by the schema validator | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-BUG-013` | QA-001-005: shared mutable defaults and mutable command contracts | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-QA-002` | Claude Code verification of research archive DKP-RD-001-R2 (Windows) | Claude Code | MEDIUM | **IMPLEMENTED** |

### Подзадачи `DKP-DEV-001`

| ID | Подзадача | Статус |
|----|-----------|--------|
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

## Блокирующие проблемы

* **BLK-002** — Phase 2 requires founder approval after DKP-QA-001 and DKP-ARCH-001 (ждёт: founder; задача `DKP-DEV-002`)

## Непринятые ADR и открытые вопросы

* **Q-004** — ADR-0006 proposals not covered by the license decision: documentation license (CC BY-SA 4.0), contributions under DCO, trademark policy for 'DKP OS' / 'Dikenocracy' → решает: founder ([docs/architecture/adr/0006-project-license.md](docs/architecture/adr/0006-project-license.md))

## Передачи результатов (handoff)

* `DKP-DEV-000` — [docs/handoffs/DKP-DEV-000_HANDOFF.md](docs/handoffs/DKP-DEV-000_HANDOFF.md), проверенный коммит `985f44cd0e`; пакет: dist/DKP-DEV-000.zip (local, not in git)
* `DKP-DEV-001` — [docs/handoffs/DKP-DEV-001_HANDOFF.md](docs/handoffs/DKP-DEV-001_HANDOFF.md), проверенный коммит `3e22995b4f`; пакет: dist/DKP-DEV-001.zip and dist/DKP-QA-001.zip (local, not in git; built from the handoff commit)
* `DKP-QA-001 iteration 1 response (R1)` — [docs/reviews/DKP-QA-001/HANDOFF.md](docs/reviews/DKP-QA-001/HANDOFF.md), проверенный коммит `09df3f46ee`; пакет: dist/DKP-QA-001-R1.zip (local, not in git; built from the handoff commit)
* `DKP-PRE-PHASE-2` — [docs/handoffs/DKP-PRE-PHASE-2_HANDOFF.md](docs/handoffs/DKP-PRE-PHASE-2_HANDOFF.md), проверенный коммит `09df3f46ee`; пакет: dist/DKP-PRE-PHASE-2.zip (local, not in git)

## Ожидаемые результаты исследований

* `DKP-RD-001` (Z.ai): DKP-RD-001.zip (REPORT, ENGINE_REGISTRY, ENGINE_INTEGRATION_MATRIX.csv, ENGINE_ADAPTER_PROPOSAL, LICENSE_COMPATIBILITY, ENGINE_PROTOTYPES/, RECOMMENDATIONS, HANDOFF). Приём: [docs/research/DKP-RD-001/README.md](docs/research/DKP-RD-001/README.md)

## Контрольные точки

| ID | Контрольная точка | Критерий | Статус |
|----|-------------------|----------|--------|
| M-0 | Phase 0 handed off to coordinator | DKP-DEV-000 handoff + audit package published | IMPLEMENTED |
| M-1 | Phase 1 core: events, commands, formats, handlers, tab protocol (DKP-DEV-001.01–.05) | all tests green, open_path uses handler registry | UNDER_REVIEW |
| M-2 | Phase 1 complete: release candidate v1.5.0-rc.1, DKP-QA-001 package (stable v1.5.0 after acceptance) | MASTER_ROADMAP Phase 1 criteria | UNDER_REVIEW |
| M-3 | Independent audit DKP-QA-001 and architectural acceptance DKP-ARCH-001 | no open CRITICAL/HIGH findings | ASSIGNED |
| M-4 | Founder approval of Phase 2 | M-3 done | BLOCKED |

## Контуры

| Контур | Где | Запуск |
|--------|-----|--------|
| Stable | .stable/ (git worktree, v1.4.1) | DKPReadEditor.bat, DKPReadEditor.lnk |
| Development | working copy, profile .dkp-profile/dev | DKPReadEditor-dev.bat / tools/contours.py dev-run |
| Testing | pytest, temporary profile | tools/contours.py test |

## Phase 2 и далее

Не начинать без отдельного разрешения основателя, после DKP-QA-001 и DKP-ARCH-001 (ADR-0011).
