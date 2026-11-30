# Журнал изменений

Формат — [Keep a Changelog](https://keepachangelog.com/ru/1.1.0/); версии — SemVer ([ADR 0008](docs/architecture/adr/0008-git-workflow.md)).

## [Unreleased]
Phase 1 — Universal Foundation (в работе).

## [1.4.1] — 2026-11-30 — Phase 0
Проверка: 123 автотеста (120 проходят, 3 strict xfail — ошибки 1.4), CI зелёный.
**Ручной чек-лист `docs/TEST_PLAN.md` не выполнялся** (печать, TTS, перетаскивание, диалоги
подписи) — рекомендуется владельцу.

### Исправлено (ошибки, существовавшие до реорганизации)
- **KL-004:** PDF с паролем не открывался: окно ввода пароля повторялось бесконечно (PyMuPDF 1.28).
- **KL-006 (безопасность):** правка PDF с паролем и сохранение молча удаляли пароль.
- **KL-007 (безопасность):** после «Сохранить защищённую копию» обычное сохранение шифровало оригинал
  паролем копии. Уменьшенная копия защищённого PDF теперь тоже защищена.
- **KL-005:** после закрытия вкладки PDF фоновые таймеры обращались к закрытому документу.

### Добавлено
- Изолированный профиль данных `DKP_PROFILE_DIR`; по умолчанию поведение не изменилось.
- Контуры Stable / Development / Testing: `tools/contours.py`, `DKPReadEditor-dev.bat`.
  `DKPReadEditor.bat` и ярлык запускают Stable.
- Автотесты (pytest + pytest-qt): все поддерживаемые форматы, Unicode, иврит, математика, PDF,
  подписи, LaTeX. CI на GitHub Actions.
- `constraints.txt` — воспроизводимая установка зависимостей.
- Документация: MANIFESTO, AGENTS, CLAUDE, ARCHITECTURE, MASTER_ROADMAP, PROJECT_STATE,
  KNOWN_LIMITATIONS, LICENSE_MATRIX, DEPENDENCIES, FORMAT_REGISTRY, FEATURE_MATRIX, TEST_PLAN,
  SECURITY_MODEL, COMPATIBILITY_MATRIX, AI_INTEGRATION, ADR 0001–0010, отчёт Phase 0.

## [1.4] — до 2026-11-30
Исходная версия DKPReadEditor (тег `baseline-1.4`): PDF, Word/ODT/RTF/HTML, текст, LaTeX,
электронные книги, история версий, цифровая подпись. Подробно — `ДОКУМЕНТАЦИЯ.md`.
