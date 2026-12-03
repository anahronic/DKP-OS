# HANDOFF — DKP-DEV-002 (Phase 2: Code Studio and AI Hub) — пакет приёмки

| Поле | Значение |
|------|----------|
| Задача | `DKP-DEV-002` — Phase 2 «Code Studio and AI Hub», подфазы 2A–2M |
| Исполнитель | Claude Code (ведущий разработчик) |
| Техническое задание | [S-11](../specifications/2026-12-01_PHASE-1-ACCEPTANCE_PHASE-2-SPEC.md) §15–§27, [S-13](../specifications/2026-12-02_FUNCTIONAL-PRIORITY_PHASE-2-AUTHORIZATION.md) §14, [S-17](../specifications/2026-12-02_PHASE-2-CONTINUATION_AGENT-SAFETY.md), [S-19](../specifications/2026-12-02_DKP-ARCH-003_CE-V0.2.0_DECISION.md), [S-21](../specifications/2026-12-02_DKP-ARCH-004_FINAL-ALIGNMENT.md), [S-22](../specifications/2026-12-02_DKP-ARCH-005_MCP-ACCEPTANCE_CORE-CONTRACTS.md); [MASTER_ROADMAP](../../MASTER_ROADMAP.md) §4 |
| Ветка | `phase-2-code-studio` (от `main` = `c8a488a`, выпуск v1.5.0 `e2c9c29`) |
| Проверенный коммит | код — `b24245ab423464a9082e532aecef437bef77ca07` (CI зелёный на Windows и Linux); коммит документа передачи — в `FILE_MANIFEST.json` пакета `dist/DKP-DEV-002.zip` |
| Дата | 2026-12-03 |
| Статус | IMPLEMENTED — на приёмку координатору (S-22 §5 п. 4). Stable 1.5.0 не изменялась |

## 1. Выполненные работы

| Подфаза | Подзадача | Статус | Что сделано |
|---------|-----------|--------|-------------|
| 2A | .01 | IMPLEMENTED | исследование IDE, ADR-0013 (QPlainTextEdit + Pygments) |
| 2B | .02 | IN_PROGRESS | Code Studio: подсветка 14 языков, отступы, скобки, комментарии, дополнение (слова и LSP), кодировки и концы строк, дерево проекта, поиск по проекту, сравнение с сохранённым, автосохранение; **нет** сворачивания и мультикурсора (KL-028) |
| 2C | .03 | IMPLEMENTED | терминал ConPTY/PTY (ADR-0014); Git: состояние, различия, подготовка, коммит, ветки, история, сеть, конфликты (D-057) |
| 2D | .04 | IMPLEMENTED | LSP (pylsp: диагностика, «Проблемы», подсказки, переход к определению, дополнение — D-059); отладчик Python через DAP, debugpy отдельным процессом (D-060) |
| 2E–2G | .05–.07 | IMPLEMENTED | адаптер поставщиков; Claude Code (CLI stream-json + MCP-сервер подтверждений, ADR-0015); Codex (App Server) |
| 2H | .08 | IMPLEMENTED, предварительно принят (S-22) | MCP поверх реестра команд (ADR-0016): уровни доступа, гранты, подтверждение, отмена, аудит; неблокирующее исполнение через общий планировщик |
| 2I | .09 | IN_PROGRESS | снимки перед ходом агента, журнал, опасные команды и выход за папку, защита файлов работающей DKP OS, права MCP; **нет** хранилища секретов ОС — DKP OS секретов пока не хранит (ключи у самих CLI) |
| 2J | .10 | IMPLEMENTED | задача разработки в отдельной рабочей копии: задание агенту, тесты, изменения, коммит, полный откат ([SELF_DEVELOPMENT](../SELF_DEVELOPMENT.md), D-066) |
| 2K | .11 | IMPLEMENTED | панель разработки по `PROJECT_STATE.json`, ADR, передачам, проверкам, PR/CI, рабочим копиям и агентам (D-067) |
| 2L | .12 | APPROVED | расширения IDE — не блокирует переход (MASTER_ROADMAP) |
| — | .13, .14 | IMPLEMENTED | интеллектуальное автосохранение (S-15); внешние изменения открытых файлов (D-051) |
| 2M | .15 | IMPLEMENTED | контракты ядра v1, A1–A9, `HostServices` (ADR-0017, D-065) |

## 2. Изменённые файлы
`git diff --stat c8a488a..<проверенный коммит>`: около 160 файлов, +27 тыс. строк. Новые пакеты:
`studios/code`, `studios/terminal`, `studios/git`, `studios/debug`, `studios/devtask`, `agents/`;
новые модули ядра: `core/api, storage, events 1.1, audit, grants, tasks, processes, git, workspaces,
plugins, host, redaction, devtask, devstate, jsonframes, components, autosave, recovery, diskstate`.

