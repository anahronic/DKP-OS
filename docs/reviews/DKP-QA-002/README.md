# DKP-QA-002 — пакет независимого технического аудита Phase 2

| Поле | Значение |
|------|----------|
| Аудит | DKP-QA-002, Phase 2 «Code Studio and AI Hub» (подфазы 2A–2M) |
| Основание | [S-23](../../specifications/2026-12-03_DKP-ARCH-006_PHASE-2-CONDITIONAL-ACCEPTANCE.md) §11 |
| Состояние | аудит проведён координатором (S-24 §2); замечания [устранены](RESPONSE.md); [итоговый отчёт](FINAL_REPORT.md) — повторная проверка R1 |
| Проверяемый код | коммит и прогоны CI — в [документе передачи DKP-DEV-002](../../handoffs/DKP-DEV-002_HANDOFF.md) §0 и в `FILE_MANIFEST.json` пакета |

## 1. Что получает аудитор

Повторная проверка после исправлений (R1) — пакеты `DKP-QA-002-R1*`. Пакеты первой проверки
(`DKP-QA-002*` без R1, код `a282ffa`) сохранены без изменений.

| Артефакт | Как получить | Зачем |
|----------|--------------|-------|
| **Исходный код** проверяемого коммита | `dist/DKP-QA-002-R1-source.zip` (`git archive`, весь репозиторий без истории) или `dist/DKP-QA-002-R1.bundle` (`git clone DKP-QA-002-R1.bundle`, вся история ветки) либо GitHub `anahronic/DKP-OS`, ветка `phase-2-code-studio` | проверка кода и воспроизведение испытаний |
| Diff исправлений | `dist/DKP-QA-002-R1-fixes.diff` (`git diff 4aa21a6 858d6a5`) | что изменилось после первой проверки |
| Документы аудита | `dist/DKP-QA-002-R1.zip`: этот каталог (с итоговым отчётом), передача DKP-DEV-002, контракты, анализ угроз, ограничения, решения | что проверять и с чем сверять |
| Контрольные суммы | `FILE_MANIFEST.json` в каждом ZIP; SHA-256 архивов — в отчёте основателю | целостность |

Одного пакета документов недостаточно (S-23 §11): все утверждения проверяются на коде и
воспроизводятся командами из [REPRODUCTION](REPRODUCTION.md).

## 2. Охват (S-23 §11)

| Область | С чего начать | Список проверок |
|---------|---------------|-----------------|
| Архитектура | `ARCHITECTURE.md` ч. C–D, ADR-0013…0017 | [REVIEW_CHECKLIST](REVIEW_CHECKLIST.md) §1 |
| Безопасность | `docs/SECURITY_MODEL.md`, `docs/SELF_DEVELOPMENT_THREATS.md` | §2 |
| Исходный код | `dkpreadeditor/core`, `agents`, `studios`, `shell` | §3 |
| Контракты ядра | `docs/contracts/README.md`, `DKP_CORE_CONTRACTS.md`, `tests/contracts/` | §4 |
| Управление процессами | `core/processes.py`, `core/tasks.py`, `core/platform.py` | §5 |
| Разрешения | `core/grants.py`, `core/permissions.py`, `agents/tools.py`, `agents/policy.py` | §6 |
| Журнал аудита | `core/audit.py`, `core/redaction.py` | §7 |
| Изоляция рабочих пространств | `core/workspaces.py`, `core/storage.py`, `core/safefile.py` | §8 |
| Лицензирование | `docs/LICENSE_MATRIX.md`, `NOTICE`, `tools/license_check.py` | §9 |
| Воспроизводимость тестов | `tools/verify.py`, CI `.github/workflows/` | §10 |
| Сохранение функциональности Phase 1 | тесты Phase 1, Stable 1.5.0 не менялась | §11 |
| Готовность к следующим фазам | `PROPOSAL_APPLICATION_CAPABILITIES.md`, KNOWN_LIMITATIONS | §12 |

## 3. Известное заранее (не требуется находить заново)

KNOWN_LIMITATIONS KL-028…040; KL-035 (необъяснённый SIGSEGV на Linux, исследование —
`docs/investigations/KL-035.md`) открыта; отсутствующие гарантии безопасности — `docs/contracts/README.md` §5.
Ценнее всего замечания, которые эти документы не покрывают или опровергают.

## 4. Формат замечаний

Как в DKP-QA-001: идентификатор `QA-002-NNN`, уровень (CRITICAL, HIGH, MEDIUM, LOW, INFO), область,
файл и строка или тест, шаги воспроизведения, ожидаемое и фактическое поведение, рекомендация.
