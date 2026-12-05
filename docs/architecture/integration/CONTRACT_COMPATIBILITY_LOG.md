# Журнал совместимости контрактов DKP-OS

| Поле | Значение |
|------|----------|
| Документ | DKP-ARCH-005 / журнал совместимости |
| Основание | [S-22](../../specifications/2026-12-02_DKP-ARCH-005_MCP-ACCEPTANCE_CORE-CONTRACTS.md) §3, D-064 |
| Ведёт | Claude Code (ведущий разработчик DKP-OS) |
| Читатели | разработчики DKP-ACE (Z.ai, DKP-ACE-DEV-001) и DKP-CE; координатор |

DKP-ACE разрабатывается вне основного репозитория по контрактам DKP-OS, переданным координатором.
Чтобы будущая адаптация была минимальной, **каждое изменение переданных контрактов** записывается
сюда: что изменилось, класс изменения по правилам контракта 17 (MINOR — обратно совместимое
добавление, MAJOR — всё остальное) и что нужно сделать подсистеме.

Источник истины — [DKP_CORE_CONTRACTS](DKP_CORE_CONTRACTS.md) и код `dkpreadeditor/core/` (таблица
версий `core/api.py`, контракт 17). Если запись журнала расходится с ними, верны они, а журнал
исправляется.

## Базовые редакции

| Редакция | Коммит | SHA-256 `DKP_CORE_CONTRACTS.md` | Где передана |
|----------|--------|-------------------------------|--------------|
| R1 | `270c88e` | `ded78ba6cb92f25649c20b1b75e4906ef79d2151bbf8ee1f7680c63cf1f29722` | пакет `dist/DKP-ARCH-003.zip` (проверен координатором, S-21 §1) |
| R2 | `2a91dad` | `f71143140410834ee5cfe33c6f90c1ee87e6c941ccb1d1953118bfb8593a56c0` | ветка `phase-2-code-studio` после S-21 |

Если подсистеме передана редакция R1, к ней применимы записи, начиная с C-001.

## Изменения

