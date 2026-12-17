# Матрица интеграции DKP-OS ⇄ DKP-CE ⇄ DKP-ACE

| Поле | Значение |
|------|----------|
| Документ | DKP-ARCH-002 / матрица интеграции |
| Дата | 2026-12-02 |
| Статус | PROPOSED; дополнено по DKP-CE v0.2.0 ([DKP_CE_V020_DELTA_REVIEW](DKP_CE_V020_DELTA_REVIEW.md)) |

Обозначения решений: **AS-IS** — подключается без изменений; **ADAPT** — через адаптер к службе
DKP-OS; **REPLACE** — заменяется общей инфраструктурой DKP-OS; **DEFER** — до непосредственной
интеграции; **REJECT** — в текущем виде не принимается (безопасность). Категории A/B/C —
[ROADMAP_ADJUSTMENTS](ROADMAP_ADJUSTMENTS.md). Контракты — [DKP_CORE_CONTRACTS](DKP_CORE_CONTRACTS.md).

## 1. Компоненты DKP-CE v0.1.0

| Компонент CE | Аналог в DKP-OS | Состояние DKP-OS | Решение | Контракт | Кат. | Риск | Проверка |
|--------------|-----------------|------------------|---------|----------|------|------|----------|
| `domain/model.py`, `lifecycle.py`, `cp.py` | нет | — | AS-IS | — | C | низкий | тесты CE, CT-PLG-005 |
| `domain/events.py` (`EventBus`) | `core/events.BUS` | реализовано | ADAPT (мост `ce.*`) | 2 | A (конверт), C (мост) | средний: события не видны журналу хоста | CT-EVT-002, CT-EVT-004 |
| `policy/gate.py` (`PolicyGate`) | `core/permissions.py`, права команд, `agents/policy.py` | частично | ADAPT: предметные правила CE остаются; ресурсы хоста — Permission Manager | 4 | B | высокий: две модели прав | CT-PRM-001…006 |
| Аудит CE (цепочка SHA-256) | журнал команд, журнал агентов | частично | REPLACE (общая служба по модели CE) | 12 | A | средний | CT-AUD-001…003 |
| `storage/sqlite_storage.py` | `data_dir()`, QSettings, `safefile` | частично | ADAPT: путь `data_dir("ce")`, экспорт и удаление через хост | 10 | A (пространства имён), B | средний: профиль `~/.dkp-ce` (CE-F11) | CT-STO-001…004 |
| `adapters/git_adapter.py` | `studios/git/repo.py` | реализовано (без worktree) | REPLACE: Git Service + Workspace Manager | 9, 7 | A | средний: CE-F08, CE-F12 | CT-GIT-003, CT-WSP-001…005 |
| `adapters/sandbox.py` | нет | — | **REJECT** (CE-F01…F04, F09) → Sandbox Manager | 6 | B | **критический** | CT-SBX-001…006 |
| `adapters/ace.py` (Null, Manual, HTTP) | `agents/` (сеансы Claude Code, Codex) | частично | ADAPT: поставщики стиля «задание» в Agent Manager | 5 | B | средний | CT-AGT-001…005 |
| `adapters/hub_http.py` | нет | — | ADAPT через Network Service | 13 | B, C | высокий: CE-F06 | CT-NET-001…005 |
| Хранение токена Hub | нет (2I) | — | REPLACE: Identity Service, хранилище ОС | 11 | B (до любой сетевой функции) | высокий: CE-F06 | CT-IDN-001…003 |
| `application/*` (сервисы) | нет | — | AS-IS при условии портов хоста | 0.2 | C | средний: потоки (QThreadPool + общий SQLite) | CT-TSK-003, тесты CE |
| `ui/main_window.py` (`create_embedded_widget`) | вкладки и панели оболочки | частично | ADAPT: через UI Integration и Plugin Lifecycle | 15, 14 | B | средний: тема и язык (CE-F11, §3.8 обзора) | CT-UI-001…004 |
| `ui/theme.py`, `i18n` | `theme.py`, `i18n._t` | реализовано | ADAPT: язык и токены темы от хоста; каталоги строк CE — свои | 15 | B | низкий | CT-UI-002, CT-UI-004 |
| `cli/main.py` | нет общего CLI (Phase 7) | — | DEFER: CLI CE поверх команд реестра хоста | 1 | C | низкий | CT-CMD-001 |
| `contracts/v1/*.schema.json` | нет | — | AS-IS как схемы CE; `skill_package` и `ace_protocol` — кандидаты в общие | 16, 5 | B | низкий | CT-SKL-001…003, CT-AGT-005 |
| `server/dkp_ce_hub` | нет | — | DEFER: отдельная поставка и развёртывание; в настольный пакет не входит | — | C | высокий: CE-F07 | тесты Hub, внешний аудит |
| Пакеты навыков (`application/skills.py`) | нет | — | ADAPT через Memory and Skill Exchange | 16 | B | средний: подписи (KL-CE-005) | CT-SKL-001…003 |
| Портфолио и карточки (PNG) | нет | — | AS-IS | — | C | низкий | тесты CE |
| Команды `community.*` | реестр команд | реализовано | ADAPT: полноценные `Command` со схемами и правами | 1 | C | низкий | CT-CMD-001…006 |
| v0.2.0: повторы и скачивание в `hub_http.py` | нет (Network Service — B2) | — | REPLACE: повторы, перенаправления и пределы размера — в Network Service | 13 | B | средний: CE-F17, CE-F20 | CT-NET-006, CT-NET-007 |
| v0.2.0: обмен навыками (схема пакета 1.1, совместимость, зависимости, импорт из Hub) | нет | — | ADAPT: глобальная идентичность навыка, кэш по хешу содержимого | 16 | B | высокий: CE-F16, CE-F21 | CT-SKL-004, CT-SKL-005 |
| v0.2.0: резервное копирование и восстановление Hub, миграции Hub | нет (резервное копирование DKP-OS — DKP-INFRA-004, другой объект) | — | DEFER: эксплуатация отдельной поставки Hub | — | C | средний: CE-F18, CE-F19 | тесты Hub в CE-I2 |

