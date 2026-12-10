# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ход агента через API внешней модели (S-28 §3.2, D-090).

Модель только предлагает действия. Каждое действие исполняет DKP OS после проверок:

* файлы проекта (``read_file``, ``list_dir``, ``write_file``, ``edit_file``) — только внутри папки хода (с учётом
  символических ссылок); каждое действие проходит правила панели агента: оценка риска, несохранённые
  вкладки, карточка подтверждения или правило «в этом разговоре», снимок файла до правки. Чтение тоже
  подтверждается: содержимое файла уходит внешнему поставщику;
* команды DKP OS — через ``ToolHost`` (как MCP-инструменты Claude Code и Codex): уровень доступа, гранты,
  подтверждение, бюджет, отмена, ``agent.stop_all``; права проверяются заново перед исполнением;
* текст модели не исполняется как команда оболочки или программа.

Модель без вызова инструментов (или режим «Только чат») получает разговор без инструментов. Лимиты хода:
число запросов, токены ответа, бюджет (цена неизвестна — расход показывается как неизвестный, не как ноль).
Ключ читается из хранилища секретов на время хода; состояние хранилища «неизвестно» — отказ.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid

from PySide6.QtCore import QObject, Qt, Signal

from ...core import egress
from ...i18n import _t
from ..events import DENIED, ERROR, INFO, RESULT, SESSION, TEXT, TOOL, TOOL_RESULT, AgentEvent
from .. import policy
from .adapters import ADAPTERS, VERSION, ApiError

READ_LIMIT = 200_000
LIST_LIMIT = 500
SYSTEM = ("You are a coding assistant working inside DKP OS on the user's project folder {root}. "
          "You can only act through the provided tools; DKP OS asks the user before every file access and change. "
          "Paths are relative to the project folder. Answer in the user's language.")
CHAT_SYSTEM = "You are an assistant inside DKP OS. You cannot read or change files; answer in the user's language."

BUILTIN = {
    "read_file": {"description": "Read a text file of the project (DKP OS asks the user first).",
                  "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    "list_dir": {"description": "List a folder of the project (DKP OS asks the user first).",
                 "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    "write_file": {"description": "Create or overwrite a text file of the project (the user confirms the diff).",
                   "parameters": {"type": "object", "properties": {"path": {"type": "string"},
                                                                   "content": {"type": "string"}},
                                  "required": ["path", "content"]}},
    "edit_file": {"description": "Replace one exact occurrence of old_text with new_text in a project file "
                                 "(the user confirms the diff).",
                  "parameters": {"type": "object", "properties": {"path": {"type": "string"},
                                                                  "old_text": {"type": "string"},
                                                                  "new_text": {"type": "string"}},
                                 "required": ["path", "old_text", "new_text"]}},
}
POLICY_NAME = {"read_file": "Read", "list_dir": "LS", "write_file": "Write", "edit_file": "Edit"}

# разговоры API хранятся только в памяти DKP OS (на диск — нет): id разговора → (профиль, сообщения)
SESSIONS: dict[str, tuple[str, list]] = {}


class ApiToolRequest:
    """Действие модели над файлами проекта: интерфейс запроса подтверждения панели агента."""

    def __init__(self, run, call_id, tool_name, inp):
        self.run, self.tool_use_id, self.tool_name, self.input = run, call_id, tool_name, inp
        self.answered = self.cancelled = False
        self.result = None          # (текст для модели, ошибка ли)
        self.event = threading.Event()

    def _close(self, result):
        self.result = result
        self.event.set()
        self.run.resolved.emit(self)

    def allow(self, updated_input=None):
        if self.answered or self.cancelled:
            return False
        self.answered = True
        try:
            self._close((self.run._execute(self.tool_name, self.input), False))
        except (OSError, ValueError) as e:
            self._close((f"error: {e}", True))
        return True

    def deny(self, message=""):
        if self.answered or self.cancelled:
            return False
        self.answered = True
        self._close((message or _t("Пользователь отклонил это действие."), True))
        return True

    def cancel(self):
        if self.answered or self.cancelled:
            return
        self.cancelled = True
        self.result = (_t("отменено"), True)
        self.event.set()
        self.run.cancelled.emit(self)


