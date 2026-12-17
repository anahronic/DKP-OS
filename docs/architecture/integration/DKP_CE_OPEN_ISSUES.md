# DKP-CE: реестр открытых задач интеграции

| Поле | Значение |
|------|----------|
| Документ | DKP-ARCH-003 / открытые задачи |
| Дата | 2026-12-02 |
| Ответственный | Claude (интегратор; S-19 §4). Активная разработка DKP-CE силами Z.ai завершена |
| Сроки | S-25 (2P): доработка и интеграция — Claude в рабочей копии `modules/dkp-ce` ([происхождение](../../../modules/dkp-ce/PROVENANCE.md)); прежний срок (S-19 §7) заменён. Сейчас — только задачи, затрагивающие основную архитектуру DKP-OS |

Статусы: **OPEN** — не начато; **CORE** — затрагивает основную архитектуру DKP-OS и выполняется в
подфазе 2M или интерфейсах категории B; **CLOSED** — только после теста, подтверждающего устранение.
Этапы — [DKP_CE_INTEGRATION_PLAN](DKP_CE_INTEGRATION_PLAN.md) (CE-I0…CE-I5).

## 1. Недостатки безопасности

Подробности — [DKP_CE_ARCHITECTURE_REVIEW](DKP_CE_ARCHITECTURE_REVIEW.md) §4 (F01–F15) и
[DKP_CE_V020_DELTA_REVIEW](DKP_CE_V020_DELTA_REVIEW.md) §2–§3 (F16–F24). F25 найдена интегратором при устранении F08/F12.

