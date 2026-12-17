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
* **права проверяются непосредственно перед исполнением**: уровень доступа выдаётся грантами единой
  модели прав (``core/grants``, A8; субъект ``agent:*``, ресурсы ``command:<группа>``); смена уровня
  отзывает прежние гранты сразу. После подтверждения политика строится заново, гранты проверяются
  ``authorize`` (с записью решения в аудит), затем реестр проверяет права вызывающего ещё раз — обойти
  Permission Manager нельзя, а отзыв во время ожидания подтверждения отклоняет вызов;
* **неблокирующее исполнение** (S-22 §2): длительная часть команды (``Work``) выполняется в общем
  планировщике задач (``core/tasks``) с признаком ИИ и бюджетом ``MCP_BUDGET``; отдельного планировщика
  для MCP нет; ``agent.stop_all`` отменяет такие задачи вместе с их процессами;
* **побочные эффекты** помечены в описании и аннотациях инструмента; ``write``, ``exec``, ``net`` и
  ``dangerous`` требуют подтверждения пользователя **при каждом вызове** (карточка в панели агента);
  ``dangerous`` нельзя разрешить «на весь разговор»;
* **параметры** проверяются схемой команды (ошибка ``invalid_params``);
* **отмена** — ``notifications/cancelled``: ожидающее подтверждение отклоняется, выполняемой команде
  передаётся ``CancelToken``;
* **объём ответа** ограничен ``MAX_RESULT_CHARS``; **конфиденциальные данные** (ключи ``token``,
  ``password``, ``secret``…, закрытые ключи) заменяются на ``***``;
* **аудит** — каждый запрос списка, вызов, решение и результат записываются в журнал агентов;
  решения о правах и вызовы команд — в независимый журнал аудита (контракт 12) с общим
  ``correlation_id``.