## 3. Архитектурные решения
ADR-0013…0017; DECISION_LOG D-048…D-067. Ключевые: редактор (0013), терминал (0014), агенты через
официальные CLI (0015), MCP поверх реестра команд (0016), контракты ядра v1 (0017).

## 4. Добавленные зависимости
`Pygments 2.21.0`, `pyte 0.8.2`, `wcwidth 0.9.5`, `pywinpty 3.1.2` (Windows), `python-lsp-server 1.15.0`,
`pyflakes 3.2.0`, `debugpy 1.8.22` (только отдельным процессом). Полные закрепления — `constraints.txt`.

## 5. Изменения лицензирования
Лицензия проекта не менялась (AGPL-3.0-or-later). debugpy (MIT) содержит pydevd (EPL-1.0): поставка —
агрегат, debugpy никогда не импортируется в процесс DKP OS (тест), уведомления — `NOTICE`,
`docs/LICENSE_MATRIX.md`; проверка дистрибутива `tools/license_check.py` (53 поставки, 0 проблем).
**D-060 ожидает утверждения владельцем** (координатор рекомендует, S-21 §2, S-22 §1).

## 6. Команды воспроизведения
```
python -m pip install -r requirements-dev.txt -c constraints.txt
python tools/verify.py tests --scope full        # все тесты, запись проверки для коммита
python tools/license_check.py --report           # лицензии фактического дистрибутива
python tools/api_snapshot.py                     # сигнатуры контрактов совпадают со снимком
DKP_REAL_AGENTS=1 python -m pytest tests/real -q -s   # испытания с настоящими агентами (нужны учётные записи)
```

## 7. Результаты автоматических тестов

| Где | Коммит | Итог |
|-----|--------|------|
| Локально, Windows 10, `verify.py --scope full` | `b24245a` | 851 passed, 7 skipped (все — `PLATFORM:` символические ссылки и права POSIX; выполняются на Linux) |
| CI 47046593443 (контракты ядра) | `d060f58` | Windows 844 passed / 1 skipped; Linux 843 passed / 2 skipped |
| CI 47049657644 | `b24245a` | Windows 856 passed / 1 skipped; Linux 855 passed / 2 skipped (все пропуски — `PLATFORM:`) |

Контрактные тесты — `tests/contracts/` (CT-2/7/8/9/10/12/17, CT-HST, CT-PRM, CT-PLG, CT-CMD), сценарий
самостоятельной разработки — `tests/test_selfdev.py`, панель разработки — `tests/test_devpanel.py`.

## 8. Результаты ручного и реального тестирования
* Испытания с настоящими агентами 2026-12-03 (`tests/real`): **Claude Code 2.1.319** (модель haiku) в
  задаче разработки вызвал через MCP `dev.task_status`, создал модуль и тест (каждая правка — с
  подтверждения), вызвал `dev.run_tests` — 2 passed; **Codex 0.160.1** (App Server) вызвал через MCP
  `dev.task_status`. Ранее (2H): Claude Code вызвал `git.status` через MCP.
* LSP с настоящим pylsp, отладка с настоящим debugpy — автоматические тесты на обеих платформах.

## 9. Gate 2 (MASTER_ROADMAP §4) — пункты и доказательства

| Пункт | Выполнено | Доказательство |
|-------|-----------|----------------|
| документный функционал Phase 1 сохранён | да | все тесты Phase 1 проходят; Stable 1.5.0 не менялась |
| Code Studio на Windows и Linux | да | `tests/test_code_studio.py`, CI на обеих платформах |
| файлы открываются, правятся, сохраняются; дерево и поиск | да | `tests/test_code_studio.py`, `tests/test_safe_save.py` |
| терминал интерактивный | да | `tests/test_terminal.py` (ConPTY/PTY, Ctrl+C, размер) |
| Git не обходит `verify.py` | да | хуки выполняются для операций пользователя (CT-GIT-002), `tests/test_verify.py` (pre-push) |
| проверен хотя бы один LSP | да | `tests/test_lsp.py` (настоящий pylsp) |
| Claude Code и Codex реально подключены | да | раздел 8; `tests/real` |
| у MCP-команд явная модель прав; неавторизованное отклоняется | да | `tests/test_mcp.py`, `tests/contracts/test_ct_permissions.py` |
| изменения агента видны до применения; отмена и восстановление | да | `tests/test_agents.py` (различия, откат, снимки), `tests/test_selfdev.py` |
| недоступность провайдера не блокирует собственные функции | да | `test_missing_cli_is_reported`, `test_without_debugpy_…`, `test_toggle_setting_and_language_without_server` |
| Stable разрабатывает отдельную копию; поломка Development не задевает Stable | да | `test_broken_development_copy_is_fixed_from_stable`, копия задачи вне каталога программы, `tools/contours.py` |
| воспроизводимый сценарий самостоятельной разработки | да | `tests/test_selfdev.py`, [SELF_DEVELOPMENT](../SELF_DEVELOPMENT.md) |
| тесты, документация, лицензии и ограничения актуальны | да | `verify.py`, `license_check.py`, KNOWN_LIMITATIONS (KL-028…039) |
| контрактные тесты CT-2, 7, 8, 9, 10, 12, 17 на Windows и Linux | да | `tests/contracts/`, CI раздела 7 |
| пакет независимого аудита подготовлен | да | этот документ и `dist/DKP-DEV-002.zip` |

