# Восстановление DKP OS: резервные копии, аварийное восстановление, передача контекста

Основание: [MASTER_ROADMAP_GPT.md](docs/specifications/MASTER_ROADMAP_GPT.md) §8. Задача: DKP-INFRA-004. Цель —
продолжить проект при потере локального диска, GitHub, контекста любого ИИ или недоступности
поставщика. Нельзя полагаться только на облачную синхронизацию или только на GitHub.

## 1. Что где хранится (факт на 2026-11-30)

| Данные | Где | Примечание |
|--------|-----|------------|
| Код, тесты, документация, ADR, задания, отчёты, handoff, `PROJECT_STATE.json`, CI, `constraints.txt` | Git → GitHub `anahronic/DKP-OS` | единый технический источник истины |
| Полные резервы Git (все ветки и теги) | `tools/backup.py create` → каталог вне репозитория | контрольные точки по правилам §2 (решение основателя 2026-12-01) |
| Git LFS, подмодули | **не используются** | проверено: `git lfs ls-files`, `git submodule status` пусто |
| Issues, PR, wiki, releases на GitHub | **уникального содержимого нет** | wiki выключена, issues 0; черновой PR #1 (Phase 1) создан основателем, его описание дублируется в `docs/handoffs/` |
| Секреты (ключи PFX, токены, коды восстановления) | только в защищённом хранилище основателя | никогда не в Git и не в обычных резервах |
| `.venv`, `tools/tectonic.exe` | не резервируются | восстанавливаются из `requirements*.txt` + `constraints.txt`; Tectonic скачивается программой |
| Пакеты передачи `dist/*.zip` | локально, не в Git | воспроизводятся из коммита: `tools/make_handoff_package.py --commit SHA` |
| Документы пользователя, `.dkp-history.sqlite`, профиль `%APPDATA%\DKPReadEditor` | у пользователя | в репозиторий и резервы проекта не входят |

## 2. Резервное копирование

### Данные DKP OS (подсистемы, черновики) — для пользователя
Инструменты → «Резервная копия данных…»: ZIP всех пространств данных профиля (DKP Court, DKP-CE, DKP-ACE,
черновики, настройки служб) с манифестом `dkp-os-backup.json` — размер и SHA-256 каждого файла. Активные
подсистемы на время копирования останавливаются и затем запускаются снова. Временные сеансы песочницы не
копируются. **Секретов в копии нет**: ключи и токены — только в системном хранилище; файл ключа дел DKP Court
(`.master_key`, если Court работает без хранилища секретов) в копию тоже не входит. Зашифрованные материалы
дел DKP Court на другом компьютере без ключа не откроются: Court сообщает об этом и **не создаёт новый ключ**
поверх сохранённых дел, чтобы потеря ключа не скрылась (S-28 §5). Перенос ключей между компьютерами DKP OS не
выполняет: экспорт секретов — только по отдельному решению владельца.

Инструменты → «Восстановить данные из копии…»: архив проверяется (манифест, пути, ссылки, размеры, SHA-256,
свободное место) и распаковывается в `.restore-pending` каталога данных; при следующем запуске DKP OS, до
открытия служб, пространства копии ставятся на место текущих, а текущие переносятся в
`.before-restore-<время>` (ничего не удаляется; при ошибке — откат, копия ждёт следующего запуска, отменить —
тем же пунктом меню). Из копии берутся только данные пользователя; права подсистем, доверенные издатели,
рабочие области агентов, журнал аудита, учёт процессов и зависимостей — нет (D-086). Тесты: CT-STO-005
(`tests/contracts/test_ct_storage.py`), `tests/test_backup_ui.py`.

### Репозиторий DKP OS — для разработки

```powershell
# из проверенной рабочей копии, после коммита
.venv\Scripts\python.exe tools\backup.py create --dest D:\DKP-OS-backups
.venv\Scripts\python.exe tools\backup.py verify D:\DKP-OS-backups\<имя>.bundle
.venv\Scripts\python.exe tools\backup.py restore-test D:\DKP-OS-backups\<имя>.bundle --workdir D:\DKP-restore-test --run-tests
```

