# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""События ИИ-агента в форме, не зависящей от поставщика (2E).

Адаптер поставщика (Claude Code, Codex) переводит вывод своего официального интерфейса в эти
события; панель агента и учёт изменений работают только с ними.

Модуль не импортирует Qt.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# виды событий
SESSION = "session"          # сеанс начат: session_id, model, mode, cwd
TEXT = "text"                # текст ответа агента
TOOL = "tool"                # агент вызывает инструмент: id, name, input; text — краткое описание
TOOL_RESULT = "tool_result"  # результат инструмента: id, error; text — вывод (сокращённый)
LIMITS = "limits"            # сведения о лимитах подписки или API
RETRY = "retry"              # повтор запроса к API
DENIED = "denied"            # действие отклонено (правилами или пользователем)
RESULT = "result"            # ход завершён: ok, session_id, cost, turns, duration_ms, denials, text
ERROR = "error"              # ошибка запуска или протокола
INFO = "info"                # прочие сведения


@dataclass
class AgentEvent:
    kind: str
    text: str = ""
    data: dict = field(default_factory=dict)
    nested: bool = False     # событие подзадачи (субагента)


@dataclass
class RunOptions:
    """Параметры одного хода агента."""
    prompt: str
    cwd: str
    mode: str = "default"
    model: str = ""
    resume: str = ""
    max_turns: int = 0
    max_budget_usd: float = 0.0
    user_mcp: bool = False     # подключать MCP-серверы из настроек пользователя


@dataclass
class ApprovalEndpoint:
    """Куда адаптер направляет запросы подтверждений (локальный мост DKP OS). ``tools_script`` — MCP-сервер
    инструментов DKP OS (2H); пусто — инструменты агенту не подключаются."""
    port: int
    token: str
    python: str
    server_script: str
    tools_script: str = ""