class LocalToolCall:
    """Вызов команды DKP OS (как запрос MCP-моста) — для ``ToolHost``."""

    def __init__(self, agent, name, arguments):
        self.op, self.agent, self.name, self.arguments = "call", agent, name, arguments
        self.request_id = uuid.uuid4().hex
        self.cancelled = self.answered = False
        self.reply_data = None
        self.event = threading.Event()

    def reply(self, data):
        if self.answered:
            return
        self.answered = True
        self.reply_data = data
        self.event.set()


class ApiAgentRun(QObject):
    event = Signal(object)
    done = Signal(object)
    requested = Signal(object)
    resolved = Signal(object)
    cancelled = Signal(object)
    _to_main = Signal(object)

    def __init__(self, provider, opts, parent=None, secret_reader=None, tool_host=None):
        super().__init__(parent)
        self.provider, self.opts = provider, opts
        self.profile = provider.profile
        self.adapter = ADAPTERS[self.profile.adapter]
        self.secret_reader = secret_reader
        self.tool_host = tool_host
        self.cancel = egress.Cancel()
        self.stopped = False
        self.result = None
        self._thread = None
        self._finished = False
        self._open = set()
        self._to_main.connect(lambda fn: fn(), Qt.QueuedConnection)
        self.root = os.path.abspath(opts.cwd)
        self.chat_only = opts.mode == "chat" or not self.profile.tools
        self.session_id = opts.resume or uuid.uuid4().hex
        self.agent_name = f"api-{self.profile.id}"

    # ------------------------------------------------------------------ жизненный цикл
    @property
    def running(self):
        return self._thread is not None and self._thread.is_alive()

    def start(self):
        self._thread = threading.Thread(target=self._loop, name=f"dkp-api-{self.profile.id}", daemon=True)
        self._thread.start()
        return True

    def stop(self):
        if self._finished:
            return False
        self.stopped = True
        self.cancel.cancel()
        self._to_main.emit(self._cancel_open)
        return True

    def _cancel_open(self):
        for req in list(self._open):
            if isinstance(req, ApiToolRequest):
                req.cancel()
            else:
                req.cancelled = True
                req.event.set()
                if self.tool_host is not None:
                    self.tool_host.cancel(req.request_id, self.agent_name)
        self._open.clear()

    def _main(self, fn):
        self._to_main.emit(fn)

    def _wait(self, obj):
        while not obj.event.wait(0.2):
            if self.cancel.cancelled:
                self._main(self._cancel_open)
                obj.event.wait(5)
                break

    # ------------------------------------------------------------------ инструменты
    def tool_specs(self) -> list[dict]:
        if self.chat_only:
            return []
        specs = [{"name": n, **spec} for n, spec in BUILTIN.items()]
        self._dkp_tools = {}
        if self.tool_host is not None and self.tool_host.enabled:
            from ...core.permissions import tool_descriptors
            from ...core.commands import REGISTRY
            from ..tools import policy_for
            for d in tool_descriptors(REGISTRY, policy_for(self.agent_name)):
                name = "dkp_" + d["name"]
                if len(name) <= 64:
                    self._dkp_tools[name] = d["name"]
                    specs.append({"name": name, "description": d["description"][:1000],
                                  "parameters": d.get("inputSchema") or {"type": "object", "properties": {}}})
        return specs

    def _path(self, value) -> str:
        if not isinstance(value, str) or not value.strip() or "\x00" in value:
            raise ValueError("путь не указан")
        path = value if os.path.isabs(value) else os.path.join(self.root, value)
        path = os.path.abspath(path)
        if not policy.inside(path, self.root):
            raise PermissionError(_t("путь вне папки проекта — DKP OS отклоняет без вопроса: ") + value)
        return path

    def _prepare(self, name, args):
        """(имя для правил панели, вход) или исключение — до вопроса пользователю."""
        if name == "read_file":
            return "Read", {"file_path": self._path(args.get("path"))}
        if name == "list_dir":
            return "LS", {"path": self._path(args.get("path") or ".")}
        if name == "write_file":
            if not isinstance(args.get("content"), str):
                raise ValueError("content — строка")
            return "Write", {"file_path": self._path(args.get("path")), "content": args["content"]}
        if name == "edit_file":
            if not isinstance(args.get("old_text"), str) or not isinstance(args.get("new_text"), str) \
                    or not args["old_text"]:
                raise ValueError("old_text и new_text — строки, old_text не пустой")
            return "Edit", {"file_path": self._path(args.get("path")), "old_string": args["old_text"],
                            "new_string": args["new_text"]}
        raise ValueError("неизвестный инструмент")

    def _execute(self, tool, inp) -> str:
        """Исполнение после решения пользователя (поток интерфейса); путь проверяется ещё раз."""
        from ...core import safefile
        path = inp.get("file_path") or inp.get("path")
        if not policy.inside(path, self.root):
            raise ValueError("путь вне папки проекта")
        if tool == "Read":
            with open(path, "rb") as f:
                data = f.read(READ_LIMIT + 1)
            if b"\x00" in data[:8192]:
                raise ValueError("двоичный файл не передаётся")
            text = data[:READ_LIMIT].decode("utf-8", errors="replace")
            return text + ("\n…[обрезано]" if len(data) > READ_LIMIT else "")
        if tool == "LS":
            entries = sorted(os.scandir(path), key=lambda e: e.name.lower())
            names = [e.name + ("/" if e.is_dir() else "") for e in entries[:LIST_LIMIT]]
            return "\n".join(names) + (f"\n…[ещё {len(entries) - LIST_LIMIT}]" if len(entries) > LIST_LIMIT else "")
        if tool == "Write":
            os.makedirs(os.path.dirname(path), exist_ok=True)
            safefile.write_text(path, inp["content"])
            return f"written {len(inp['content'])} characters"
        if tool == "Edit":
            with open(path, encoding="utf-8") as f:
                text = f.read()
            n = text.count(inp["old_string"])
            if n != 1:
                raise ValueError(f"old_text встречается {n} раз(а), нужен ровно один")
            safefile.write_text(path, text.replace(inp["old_string"], inp["new_string"], 1))
            return "edited"
        raise ValueError("неизвестный инструмент")

    def _ask(self, req):
        self._open.add(req)
        self.requested.emit(req)

    def _run_tool(self, call) -> tuple[str, bool]:
        name, args = call["name"], call.get("arguments") or {}
        if name in BUILTIN and not self.chat_only:
            try:
                tool, inp = self._prepare(name, args)
            except (ValueError, PermissionError) as e:
                self.event.emit(AgentEvent(DENIED, data={"tool_name": f"{name}: {e}"}))
                return f"denied by DKP OS: {e}", True
            self.event.emit(AgentEvent(TOOL, self.provider.describe_tool(tool, inp),
                                       {"id": call["id"], "name": tool, "input": inp}))
            req = ApiToolRequest(self, call["id"], tool, inp)
            self._main(lambda: self._ask(req))
            self._wait(req)
            self._open.discard(req)
            text, err = req.result or (_t("отменено"), True)
            if err:
                self.event.emit(AgentEvent(TOOL_RESULT, text, {"id": call["id"], "error": True}))
            return text, err
        cmd = getattr(self, "_dkp_tools", {}).get(name)
        if cmd and self.tool_host is not None:
            self.event.emit(AgentEvent(TOOL, f"DKP OS · {cmd}", {"id": call["id"], "name": name, "input": args}))
            lc = LocalToolCall(self.agent_name, cmd, dict(args))
            self._open.add(lc)
            self._main(lambda: self.tool_host.handle(lc))
            self._wait(lc)
            self._open.discard(lc)
            data = lc.reply_data or {"ok": False, "error": {"message": _t("отменено")}}
            if data.get("ok"):
                return str(data.get("text", "")), False
            msg = str((data.get("error") or {}).get("message") or "error")
            self.event.emit(AgentEvent(TOOL_RESULT, msg, {"id": call["id"], "error": True}))
            return msg, True
        self.event.emit(AgentEvent(DENIED, data={"tool_name": name}))
        return "unknown tool", True

    # ------------------------------------------------------------------ ход
    def _cost(self, usage) -> float | None:
        p = self.profile
        if p.price_in is None or p.price_out is None:
            return None
        return (usage["input_tokens"] * p.price_in + usage["output_tokens"] * p.price_out) / 1_000_000

    def _loop(self):
        t0 = time.monotonic()
        usage = {"input_tokens": 0, "output_tokens": 0, "unknown": False}
        actual, ok, subtype, errors, requests, denials = "", False, "success", [], 0, []
        prev = SESSIONS.get(self.opts.resume) if self.opts.resume else None
        history = list(prev[1]) if prev and prev[0] == self.profile.id else []
        messages = history + [{"role": "user", "text": self.opts.prompt}]
        try:
            key = self.secret_reader() if self.secret_reader is not None else ""
            if self.profile.auth != "none" and not key:
                raise ApiError("auth", _t("ключ профиля не сохранён в хранилище секретов DKP OS"))
            tools = self.tool_specs()
            system = CHAT_SYSTEM if self.chat_only else SYSTEM.format(root=self.root)
            self.event.emit(AgentEvent(SESSION, data={"session_id": self.session_id, "model": self.profile.model,
                                                      "mode": "chat" if self.chat_only else "ask", "cwd": self.root}))
            while True:
                if self.cancel.cancelled:
                    subtype = "stopped"
                    break
                if requests >= self.profile.max_requests:
                    subtype = "error_max_turns"
                    break
                cost = self._cost(usage)
                if self.profile.budget_usd is not None and cost is not None and cost >= self.profile.budget_usd:
                    subtype = "error_max_budget_usd"
                    break
                requests += 1
                reply = {"role": "assistant", "text": "", "tool_calls": [], "raw": {}}
                stop = ""
                for kind, value in self.adapter.stream(self.profile, key, system, messages, tools, self.cancel):
                    if kind == "text":
                        reply["text"] += value
                    elif kind == "tool_call":
                        reply["tool_calls"].append(value)
                    elif kind == "usage":
                        for k in ("input_tokens", "output_tokens"):
                            if isinstance(value.get(k), int):
                                usage[k] += value[k]
                            else:
                                usage["unknown"] = True
                    elif kind == "model":
                        actual = value
                    elif kind == "raw":
                        reply["raw"].update(value)
                    elif kind == "stop":
                        stop = str(value)
                messages.append(reply)
                if reply["text"].strip():
                    self.event.emit(AgentEvent(TEXT, reply["text"]))
                if stop in ("max_tokens", "length", "MAX_TOKENS", "max_output_tokens"):
                    self.event.emit(AgentEvent(INFO, _t("Ответ обрезан пределом токенов ответа профиля.")))
                if not reply["tool_calls"]:
                    ok = True
                    break
                if self.chat_only:
                    ok = True
                    break
                for call in reply["tool_calls"]:
                    text, err = self._run_tool(call)
                    if err:
                        denials.append({"tool_name": call["name"], "tool_use_id": call["id"]})
                    messages.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"],
                                     "content": text, "is_error": err})
                    if self.cancel.cancelled:
                        break
        except ApiError as e:
            subtype = "stopped" if e.code == "cancelled" or self.cancel.cancelled else f"error_{e.code}"
            if subtype != "stopped":
                errors.append(e.message)
                self.event.emit(AgentEvent(ERROR, e.message))
        except Exception as e:      # noqa: BLE001 — сбой адаптера не должен оставить панель в ожидании
            subtype = "error_internal"
            errors.append(f"{type(e).__name__}: {e}")
            self.event.emit(AgentEvent(ERROR, _t("Сбой адаптера: ") + f"{type(e).__name__}: {e}"))
        if self.stopped:
            ok, subtype = False, "stopped"
        SESSIONS[self.session_id] = (self.profile.id, messages)
        cost = None if usage["unknown"] else self._cost(usage)
        self.result = {
            "ok": ok, "subtype": subtype, "session_id": self.session_id, "cost": cost,
            "tokens_total": usage["input_tokens"] + usage["output_tokens"], "turns": requests,
            "duration_ms": int((time.monotonic() - t0) * 1000), "denials": denials, "errors": errors,
            "usage": {"input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"],
                      "unknown": usage["unknown"]},
            "provenance": {"provider": self.adapter.ID, "endpoint": self._origin(), "requested_model": self.profile.model,
                           "actual_model": actual or None, "adapter_version": VERSION, "profile": self.profile.id,
                           "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "price": "known" if cost is not None else "unknown"}}
        self.event.emit(AgentEvent(RESULT, "; ".join(errors), self.result))
        self._finished = True
        self.done.emit({"ok": ok, "exit_code": 0 if ok else 1, "result": self.result, "stderr": "",
                        "stopped": self.stopped})

    def _origin(self) -> str:
        try:
            return egress.endpoint(self.profile.base_url, self.profile.allow_private).origin
        except egress.EgressError:
            return "?"


def describe_args(args) -> str:
    return json.dumps(args, ensure_ascii=False)[:200]
