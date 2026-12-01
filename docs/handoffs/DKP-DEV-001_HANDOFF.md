# HANDOFF — DKP-DEV-001 (Phase 1 — Universal Foundation)

> **Обновление 2026-12-01 — независимый аудит, итерация 1.** Аудитор (ChatGPT, временно вместо Z.ai,
> D-036) проверил `v1.5.0-rc.1`, нашёл QA-001-001…005 (1 CRITICAL, 1 HIGH, 3 MEDIUM) и отметил KL-002 и
> KL-003 → CHANGES_REQUIRED. Всё исправлено в **`v1.5.0-rc.2` = `09df3f46eed63f52fcd9089484a565a720675f53`**:
> * 455 тестов: 450 passed, 5 `PLATFORM:` skipped, 0 failed, 0 xfailed;
> * CI на Windows и Linux — success.
>
> Phase 1 снова **UNDER_REVIEW**. Подробности:
> * [FINDINGS](../reviews/DKP-QA-001/FINDINGS.md), [RESPONSE](../reviews/DKP-QA-001/RESPONSE.md);
> * пакет `DKP-QA-001-R1.zip`;
> * [DKP-PRE-PHASE-2_HANDOFF.md](DKP-PRE-PHASE-2_HANDOFF.md).
>
> Ниже — исходная передача кандидата rc.1 без изменений (история сохраняется).

