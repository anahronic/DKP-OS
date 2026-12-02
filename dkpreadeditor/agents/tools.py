# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Инструменты DKP OS для ИИ-агентов — MCP поверх реестра команд (Phase 2, 2H, S-21 §5).

Сторона DKP OS для ``mcp_server.py``. Требования и как они выполняются:
* **только зарегистрированные команды** — инструмент = команда реестра (ADR-0003); второго механизма
  исполнения нет;
* **уровень доступа** (настройка ``agents/dkp_tools``): ``off`` — по умолчанию, агенту ничего не
  видно; ``read`` — только команды с правом ``read``; ``full`` — также изменения, процессы, сеть и
  опасные операции. Видны только команды из ``ALLOW`` с объявленными правами; команды интерфейса
  (``ui``) и управления агентами (``agent.*``) не видны никогда;
* **права проверяются непосредственно перед исполнением**: политика строится заново из текущих
  настроек после подтверждения, затем ``execute_for_agent`` и реестр проверяют её ещё раз —
  обойти Permission Manager нельзя;
* **побочные эффекты** помечены в описании и аннотациях инструмента; ``write``, ``exec``, ``net`` и
  ``dangerous`` требуют подтверждения пользователя **при каждом вызове** (карточка в панели агента);
  ``dangerous`` нельзя разрешить «на весь разговор»;
* **параметры** проверяются схемой команды (ошибка ``invalid_params``);
* **отмена** — ``notifications/cancelled``: ожидающее подтверждение отклоняется, выполняемой команде
  передаётся ``CancelToken``;
* **объём ответа** ограничен ``MAX_RESULT_CHARS``; **конфиденциальные данные** (ключи ``token``,
  ``password``, ``secret``…, закрытые ключи) заменяются на ``***``;
