# DKP OS

**DKP OS** — бесплатная свободная универсальная вычислительная среда для чтения, создания,
редактирования, обработки, конвертации и исполнения любого цифрового контента. В перспективе это
самостоятельная операционная система на базе Linux. Проект — первый практический шаг к
Дикенократии (<https://dikenocracy.com>). Он создаётся не ради прибыли, а чтобы дать человечеству
универсальный цифровой инструментарий: бесплатно, с открытым кодом, без рекламы, телеметрии и
обязательной регистрации, с полноценной работой офлайн. Подробнее — **[MANIFESTO.md](MANIFESTO.md)**.

> *English:* DKP OS is a free, open universal computing environment — and eventually a Linux-based
> operating system — for reading, creating, editing, processing, converting and running any digital
> content. It is the first practical step towards Dikenocracy: no paid editions, no ads, no hidden
> telemetry, no mandatory registration, full offline operation; commercial AI services are optional.

## Текущее состояние
Основа DKP OS — настольное приложение **DKPReadEditor** (Windows, Linux).
* Стабильная версия — **1.5.0** (`main`, контур Stable): Phase 1, модульное ядро
  ([docs/reports/PHASE_1_REPORT.md](docs/reports/PHASE_1_REPORT.md)).
* Ветка `phase-2-code-studio` — кандидат выпуска **1.6.0-rc.1**: среда разработки, DKP Graphics Studio и
  DKP Audio Studio в составе DKP OS (DKP-DEV-011-R1). Статус — UNDER_REVIEW: ждёт приёмки владельцем;
  независимые аудиты и их рассмотрение — `docs/acceptance/DKP-DEV-011-R1_AUDIT_1.md`, `…_AUDIT_2.md`.
* Ядро без Qt: события, команды, форматы, обработчики, права агентов. Студия PDF. Палитра команд
  (Ctrl+Shift+P). Интерфейс на иврите справа налево.

Подробно — [PROJECT_STATE.md](PROJECT_STATE.md), план — [MASTER_ROADMAP.md](MASTER_ROADMAP.md),
подключение новых возможностей — [docs/PLUGIN_API.md](docs/PLUGIN_API.md).

Что умеет DKPReadEditor (русский, английский и иврит):
- **PDF** — просмотр, поиск, комментарии, заполнение форм, собственноручная и цифровая подпись,
  проверка подписей, работа со страницами, защита паролем, экспорт (в том числе в Word), печать.
- **Документы** Word (DOCX, DOC), ODT, RTF, HTML — редактор с форматированием, таблицами и рисунками.
- **Текстовые файлы** любых видов — номера строк, кодировки, поиск и замена.
- **LaTeX** в стиле Overleaf: исходник и PDF рядом, компиляция встроенным Tectonic, SyncTeX,
  автодополнение, список ошибок, проекты из нескольких файлов.
- **Электронные книги** EPUB, FB2, MOBI, AZW3, CBZ — читалка с темами, шрифтами, оглавлением и
  закладками, а также редактирование книг с сохранением в EPUB и FB2.

Изменения сохраняются автоматически. Все версии файлов хранятся в истории
(`.dkp-history.sqlite` в папке проекта; файл появляется при первом сохранении), к любой можно
откатиться. Фактическая поддержка
форматов — в [docs/FORMAT_REGISTRY.md](docs/FORMAT_REGISTRY.md).

## Установка и запуск (Windows)
```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt -c constraints.txt
```
* **`DKPReadEditor.bat`** или ярлык `DKPReadEditor.lnk` (создаётся `tools\make_shortcut.ps1`) —
  стабильная версия (контур Stable). Если она не установлена, запускается рабочая копия.
* **`DKPReadEditor-dev.bat`** — разрабатываемая версия с отдельным профилем настроек (контур
  Development).
* Напрямую: `.venv\Scripts\python.exe main.py [файлы …]`. Файлы можно перетаскивать в окно.

Контуры Stable, Development и Testing описаны в [ADR 0005](docs/architecture/adr/0005-stable-development-testing.md).

## Тесты
```powershell
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -c constraints.txt
.venv\Scripts\python.exe -m pytest
```
Тесты используют только синтетические документы и изолированный профиль. Они автоматически
запускаются в GitHub Actions. План тестирования — [docs/TEST_PLAN.md](docs/TEST_PLAN.md).

## Документация
| Для кого | Документ |
|----------|----------|
| Пользователям | [ДОКУМЕНТАЦИЯ.md](ДОКУМЕНТАЦИЯ.md) · [DOCUMENTATION_EN.md](DOCUMENTATION_EN.md) · в программе: **Справка → Руководство (F1)** |
| Миссия | [MANIFESTO.md](MANIFESTO.md) |
| Разработчикам и ИИ-агентам | [AGENTS.md](AGENTS.md) · [CLAUDE.md](CLAUDE.md) |
| Управление проектом | [TEAM](docs/governance/TEAM.md) · [DEVELOPMENT_RULES](docs/governance/DEVELOPMENT_RULES.md) · [TASK_REGISTRY](docs/governance/TASK_REGISTRY.md) · [DECISION_LOG](docs/governance/DECISION_LOG.md) · [RISK_REGISTER](docs/governance/RISK_REGISTER.md) · `PROJECT_STATE.json` |
| Архитектура и планы | [ARCHITECTURE](ARCHITECTURE.md) · [MASTER_ROADMAP](MASTER_ROADMAP.md) · [PROJECT_STATE](PROJECT_STATE.md) · [ADR](docs/architecture/adr/README.md) |
| Подключение студий, форматов, команд | [PLUGIN_API](docs/PLUGIN_API.md) · [COMMANDS](docs/COMMANDS.md) |
| Возможности | [FORMAT_REGISTRY](docs/FORMAT_REGISTRY.md) · [FEATURE_MATRIX](docs/FEATURE_MATRIX.md) · [COMPATIBILITY_MATRIX](docs/COMPATIBILITY_MATRIX.md) · [KNOWN_LIMITATIONS](KNOWN_LIMITATIONS.md) · [документы протоколов Дикенократии](docs/PROTOCOL_DOCUMENTS.md) |
| Качество и безопасность | [TEST_PLAN](docs/TEST_PLAN.md) · [SECURITY_MODEL](docs/SECURITY_MODEL.md) · [AI_INTEGRATION](docs/AI_INTEGRATION.md) |
| Зависимости и лицензии | [DEPENDENCIES](docs/DEPENDENCIES.md) · [LICENSE_MATRIX](docs/LICENSE_MATRIX.md) |
| Восстановление | [RECOVERY.md](RECOVERY.md) — резервные копии, аварийное восстановление, передача контекста новому агенту |
| История и передача | [CHANGELOG.md](CHANGELOG.md) · [отчёты](docs/reports/) · [HANDOFF](docs/handoffs/) · [исследования](docs/research/) · [аудиты](docs/reviews/) |
| Исходные ТЗ и решения основателя | [docs/specifications/](docs/specifications/INDEX.md) |

## Технологии
Python 3.12, PySide6 (Qt 6), PyMuPDF, pyHanko, python-docx, olefile, lxml, Pillow, cryptography,
Tectonic (скачивается программой при первой компиляции LaTeX).

## Лицензия
Собственный код DKP OS распространяется по лицензии **GNU Affero General Public License v3.0 or
later** (SPDX: `AGPL-3.0-or-later`). Решение основателя от 2026-12-01
([ADR 0006](docs/architecture/adr/0006-project-license.md)).
* Полный текст лицензии — [LICENSE](LICENSE); краткое уведомление и перечень сторонних
  компонентов — [NOTICE](NOTICE).
* В каждом исходном файле есть заголовок `SPDX-License-Identifier: AGPL-3.0-or-later`.
* Сторонние компоненты сохраняют свои лицензии: [docs/LICENSE_MATRIX.md](docs/LICENSE_MATRIX.md).
* Официальные версии DKP OS распространяются бесплатно, без рекламы, обязательных подписок и
  искусственных ограничений функциональности.
