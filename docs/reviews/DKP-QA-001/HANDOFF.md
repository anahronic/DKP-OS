# DKP-QA-001 — передача на независимый аудит

**Проверяемый коммит:** `3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d` (ветка `phase-1-foundation`,
репозиторий https://github.com/anahronic/DKP-OS). Коммит, из которого собран пакет, — в
`FILE_MANIFEST.json`. Он отличается от проверяемого только документами передачи: код, тесты и
инструменты совпадают.

Полный документ передачи (Governance §10) — [docs/handoffs/DKP-DEV-001_HANDOFF.md](../../handoffs/DKP-DEV-001_HANDOFF.md)
(входит в пакет). Здесь — порядок работы с пакетом.

## Состав пакета (Governance §11)
| Файл | Назначение |
|------|------------|
| `HANDOFF.md` | этот файл |
| `REQUIREMENTS.md` | требования Phase 1 и где они проверяются |
| `CHANGES.md` | что изменилось относительно Phase 0 (`5910d54`) |
| `ARCHITECTURE_SUMMARY.md` | сводка архитектуры после Phase 1 |
| `TEST_RESULTS.md` | результаты тестов, CI, производительность, ручная проверка |
| `KNOWN_LIMITATIONS.md` | открытые ограничения, относящиеся к аудиту |
| `REVIEW_CHECKLIST.md` | что проверить и формат замечаний |
| `REPRODUCTION.md` | как воспроизвести проверку |
| `FILE_MANIFEST.json` | коммит, список файлов, размеры, SHA-256 (создаёт `tools/make_handoff_package.py`) |

Кроме того, в архив входят исходный код (`dkpreadeditor/`, `tests/`, `tools/`, `main.py`),
конфигурация, CI, лицензии и документация проекта. Пути сохраняются.

## Результаты аудита
Оформляются в `docs/reviews/DKP-QA-001/FINDINGS.md` (Governance §12):
* серьёзность: CRITICAL / HIGH / MEDIUM / LOW / INFO;
* поля замечания: ID, описание, место в коде, обоснование, воспроизведение, последствия,
  рекомендуемое исправление, статус.

Ответ разработчика — `RESPONSE.md`.

Учётных данных, токенов, ключей и пользовательских файлов в пакете нет: содержимое каждого файла
проверено `tools/secret_scan.py` при сборке.

---

## R1 — повторная проверка после итерации 1 (2026-12-01)

Итерация 1 (аудитор — ChatGPT, D-036) нашла QA-001-001…005 и отметила KL-002, KL-003 на кандидате
`v1.5.0-rc.1`. Phase 1 → CHANGES_REQUIRED. Исправления — в новом кандидате. Предыдущий пакет
`DKP-QA-001.zip` и его результаты сохраняются без изменений.

| Что | SHA / значение |
|-----|----------------|
| **Проверяемый код (новый кандидат)** | `v1.5.0-rc.2` = **`09df3f46eed63f52fcd9089484a565a720675f53`** |
| Предыдущий кандидат | `v1.5.0-rc.1` = `3e22995b4f90ce5ad8ceed25f4d2b3d7ac23f51d` (тег не перемещался) |
| Коммит с документами передачи R1 | следующий за `09df3f4`; код, тесты и инструменты в нём **совпадают** с `09df3f4` — `FILE_MANIFEST.json` пакета `DKP-QA-001-R1.zip` и `git diff 09df3f4 <коммит передачи> -- dkpreadeditor tests tools` (пусто) |
| SHA-256 архивов | прежних пакетов — [DKP-PRE-PHASE-2_HANDOFF.md](../../handoffs/DKP-PRE-PHASE-2_HANDOFF.md) §3; новых — файл `dist/PACKAGES.sha256` рядом с архивами (архив не может содержать собственный хеш) |
| Локальная проверка | `verify.py tests --scope full` на `09df3f4`: **455 тестов — 450 passed, 0 failed, 0 errors, 0 xfailed, 0 xpassed, 5 skipped** (все с причиной `PLATFORM:`: символические ссылки и права POSIX в Windows), 3 предупреждения сторонних библиотек |
| CI | GitHub Actions на `09df3f4`: Windows и Linux — success (push и PR #1). Тесты с символическими ссылками выполняются на Linux; их результат по журналам не подтверждён — журналы доступны только администраторам, упавших тестов в аннотациях нет |
| Что изменилось | [RESPONSE.md](RESPONSE.md); код: `git diff 3e22995 09df3f4 -- dkpreadeditor tests tools` |

Пакет `DKP-QA-001-R1.zip`:
* исходный код и тесты кандидата;
* `FINDINGS.md`, `RESPONSE.md`, `repro_iteration1.py`;
* этот файл;
* KNOWN_LIMITATIONS, SECURITY_MODEL, CHANGELOG, `PROJECT_STATE.json`;
* `FILE_MANIFEST.json`.

Для повторной проверки:
1. сценарий `repro_iteration1.py` на коде кандидата — все пять замечаний устранены;
2. регрессионные тесты `tests/core/test_qa001.py`, `tests/core/test_safefile.py`,
   `tests/test_kl002_kl003.py`;
3. полный прогон по [REPRODUCTION.md](REPRODUCTION.md) с SHA `09df3f4`.
