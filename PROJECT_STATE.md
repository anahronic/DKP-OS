<!-- Сгенерировано из PROJECT_STATE.json командой `python tools/project_state.py render`. Не редактировать вручную. -->

# Состояние проекта DKP OS

**Обновлено:** 2026-12-10 · **Версия:** 1.5.0 · **Стабильный тег:** `v1.5.0` (e2c9c29, 2026-12-02) — Phase 1 ACCEPTED by the founder and the coordinator (S-14, D-048); docs/acceptance/PHASE_1_ACCEPTANCE.md

**Текущий этап:** Phase 2 — Code Studio and AI Hub — задача `DKP-DEV-002`, ветка `phase-2-code-studio`.
Предыдущий: `DKP-DEV-001` — **ACCEPTED** (передача: [docs/acceptance/PHASE_1_ACCEPTANCE.md](docs/acceptance/PHASE_1_ACCEPTANCE.md)).

**Следующее действие:** Gate 2 ACCEPTED (S-25 scope, b7543a4). Pre-release stage 2R (S-28): 2R-B workspace and 2R-C external models with frozen local code agent IMPLEMENTED; DKP-BUG-016 approval bridge fixed (repeat series 20/20 Windows and Linux); backup holds no key files, Court never hides a lost key. Gate 2R summary docs/acceptance/RELEASE_1_6_GATE2R.md (verified code d34fe4a) — NOT closed: 2R-D DKP Graphics Studio BLOCKED (BLK-GS-001: owner's file 855d513d... or decision on 50e0ee20...; audit docs/architecture/integration/DKP_GS_AUDIT_2R.md). AI-12 real API test NOT_RUN (owner's key). After the owner's decision: GS integration -> Gate 2R -> 1.6.0-rc.1 -> PR to main after approval. Stable 1.5.0, main and tags unchanged; Phase 3 not started.

**Baseline:** `919c38a924e8522b1c3af16be878c2cddff850f1` · **Последний проверенный коммит:** `e2c9c29acc99c19d9fefea7c12a2b021f70ed2c4`

Миссия — [MANIFESTO.md](MANIFESTO.md). Долгосрочный план — [MASTER_ROADMAP_GPT.md](docs/specifications/MASTER_ROADMAP_GPT.md) v1.0; рабочая редакция — [MASTER_ROADMAP.md](MASTER_ROADMAP.md) v1.13. Все задачи — [docs/governance/TASK_REGISTRY.md](docs/governance/TASK_REGISTRY.md). Восстановление — [RECOVERY.md](RECOVERY.md). Источник данных — `PROJECT_STATE.json`.

## Последний прогон тестов

* Локально (2026-12-02, коммит `e2c9c29acc99c19d9fefea7c12a2b021f70ed2c4`, Windows 10 22H2, Python 3.12.10, PySide6 6.11.2, PyMuPDF 1.28.2 (local, full scope incl. network)): всего **457**, прошло **452**, упало **0**, xfail **0**, пропущено **5**.
* CI: `success` на `e2c9c29` (windows-latest + ubuntu-latest, not network).

## Активные задачи

