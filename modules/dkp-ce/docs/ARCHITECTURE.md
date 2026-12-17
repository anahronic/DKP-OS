# Архитектура DKP-CE v0.2.0

> Hexagonal-архитектура: домен — чистый Python (без Qt и инфраструктуры), UI —
> только через application-сервисы и типизированные события. Границы
> проверяются тестом `tests/unit/test_i18n_architecture.py`.

```
┌───────────────────────────────────────────────────────────────┐
│ UI (PySide6): CEWindow + 9 экранов, i18n RU/EN/HE + RTL, темы │
│ standalone: python -m dkp_ce | embedded: create_embedded_widget│
├───────────────────────────────────────────────────────────────┤
│ Application-сервисы (без Qt): catalog, ideas, workspace,       │
│ review, portfolio, skills, adaptive help, settings, sync, jobs│
│ каждый привилегированный путь — через Policy Gate + аудит      │
├───────────────────────┬───────────────────────────────────────┤
│ Domain (чистый):      │ Policy Gate (default deny, fail-closed,│
│ TaskSpec, Contribution,│ версии политики, аудит-цепочка SHA-256)│
│ Consent, Review, Skill,│                                       │
│ AuditEvent, Job;      │                                       │
│ lifecycle-матрица, CP  │                                       │
├───────────────────────┴───────────────────────────────────────┤
│ Ports (протоколы): Storage, Git, Sandbox, ACE, Hub, Host       │
├───────────────────────────────────────────────────────────────┤
│ Adapters: SQLite (миграции, optimistic locking), LocalGit      │
│ (worktree, пин коммита), Sandbox (docker/bwrap/unshare/manual),│
│ ACE (Null/Manual/HTTP), HubHTTPClient / NullHub, card renderer │
├───────────────────────────────────────────────────────────────┤
│ Community Hub (отдельный FastAPI-сервис, server/dkp_ce_hub):  │
│ SQLite/PostgreSQL, JWT/OIDC-guard, идемпотентность, rate limit│
│ v0.2.0: уведомления, история изменений, очередь модерации,   │
│ обмен навыками (версии/зависимости/совместимость), бэкап,    │
│ миграции БД (schema_migrations)                               │
└───────────────────────────────────────────────────────────────┘
```

## Ключевые решения
- **Матрица переходов** (`domain/lifecycle.py`) — единственная точка смены
  состояния вклада: DRAFT→…→RELEASED; скип уровней невозможен ни из UI, ни
  прямым API; MERGED/RELEASED — только по внешнему проверенному доказательству.
- **CP** (`domain/cp.py`) = проверенные обязательные критерии / обязательные
  критерии; привязан к хешу артефакта; одинаковые входы дают одинаковый CP.
- **Policy Gate** (`policy/gate.py`): default deny, гранты по
  актёр/операция/ресурс/срок, политика read-only для агента, fail-closed при
  недоступном аудите. `authorize()` — привилегированный путь (аудит обязателен),
  `check()` — рекомендательный запрос UI (без аудита, без выдачи прав).
- **Аудит** — append-only с цепочкой SHA-256 (`prev_hash` → `integrity`);
  подделка любой записи детектируется `verify_chain()`.
- **Storage** — SQLite в изолированном профиле; оптимистическая блокировка
  (version), FK, транзакции; экспорт/импорт со схемой `dkp-ce-export/v1` и
  разрешением конфликтов (skip/overwrite/fail).
- **Sandbox** — реальная изоляция (контейнер/namespace); при отсутствии
  бэкендов исполнение честно отключается, патч экспортируется вручную.
  Subprocess без изоляции песочницей не считается.
- **ACE-контракт** — capabilities/submit/status/cancel/result; результаты —
  предложенные артефакты + provenance, без права применять; вывод модели —
  недоверенные данные.
- **Hub** — отдельный сервис; самопроверка запрещена на сервере; критические
  изменения требуют два независимых ревью; мутации идемпотентны
  (Idempotency-Key + fingerprint payload); локальная парольная идентичность
  запрещена в production (production guard → OIDC).

## Поток вклада (сценарий 4)
idea → spec (approved_by_human) → [DRAFT→SPEC_APPROVED] → worktree от пинного
коммита → [→SANDBOX] → тесты в песочнице + доказательства по хешу артефакта →
[→TESTED] → согласие publish_contribution → [→SUBMITTED] → независимые ревью
(для CRITICAL — два) → [→REVIEWED] → внешнее доказательство PR merge →
[→MERGED] → внешний релиз → [→RELEASED].

Подробности решений — в docs/ADR/ (ADR-0001…0010).