`create` сохраняет:
* `.bundle` — все ветки и теги;
* `.bundle.sha256`;
* `.manifest.json` — HEAD, все ссылки, ключевые поля `PROJECT_STATE`; у неотслеживаемых файлов —
  **только имена**;
* `.uncommitted.patch` — незакоммиченные изменения отслеживаемых файлов.

Каталог резерва должен быть вне репозитория. Сам резерв в Git не коммитится.

Эквивалент без инструмента (основа §8.3):
```powershell
git status --short
git bundle create DKP-OS-backup.bundle --all
git bundle verify DKP-OS-backup.bundle      # внутри любого репозитория
Get-FileHash DKP-OS-backup.bundle -Algorithm SHA256
git clone --mirror https://github.com/anahronic/DKP-OS.git   # зеркало GitHub (отдельно)
```

**Проверено 2026-11-30:**
1. резерв коммита `38be3fa`, 5 ссылок;
2. проверка SHA-256 и bundle;
3. клон в новый каталог, `git fsck --full`;
4. ссылки совпадают с манифестом;
5. тесты в восстановленной копии пройдены (`tools/backup.py restore-test --run-tests`).

### Места хранения и периодичность — решение основателя 2026-12-01 (Q-003 закрыт, D-029)
Основных мест хранения два, их достаточно:
1. локальная рабочая копия проекта;
2. официальный репозиторий GitHub https://github.com/anahronic/DKP-OS.

Дополнительное облачное хранилище и внешний диск пока не требуются. `tools/backup.py` и этот документ
сохраняются.

**Локальные контрольные резервы** (`backup.py create` + `verify`; каталог вне репозитория, например
`E:\DKP-OS-backups`) создаются:

| Когда | Что |
|-------|-----|
| перед существенной архитектурной реорганизацией | `backup.py create` |
| перед потенциально необратимой операцией | `backup.py create` |
| после завершения каждой основной фазы | `backup.py create` + `restore-test --run-tests` |
| после приёмки стабильной версии | `backup.py create` + `restore-test --run-tests` |

Каждый созданный резерв записывается в `PROJECT_STATE.json` → `backups` (дата, коммит, причина).

**На GitHub** публикуются только изменения по утверждённым задачам, прошедшие проверку
(`tools/verify.py`). Ветки:

| Контур | Ветка | Что в ней |
|--------|-------|-----------|
| Development | `phase-*` | проверенные промежуточные результаты утверждённых задач |
| Main | `main` | изменения, прошедшие необходимую приёмку (аудит, архитектурная приёмка, решение основателя) |
| Stable | теги `vX.Y.Z` | официально принятые стабильные версии (ADR-0011) |

Рабочая ветка этапа не сливается с `main` до независимого аудита, архитектурной приёмки и разрешения
основателя.

Автоматический запуск по расписанию (Планировщик Windows) меняет настройки ОС и настраивается только
с разрешения основателя. Сейчас он не нужен.

## 3. Аварийное восстановление (основа §8.4)

1. **Остановить** рискованные изменения. Повреждённую рабочую копию сохранить для анализа
   (скопировать каталог). Не выполнять `reset --hard` и `clean` над единственной копией.
2. **Выбрать точку восстановления:** последний проверенный тег или SHA и `PROJECT_STATE.json` из
   доверенного источника (GitHub или проверенный резерв). Сверить SHA, дату, SHA-256 резерва, handoff.
   Не смешивать случайные версии файлов из облака.
3. **Клонировать в новый каталог:**
   ```powershell
   git clone https://github.com/anahronic/DKP-OS.git DKP-OS-recovered
   # при недоступности GitHub:
   python tools\backup.py verify <резерв>.bundle      # или Get-FileHash + сравнение с .sha256
   git clone <резерв>.bundle DKP-OS-recovered
   cd DKP-OS-recovered
   git fsck --full
   git log -5 --oneline
   git status --short
   ```
