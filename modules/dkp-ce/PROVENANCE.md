# DKP-CE в DKP OS — происхождение рабочей копии

| Поле | Значение |
|------|----------|
| Подсистема | DKP-CE (Community Engine) |
| Исходный артефакт | `DKP-CE_IMPLEMENTATION_v0.2.0.zip`, SHA-256 `d1f19770c3a1ce5ac242df6c5a9d969869b800cf6093cec433f4d805f358bc97`; хранится неизменяемым вне Git ([учёт](../../docs/architecture/integration/DKP_CE_SOURCE_ARTIFACTS.md)) |
| Автор исходной реализации | Z.ai (задание DKP-CE-DEV-001) |
| Лицензия | AGPL-3.0-or-later (`LICENSE`, `NOTICE` поставщика сохранены) |
| Основание доработки | S-25 §2, §7 (2P): доработка и интеграция — Claude |
| Открытые находки | [DKP_CE_OPEN_ISSUES](../../docs/architecture/integration/DKP_CE_OPEN_ISSUES.md) (CE-F01…F24) |
| Дата переноса | 2026-12-06 |

## Перенос (первый коммит рабочей копии)

Файлы скопированы из распаковки проверенного архива **без изменений содержимого** (распаковка заново из
неизменяемого хранилища побайтно совпала). Изменена только раскладка:

| В архиве | В рабочей копии |
|----------|-----------------|
| `src/dkp_ce/` | `dkp_ce/` |
| `tests/` | `dkp_ce_tests/` |
| `server/` (Hub, `dkp_ce_hub`), `contracts/`, `docs/`, `examples/`, `evidence/`, `Dockerfile.hub`, `docker-compose.yml` | те же имена |
| `sbom/`, `tools/` | `upstream-sbom/`, `upstream-tools/` |
| `pyproject.toml`, `PROJECT_STATE.json` | `upstream-pyproject.toml`, `upstream-PROJECT_STATE.json` |

Не перенесён `MANIFEST.sha256` (содержит хеш самого себя, CE-F22).

Контрольная сумма перенесённого дерева (пути и содержимое 129 файлов, до правок): SHA-256
`70ecd452cda4b1b66c68464c49d91a65c40128020972dd852d1251d3d0914e1d`.

## Изменения DKP OS

Все правки относительно поставщика видны в истории Git (`git log -- modules/dkp-ce`).