| ID | Серьёзность | Суть | Устранение | Этап | Статус |
|----|-------------|------|------------|------|--------|
| CE-F01 | CRITICAL | песочница изолирует только сеть | Sandbox Manager хоста (контракт 6) | CE-I4 | **CLOSED** (2P: собственные бэкенды CE удалены, вклады — в Sandbox Manager DKP OS уровня isolated; `test_sandbox_ace.py::TestDkpOsSandbox`, `tests/test_ce_module.py`) |
| CE-F02 | CRITICAL | окружение хоста видно в песочнице | то же | CE-I4 | **CLOSED** (2P: собственные бэкенды CE удалены, вклады — в Sandbox Manager DKP OS уровня isolated; `test_sandbox_ace.py::TestDkpOsSandbox`, `tests/test_ce_module.py`) |
| CE-F03 | HIGH | bwrap монтирует `/` целиком | то же | CE-I4 | **CLOSED** (2P: собственные бэкенды CE удалены, вклады — в Sandbox Manager DKP OS уровня isolated; `test_sandbox_ace.py::TestDkpOsSandbox`, `tests/test_ce_module.py`) |
| CE-F04 | HIGH | лимит времени не действует во время прогона | Task Scheduler + Sandbox Manager | CE-I4 | **CLOSED** (2P: собственные бэкенды CE удалены, вклады — в Sandbox Manager DKP OS уровня isolated; `test_sandbox_ace.py::TestDkpOsSandbox`, `tests/test_ce_module.py`) |
| CE-F05 | HIGH | доказательство подтверждает любой критерий | команды критерия — из утверждённой спецификации | CE-I0 | **CLOSED** — команда проверки — поле критерия `test_command` утверждённой TaskSpec (схема `taskspec.schema.json`); каждая команда — отдельный сеанс песочницы, доказательство — только своему критерию, с командой и хешем спецификации; команды вызывающего — диагностика без доказательств; критерий без команды автоматически не подтверждается (`dkp_ce_tests/e2e/test_service_flows.py::TestEvidenceOnlyFromApprovedCommands`, `unit/test_domain_model.py::TestCriterionTestCommand`) |
| CE-F06 | HIGH | токен в SQLite, `http`, авторизация при перенаправлении | Identity Service + Network Service (контракты 11, 13) | CE-I4 | **CLOSED в DKP OS** — токен Hub в хранилище секретов DKP OS при одобренных `secret.read`/`secret.write` (прежний переносится из профиля после проверки чтением), Hub — только HTTPS (HTTP — лишь loopback), перенаправление на другой адрес — отказ, токен не уходит (`dkp_ce_tests/security/test_hub_transport.py`, `tests/test_ce_module.py::test_ce_hub_token_moves_to_dkp_os_secret_store`); CE вне DKP OS хранит токен в профиле |
| CE-F07 | HIGH | OIDC не проверяется, HS256 | настоящая проверка OIDC в Hub | поставка Hub | OPEN |
| CE-F08 | MEDIUM | хуки срабатывают при `worktree add` | Git Service с worktree (A5) | 2M → CE-I3 | **CLOSED** — как в Git Service хоста (A5): `-c core.hooksPath=<пустой каталог>` и `core.fsmonitor=false` у каждой команды адаптера, включая `worktree add` (`integration/test_git_adapter.py::TestHooksAndUserConfig`) |
| CE-F09 | MEDIUM | контейнер `--read-only` без tmpfs | Sandbox Manager | CE-I4 | **CLOSED** (2P: собственные бэкенды CE удалены, вклады — в Sandbox Manager DKP OS уровня isolated; `test_sandbox_ace.py::TestDkpOsSandbox`, `tests/test_ce_module.py`) |
| CE-F10 | MEDIUM | учитывается одна роль | модель `Actor` | CE-I0 | **CLOSED** — гранты сопоставляются с каждой ролью пользователя Hub (`Actor.principals`), права объединяются; в аудите — все роли (`unit/test_policy_gate.py::test_all_roles_of_hub_user_count`) |
| CE-F11 | MEDIUM | профиль `~/.dkp-ce` | пространства имён данных (A2) | 2M → CE-I3 | **CLOSED в DKP OS** — данные только в пространстве модуля (`storage.data_dir()`, пространство `ce`), рабочие копии вкладов — там же (CE-F26); `~/.dkp-ce` — только отдельный режим. Тесты: `tests/test_ce_module.py`, сценарий B |
| CE-F12 | MEDIUM | `--no-verify`, фиксированный автор | Git Service хоста | CE-I3 | **CLOSED** — автор — пользователь (`user.name`/`user.email` его Git; без них — отказ); хуки в рабочей копии вклада не выполняются намеренно: там недоверенное содержимое, хук исполнялся бы вне песочницы (S-26). Отправки в CE нет — в репозиторий DKP OS изменения попадают только через Git Service хоста, где действуют его хуки (pre-push → verify) (`integration/test_git_adapter.py`) |
| CE-F13 | LOW | `PolicyGate.reload` в процессе | модель угроз | CE-I0 | **CLOSED** — ограничение явно указано в модели угроз (`modules/dkp-ce/docs/SECURITY_MODEL.md`): неизменяемость политики гарантирована только для кода вне процесса; в DKP OS решения о правах принимает хост (`HostPolicyGate` только сужает) |
| CE-F14 | LOW | секреты разработки в compose | поставка Hub | поставка Hub | OPEN |
| CE-F15 | INFO | доказательства только Linux, PySide6 не закреплён | CI CE на Windows и Linux с версиями DKP-OS | CE-I0 | **CLOSED в DKP OS** — набор `modules/dkp-ce/dkp_ce_tests` и `tests/test_ce_module.py` идут в CI DKP OS на Windows и Linux (`pytest.ini`, `.github/workflows/tests.yml`); PySide6 закреплён в `requirements.txt`. Отдельная поставка CE вне DKP OS — поставка Hub |
| CE-F16 | HIGH | `skill_id` из Hub становится путём файла | имя кэша — хеш содержимого (контракт 16) | CE-I0 | **CLOSED** — идентификатор проверяется до использования, имя файла в кэше — SHA-256 содержимого; не-zip — отказ (`dkp_ce_tests/security/test_hub_transport.py`) |
| CE-F17 | MEDIUM | скачивание пакета без предела размера | Network Service (CT-NET-006) | CE-I4 | **CLOSED** — предел ответа: JSON — 10 МБ, пакет — 50 МБ, проверка `Content-Length` и чтения (`dkp_ce_tests/security/test_hub_transport.py`) |
| CE-F18 | MEDIUM | копии Hub с хешами паролей, без защиты и подписи | поставка Hub | поставка Hub | OPEN |
| CE-F19 | MEDIUM | восстановление Hub без режима обслуживания | поставка Hub | поставка Hub | OPEN |
| CE-F20 | LOW | повтор неидемпотентных запросов | Network Service (CT-NET-007) | CE-I4 | **CLOSED** — автоматически повторяются только GET и запросы с `Idempotency-Key` (`dkp_ce_tests/security/test_hub_transport.py`) |
| CE-F21 | LOW | подтверждение источника навыка — общим «Да» | интерфейс CE | CE-I3 | **CLOSED** (S-30 E2) — отдельный флажок «Я проверил источник…»; «Да» без отметки ничего не импортирует (`dkp_ce_tests/ui/test_hub_screen_v020.py::test_ce_f21_source_confirmation_is_a_separate_checkbox`) |
| CE-F22 | INFO | `MANIFEST.sha256` с самоссылкой | исключить манифест из самого себя | CE-I0 | **CLOSED — не применимо** (S-30 E2): манифест поставщика в DKP OS не импортирован; происхождение — `modules/dkp-ce/PROVENANCE.md` |
| CE-F23 | INFO | 238 предупреждений тестов | анализ и устранение источников | CE-I0 | OPEN |
| CE-F24 | INFO | `psycopg` без закрепления | закрепить версии | CE-I0 | OPEN |
| CE-F25 | HIGH | создание рабочей копии выключало хуки во всём репозитории пользователя: `git config core.hooksPath` в связанной рабочей копии пишет в общий конфиг репозитория и остаётся после её удаления | конфиг репозитория не менять; хуки — выключать у самой команды | CE-I0 | **CLOSED** — запись удалена, хуки выключаются флагом команды (`integration/test_git_adapter.py::TestHooksAndUserConfig`: конфиг репозитория до и после совпадает). Репозиторий DKP OS не затронут (`core.hooksPath=.githooks`); кто запускал CE v0.2.0 отдельно, проверяет `git config --get core.hooksPath` |
| CE-F26 | HIGH | в DKP OS рабочая копия вклада создавалась рядом с репозиторием пользователя (`.ce_worktrees`): вход вне каталогов модуля, и изолированная среда DKP OS отказывалась проверять вклад | рабочие копии — в каталоге данных CE | 2P | **CLOSED** — `LocalGitAdapter(worktree_root=...)`, в DKP OS — `data_dir/worktrees` (`tests/scenarios/test_scenario_b_contribution.py`: рабочая копия в каталоге данных CE, репозиторий пользователя не меняется, проверка — уровень isolated) |
| CE-F27 | MEDIUM | ИИ CE в DKP OS шёл к HTTP-поставщику из настроек профиля мимо DKP OS (S-25 §8.4), ответ ИИ на экране вклада не показывался; фоновые операции CE — в собственном пуле потоков, мимо общего планировщика (S-25 §9) | поставщик `dkp-os` через `ace.task`; фоновые операции — порт `tasks` | 2P | **CLOSED** — `DkpOsACEProvider`, `help_result`, `HostTaskExecutor` (`tests/scenarios/test_scenario_b_contribution.py`, `test_scenario_e_concurrent.py`, `tests/test_ce_module.py::test_ce_background_work_runs_in_dkp_os_scheduler`) |