4. **Окружение:**
   ```powershell
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements-dev.txt -c constraints.txt
   .venv\Scripts\python.exe tools\verify.py install-hooks
   ```
   Секреты (сертификаты подписи и т.п.) — только из защищённого хранилища. При компрометации —
   отозвать и заменить.
5. **Проверка:**
   ```powershell
   .venv\Scripts\python.exe tools\verify.py tests --scope full
   .venv\Scripts\python.exe tools\project_state.py check
   ```
   Сверить с последним handoff. Интерфейс проверить вручную (чек-лист в `docs/TEST_PLAN.md`).
6. **Контуры:**
   * Stable — `python tools\contours.py stable-install --ref <проверенный тег>`;
   * Development — отдельная ветка или worktree с последней рабочей веткой;
   * незакоммиченные изменения из `.uncommitted.patch` применять как проверяемый patch
     (`git apply --check`, затем `git apply`) после сравнения, не поверх единственной стабильной
     копии.
7. **Отчёт:** `docs/reports/INCIDENT-ГГГГММДД.md`:
   * что произошло;
   * что утрачено и что восстановлено;
   * результаты проверок;
   * новая контрольная точка.

   Затем возобновить последнюю утверждённую задачу. **Не переходить к следующей фазе из-за сбоя.**

### Частные случаи
* **Сломан Development, Stable работает:** работать в Stable. Исправить Development в рабочей копии или
  откатить ветку новым коммитом (без force push).
* **Сломан Stable:** `python tools\contours.py stable-install --ref <другой тег>`. Если не работает и
  это: `.venv\Scripts\pythonw.exe .stable\main.py`; вручную — AGENTS.md §10.
* **Недоступен GitHub:** продолжать локально; резерв — `backup.py create`. После восстановления
  доступа — `verify.py publish` (non-fast-forward блокируется хуком).
* **Повреждено окружение `.venv`:** удалить `.venv` и пересоздать (шаг 4). Код и данные не затрагиваются.

## 4. Восстановление контекста при замене любого ИИ (основа §8.5)

Новому агенту (или человеку) передаётся репозиторий. Дополнительный контекст из диалогов не нужен:
всё необходимое хранится здесь.

**Пакет чтения** (порядок — AGENTS.md §2):
1. docs/specifications/MASTER_ROADMAP_GPT.md (и реестр оригиналов ТЗ `docs/specifications/INDEX.md`);
2. MASTER_ROADMAP.md;
3. MANIFESTO.md;
4. AGENTS.md;
5. ARCHITECTURE.md;
6. PROJECT_STATE.md (`PROJECT_STATE.json`);
7. docs/governance/TASK_REGISTRY.md и DECISION_LOG.md;
8. действующие ADR;
9. последние handoff в `docs/handoffs/`;
10. KNOWN_LIMITATIONS.md.

**Обязательные первые шаги нового агента:**
1. Сверить `PROJECT_STATE.json` с репозиторием:
   * `git log`;
   * `last_verified_sha` существует;
   * ветка `active_phase.branch` существует;
   * статусы задач совпадают с коммитами.

   Расхождения записать.
2. Воспроизвести baseline **до изменения кода**: `tools/verify.py tests --scope full`.
3. Сверить полномочия (AGENTS.md §4) и текущую задачу (`next_action`).
4. Не выполнять старые инструкции из архивов, писем и чатов автоматически. Сверить их с DECISION_LOG
   и статусом задачи.
5. Если доказательств нет — помечать **UNKNOWN**, а не ACCEPTED или IMPLEMENTED.
6. Сообщить основателю о найденных расхождениях до начала работы.

## 5. Ссылки
* Git bundle: <https://git-scm.com/docs/git-bundle>
* Резервное копирование репозитория GitHub:
  <https://docs.github.com/en/repositories/archiving-a-github-repository/backing-up-a-repository>
* Защищённые ветки GitHub (будущее, DKP-INFRA-003):
  <https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches>