| № | Что | Где | Почему |
|---|-----|-----|--------|
| 1 | пути тестов без `src/` и без путей машины поставщика (`/home/z/my-project/...`), импорт `dkp_ce_tests` | `dkp_ce_tests/` | раскладка рабочей копии, общий прогон DKP OS |
| 2 | символическая ссылка в Windows без прав разработчика — пропуск `PLATFORM:` | `dkp_ce_tests/integration/test_git_adapter.py` | правило DKP OS для WinError 1314 |
| 3 | адаптер DKP OS: активация через `HostServices`, права — `HostPolicyGate` (хост и политика CE, CE только сужает), аудит — и в журнал хоста (fail-closed), события — в шину хоста с префиксом `ce.`, команда `community.status`, окно — панелью с языком и темой хоста | `dkp_ce/adapters/host_dkp_os.py`, `dkp-plugin.json` | S-25 §7.1 |
| 4 | собственные бэкенды песочницы (`ContainerSandbox`, `BwrapSandbox`, `UnshareNetSandbox`) удалены; вклады — в Sandbox Manager DKP OS уровня isolated, и во встроенном, и в отдельном режиме; сеть недоверенного кода запрещена; доступность — по фактической проверке | `dkp_ce/adapters/sandbox.py`, `dkp_ce/application/context.py` | CE-F01…F04, F09 |
| 5 | трёхсоставные операции Hub в формате прав хоста (`hub.review.decide` → `hub.review_decide`) | `host_dkp_os.host_operation`, манифест | формат прав хоста «операция.действие» |
| 6 | `CLAUDE_PENDING_TASKS.md` — ссылка на оригинал S-20 (копии оригиналов в репозитории не держатся) | корень модуля | правило реестра спецификаций |
| 7 | тесты песочницы — на настоящей изолированной среде DKP OS (сеть, чужие файлы, оригинал, время) | `dkp_ce_tests/integration/test_sandbox_ace.py` | замена проверок `unshare` |
| 8 | клиент Hub: только HTTPS (HTTP — loopback), перенаправление только в пределах адреса Hub, предел объёма ответа, повтор только GET и запросов с `Idempotency-Key`; токен Hub — в хранилище секретов DKP OS (порт `identity`, права `secret.read`/`secret.write`) с переносом из профиля; пакет навыка в кэше — по хешу содержимого, идентификатор проверяется, не-zip — отказ | `dkp_ce/adapters/hub_http.py`, `dkp_ce/application/{context,settings_service,skills}.py`, `dkp_ce/adapters/host_dkp_os.py`, `dkp_ce/storage/sqlite_storage.py`, манифест, `dkp_ce_tests/security/test_hub_transport.py` | CE-F06, CE-F16, CE-F17, CE-F20, CE-P08 |
| 9 | доказательство критерия — только по его команде из утверждённой спецификации (`AcceptanceCriterion.test_command`, схема TaskSpec), отдельный прогон на команду, команды вызывающего — диагностика; права всех ролей пользователя Hub; коммит от имени пользователя; хуки выключены флагом каждой команды Git (и при `worktree add`), конфиг репозитория пользователя не меняется; текст задач Hub в каталоге экранируется | `dkp_ce/domain/model.py`, `contracts/v1/taskspec.schema.json`, `dkp_ce/application/workspace.py`, `dkp_ce/policy/gate.py`, `dkp_ce/adapters/git_adapter.py`, `dkp_ce/ui/screens/{catalog,workspace_screen}.py`, `dkp_ce/i18n`, тесты | CE-F05, CE-F08, CE-F10, CE-F12, CE-F25 |
| 10 | пакет-кандидат навыка из принятого вклада подписывается ключом DKP-CE службой DKP OS `signing` (право `signing.sign`, область `dkp-ace.skill`); без службы подписи — отказ, а не неподписанный пакет под видом подписанного | `dkp_ce/application/{skills,context}.py`, `dkp_ce/adapters/host_dkp_os.py`, `dkp_ce/ui/screens/misc_screens.py`, манифест | D-083 |
| 11 | в DKP OS: ИИ — поставщик `dkp-os` (`DkpOsACEProvider`, задачи `ace.task` через команды хоста, право `command.exec`), ответ — предложение (`help_result`); рабочие копии вкладов — в каталоге данных CE (`LocalGitAdapter(worktree_root=...)`); фоновые операции экрана — общий планировщик DKP OS (`HostTaskExecutor`, `AsyncRunner(executor=...)`) | `dkp_ce/adapters/{ace,host_dkp_os,git_adapter}.py`, `dkp_ce/application/{skills,context}.py`, `dkp_ce/ui/screens/workspace_screen.py`, `dkp_ce/ui/widgets/async_runner.py`, `dkp_ce/i18n`, манифест | CE-F26, CE-F27, D-084 |
| 12 | команды чтения в реестре DKP OS: `community.task_list`, `community.task_get`, `community.contribution_status` (схемы параметров и результата, право `read`; без кода вклада и сведений об авторе); из манифеста убраны `github.read`/`github.create_pr` — адаптера GitHub нет (CE-P05), пользователю не предлагается одобрить несуществующую возможность | `dkp_ce/adapters/host_dkp_os.py`, манифест | CE-P02, Z-EVT-01 |

Зависимости сервера Hub: `SQLAlchemy`, `PyJWT` (MIT), `fastapi`, `uvicorn`; драйвер PostgreSQL (`psycopg`, LGPL) —
только для развёртывания, в среду DKP OS не ставится.