"""
from __future__ import annotations

import json
import time

from PySide6.QtCore import QObject

from ..core.commands import REGISTRY, CancelToken, CommandError
from ..core.events import new_id
from ..core.grants import MANAGER
from ..core.permissions import AgentPolicy, command_id, submit_for_agent, tool_descriptors
from ..core.redaction import redact
from ..core.tasks import TASKS, Budget
from ..i18n import _t
from ..utils import settings
from . import policy as risk_policy

LEVELS = ("off", "read", "full")
ALLOW = ("code.diagnostics", "debug.*", "dev.*", "git.*", "terminal.run")
DENY = ("agent.*",)
GRANTS = {"off": frozenset(), "read": frozenset({"read"}),
          "full": frozenset({"read", "write", "exec", "net", "dangerous"})}
MAX_RESULT_CHARS = 64_000
MCP_BUDGET = Budget(wall_seconds=300)
GRANT_NOTE = "agents/dkp_tools"
PRINCIPAL = "agent:*"


def level() -> str:
    v = settings().value("agents/dkp_tools", "off")
    return v if v in LEVELS else "off"


def policy_for(agent: str, lvl: str | None = None) -> AgentPolicy:
    lvl = lvl or level()
    return AgentPolicy(agent=agent, granted=GRANTS[lvl], allow=ALLOW if lvl != "off" else (), deny=DENY,
                       require_permissions=True)


def sync_grants(lvl: str | None = None, manager=None) -> list:
    """Гранты единой модели прав для текущего уровня доступа (прежние отзываются немедленно)."""
    pm = manager or MANAGER
    lvl = lvl or level()
    pm.revoke_where(lambda g: g.note.startswith(GRANT_NOTE), reason=f"level={lvl}")
    if lvl == "off":
        return []
    res = tuple("command:" + p for p in ALLOW)
    out = [pm.grant(PRINCIPAL, ["command.read"], res, confirm=False, note=f"{GRANT_NOTE}:read")]
    if lvl == "full":
        out.append(pm.grant(PRINCIPAL, ["command.write", "command.exec", "command.net", "command.dangerous"], res,
                            confirm=True, note=f"{GRANT_NOTE}:full"))
    return out


def _ops(cmd):
    return [f"command.{p}" for p in sorted(cmd.permissions)]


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
        principal = f"agent:{call.agent}"
        checks = [MANAGER.check(principal, op, f"command:{cid}") for op in _ops(cmd)]
        if not all(d.allowed for d in checks):
            self._reply_error(call, cid, CommandError("permission_denied", "нет действующего разрешения", cid),
                              decision="no_grant")
            return
        params = dict(call.arguments)
        if pol.needs_confirmation(cmd) or any(d.needs_confirmation for d in checks):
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
        decision = "confirmed" if confirmed else "auto"
        corr = new_id()
        # права — заново, непосредственно перед исполнением: уровень могли понизить, пока ждали решения
        principal = f"agent:{call.agent}"
        for op in _ops(cmd):
            d = MANAGER.authorize(principal, op, f"command:{cmd.id}", correlation_id=corr,
                                  confirm=lambda _text: confirmed)
            if not d.allowed:
                self._reply_error(call, cmd.id, CommandError("permission_denied", d.reason, cmd.id),
                                  decision=decision)
                return
        token = CancelToken()
        self.running[call.request_id] = [token, None]
        t0 = time.perf_counter()

        def done(ok, value):
            self.running.pop(call.request_id, None)
            if not ok:
                self._reply_error(call, cmd.id, value if isinstance(value, CommandError) else
                                  CommandError("failed", str(value), cmd.id), decision=decision)
                return
            text, structured, truncated = render(value)
            self._journal("tool_call", agent=call.agent, tool=cmd.id, params=redact(params), ok=True,
                          decision=decision, chars=len(text), truncated=truncated, correlation_id=corr,
                          ms=round((time.perf_counter() - t0) * 1000, 1))
            call.reply({"ok": True, "text": text, "structured": structured, "truncated": truncated})
        def still_allowed(principal=principal, ops=_ops(cmd), res=f"command:{cmd.id}"):
            # перед стартом фоновой части: разрешение могли отозвать, пока задача ждала очереди
            for op in ops:
                d = MANAGER.check(principal, op, res)
                if not d.allowed:
                    return "разрешение отозвано до начала выполнения: " + d.reason
            return ""
        task_id = submit_for_agent(REGISTRY, policy_for(call.agent), cmd.id, params, on_done=done,
                                   confirm=lambda _c, _p: confirmed, token=token, correlation_id=corr,
                                   budget=MCP_BUDGET, guard=still_allowed)
        if task_id and call.request_id in self.running:
            self.running[call.request_id][1:] = [task_id, principal, cmd]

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
        run = self.running.get(request_id)
        self._stop_running(run)
        self._journal("tool_cancel", agent=agent, request_id=request_id,
                      state="waiting" if req else ("running" if run else "unknown"))

    def revalidate(self, reason="") -> int:
        """После смены прав (уровень доступа): отменить выполняемые вызовы, которым права больше не хватает.
        Уже начатая синхронная часть команды не прерывается; фоновая часть отменяется вместе с процессами."""
        n = 0
        for rid, run in list(self.running.items()):
            if len(run) < 4:
                continue
            principal, cmd = run[2], run[3]
            if not all(MANAGER.check(principal, op, f"command:{cmd.id}").allowed for op in _ops(cmd)):
                self._stop_running(run)
                self._journal("tool_cancel", agent=principal.split(":", 1)[-1], request_id=rid, state="revoked",
                              reason=reason)
                n += 1
        return n

    @staticmethod
    def _stop_running(run):
        if run is None:
            return
        token, task_id = run[0], run[1]
        token.cancel()
        if task_id:
            TASKS.cancel(task_id)   # завершает и процессы задачи

    def cancel_all(self, reason="") -> int:
        """Отклонить ожидающие и отменить выполняемые вызовы (``agent.stop_all``)."""
        n = 0
        for rid, req in list(self.waiting.items()):
            self.waiting.pop(rid, None)
            if not req.answered:
                req.answered = True
                self.panel._drop_card(req)
                self._reply_error(req.call, req.cmd.id, CommandError("cancelled", reason or _t("остановлено"),
                                                                     req.cmd.id), decision="stop_all")
                n += 1
        for rid, run in list(self.running.items()):
            self._stop_running(run)
            n += 1
        return n

    def dropped(self, call):
        """Соединение закрыто до ответа (агент остановлен): убрать карточку, отменить выполнение."""
        req = self.waiting.pop(call.request_id, None)
        if req is not None:
            req.answered = True
            self.panel._drop_card(req)
        self._stop_running(self.running.get(call.request_id))