## 2. Замечания аудита координатора (S-19 §5)

| ID | Задача | Этап | Статус |
|----|--------|------|--------|
| CE-A01 | `MANIFEST.sha256` содержит ошибочную самоссылку (= CE-F22) | CE-I0 | **CLOSED — не применимо** (= CE-F22) |
| CE-A02 | Реальный запуск PostgreSQL не подтверждён независимыми испытаниями | CE-I2 (изолированная среда) | OPEN |
| CE-A03 | `Dockerfile.hub` требует проверки сборкой | CE-I2 | OPEN |
| CE-A04 | Анализ предупреждений автоматических тестов (= CE-F23) | CE-I0 | OPEN |
| CE-A05 | Полноценный режим обслуживания Hub при восстановлении копии (= CE-F19) | поставка Hub | OPEN |
| CE-A06 | Межсерверное разрешение зависимостей пакетов навыков (KL-CE-013; контракт 16, CT-SKL-005) | CE-I3 | OPEN |
| CE-A07 | Все задачи CLAUDE_PENDING_TASKS (раздел 3 ниже) | по разделам | OPEN |
| CE-A08 | Все нарушения безопасности v0.1.0, сохранившиеся в v0.2.0 (раздел 1: CE-F01…F15 — все сохранились) | по строкам | **CLOSED в DKP OS** как сводный пункт: из CE-F01…F15 открыты только CE-F07 и CE-F14 (поставка Hub, в DKP OS сервер Hub не входит); остальные закрыты тестами по строкам раздела 1 |

## 3. Задачи, переданные интегратору (CLAUDE_PENDING_TASKS, [S-20](../../specifications/2026-12-02_DKP-CE_v0.2.0_CLAUDE_PENDING_TASKS.md))

