# Architecture Decision Records

Каждое существенное архитектурное решение оформляется файлом `NNNN-название.md` по
[шаблону](TEMPLATE.md) (Governance §8). Статусы: PROPOSED · ACCEPTED · REJECTED · SUPERSEDED.
Решение со статусом PROPOSED не действует до утверждения. Хронология всех решений, в том числе
мелких, — [DECISION_LOG.md](../../governance/DECISION_LOG.md).

| № | Решение | Автор | Статус |
|---|---------|-------|--------|
| [0001](0001-python-qt-core.md) | Python 3.12 и PySide6/Qt 6 — ядро платформы | Claude Code | ACCEPTED |
| [0002](0002-integrate-existing-engines.md) | Интеграция готовых движков вместо самостоятельной реализации | Claude Code | ACCEPTED |
| [0003](0003-command-registry.md) | Единый реестр команд — единственный путь выполнения действий | Claude Code | ACCEPTED (реализация — Phase 1) |
| [0004](0004-linux-based-os.md) | DKP OS на основе ядра Linux | ТЗ §20 | ACCEPTED |
| [0005](0005-stable-development-testing.md) | Контуры Stable / Development / Testing | Claude Code | ACCEPTED |
| [0006](0006-project-license.md) | Лицензия проекта (рекомендуется AGPL-3.0-or-later) | Claude Code | **PROPOSED — ждёт основателя** |
| [0007](0007-pdf-backend.md) | PyMuPDF остаётся; фасад PDF-движка | Claude Code | ACCEPTED |
| [0008](0008-git-workflow.md) | Ветки, теги, версии | Claude Code | ACCEPTED; правило стабильных тегов заменено ADR-0011 |
| [0009](0009-mission-constraints.md) | Ограничения миссии | основатель / Claude Code | ACCEPTED |
| [0010](0010-testing-strategy.md) | Стратегия тестирования | Claude Code | ACCEPTED |
| [0011](0011-release-acceptance.md) | Стабильные теги и переходы фаз — только после приёмки | ChatGPT (основа §6) | ACCEPTED; частично заменяет 0008 |
| [0012](0012-universal-engine-adapter.md) | Universal Engine Adapter: реестры движков и возможностей, супервизор, JobSpec, изоляция | Z.ai / Claude Code | ACCEPTED концептуально (S-11 §7); реализация — Phase 3+ |
| [0013](0013-code-editor.md) | Редактор Code Studio: QPlainTextEdit + Pygments; Monaco — возможная замена | Claude Code | ACCEPTED (обратимое, Phase 2) |
| [0014](0014-terminal.md) | Встроенный терминал: ConPTY/PTY + модель экрана pyte + свой разборщик VT | Claude Code | ACCEPTED (обратимое, Phase 2) |
| [0015](0015-agent-integration.md) | ИИ-агенты: официальный CLI (stream-json) + MCP-сервер подтверждений DKP OS | Claude Code | ACCEPTED (обратимое, Phase 2) |
| [0016](0016-mcp-over-command-registry.md) | Инструменты DKP OS для агентов: MCP поверх реестра команд | Claude Code | ACCEPTED (обратимое, Phase 2, S-21 §5) |
| [0017](0017-core-contracts-v1.md) | Контракты ядра v1 (2M): версии, хранилище, события 1.1, аудит, Git и рабочие области, задачи и процессы, общая остановка ИИ, права, манифест, `HostServices` | Claude Code | ACCEPTED (обратимое, Phase 2, S-22 §2) |
| [0018](0018-sandbox-manager.md) | Sandbox Manager (2N): уровни, политика без понижения, гарантии по пробному запуску, AppContainer (Windows), bubblewrap (Linux), порт модуля | Claude Code | ACCEPTED (Phase 2, S-25 §5) |
| [0019](0019-subsystems-and-module-manager.md) | Подсистемы: рабочие копии в `modules/`, уровни доверия (встроенные — в процессе через `HostServices`, внешние — никогда), менеджер модулей, порт ui | Claude Code | ACCEPTED (Phase 2, S-25 §11) |