| № | Дата | Контракт | Версия | Изменение | Класс | Что сделать подсистеме |
|---|------|----------|--------|-----------|-------|------------------------|
| C-001 | 2026-12-02 | 0.2 `HostServices` | — | Фасад собирается отдельно для каждого модуля и агентного сеанса: только объявленные в манифесте службы и права, порты ограничены областью модуля, права — `Grant` со сроком и отзывом, аудит, `require()`, безопасное отключение; тесты CT-HST-001…004 (R1 → R2) | уточнение (код подсистем не ломает, если они не полагались на доступ ко всем службам) | не рассчитывать на службы, не объявленные в манифесте; обрабатывать `None` и `unavailable` |
| C-002 | 2026-12-02 | 5 Agent Manager | 1.0 | Границы `agent.stop_all`: что останавливается и что только перечисляется в отчёте; тест CT-AGT-006 (R1 → R2) | уточнение | задания ACE регистрировать в Task Scheduler с признаком ИИ, чтобы общая остановка их отменяла |
| C-003 | 2026-12-02 | 17 API Versioning | 1.0 | Реализовано: `core/api.py` (`CONTRACTS`, `ApiInfo.supports`, `ContractError`), снимок сигнатур `tests/contracts/api_snapshot.json`. Коды ошибок дополнены `failed` | MINOR | проверять `require(name, min_version)` и диапазоны `>=1.0,<2` |
| C-004 | 2026-12-02 | 2 Event Bus | 1.1 | Конверт `id`/`correlation_id`/`schema` — необязательные поля, `correlation_id` по умолчанию из контекста. Событие из фонового потока доставляется подписчикам в потоке интерфейса (асинхронно, порядок одного издателя сохраняется). Порт подсистемы — `ScopedEventBus`: `publish(name, data, *, correlation_id, schema)` без параметра `source` (задаётся хостом) | MINOR | не полагаться на синхронную доставку при публикации из фонового потока; передавать `correlation_id` из задания |
| C-005 | 2026-12-02 | 1 Command Registry | 1.1 | `execute(..., *, correlation_id)`, неблокирующий `submit(..., on_done=...)`, обработчик может вернуть `Work(run, then)`; новый код ошибки `budget_exceeded`; вызовы агентов и модулей пишутся в аудит до и после исполнения, при недоступном аудите — `permission_denied` | MINOR | длительные команды подсистем оформлять как `Work` (без Qt в `run`) |
| C-006 | 2026-12-02 | 4 Permission Manager | 1.0 | Реализовано: операции команд — `command.<право>` (`command.read`, `command.write`, `command.exec`, `command.net`, `command.dangerous`), ресурсы — `command:<id>`, `fs:<рабочая область>/<путь>`; шаблоны `fnmatch` в субъекте и ресурсах; без настроенного аудита разрешения не выдаются | уточнение | запрашивать права в манифесте в этих терминах |
| C-007 | 2026-12-02 | 8 Task Scheduler | 1.0 | Реализовано: `TaskSpec` дополнен необязательным `ai` (для `agent.stop_all`); `disk_mb` пока отклоняется (`unavailable`); `TaskContext.run_process` — процессы под управлением дерева | MINOR | задания ACE отмечать `ai=True`; не задавать `disk_mb` |
| C-008 | 2026-12-02 | 9 Git Service | 1.1 | Модуль — `core/git.py`; `worktree_add(path, branch, base, run_hooks=False)`, `worktree_remove`, `worktrees`; `GitRepo(root, hooks=False, runner=...)` | MINOR | — |
| C-009 | 2026-12-02 | 7 Workspace Manager | 1.0 | Реализовано: добавлены `get`, `list`, `create_scratch`, `resolve(ws_id, path)` (единственный путь внутрь области) | MINOR | пути внутри области получать только через `resolve` |
| C-010 | 2026-12-02 | 10 Storage, 12 Audit | 1.0 | Реализовано: порт подсистемы `ScopedStorage` (`data_dir`, `path`, `write_atomic(rel, bytes)`, `read_bytes`, `settings`); аудит — `record(actor, operation, resource, decision, **metadata)`, `verify(day)` с подробным отчётом; порт подсистемы пишет только от своего имени; в путях внутри пространства и рабочей области запрещены `..`, абсолютные пути и символ `:` (на всех ОС) | уточнение | данные CE — в пространстве `ce` профиля вместо `~/.dkp-ce` |
| C-011 | 2026-12-02 | 0.2 `HostServices`, 14 Plugin Lifecycle | 1.0 | Реализовано: `build_host_services(manifest, ...) -> PluginHandle`; поле `module_id`; `deactivate()`; схема манифеста `docs/contracts/dkp-plugin.schema.json` (`$id` …/dkp-plugin/1.0); `default_enabled` только `false`; пространства имён хоста заняты | уточнение | манифест CE/ACE проверять по схеме; права — в терминах C-006 |
| C-012 | 2026-12-03 | 11 Identity (секреты), 0.2 `HostServices` | identity 1.0, host 1.1 | Реализована часть контракта 11 — секреты: `SecretStore.set/get/delete/revoke/rotate/list/scoped`, ключ «пространство.имя»; значения только в хранилище ОС. `build_host_services(..., secrets=)` выдаёт порт `identity` (`ScopedSecrets`: `get`, `set`, `delete`, `revoke`, `rotate`, `list` — только своё пространство `namespaces.data`) при объявлении `identity` в манифесте и одобренном праве `secret.read` или `secret.write`. Учётные записи и субъекты контракта 11 (`local_subject`, `accounts`) пока не реализованы | MINOR | секреты подсистемы — только через порт `identity`; при `None` или `unavailable` функцию, которой нужен секрет, отключать |
| C-013 | 2026-12-04 | 1 Command Registry, 4 Permission Manager, 11 Identity | commands 1.2, identity 1.1 | QA-002-001: `submit(..., guard=)` — проверка перед стартом фоновой части; `authorize` перепроверяет грант после подтверждения. QA-002-002: `SecretStore.delete()` возвращает `{key, os_value, metadata_removed}` и при неудавшемся удалении поднимает `failed`; `revoke()` возвращает `{revoked_in_dkp_os, os_value_deleted, os_value, provider_revoked, note}`; новые `retry_cleanup()`, `reconcile()`; бэкенд macOS не выбирается | MINOR (результаты — словари, истинные как прежнее `True`) | длительную работу с правами передавать с `guard`; не считать отзыв в DKP OS отзывом у поставщика |
| C-014 | 2026-12-05 | 11 Identity | identity 1.2 | QA-002-002-R1: три состояния значения в хранилище ОС — `present`, `absent`, `unknown` (`Backend.lookup`); Windows: отсутствие только по `ERROR_NOT_FOUND` после `CredReadW`; Linux: только при молчании `secret-tool` и проверенно доступной службе. `get` при неизвестном состоянии — `ContractError("unavailable")` (раньше `None`); `delete` — `unavailable`, запись сохраняется с `pending_delete`, выдача блокируется; `revoke` может вернуть `os_value: unknown` (`os_value_deleted: false`); `reconcile` возвращает ещё `unknown`; `list` — ещё `pending_delete`; `retry_cleanup` и `reconcile` включены в публичный API | MINOR (новые поля и состояние; `None` из `get` теперь означает только доказанное отсутствие) | обрабатывать `unavailable` от `get`; не считать `unknown` удалением |
| C-015 | 2026-12-05 | 6 Sandbox Manager, 0.2 HostServices | sandbox 1.0, host 1.2 | Новый контракт `sandbox` (`core/sandbox.py`): уровни `trusted-native`, `restricted-process`, `isolated`, `vm`; `Profile`, `Limits`, `Capability`, `SandboxManager.capabilities/levels/plan/run/active/history/stop/stop_all/recover`, `SandboxResult`; отказ без понижения уровня. Порт `HostServices.sandbox` (`ScopedSandbox`) — при одобренном праве `sandbox.run:<уровень>`; `build_host_services(..., sandbox=)` | MINOR (новые контракт, порт и параметр) | модулям — запрашивать `sandbox` в `optional`, право `sandbox.run:isolated`; обрабатывать `status="refused"` |
| C-016 | 2026-12-05 | 14 Plugin Lifecycle, 15 UI Integration, 0.2 HostServices | host 1.3, ui 1.0 | Менеджер модулей `core/modules.py` (обнаружение, проверка, включение с одобрением прав, активация, отключение, установка и удаление внешних модулей, сброс ошибок, диагностика); порт `ui` (`ScopedUi.add_dock`, `locale`); `build_host_services(..., ui=)`; манифест может указывать `entry_widget` | MINOR | модулям — `optional.ui`, панель через `services.ui.add_dock`; внешние модули — только `isolation: out-of-process` |
| C-017 | 2026-12-06 | 4 Permission Manager, 0.2 HostServices | host 1.3 (без смены версии) | `build_host_services` выдаёт модулю гранты по одобренным пользователем правам манифеста (`операция.действие[:ресурс]`, без ресурса — любой ресурс операции); отзываются при `deactivate` | MINOR (прежде одобренные права влияли только на порты commands, identity, sandbox) | модулям — проверять права через `services.permissions.check` |

Новые записи добавляются при каждом изменении контрактов в ходе 2M и далее.