| ID | Раздел | Задача | Связь с DKP-OS | Статус |
|----|--------|--------|----------------|--------|
| CE-P01 | §1 | Встраивание CE в DKP-OS | через `HostServices` и Plugin Lifecycle, а не `create_embedded_widget` с собственной инфраструктурой (Z-HOST-01…05) | **CLOSED** — `activate(services)`: права, аудит, песочница, задачи, секреты, подпись, ИИ, события — службы DKP OS; окно CE получает службы активированного модуля. Тесты: `tests/test_ce_module.py` (активация, отказ без гранта, снятие при отключении, панель) |
| CE-P02 | §1 | Команды `community.*` в реестре DKP-OS | контракт 1 (Z-EVT-01) | **CLOSED** — `community.status`, `community.task_list`, `community.task_get`, `community.contribution_status`: схемы параметров и результата, право `read`, без кода вклада и сведений об авторе. Изменяющие действия — в окне CE под грантами Permission Manager. Тест: `tests/test_ce_module.py::test_ce_tasks_and_contribution_status_are_dkp_os_commands` |
| CE-P03 | §1 | Приёмочные сценарии внутри DKP-OS | CE-I3 | **CLOSED** — сценарии B (вклад: ИИ, проверка в песочнице, рецензия) и E (три подсистемы одновременно): `tests/scenarios/` |
| CE-P04 | §1 | Профиль данных CE ↔ DKP-OS; аудит через хост | A2 (**CORE**), контракт 12 | **CLOSED** — профиль в пространстве данных модуля (CE-F11); решения политики пишутся в журнал DKP OS (актор `plugin:dkp-ce`), отказ журнала — отказ действия. Тест: `tests/test_ce_module.py::test_ce_activates_and_uses_dkp_os_services` |
| CE-P05 | §2 | Адаптер GitHub; учётные данные — в хранилище DKP-OS | Identity Service (B3), Network Service (B2) | OPEN — адаптера нет; права `github.*` из манифеста DKP OS убраны, чтобы не предлагать пользователю несуществующую возможность. Нужна регистрация приложения GitHub — внешний ресурс, решение владельца |
| CE-P06 | §3 | Промышленная безопасность Hub: OIDC, TLS, Redis для ограничителя частоты, секреты, мониторинг | поставка Hub (C) | OPEN |
| CE-P07 | §4 | Единая песочница CE ↔ DKP-OS | Sandbox Manager (B1) | **CLOSED** — собственные бэкенды CE удалены; проверки вкладов — в Sandbox Manager DKP OS уровня «изолированная среда» (CE-F01…F04, F09); без права `sandbox.run:isolated` — честная недоступность. Тесты: `tests/test_ce_module.py`, сценарии B, E |
| CE-P08 | §5 | Токен Hub и парольная фраза — в хранилище ОС | Identity Service (B3) | **CLOSED в DKP OS** для токена (= CE-F06); парольная фраза есть только на сервере Hub — поставка Hub (CE-P06) |
| CE-P09 | §6 | Подписи пакетов навыков, централизованный подписанный аудит, межэкземплярные зависимости | контракты 12, 16 | OPEN (частично) — подпись пакетов навыков: **CLOSED** (D-083, сценарий C); аудит — журнал DKP OS с цепочкой хешей (контракт 12); межэкземплярные зависимости — CE-A06 |
| CE-P10 | §7 | Внешний аудит модуля, матрицы полномочий, схемы БД и миграций | CE-I2 | OPEN |
| CE-P11 | §8 | KL-CE-006, 009, 010, 011, 012; роли Hub без прямой записи в БД | поставка Hub | OPEN |
| CE-P12 | §9 | Подключение реального DKP-ACE | после ACE-1 (DKP-ACE пока не реализуется) | **CLOSED** — в DKP OS ИИ CE — задачи DKP-ACE в общем планировщике (`DkpOsACEProvider`, `ace.task`; D-084, CE-F27). Сценарий B |
| CE-P13 | §10 | Публичное развёртывание Hub, пилот CE-10, выпуск CE-11 | решения владельца | OPEN |

## 4. Чек-лист интеграции

[ZAI_COMPATIBILITY_REQUIREMENTS](ZAI_COMPATIBILITY_REQUIREMENTS.md) (Z-SEC, Z-HOST, Z-DATA, Z-GIT, Z-EVT, Z-UI, Z-ACE, Z-HUB, Z-CI,
Z-PKG) сохраняется как основа интеграционного чек-листа и выполняется интегратором. Z.ai его не
передаётся без отдельного решения координатора (S-19 §4).