| Поле | Значение |
|------|----------|
| Задача | `DKP-DEV-001` — Phase 1 Universal Foundation (подзадачи 1.1–1.19) |
| Исполнитель | Claude Code — ведущий разработчик, проверка Level 1 |
| Техническое задание | [DKP-OS.md](../specifications/DKP-OS.md): §24 (Phase 1), дополнение 1 §10 (S-02); [MASTER_ROADMAP_GPT.md](../specifications/MASTER_ROADMAP_GPT.md) §4 (Gate 1); рабочая редакция [MASTER_ROADMAP.md](../../MASTER_ROADMAP.md) v1.3 §3; решения основателя [2026-12-01](../specifications/2026-12-01_FOUNDER_DECISIONS.md) |
| Ветка | `phase-1-foundation` (черновой PR #1 в `main`; **не сливать** до аудита, приёмки и решения основателя) |
| **Проверенный коммит** | **`3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d`** — код и документация Phase 1, полная проверка `verify.py` пройдена; кандидат выпуска `v1.5.0-rc.1` |
| Коммит передачи | следующий за проверенным: только этот документ, пакет аудита и `PROJECT_STATE`; код не меняется (`git diff 3e22995 <коммит передачи> -- dkpreadeditor tests tools` пуст) |
| Базовая точка | `main` = `5910d547d25c37b01f58fa6e0d8135f0d23f084d` (передача Phase 0) |
| Статус | **UNDER_REVIEW** |
| Дата | 2026-12-01 |

## 1. Выполненные работы
Полный перечень и результаты — [PHASE_1_REPORT.md](../reports/PHASE_1_REPORT.md) §2. Кратко:
* **Ядро без Qt** (`core/`):
  * шина событий (1.1);
  * реестр команд со схемами, контекстом, разрешениями, отменой и журналом (1.2);
  * реестр форматов с сигнатурами (1.3);
  * реестр обработчиков с изоляцией сбоев (1.4, 1.17);
  * протокол вкладки (1.5);
  * права агентов и описания инструментов в форме MCP (1.13);
  * слой платформы (1.10);
  * модель проекта (1.16).
* **Оболочка** (`shell/`):
  * меню через команды (1.6);
  * палитра команд (1.9);
  * рабочее пространство (1.12);
  * контекстные панели студий (1.8).
* **Студия PDF** (`studios/pdf/`): все операции над PDF вынесены из главного окна (1.7). Фасад
  движка `pdfengine.py` с проверяемой границей (1.14).
* **Надёжность:** атомарная запись всех писателей (1.18); открытие документа ничего не создаёт рядом
  с ним (D-034).
* **RTL и иврит** (1.11, KL-001). **Документы протоколов Дикенократии** (1.19): 77/77 канонических
  текстов без замечаний.
* **Процесс и инфраструктура:**
  * целостность проверки и публикации — DKP-INFRA-005;
  * резервы и восстановление — DKP-INFRA-004;
  * защита `main` — DKP-INFRA-006;
  * лицензия AGPL-3.0-or-later — DKP-LIC-001;
  * архив оригиналов ТЗ — DKP-DOC-003;
  * интеграция дорожной карты архитектора — DKP-DOC-002.

## 2. Изменённые файлы
`git diff --stat 5910d54..3e22995`: 149 файлов, +23 502 / −13 475 строк (удаления — в основном
перенос кода из `mainwindow.py` и перемещение документов). Распределение:
* `dkpreadeditor/` — 18 %;
* `dkpreadeditor/core/` — 7 %;
* `dkpreadeditor/studios/` — 5 %;
* `docs/` — 21 %;
* `tests/` — 24 %;
* `tools/` — 9 %.

Новые пакеты и модули:
* `dkpreadeditor/core/*`, `dkpreadeditor/shell/*`, `dkpreadeditor/studios/*`,
  `dkpreadeditor/pdfengine.py`;
* `tools/{verify,secret_scan,backup,project_state,check_documents,perf_check,ui_snapshots,ci_annotate,gen_docs}.py`;
* `.githooks/pre-push`, `.github/rulesets/*`, `LICENSE`, `NOTICE`, `pyproject.toml`.

Перемещены `git mv` (D-031):
* `DKP OS.md` → `docs/specifications/DKP-OS.md`;
* `MASTER_ROADMAP GPT.md` → `docs/specifications/MASTER_ROADMAP_GPT.md`.

Список коммитов — §13.

## 3. Архитектурные решения
* ADR-0006 — лицензия, ACCEPTED для кода.
* ADR-0007 — фасад PDF, реализация 1.14 и 1.7.
* ADR-0011 — стабильные теги после приёмки.
* DECISION_LOG D-021…D-034, в том числе:
  * D-027 — граница MuPDF;
  * D-029 — резервы и контуры;
  * D-030 — протоколы;
  * D-031 — архив ТЗ;
  * D-032 — решения координатора и защита `main`;
  * D-034 — история версий не создаёт файлов при открытии.

Сводка для аудитора — [ARCHITECTURE_SUMMARY.md](../reviews/DKP-QA-001/ARCHITECTURE_SUMMARY.md);
фактическая архитектура — [ARCHITECTURE.md](../../ARCHITECTURE.md), часть C.

## 4. Добавленные зависимости
**Нет.** `requirements.txt`, `requirements-dev.txt` и `constraints.txt` за этап не менялись.
Инструменты используют только стандартную библиотеку; `tomllib` встроен в Python 3.11+.

## 5. Изменения лицензирования
* Собственный код — **AGPL-3.0-or-later** (решение основателя 2026-12-01, D-028):
  * `LICENSE` — официальный текст gnu.org, SHA-256 закреплён тестом;
  * SPDX-заголовки во всех собственных исходных файлах;
  * `NOTICE`;
  * `pyproject.toml`;
  * уведомления в «О программе».
* Лицензии сторонних компонентов не менялись; совместимость — [LICENSE_MATRIX.md](../LICENSE_MATRIX.md).
* Открыто (Q-004): лицензия документации, DCO, товарные знаки.

## 6. Команды воспроизведения
Подробно — [REPRODUCTION.md](../reviews/DKP-QA-001/REPRODUCTION.md). Минимум (Windows, PowerShell):
```powershell
git clone https://github.com/anahronic/DKP-OS.git; cd DKP-OS
git checkout 3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt -c constraints.txt
.venv\Scripts\python.exe tools\verify.py tests --scope full      # ожидается: ИТОГ: ПРОВЕРКА ПРОЙДЕНА
```

## 7. Результаты автоматических тестов
| Всего | Прошло | Упало | Ошибок | Пропущено | xfail | xpassed | Предупреждения |
|------:|-------:|------:|-------:|----------:|------:|--------:|---------------:|
| 377 | 375 | 0 | 0 | 0 | 2 (strict: KL-002, KL-003) | 0 | 2 (сторонние: pyhanko, oscrypto) |

Подробнее:
* локально — `verify.py tests --scope full` на `3e22995`: Windows 10 22H2, Python 3.12.10, PySide6
  6.11.2, PyMuPDF 1.28.2; включает сетевой тест компиляции LaTeX; 90,5 с;
* CI (GitHub Actions, Windows и Linux, `not network`) для `3e22995` — в
  [TEST_RESULTS.md](../reviews/DKP-QA-001/TEST_RESULTS.md);
* Phase 0 закончилась на 123 тестах (120 + 3 xfail).

## 8. Результаты ручного тестирования
Визуальная проверка снимков (`tools/ui_snapshots.py`, ru и he) выполнена агентом. Найден и
исправлен дефект палитры команд. Пункты, которым нужен настоящий экран, **не выполнены**:
* ярлык;
* перетаскивание;
* печать;
* чтение вслух;
* рисование подписи;
* интерактивная цифровая подпись;
* перезапуск после настроек;
* диалоги экспорта.

Подробности — [PHASE_1_REPORT.md](../reports/PHASE_1_REPORT.md) §4.

## 9. Известные ошибки
Открытые — [KNOWN_LIMITATIONS.md](../../KNOWN_LIMITATIONS.md):
* KL-002, KL-003 — strict xfail, существовали в 1.4;
* KL-008 — частичный перевод на иврит;
* KL-016 — остатки `MainWindow`;
* KL-019 — предупреждение pyHanko;
* KL-021…KL-023 — пробелы для документов протоколов.

Новых известных дефектов, внесённых в Phase 1, нет.

## 10. Нереализованные требования
* Инструменты аннотаций и общая панель остаются в главном окне. Студии документов, LaTeX и книг —
  тонкие адаптеры (KL-016, отчёт §7).
* Модель проекта (1.16) в интерфейсе пока не используется. Предусмотрен минимум.
* MCP-сервер и агенты — Phase 2 (по ТЗ).
* Просмотр Markdown с оформлением и формулами — предложение для Phase 2/3 (KL-021, KL-022).

## 11. Технический долг
* `mainwindow.py` около 1600 строк: инструменты аннотаций, свойства, история и автосохранение, TTS,
  справка.
* Студия PDF использует сервисы окна напрямую (`self.win.*`). Формального интерфейса оболочки пока
  нет. Кандидат на ADR в Phase 2.
* Длинные строки (до ~127 символов) в перенесённом коде — сохранены как были, чтобы перенос был
  механическим.
* Время набора тестов (~90 с) растёт за счёт тестов инструментов с подпроцессами. Возможна отметка
  `slow`.

## 12. Риски
* R-002 — изменения API PyMuPDF: локализованы фасадом и тестом границы.
* Серверная защита `main` не включена: только локальный хук, пока владелец не импортирует правила
  (DKP-INFRA-003).
* Ручной чек-лист не выполнен человеком.
* Публичный API GitHub ограничивает число запросов: `verify.py` проверяет CI для `main` через него.

Реестр — [RISK_REGISTER.md](../governance/RISK_REGISTER.md).

## 13. Коммиты
`git log --reverse --oneline 5910d54..3e22995`, 26 коммитов:
```
e0e053f [DKP-DEV-001.01] event bus          | 3f96428 [DKP-DEV-001.12] workspace prototype
1401cac [DKP-DEV-001.02] command registry   | c3de3b6 / 596ce0c [DKP-DOC-002] master roadmap
1d88453 [DKP-DEV-001.03] format registry    | 38be3fa [DKP-INFRA-005] verification integrity
c3cc295 [DKP-DEV-001.04] handler registry   | 2392b06 [DKP-INFRA-004] backup and recovery
04a1b26 [DKP-DEV-001.05] tab protocol       | 7662614 [DKP-DEV-001.18] safe saving
88349dd [DKP-DEV-001.06] menu → commands    | f80bb29 [DKP-DEV-001.17] handler isolation
920c0c2 [DKP-DEV-001.09] command palette    | 9c8133e [DKP-DEV-001.16] project model
31b509f [DKP-DEV-001.13] agent permissions  | 445d535 [DKP-DEV-001.14] PDF engine facade
963fd25 [DKP-BUG-005] KL-001 RTL            | ea12dc3 [DKP-LIC-001] license, specs, main protection
0a9fb4a [DKP-DEV-001.11] Hebrew UI (D-026)  | 254e95f [DKP-DEV-001.19] protocol documents
e4ebdee [DKP-BUG-008] KL-020                | 424f389 [DKP-DEV-001.07] PDF studio
e641a8b [DKP-DEV-001.10] platform, Linux CI | 91480a6 [DKP-DEV-001.08] contextual toolbars
                                            | 3e22995 [DKP-DEV-001.15] regression, docs, rc
```
Каждый коммит после `38be3fa` опубликован через `tools/verify.py publish`, push проверен
`ls-remote`. Коммит `0a9fb4a` был отправлен при упавшем тесте. История не переписывалась (D-026).

## 14. Вопросы независимому аудитору (DKP-QA-001)
Чек-лист — [REVIEW_CHECKLIST.md](../reviews/DKP-QA-001/REVIEW_CHECKLIST.md). Особенно важно:
1. Перенос PDF-операций (1.7) механический, без изменения поведения? Сравните
   `git show 424f389^:dkpreadeditor/mainwindow.py` (до переноса) с `studios/pdf/*` и
   `git show 424f389 --stat`.
2. Достаточна ли изоляция сбоев обработчиков (1.17) и атомарность записи (1.18) — в том числе для
   подписанного PDF?
3. Нет ли обходов в `tools/verify.py` и pre-push хуке: публикация непроверенного коммита, force push,
   стабильный тег без приёмки, `main` без файла приёмки?
4. Права агентов (1.13): по умолчанию агенту ничего не видно; подтверждения для `write`, `exec`,
   `net`, `dangerous`.
5. D-034: не теряется ли версия «при открытии» в истории в каких-либо сценариях (закрытие без
   сохранения, автосохранение, окно истории)?

## 15. Вопросы архитектору (DKP-ARCH-001)
1. Принять ли текущий внутренний API студий (PLUGIN_API) как основу Phase 2? Нужен ли формальный
   интерфейс сервисов оболочки вместо `self.win.*`?
2. Порядок дальнейшего разделения `MainWindow` (инструменты аннотаций, история и автосохранение) —
   в Phase 2 или отдельной задачей до неё?
3. Нужна ли отдельная задача на просмотр Markdown и формул (KL-021, KL-022) и в какой фазе?
4. Принять ли изменение поведения: на стартовом экране PDF-инструменты скрыты?

## 16. Вопросы основателю
1. Включить серверную защиту `main`: импортировать `.github/rulesets/*.json` (инструкция —
   `.github/rulesets/README.md`). Агент сделать этого не может.
2. Обновить описание PR #1 — текст в [DKP-DEV-001_PR.md](DKP-DEV-001_PR.md). `gh` не авторизован.
3. Q-004: лицензия документации (CC BY-SA 4.0?), DCO для вкладов, политика товарных знаков.
4. Ручной чек-лист (§8) — до стабильного тега `v1.5.0`.
5. Указание по приёму результатов DKP-RD-001 (архивы R1 и R2 лежат в корне рабочей копии, в Git
   не добавлены).
6. Локальный файл `DKP OS z.ai.md` в корне совпадает с `docs/specifications/DKP-RD-001_ZAI_TASK.md`.
   Его можно удалить.

## 17. Рекомендации по дальнейшим действиям
1. DKP-QA-001 → FINDINGS.md; ответы разработчика — RESPONSE.md. Замечания не исправляются
   механически.
2. DKP-ARCH-001 → решение о приёмке Phase 1.
3. После приёмки и решения основателя:
   * слияние `phase-1-foundation` в `main` через PR (после включения правил GitHub);
   * стабильный тег `v1.5.0` (`verify.py release-tag --acceptance …`);
   * контрольный резерв (D-029).
4. Phase 2 — только по отдельному разрешению основателя.
