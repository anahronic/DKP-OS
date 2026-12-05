# DKP-CE — Community Engine для DKP OS

Подсистема добровольных вкладов DKP OS (https://github.com/anahronic/DKP-OS,
миссия: https://dikenocracy.com): путь от идеи до принятого улучшения с
проверяемыми критериями, без обязательной регистрации, сети и ИИ.
Лицензия AGPL-3.0-or-later (см. LICENSE, NOTICE). DKP-OS не изменялся;
CE — самостоятельный встраиваемый модуль (интеграция: docs/CLAUDE_INTEGRATION.md).

## Возможности v0.2.0
- Desktop-приложение PySide6 (9 экранов, RU/EN/HE + RTL, тёмная/светлая тема):
  `python -m dkp_ce`; CLI: `dkp-ce` (init/status/export/delete-data/self-test).
- Каталог задач с явными фильтрами; мастер идеи с проверкой дубликатов и
  ручным утверждением спецификации; CP (Contribution Proximity) — прозрачный
  прогресс по обязательным критериям.
- Реальный локальный Git: worktree на задачу от пинного коммита, патчи, diff;
  оригиналы не изменяются.
- Песочница с честным отключением (docker/podman/bwrap/unshare; без бэкенда —
  только ручной экспорт) + детерминированные ручные доказательства.
- Community Hub (FastAPI, SQLite/PostgreSQL): идемпотентные мутации
  (Idempotency-Key), пагинация, rate limit, роли, запрет самопроверки, два
  независимых ревью для критических изменений, MERGED/RELEASED только по
  внешним доказательствам, production guard (OIDC).
- v0.2.0 «Community Hub в GUI» (экран Hub, 8 вкладок): поиск и фильтрация
  каталога задач; обсуждения — новые темы, ответы, жалобы на сообщения;
  свои вклады и их история изменений; очередь ревью и отправка ревью;
  очередь модерации со снимками целевых объектов; каталог навыков Hub
  (версии, зависимости, совместимость, импорт в другой экземпляр);
  уведомления о состоянии вклада с прочитанностью; вход/регистрация;
  разрешение конфликтов версий прямо в очереди отправки.
- v0.2.0 «Сервер»: уведомления (`/api/v1/notifications`), история изменений
  задач и вкладов (`…/history`), очередь модерации (`/api/v1/reports` со
  снимками), список вкладов с фильтрами (`mine`, `state`), резервное
  копирование и восстановление (JSON-снапшот с SHA-256; `/api/v1/admin/backup`,
  `/admin/restore`, `/admin/backups`), версионируемые миграции БД
  (обновление v0.1.0 → v0.2.0 без потери данных), восстановление соединения
  на клиенте (повторы с экспоненциальной задержкой при обрывах/таймаутах/
  502–504; ответы сервера — без повторов).
- v0.2.0 «Обмен навыками между экземплярами DKP-ACE»: каталог Hub с поиском
  и тегами; публикация только из принятого вклада (merged/released) с
  действующим согласием skill_export; версионирование с lineage
  (`supersedes`); зависимости (навык-цель существует, активен, версия в
  диапазоне); совместимость версий DKP-CE (`dkp_ce_min/max`, semver);
  метаданные; история происхождения (origin); скачивание пакета
  (`…/package`, формат v0.1.0-совместимый) и импорт в другой экземпляр
  с теми же проверками; отзыв с карантином зависимых навыков и
  уведомлением автора.
- Policy Gate (default deny, fail-closed аудит, версии политики; ce-1.1.0 —
  сетевому актору добавлен skills.import для обмена навыками, прочее без
  изменений), аудит с SHA-256-цепочкой, офлайн-outbox с предпросмотром
  payload и явным подтверждением отправки, экспорт/удаление данных, карточки
  результатов (PNG/текст, без трекинга).

## Быстрый старт
```bash
pip install -e .          # ядро + desktop
pip install -e .[dev]      # + тесты и Hub
python -m dkp_ce          # desktop standalone
dkp-ce self-test          # быстрая проверка ядра
QT_QPA_PLATFORM=offscreen python -m pytest tests -q   # тесты (296 passed)
docker compose up         # Hub-пилот: PostgreSQL + uvicorn → :8080/docs
```

## Структура
`src/dkp_ce` (domain/application/policy/ports/adapters/storage/ui/i18n/cli) •
`server/dkp_ce_hub` • `contracts/v1` (JSON Schema) • `tests` (unit/integration/
ui/e2e/security/contract) • `docs` (ARCHITECTURE, USER_GUIDE, API,
SECURITY_MODEL, POLICY_MATRIX, CLAUDE_INTEGRATION, ADR, KNOWN_LIMITATIONS,
IMPLEMENTATION_REPORT, NORMATIVE_BASE) • `evidence` (test-logs, coverage,
screenshots, sbom) • `tools` • `examples` • `.github/workflows/ci.yml`.

Статусы этапов CE-0…CE-11 и оставшиеся задачи: docs/IMPLEMENTATION_REPORT.md
(CE-10/CE-11 требуют людей и владельца; GitHub-адаптер и реальный ACE —
следующие итерации, см. KNOWN_LIMITATIONS). Данные CE — изолированный профиль
`~/.dkp-ce`; сеть и community выключены по умолчанию.
