# Phase 1 — заключительная проверка и приёмка выпуска v1.5.0

| Поле | Значение |
|------|----------|
| Основание | [S-13](../specifications/2026-12-02_FUNCTIONAL-PRIORITY_PHASE-2-AUTHORIZATION.md) §3: повторный полный аудит не требуется; проверить исправления CRITICAL и HIGH, отсутствие регрессий и обязательные критерии приёмки |
| Проверил | Claude Code, 2026-12-02 |
| Кандидат | `v1.5.0-rc.2` = `09df3f46eed63f52fcd9089484a565a720675f53` |
| Выпуск | `1.5.0` — ветка `phase-1-foundation` (PR #1); код = rc.2 + исправление DKP-BUG-014 + номер версии |
| Решение | **ACCEPTED** — выпуск **v1.5.0** утверждён |
| Утверждение | основатель утвердил Phase 1; координатор (главный архитектор) — [S-14](../specifications/2026-12-02_PHASE-1-FINAL-ACCEPTANCE.md), 2026-12-02: Phase 0 и Phase 1 — ACCEPTED; DKP-QA-001 и DKP-ARCH-001 — ACCEPTED / CLOSED; выпуск v1.5.0 — AUTHORIZED; Phase 2 — APPROVED |
| Слияние | PR #1 в `main` через GitHub с обязательными проверками (без обхода правил сервера) |
| Тег | `v1.5.0` — на проверенный коммит слияния в `main`: `tools/verify.py release-tag --tag v1.5.0 --acceptance docs/acceptance/PHASE_1_ACCEPTANCE.md` |

## 1. Результат проверки
| Что | Как проверено | Результат |
|-----|---------------|-----------|
| QA-001-001 (CRITICAL), запись через подменённый временный файл | сценарий аудитора [repro_iteration1.py](../reviews/DKP-QA-001/repro_iteration1.py) на текущем коде; регрессионные тесты `tests/core/test_qa001.py`, `tests/core/test_safefile.py` | вариант с жёсткой ссылкой (Windows, без прав администратора): посторонний файл не изменён; вариант с символической ссылкой — тесты на Linux CI (§2) |
| QA-001-002 (HIGH), права вызывающего | тот же сценарий; `tests/core/test_qa001.py` | вызов без прав → `permission_denied` |
| QA-001-003…005 (MEDIUM) | тот же сценарий | манифест без `integrity` отклонён; NaN отклонён; значения по умолчанию не общие |
| Регрессии | полный прогон `verify.py tests --scope full` (§2); CI Windows и Linux | см. §2 |
| Gate 1 | тесты реестров обработчиков и форматов (новый формат и студия без правки `MainWindow`), «меню ↔ реестр», сохранение состояния и атомарная запись, изоляция обработчиков | входят в полный прогон, проходят |
| KL-002 — условие приёмки | предупреждение над документом; «Сохранить» спрашивает; **автосохранение** | **найден и исправлен дефект DKP-BUG-014**: автосохранение (по умолчанию каждые 5 с) перезаписывало исходный DOCX с формулами без вопроса. Теперь оно отключено для такого файла, об этом сказано в предупреждении. Тест `test_kl002_autosave_never_overwrites_formulas` до исправления падал |
| Ручная проверка, защита `main` | основатель (S-13 §3) | выполнено; `verify.py protection`: `main` защищена, правила `deletion`, `non_fast_forward`, `pull_request`, `required_status_checks` |

KL-002 принимается как документированное ограничение: структура формул при записи не сохраняется,
обратимое редактирование OMML — backlog Document Studio (MASTER_ROADMAP §6).

## 2. Тесты
| Прогон | Всего | Прошло | Упало / ошибок | Пропущено |
|--------|------:|-------:|---------------:|----------:|
| Локально, Windows 10, `--scope full`, код выпуска 1.5.0 | 457 | 452 | 0 / 0 | 5 (`PLATFORM:`) |
| CI Linux (ubuntu-latest), rc.2 `09df3f4`, `--scope ci`, задание 142989626950 | 454 (+1 сетевой исключён) | 454 | 0 / 0 | 0 |
| CI Windows (windows-latest), rc.2 `09df3f4`, задание 142989627618 | — | success | 0 / 0 | 5 (`PLATFORM:`) |
| **CI Linux, коммит выпуска `1b4209e`**, `--scope ci`, задание 143287725386 | 456 | 456 | 0 / 0 | 0 |
| **CI Windows, коммит выпуска `1b4209e`**, задание 143287725750 | 456 | 455 | 0 / 0 | 1 (`PLATFORM:` права POSIX) |

**Платформенные пропуски (S-13 §3: метка не доказательство).** Пять тестов, пропущенных в Windows,
выполнены на Linux и прошли. Проверено по JUnit-отчёту задания Linux (артефакт
`test-results-ubuntu-latest` запуска 46744300901) и по его журналу:

| Тест | Windows | Linux CI |
|------|---------|----------|
| `test_qa001.py::test_qa001_001_planted_symlink_temp_does_not_overwrite_foreign_file` | PLATFORM: нет прав на символические ссылки | passed |
| `test_qa001.py::test_qa001_001_manifest_symlink_target_refused` | то же | passed |
| `test_safefile.py::test_planted_symlink_at_temp_name_does_not_redirect_write` | то же | passed |
| `test_safefile.py::test_target_symlink_is_refused` | то же | passed |
| `test_safefile.py::test_permissions_preserved_on_update` | PLATFORM: права POSIX | passed |

С этого выпуска CI публикует итог прогона и список пропусков аннотацией (`tools/ci_annotate.py`):
результат по платформам виден и без доступа к журналам. На коммите выпуска аннотация Linux: «456 tests, 456 passed, 0 failing,
0 xfailed, 0 skipped». На Windows-сервере GitHub символические ссылки разрешены, поэтому там пропущен
только тест прав POSIX; он выполнен на Linux.

Между rc.2 и выпуском изменены только исправление DKP-BUG-014, его тест, номер версии и сводка CI.
Задания CI на коммите выпуска должны быть зелёными до слияния: этого требуют правила `main`.

## 3. Что остаётся открытым
* KL-002 (запись OMML) — backlog Document Studio.
* KL-024…KL-026 (политика `safefile`) — описаны в KNOWN_LIMITATIONS, не блокируют выпуск.
* Q-004 — решает основатель; не блокирует Phase 2 (S-13 §5).
* Замечания исследования DKP-RD-001 — backlog Phase 3.

## 4. Утверждение (2026-12-02)
Основатель официально утвердил Phase 1. Координатор изучил этот документ, репозиторий, PR #1, историю
коммитов и результаты CI ([S-14](../specifications/2026-12-02_PHASE-1-FINAL-ACCEPTANCE.md)):
* Phase 0 — ACCEPTED; Phase 1 — ACCEPTED;
* DKP-QA-001 и DKP-ARCH-001 — ACCEPTED / CLOSED; повторный полный аудит Phase 1 не требуется;
* платформенные пропуски приняты: сценарии выполнены на Linux;
* KL-002 — документированное ограничение; редактирование и запись OMML — backlog Document Studio;
* выпуск **v1.5.0** — AUTHORIZED; Phase 2 (DKP-DEV-002) — APPROVED.

**Выпуск (2026-12-02):** PR #1 слит в `main` с обязательными проверками — коммит слияния `e2c9c29acc99c19d9fefea7c12a2b021f70ed2c4`
(содержимое совпадает с проверенным `a040fb6`); полный прогон на нём — 452 passed, 5 `PLATFORM:`; CI
`main` — success. Тег `v1.5.0` → `e2c9c29`; [GitHub Release](https://github.com/anahronic/DKP-OS/releases/tag/v1.5.0); Stable — `v1.5.0`; резервная копия
`DKP-OS-20261202T074600Z-e2c9c29acc.bundle`. Прежние теги не перемещались.