* **аудит** — каждый запрос списка, вызов, решение и результат записываются в журнал агентов.
"""
from __future__ import annotations

import json
import re
import time

from PySide6.QtCore import QObject

from ..core.commands import REGISTRY, CancelToken, CommandError
from ..core.permissions import AgentPolicy, command_id, execute_for_agent, tool_descriptors
from ..i18n import _t
from ..utils import settings
from . import policy as risk_policy

LEVELS = ("off", "read", "full")
ALLOW = ("code.diagnostics", "debug.*", "git.*", "terminal.run")
DENY = ("agent.*",)
GRANTS = {"off": frozenset(), "read": frozenset({"read"}),
          "full": frozenset({"read", "write", "exec", "net", "dangerous"})}
MAX_RESULT_CHARS = 64_000
SECRET_KEY = re.compile(r"(?i)(token|secret|password|passphrase|passwd|api[_-]?key|authorization|cookie|"
                        r"private[_-]?key|credential)")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)


def level() -> str:
    v = settings().value("agents/dkp_tools", "off")
    return v if v in LEVELS else "off"


def policy_for(agent: str, lvl: str | None = None) -> AgentPolicy:
    lvl = lvl or level()
    return AgentPolicy(agent=agent, granted=GRANTS[lvl], allow=ALLOW if lvl != "off" else (), deny=DENY,
                       require_permissions=True)


def redact(value, depth=0):
    """Скрыть конфиденциальные значения в результате команды."""
    if depth > 20:
        return "…"
    if isinstance(value, dict):
        return {k: ("***" if isinstance(k, str) and SECRET_KEY.search(k) and v not in (None, "", [], {})
                    else redact(v, depth + 1)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, depth + 1) for v in value]
    if isinstance(value, str):
        return PRIVATE_KEY.sub("***", value)
    return value


def render(result):
    """(текст, структурированный результат или None, обрезан ли)."""
    clean = redact(result)
    text = clean if isinstance(clean, str) else json.dumps(clean, ensure_ascii=False, indent=1, default=str)
    if len(text) > MAX_RESULT_CHARS:
        note = _t(f"\n…[ответ обрезан: показано {MAX_RESULT_CHARS} из {len(text)} символов]")
        return text[:MAX_RESULT_CHARS] + note, None, True
    return text, (clean if isinstance(clean, dict) else None), False


class ToolCallRequest:
    """Вызов инструмента, ожидающий решения пользователя (карточка в панели агента)."""

    def __init__(self, host, call, cmd, params):
        self.host, self.call, self.cmd, self.params = host, call, cmd, params
        self.tool_name = f"DKP OS · {cmd.id}"
        self.input = params
        self.answered = False
        effects = f" — {cmd.side_effects}" if cmd.side_effects else ""
        self.description = f"{cmd.title} ({cmd.id}){effects}. " + _t("Права: ") + ", ".join(sorted(cmd.permissions))
        cwd = host.panel.cwd()
        base = risk_policy.assess("Bash" if "command" in params else cmd.id, params, cwd)
        self.risk = base
        if "dangerous" in cmd.permissions:
            self.risk.dangerous = True
            self.risk.reasons.append(_t("опасная операция: ") + (cmd.side_effects or cmd.title))

    def allow(self, *_a):
        if self.answered:
            return False
        self.answered = True
        self.host.panel._drop_card(self)
        self.host._execute(self.call, self.cmd, self.params, confirmed=True)
        return True

    def deny(self, message=""):
        if self.answered:
            return False
        self.answered = True
        self.host.panel._drop_card(self)
        self.host._reply_error(self.call, self.cmd.id, CommandError(
            "permission_denied", message or _t("пользователь отклонил вызов"), self.cmd.id), decision="deny")
        return True


class ToolHost(QObject):
    """Исполнение инструментов DKP OS по запросам MCP-сервера (через мост панели агента)."""

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.waiting = {}       # request_id → ToolCallRequest (ждёт решения)
        self.running = {}       # request_id → CancelToken

    @property
    def enabled(self):
        return level() != "off"

    def _journal(self, kind, **data):
        self.panel.journal.write(kind, provider=getattr(self.panel.provider, "ID", ""), **data)

    # ------------------------------------------------------------------ запросы моста
    def handle(self, call):
        if call.op == "list":
            tools = tool_descriptors(REGISTRY, policy_for(call.agent))
            self._journal("tool_list", agent=call.agent, level=level(), count=len(tools))
            call.reply({"ok": True, "tools": tools})
        elif call.op == "call":
            self._call(call)
        elif call.op == "cancel":
            self.cancel(call.request_id, call.agent)
            call.reply({"ok": True})
        else:
            call.reply({"ok": False, "error": {"code": "invalid_params", "message": "unknown op"}})

    def _call(self, call):
        pol = policy_for(call.agent)
        cid = command_id(call.name)
        cmd = REGISTRY.get(cid)
        if cmd is None or not pol.permits(cmd):
            # агенту не сообщается, существует ли скрытая команда
            self._reply_error(call, cid, CommandError("unknown_command", "команда недоступна агенту", cid),
                              decision="hidden")
            return
        params = dict(call.arguments)
        if pol.needs_confirmation(cmd):
            req = ToolCallRequest(self, call, cmd, params)
            self.waiting[call.request_id] = req
            self._journal("tool_request", agent=call.agent, tool=cid, params=redact(params),
                          risk=req.risk.reasons)
            self.panel._on_request(req)
            return
        self._execute(call, cmd, params, confirmed=False)

    def _execute(self, call, cmd, params, confirmed):
        self.waiting.pop(call.request_id, None)
        if call.cancelled or call.answered:
            return
        token = CancelToken()
        self.running[call.request_id] = token
        t0 = time.perf_counter()
        try:
            # политика заново — из текущих настроек: уровень могли понизить, пока ждали решения
            result = execute_for_agent(REGISTRY, policy_for(call.agent), cmd.id, params,
                                       confirm=lambda _c, _p: confirmed, token=token)
        except CommandError as e:
            self._reply_error(call, cmd.id, e, decision="confirmed" if confirmed else "auto")
            return
        finally:
            self.running.pop(call.request_id, None)
        text, structured, truncated = render(result)
        self._journal("tool_call", agent=call.agent, tool=cmd.id, params=redact(params), ok=True,
                      decision="confirmed" if confirmed else "auto", chars=len(text), truncated=truncated,
                      ms=round((time.perf_counter() - t0) * 1000, 1))
        call.reply({"ok": True, "text": text, "structured": structured, "truncated": truncated})

    def _reply_error(self, call, cid, err, decision=""):
        self.waiting.pop(call.request_id, None)
        self._journal("tool_call", agent=call.agent, tool=cid, ok=False, code=err.code, decision=decision)
        call.reply({"ok": False, "error": {"code": err.code, "message": err.message}})

    # ------------------------------------------------------------------ отмена
    def cancel(self, request_id, agent=""):
        req = self.waiting.pop(request_id, None)
        if req is not None and not req.answered:
            req.answered = True
            self.panel._drop_card(req)
            self._reply_error(req.call, req.cmd.id, CommandError("cancelled", _t("вызов отменён агентом"),
                                                                 req.cmd.id), decision="cancelled")
        token = self.running.get(request_id)
        if token is not None:
            token.cancel()
        self._journal("tool_cancel", agent=agent, request_id=request_id,
                      state="waiting" if req else ("running" if token else "unknown"))

    def dropped(self, call):
        """Соединение закрыто до ответа (агент остановлен): убрать карточку, отменить выполнение."""
        req = self.waiting.pop(call.request_id, None)
        if req is not None:
            req.answered = True
            self.panel._drop_card(req)
        token = self.running.get(call.request_id)
        if token is not None:
            token.cancel()
