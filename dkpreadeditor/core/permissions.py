# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Разрешения ИИ-агентов и фильтр доступных им команд (DKP-DEV-001.13, ADR-0003, SECURITY_MODEL.md).

Подготовка к Phase 2 (MCP-сервер приложения). Сам сервер здесь не реализуется.

Принципы:
* **По умолчанию агенту не видна ни одна команда.** Пустая политика — ничего не разрешено.
* Команда видна агенту, только если одновременно выполнено следующее:
  - её идентификатор подходит под шаблон ``allow`` и не подходит под ``deny`` (``deny`` важнее);
  - все её разрешения входят в ``granted`` политики;
  - команда не требует интерактивного интерфейса (``ui``), если политика его не выдала явно.
* Разрешения из ``confirm`` (по умолчанию ``write``, ``exec``, ``net``, ``dangerous``) требуют
  подтверждения пользователя **при каждом вызове**. Без функции подтверждения вызов отклоняется.
* Описания команд отдаются как инструменты с JSON Schema параметров (совместимо с MCP). Имя
  инструмента — идентификатор команды, где ``.`` заменена на ``__`` (в именах MCP и API точки
  недопустимы).
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from typing import Callable

from .commands import PERMISSIONS, Caller, Command, CommandError, CommandRegistry
from .schema import thaw

DEFAULT_CONFIRM = frozenset({"write", "exec", "net", "dangerous"})
TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


@dataclass(frozen=True)
class AgentPolicy:
    agent: str
    granted: frozenset = frozenset()
    allow: tuple = ()
    deny: tuple = ()
    confirm: frozenset = field(default=DEFAULT_CONFIRM)
    require_permissions: bool = False   # скрывать команды без объявленных разрешений (MCP, 2H)

    def __post_init__(self):
        for name in ("granted", "confirm"):
            object.__setattr__(self, name, frozenset(getattr(self, name)))
        object.__setattr__(self, "allow", tuple(self.allow))
        object.__setattr__(self, "deny", tuple(self.deny))
        unknown = (self.granted | self.confirm) - set(PERMISSIONS)
        if unknown:
            raise ValueError(f"Неизвестные разрешения: {sorted(unknown)}")

    def caller(self) -> Caller:
        return Caller("agent", self.agent, permissions=self.granted)

    def permits(self, cmd: Command) -> bool:
        if not any(fnmatch.fnmatchcase(cmd.id, p) for p in self.allow):
            return False
        if any(fnmatch.fnmatchcase(cmd.id, p) for p in self.deny):
            return False
        if self.require_permissions and not cmd.permissions:
            return False
        return cmd.permissions <= self.granted

    def needs_confirmation(self, cmd: Command) -> bool:
        return bool(cmd.permissions & self.confirm)


def tool_name(command_id: str) -> str:
    name = command_id.replace(".", "__")
    if not TOOL_NAME.match(name):
        raise ValueError(f"Идентификатор {command_id} не преобразуется в имя инструмента")
    return name


def command_id(tool: str) -> str:
    return tool.replace("__", ".")


def visible_commands(registry: CommandRegistry, policy: AgentPolicy, only_available: bool = False) -> list[Command]:
    cmds = [c for c in registry.list() if policy.permits(c)]
    if only_available:
        cmds = [c for c in cmds if registry.context_ok(c)[0]]
    return cmds


def tool_descriptors(registry: CommandRegistry, policy: AgentPolicy) -> list[dict]:
    """Описания инструментов для агента (формат MCP ``tools/list``)."""
    out = []
    for c in visible_commands(registry, policy):
        notes = []
        if c.side_effects:
            notes.append(f"Побочные эффекты: {c.side_effects}.")
        if c.permissions:
            notes.append(f"Разрешения: {', '.join(sorted(c.permissions))}.")
        if policy.needs_confirmation(c):
            notes.append("Требует подтверждения пользователя.")
        if c.context:
            notes.append(f"Доступна в контексте: {', '.join(c.context)}.")
        desc = " ".join([c.title + ".", c.description, *notes]).strip()
        # «только чтение» — лишь команды, которые не меняют файлы, не запускают процессы и код, не
        # обращаются к сети (S-21 §5: например, debug.evaluate выполняет код в отлаживаемой программе)
        read_only = bool(c.permissions) and c.permissions <= {"read"}
        out.append({"name": tool_name(c.id), "title": c.title, "description": desc, "inputSchema": thaw(c.params),
                    "annotations": {"readOnlyHint": read_only,
                                    "destructiveHint": bool(c.permissions & {"write", "dangerous"}),
                                    "openWorldHint": "net" in c.permissions}})
    return out


def execute_for_agent(registry: CommandRegistry, policy: AgentPolicy, tool_or_id: str, params: dict | None = None,
                      confirm: Callable[[Command, dict], bool] | None = None, token=None):
    """Выполнение команды от имени агента: видимость, подтверждение, затем обычный ``execute`` (права
    вызывающего проверяются реестром непосредственно перед исполнением). ``token`` — отмена."""
    cid = command_id(tool_or_id)
    cmd = registry.get(cid)
    if cmd is None or not policy.permits(cmd):
        # агенту не сообщается, существует ли скрытая команда
        raise CommandError("unknown_command", "команда недоступна агенту", cid)
    params = dict(params or {})
    if policy.needs_confirmation(cmd):
        if confirm is None or not confirm(cmd, params):
            raise CommandError("permission_denied", "пользователь не подтвердил действие", cid)
    return registry.execute(cid, params, caller=policy.caller(), token=token)


def submit_for_agent(registry: CommandRegistry, policy: AgentPolicy, tool_or_id: str, params: dict | None = None, *,
                     on_done: Callable[[bool, object], None], confirm: Callable[[Command, dict], bool] | None = None,
                     token=None, correlation_id: str = "", budget=None, guard=None):
    """Неблокирующий вариант ``execute_for_agent`` (S-22 §2): те же проверки, длительная часть команды —
    в общем планировщике задач. Итог — ``on_done(ok, результат | CommandError)``."""
    cid = command_id(tool_or_id)
    cmd = registry.get(cid)
    if cmd is None or not policy.permits(cmd):
        on_done(False, CommandError("unknown_command", "команда недоступна агенту", cid))
        return None
    params = dict(params or {})
    if policy.needs_confirmation(cmd) and (confirm is None or not confirm(cmd, params)):
        on_done(False, CommandError("permission_denied", "пользователь не подтвердил действие", cid))
        return None
    return registry.submit(cid, params, caller=policy.caller(), on_done=on_done, token=token,
                           correlation_id=correlation_id, budget=budget, guard=guard)