| ID | Задача | Исполнитель | Приоритет | Статус |
|----|--------|-------------|-----------|--------|
| `DKP-DEV-002` | Phase 2 — Code Studio and AI Hub | Claude Code | HIGH | **IN_PROGRESS** |
| `DKP-DEV-003` | Phase 3 — Universal Media Reader | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-004` | Phase 4 — Professional Audio and Video (4A-4D) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-005` | Phase 5 — Graphics and Animation (5A-5C) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-006` | Phase 6 — 3D, Engineering, Science, Data/Office, Web/System (6A-6E) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-007` | Phase 7 — Unified Automation and Extensibility | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-008` | Phase 8 — Universal Runtime and Compatibility | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-009` | Phase 9 — DKP OS distribution (Linux-based) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-DEV-010` | Phase 10 — Professional Feature Parity (continuous) | Claude Code | MEDIUM | **PROPOSED** |
| `DKP-LIC-001` | Project license: AGPL-3.0-or-later | Claude Code | CRITICAL | **UNDER_REVIEW** |
| `DKP-BUG-001` | KL-004: password-protected PDF could not be opened (infinite prompt) | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-002` | KL-005: timers accessed a closed PDF after tab close | Claude Code | MEDIUM | **IMPLEMENTED** |
| `DKP-BUG-003` | KL-006 (security): editing a protected PDF and saving removed its password | Claude Code | CRITICAL | **IMPLEMENTED** |
| `DKP-BUG-004` | KL-007 (security): 'Save protected copy' later encrypted the original | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-005` | KL-001: RTL paragraph direction (w:bidi) lost in DOCX/ODT | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-INFRA-001` | Test infrastructure and CI | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-INFRA-002` | Stable / Development / Testing contours | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-SEC-001` | Network and telemetry audit of 1.4 | Claude Code | MEDIUM | **IMPLEMENTED** |
| `DKP-DOC-001` | Multi-agent governance infrastructure | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-REL-001` | Release v1.4.1 (Stable) | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-008` | KL-020: LaTeX preview rendered a closed PDF after tab close | Claude Code | MEDIUM | **UNDER_REVIEW** |
| `DKP-DOC-002` | Integrate the architect's master roadmap v1.0 | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-INFRA-004` | Backup and disaster recovery (master roadmap §8) | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-INFRA-005` | Test execution and publication integrity (coordinator ref: DKP-INFRA-001) | Claude Code | CRITICAL | **UNDER_REVIEW** |
| `DKP-DOC-003` | Specifications archive: originals of founder and coordinator tasks | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-INFRA-006` | Main branch protection beyond local hooks | Claude Code | HIGH | **UNDER_REVIEW** |
| `DKP-QA-002` | Claude Code verification of research archive DKP-RD-001-R2 (Windows) | Claude Code | MEDIUM | **IMPLEMENTED** |
| `DKP-BUG-015` | A module could claim a DKP OS data namespace (modules, signing, sandbox, deps) | Claude Code | HIGH | **IMPLEMENTED** |
| `DKP-BUG-016` | Agent approval request could hang: the bridge missed the incoming-connection notification | Claude Code | HIGH | **IMPLEMENTED** |

### Подзадачи `DKP-DEV-002`

| ID | Подзадача | Статус |
|----|-----------|--------|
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
| `DKP-DEV-002.23` | 2R-D DKP Graphics Studio provenance, completion and integration | BLOCKED |
| `DKP-DEV-002.24` | 2R-E End-to-end check, agent safety repeat series, Gate 2R, release candidate | IN_PROGRESS |

## Блокирующие проблемы

* **BLK-GS-001** — DKP Graphics Studio v0.1.1: the archive with SHA-256 855d513d9a53c342977aaa47e8cae611a7d1f4e50dd06865031e9502edb78249 (S-26, coordinator's preliminary acceptance) is not in the artifact store or the founder's folder; only 50e0ee20935f99c7cbaad98b53343f97954108c612f346381ceecaa90abee295 (5 327 765 bytes, matches the supplier's checksum file). Audit, build and tests are repeated on it in a separate working copy; it is not imported as accepted until the provenance is confirmed. Audit of 50e0ee20...: core dump in the archive, pickle in project files, 44 of 148 supplier tests fail on Windows (docs/architecture/integration/DKP_GS_AUDIT_2R.md) (ждёт: owner: the file with SHA-256 855d513d... or confirmation that the 50e0ee20... copy is the accepted one; задача `DKP-DEV-002`)

## Непринятые ADR и открытые вопросы

* **Q-004** — ADR-0006 proposals not covered by the license decision: documentation license (CC BY-SA 4.0), contributions under DCO, trademark policy for 'DKP OS' / 'Dikenocracy' → решает: founder ([docs/architecture/adr/0006-project-license.md](docs/architecture/adr/0006-project-license.md))

## Передачи результатов (handoff)

* `DKP-DEV-000` — [docs/handoffs/DKP-DEV-000_HANDOFF.md](docs/handoffs/DKP-DEV-000_HANDOFF.md), проверенный коммит `985f44cd0e`; пакет: dist/DKP-DEV-000.zip (local, not in git)
* `DKP-DEV-001` — [docs/handoffs/DKP-DEV-001_HANDOFF.md](docs/handoffs/DKP-DEV-001_HANDOFF.md), проверенный коммит `3e22995b4f`; пакет: dist/DKP-DEV-001.zip and dist/DKP-QA-001.zip (local, not in git; built from the handoff commit)
* `DKP-QA-001 iteration 1 response (R1)` — [docs/reviews/DKP-QA-001/HANDOFF.md](docs/reviews/DKP-QA-001/HANDOFF.md), проверенный коммит `09df3f46ee`; пакет: dist/DKP-QA-001-R1.zip (local, not in git; built from the handoff commit)
* `DKP-PRE-PHASE-2` — [docs/handoffs/DKP-PRE-PHASE-2_HANDOFF.md](docs/handoffs/DKP-PRE-PHASE-2_HANDOFF.md), проверенный коммит `09df3f46ee`; пакет: dist/DKP-PRE-PHASE-2.zip (local, not in git)
* `Release v1.5.0` — [docs/acceptance/PHASE_1_ACCEPTANCE.md](docs/acceptance/PHASE_1_ACCEPTANCE.md), проверенный коммит `e2c9c29acc`; пакет: https://github.com/anahronic/DKP-OS/releases/tag/v1.5.0
* `DKP-DEV-002` — [docs/handoffs/DKP-DEV-002_HANDOFF.md](docs/handoffs/DKP-DEV-002_HANDOFF.md), проверенный коммит `858d6a5772`; пакет: dist/DKP-DEV-002.zip, dist/DKP-QA-002-R1*.zip, dist/DKP-QA-002-R1.bundle, dist/DKP-QA-002-R1-fixes.diff, dist/DKP-CONTRACTS-1.1.zip (local, not in git)

## Ожидаемые результаты исследований

* `DKP-RD-001` (Z.ai): DKP-RD-001.zip (REPORT, ENGINE_REGISTRY, ENGINE_INTEGRATION_MATRIX.csv, ENGINE_ADAPTER_PROPOSAL, LICENSE_COMPATIBILITY, ENGINE_PROTOTYPES/, RECOMMENDATIONS, HANDOFF). Приём: [docs/research/DKP-RD-001/README.md](docs/research/DKP-RD-001/README.md)

## Контрольные точки

| ID | Контрольная точка | Критерий | Статус |
|----|-------------------|----------|--------|
| M-0 | Phase 0 handed off to coordinator | DKP-DEV-000 handoff + audit package published | IMPLEMENTED |
| M-1 | Phase 1 core: events, commands, formats, handlers, tab protocol (DKP-DEV-001.01–.05) | all tests green, open_path uses handler registry | ACCEPTED |
| M-2 | Phase 1 complete: release v1.5.0 (rc.1 -> rc.2 -> 1.5.0) | MASTER_ROADMAP Phase 1 criteria | ACCEPTED |
| M-3 | Independent audit DKP-QA-001 and architectural acceptance DKP-ARCH-001 | no open CRITICAL/HIGH findings — final check docs/acceptance/PHASE_1_ACCEPTANCE.md | CLOSED |
| M-4 | Founder final approval of Phase 1 (merge PR #1) and start of Phase 2 | founder approved Phase 1 and Phase 2 (S-14) | CLOSED |
| M-5 | Extended Phase 2: Gate 2 in the S-25 scope | accepted by the coordinator for b7543a4 (S-28 §0, D-087): docs/acceptance/PHASE_2_EXTENDED_GATE2.md; owner confirmation of merge and release still required | ACCEPTED |
| M-6 | Pre-release stage 2R and Gate 2R, release candidate 1.6.0-rc.1 | S-28 §5: WS-01..08, AI-01..12, GS-01..10 mandatory items closed; full suites Windows and Linux green on one commit; docs/acceptance/RELEASE_1_6_GATE2R.md; PR to main only after the owner's approval | IN_PROGRESS |

## Контуры

| Контур | Где | Запуск |
|--------|-----|--------|
| Stable | .stable/ (git worktree, v1.5.0) | DKPReadEditor.bat, DKPReadEditor.lnk |
| Development | working copy, profile .dkp-profile/dev | DKPReadEditor-dev.bat / tools/contours.py dev-run |
| Testing | pytest, temporary profile | tools/contours.py test |

## Phase 2 и далее

Не начинать без отдельного разрешения основателя, после DKP-QA-001 и DKP-ARCH-001 (ADR-0011).