## 2. Требования DKP-ACE (дорожная карта v0.1) к службам DKP-OS

| Компонент ACE | Служба DKP-OS | Состояние | Решение | Контракт | Кат. | Примечание |
|---------------|---------------|-----------|---------|----------|------|------------|
| DKP-OS Adapter (типизированный API, без админ-доступа) | Command Registry + Permission Manager | частично | ADAPT | 1, 4 | A (права с ресурсами) | ACE §03 |
| Policy Gateway вне модели | Permission Manager + MCP-сервер подтверждений (ADR-0015) | частично | REUSE подход | 4 | B | уже принцип DKP-OS |
| Inference Adapter (`generate`, `cancel`, `capabilities`, `health`) | Engine Adapter (ADR-0012) + Agent Manager | планируется | ADAPT | 5, 3 | B | ACE-1 |
| Resource Manager (CPU, GPU, RAM, VRAM, I/O) | Task Scheduler (бюджеты, приоритеты) | планируется | B → C | 8 | B | ACE-4: отзывчивость DKP-OS |
| Memory Service | Storage Service (пространства) + Memory контракт | нет | C | 10, 16 | C | ACE-3 |
| Sleep Worker, Training Lab | Task Scheduler (`IDLE`), Sandbox Manager, Workspace Manager | нет | C | 8, 6, 7 | C | ACE-5, ACE-7, ACE-8 |
| Release Controller и Audit | Audit Service, подпись выпусков (Phase 7/9) | частично | B | 12 | A (аудит), C (подпись) | ACE §07 |
| Независимая остановка | `AgentManager.stop_all` | частично (по панели) | A | 5 | **A** | ACE §07 |
| JobSpec (`job_id, subject_id, capability, data_scope, deadline, resource_budget, policy_version, approval_id`) | `TaskSpec` + `AgentJob` | планируется | B | 8, 5 | B | поля согласованы в контракте 5 |
| Изоляция процессов, сеть запрещена | Sandbox Manager | нет | B | 6 | B | ACE-2 |
| Смена модели без потери памяти и прав | права и память в службах хоста | — | B | 4, 16 | B | ACE-9 |

## 3. Службы DKP-OS: сводка состояния

| № | Служба | Факт в DKP-OS | Кто зависит | Кат. |
|---|--------|---------------|-------------|------|
| 1 | Command Registry | реализовано | все | — (версия 1.0 фиксируется) |
| 2 | Event Bus | реализовано | все | A (конверт 1.1) |
| 3 | Capability Registry | частично (форматы, вкладки, агенты, LSP) | ACE, CE, движки | B |
| 4 | Permission Manager | частично | все | A (ресурсы и сроки в контракте), B (реализация) |
| 5 | Agent Manager | частично (2 поставщика, сеансы) | ACE, CE | A (`stop_all`, реестр), B (задания) |
| 6 | Sandbox Manager | нет | CE, ACE, агенты | B |
| 7 | Workspace Manager | частично (снимки) | агенты, CE, ACE, 2J | A |
| 8 | Task Scheduler | нет | все фоновые операции | A (v0) |
| 9 | Git Service | реализовано (без worktree) | CE, 2J, агенты | A (перенос в core + worktree) |
| 10 | Storage Service | частично | CE, ACE | A (пространства имён) |
| 11 | Identity Service | нет | CE (Hub), GitHub | B |
| 12 | Audit Service | частично | все | A |
| 13 | Network Service | нет | CE, ACE | B |
| 14 | Plugin Lifecycle | нет (Phase 7) | CE, ACE | A (манифест), B (механика) |
| 15 | UI Integration | частично | CE, ACE | B |
| 16 | Memory and Skill Exchange | нет | CE, ACE | B (формат), C |
| 17 | API Versioning | нет | все | A |