**Проверки S-22 §4:**

| Проверка | Доказательство |
|----------|----------------|
| реальное взаимодействие Claude Code и Codex через MCP | раздел 8 |
| отзыв разрешений во время ожидания операции | `test_permission_rechecked_right_before_execution_and_cancel` (решение `deny` в аудите) |
| отмена длительных операций | `test_cancel_long_running_tool_call_kills_process`, CT-TSK-001/002, CT-CMD-005 |
| отзывчивость интерфейса при работе агентов | `test_gui_stays_responsive_during_long_tool_call` (паузы цикла событий < 0,5 с) |
| завершение дочерних процессов | CT-TSK-001 (дерево из 3 процессов), `test_stop_all_stops_registered_ai_and_reports_unmanaged` |
| одновременная работа нескольких агентов | `test_two_agents_work_in_parallel`, `test_parallel_agents_calls_are_independent` |
| CT-2, 7, 8, 9, 10, 12, 17 | `tests/contracts/` |
| восстановление после аварийного завершения | `test_crash_recovery_leaves_no_orphans`, `test_crash_mid_write_is_recovered_and_chain_stays_valid`, черновики S-15 |

## 10. Известные ошибки и открытые записи
* **KL-035** — необъяснённое падение на Linux (SIGSEGV) в прогоне 46935676518; с тех пор прогоны Linux
  без падений (`ff9d0f4`, `ccdaaa2`, `d658068`, `d060f58`, `73cfef9` и далее); первопричина не доказана —
  запись открыта (S-21 §1).
* **KL-036** — ограничения MVP инструментов агента; пункт «Codex не проверен» закрыт испытанием
  (предложение координатору).
* KL-028…034, 037…039 — ограничения MVP подфаз (см. KNOWN_LIMITATIONS).

## 11. Нереализованные требования
* 2B: сворачивание блоков, мультикурсор (KL-028).
* 2I: хранилище секретов ОС (Identity Service, контракт 11) — DKP OS пока не хранит секретов.
* 2L: расширения IDE (не блокирует переход).
* Службы ядра, выдаваемые как `None`: Capability Registry, Sandbox, Network, Identity, UI Integration,
  Agent Manager в стиле «задание»; загрузка модулей — Phase 7.

## 12. Технический долг
`mainwindow.py` (~1700 строк); две модели снимков агента (снимки панели и Workspace Manager) используют
общее хранилище, но разные каталоги; журнал агентов и аудит — два представления (связаны
`correlation_id`).

## 13. Риски
Объекты заданий Windows в окружениях без вложенных заданий (тогда без предела памяти, дерево —
`taskkill /T`); `RLIMIT_AS` на POSIX для программ с большим резервированием адресов; тесты задачи
выполняются без песочницы (подтверждение пользователя обязательно).

## 14. Коммиты
`git log --oneline c8a488a..<проверенный коммит>` — 26 коммитов с префиксами `[DKP-DEV-002]`,
`[DKP-ARCH-00x]`, `[DKP-INFRA-005]`.

## 15. Вопросы независимому аудитору
1. Достаточно ли изоляции `HostServices` по портам для подсистем в одном процессе до Phase 7?
2. Достаточна ли защита файлов работающей DKP OS пометкой «опасно» с подтверждением каждого запроса?

## 16. Вопросы координатору
1. Принять Phase 2 при открытых 2B (сворачивание, мультикурсор) и 2I (хранилище секретов) или закрыть их
   до приёмки?
2. Закрыть ли пункт KL-036 о непроверенном Codex по результатам испытания?

## 17. Вопросы основателю
1. **Утвердить D-060** (поставка debugpy отдельным процессом на условиях S-21 §2).
2. После приёмки координатором — разрешение на слияние `phase-2-code-studio` в `main` и подготовку
   кандидата выпуска (Stable 1.5.0 до этого не меняется).

## 18. Рекомендации
Приёмка Phase 2 координатором → независимый аудит (DKP-QA) → кандидат выпуска 1.6.0-rc.1 → слияние после
утверждения владельцем. Параллельно — серия прогонов Linux для закрытия KL-035.
