# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Codex в панели «Агент» через официальный App Server (``codex app-server``, JSON-RPC по stdio).

App Server — интерфейс Codex для интеграции в среды разработки: в нём есть запросы разрешений
по каждому действию. DKP OS запрашивает их так же, как для Claude Code:

* ``item/commandExecution/requestApproval`` — команда (``accept``, ``acceptForSession``,
  ``decline``, ``cancel``);
* ``item/fileChange/requestApproval`` — правка файлов; различия берутся из элемента ``fileChange``,
  поэтому пользователь видит изменения до применения.

Ход: ``initialize`` → ``initialized`` → ``thread/start`` (или ``thread/resume``) → ``turn/start`` →
уведомления ``item/*``, ``thread/tokenUsage/updated``, ``turn/completed``. Остановка —
``turn/interrupt``, затем завершение процесса. Протокол сверен со схемой, которую выдаёт
``codex app-server generate-json-schema`` (codex-cli 0.160.1). Сообщения — JSON-RPC без поля
``jsonrpc``.
"""
from __future__ import annotations

import json
import subprocess
import sys

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal

from ..i18n import _t
from ..shell.host import adopt_qprocess, new_session
from ..studios.terminal.pty import child_env
from ..utils import APP_VERSION
from . import codex as _exec
from .events import DENIED, ERROR, RESULT, RETRY, SESSION, TEXT, TOOL, TOOL_RESULT, AgentEvent

ID = "codex"
NAME = "Codex"
SERVER = True       # ход выполняет create_run (App Server), а не процесс на одно задание
APPROVALS = True
FILE_TOOLS = ("Write", "Edit", "Patch")
MODES = (
    ("ask", "Спрашивать разрешение"),
    ("workspace-write", "Правки в папке проекта (песочница)"),
    ("read-only", "Только чтение"),
)
# режим панели -> (песочница, политика разрешений App Server)
POLICY = {"ask": ("read-only", "untrusted"), "workspace-write": ("workspace-write", "on-request"),
          "read-only": ("read-only", "never")}
MODELS = (("", "Модель по умолчанию"),)
find_executable = _exec.find_executable
version = _exec.version
launcher = _exec.launcher
MAX_OUTPUT = 4000


def describe_tool(name, inp):
    inp = inp if isinstance(inp, dict) else {}
    if name == "Patch":
        files = [c.get("path", "") for c in inp.get("changes") or [] if isinstance(c, dict)]
        import os
        return "Изменяет файлы: " + ", ".join(os.path.basename(p) or p for p in files[:5])
    return _exec.describe_tool(name, inp)


def mcp_args(tools):
    """Переопределения конфигурации Codex (``-c ключ=значение`` в TOML): MCP-сервер инструментов DKP OS.
    Строки JSON без экранирования не-ASCII — допустимые базовые строки TOML."""
    if tools is None or not tools.tools_script:
        return []

    def s(v):
        return json.dumps(str(v), ensure_ascii=False)
    env = (f"{{DKP_APPROVAL_PORT={s(tools.port)},DKP_APPROVAL_TOKEN={s(tools.token)},"
           f"DKP_MCP_AGENT={s('codex')}}}")
    return ["-c", f"mcp_servers.dkp_os.command={s(tools.python)}",
            "-c", f"mcp_servers.dkp_os.args=[{s('-I')},{s(tools.tools_script)}]",
            "-c", f"mcp_servers.dkp_os.env={env}"]


def create_run(exe, opts, parent=None, argv=None, env=None, tools=None):
    if argv is None and tools is not None:
        argv = [*launcher(exe), "app-server", *mcp_args(tools)]
    return CodexAppRun(exe, opts, parent=parent, argv=argv, env=env)


class CodexApproval:
    """Запрос разрешения App Server (интерфейс как у ApprovalRequest моста Claude Code)."""

    def __init__(self, run, req_id, tool_name, inp):
        self.run = run
        self.req_id = req_id
        self.tool_name = tool_name
        self.input = inp
        self.tool_use_id = inp.get("item_id")
        self.answered = False
        self.cancelled = False

    def _decide(self, decision):
        if self.answered or self.cancelled:
            return False
        self.answered = True
        self.run._send({"id": self.req_id, "result": {"decision": decision}})
        self.run._pending.pop(self.req_id, None)
        self.run.resolved.emit(self)
        return True

    def allow(self, updated_input=None):
        return self._decide("accept")

    def allow_session(self):
        return self._decide("acceptForSession")

    def deny(self, message=""):
        # App Server не передаёт агенту текст отказа: «decline» — агент продолжает без этого действия
        return self._decide("decline")


class CodexAppRun(QObject):
    event = Signal(object)
    done = Signal(object)
    requested = Signal(object)
    resolved = Signal(object)
    cancelled = Signal(object)

    def __init__(self, exe, opts, parent=None, argv=None, env=None):
        super().__init__(parent)
        self.exe = exe
        self.opts = opts
        self.argv = argv or [*launcher(exe), "app-server"]
        self.env = env if env is not None else child_env()
        self.proc = None
        self.result = None
        self.stopped = False
        self.thread_id = None
        self.turn_id = None
        self._next = 0
        self._calls = {}        # id нашего запроса -> назначение
        self._pending = {}      # id запроса сервера -> CodexApproval
        self._items = {}        # itemId -> элемент (для различий правок)
        self._buf = b""
        self._err = b""
        self._finished = False
        self._tokens = None

    @property
    def running(self):
        try:
            return self.proc is not None and self.proc.state() != QProcess.NotRunning
        except RuntimeError:
            return False

    # ------------------------------------------------------------------ процесс
    def start(self):
        p = QProcess(self)
        env = QProcessEnvironment()
        for k, v in self.env.items():
            env.insert(k, v)
        p.setProcessEnvironment(env)
        p.setProgram(self.argv[0])
        p.setArguments(self.argv[1:])
        p.setWorkingDirectory(self.opts.cwd)
        p.readyReadStandardOutput.connect(self._stdout)
        p.readyReadStandardError.connect(self._stderr)
        p.finished.connect(self._on_finished)
        self.proc = p
        session = new_session(p)
        p.start()
        if not p.waitForStarted(15000):
            self.event.emit(AgentEvent(ERROR, _t("Не удалось запустить: ") + self.argv[0]))
            self._finish(-1)
            return False
        adopt_qprocess(p, owner="agent:codex", title="Codex App Server", ai=True, stop=self.stop, session=session)
        self._call("initialize", {"clientInfo": {"name": "dkp_os", "title": "DKP OS", "version": APP_VERSION}},
                   "init")
        return True

    def _send(self, msg):
        if self.running:
            self.proc.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))

    def _call(self, method, params, purpose):
        self._next += 1
        self._calls[self._next] = purpose
        self._send({"id": self._next, "method": method, "params": params})
        return self._next

    def _stdout(self):
        self._buf += bytes(self.proc.readAllStandardOutput())
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            if line.strip():
                try:
                    self._on_message(json.loads(line.decode("utf-8", errors="replace")))
                except ValueError:
                    continue

    def _stderr(self):
        self._err = (self._err + bytes(self.proc.readAllStandardError()))[-65536:]

    # ------------------------------------------------------------------ сообщения
    def _on_message(self, msg):
        if "method" in msg and "id" in msg:
            self._server_request(msg)
        elif "method" in msg:
            self._notification(msg["method"], msg.get("params") or {})
        elif "id" in msg:
            self._response(msg)

    def _response(self, msg):
        purpose = self._calls.pop(msg.get("id"), None)
        if "error" in msg:
            err = msg["error"] or {}
            self.event.emit(AgentEvent(ERROR, str(err.get("message") or err)))
            if purpose in ("init", "thread", "turn"):
                self._close()
            return
        res = msg.get("result") or {}
        if purpose == "init":
            self._send({"method": "initialized"})
            sandbox, policy = POLICY.get(self.opts.mode, POLICY["ask"])
            params = {"cwd": self.opts.cwd, "sandbox": sandbox, "approvalPolicy": policy}
            if self.opts.model:
                params["model"] = self.opts.model
            if self.opts.resume:
                self._call("thread/resume", dict(params, threadId=self.opts.resume), "thread")
            else:
                self._call("thread/start", params, "thread")
        elif purpose == "thread":
            thread = res.get("thread") or {}
            self.thread_id = thread.get("id")
            sb = res.get("sandbox")
            mode = sb.get("type") if isinstance(sb, dict) else sb
            self.event.emit(AgentEvent(SESSION, data={"session_id": self.thread_id, "model": res.get("model"),
                                                      "mode": f"{mode or ''} · {res.get('approvalPolicy') or ''}"}))
            self._call("turn/start", {"threadId": self.thread_id,
                                      "input": [{"type": "text", "text": self.opts.prompt}]}, "turn")
        elif purpose == "turn":
            self.turn_id = (res.get("turn") or {}).get("id")

    def _server_request(self, msg):
        method, params, rid = msg["method"], msg.get("params") or {}, msg["id"]
        if method == "item/commandExecution/requestApproval":
            inp = {"command": params.get("command") or "", "cwd": params.get("cwd"),
                   "description": params.get("reason") or "", "item_id": params.get("itemId")}
            req = CodexApproval(self, rid, "Bash", inp)
        elif method == "item/fileChange/requestApproval":
            item = self._items.get(params.get("itemId")) or {}
            changes = [{"path": c.get("path", ""), "kind": (c.get("kind") or {}).get("type", "update"),
                        "diff": c.get("diff", "")} for c in item.get("changes") or []]
            inp = {"changes": changes, "description": params.get("reason") or "", "item_id": params.get("itemId")}
            req = CodexApproval(self, rid, "Patch", inp)
        else:
            # прочие запросы (ввод пользователя, дополнительные права, MCP) панель пока не поддерживает
            self._send({"id": rid, "error": {"code": -32601, "message": f"DKP OS does not support {method}"}})
            return
        self._pending[rid] = req
        self.requested.emit(req)

    def _notification(self, method, p):
        if method in ("item/started", "item/completed"):
            self._item(method, p.get("item") or {})
        elif method == "thread/tokenUsage/updated":
            total = (p.get("tokenUsage") or {}).get("total") or {}
            self._tokens = total.get("totalTokens")
        elif method == "error":
            err = (p.get("error") or {}).get("message") or ""
            if p.get("willRetry"):
                self.event.emit(AgentEvent(RETRY, data={"attempt": "", "max_retries": "", "error": err}))
            else:
                self.event.emit(AgentEvent(ERROR, err))
        elif method == "turn/completed":
            turn = p.get("turn") or {}
            status = turn.get("status")
            err = (turn.get("error") or {}).get("message") or ""
            ok = status == "completed"
            self.result = {"ok": ok and not self.stopped, "subtype": "success" if ok else (status or "error"),
                           "session_id": self.thread_id, "tokens_total": self._tokens,
                           "duration_ms": turn.get("durationMs"), "denials": [], "errors": [err] if err else []}
            self.event.emit(AgentEvent(RESULT, err, self.result))
            self._close()

    def _item(self, method, item):
        it, iid = item.get("type"), item.get("id")
        if it == "fileChange":
            self._items[iid] = item
            if method == "item/completed":
                status = item.get("status")
                for c in item.get("changes") or []:
                    kind = (c.get("kind") or {}).get("type", "update")
                    name = {"add": "Write", "delete": "Delete"}.get(kind, "Edit")
                    inp = {"file_path": c.get("path", "")}
                    if status == "declined":
                        self.event.emit(AgentEvent(DENIED, data={"tool_name": name, "path": inp["file_path"]}))
                    elif status != "failed":
                        self.event.emit(AgentEvent(TOOL, describe_tool(name, inp), {"id": iid, "name": name,
                                                                                    "input": inp}))
                if status == "failed":
                    self.event.emit(AgentEvent(TOOL_RESULT, _t("правка не применена"), {"id": iid, "error": True}))
        elif it == "commandExecution":
            if method == "item/started":
                inp = {"command": item.get("command", "")}
                self.event.emit(AgentEvent(TOOL, describe_tool("Bash", inp), {"id": iid, "name": "Bash",
                                                                               "input": inp}))
            else:
                status = item.get("status")
                if status == "declined":
                    self.event.emit(AgentEvent(DENIED, data={"tool_name": "Bash"}))
                    return
                out = item.get("aggregatedOutput") or ""
                out = out if len(out) <= MAX_OUTPUT else out[:MAX_OUTPUT] + "\n…"
                failed = status == "failed" or item.get("exitCode") not in (0, None)
                self.event.emit(AgentEvent(TOOL_RESULT, out, {"id": iid, "error": failed}))
        elif it == "agentMessage" and method == "item/completed":
            text = item.get("text") or ""
            if text.strip():
                self.event.emit(AgentEvent(TEXT, text))
        elif it in ("mcpToolCall", "webSearch") and method == "item/started":
            name = "WebSearch" if it == "webSearch" else f"MCP: {item.get('server', '')}.{item.get('tool', '')}"
            text = (f"Ищет в интернете: {item.get('query', '')}" if it == "webSearch" else name)
            self.event.emit(AgentEvent(TOOL, text, {"id": iid, "name": name, "input": {}}))

    # ------------------------------------------------------------------ завершение
    def _close(self):
        """Ход закончен: процесс App Server больше не нужен."""
        for req in list(self._pending.values()):
            req.cancelled = True
            self.cancelled.emit(req)
        self._pending.clear()
        if self.running:
            self.proc.closeWriteChannel()
            QTimer.singleShot(1500, self, self._terminate)

    def _terminate(self):
        if self.running:
            self._kill_tree()

    def _kill_tree(self):
        pid = self.proc.processId()
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            self.proc.terminate()
            QTimer.singleShot(3000, self, lambda: self.running and self.proc.kill())

    def _on_finished(self, code, _status):
        self._stdout()
        self._stderr()      # текст ошибки процесса мог не успеть прийти сигналом — не терять его
        self._finish(code)

    def _finish(self, code):
        if self._finished:
            return
        self._finished = True
        for req in list(self._pending.values()):
            req.cancelled = True
            self.cancelled.emit(req)
        self._pending.clear()
        stderr = self._err.decode("utf-8", errors="replace").strip()
        if not self.result and not self.stopped and stderr:
            self.event.emit(AgentEvent(ERROR, stderr[-2000:]))
        self.done.emit({"ok": bool(self.result and self.result.get("ok")), "exit_code": code, "result": self.result,
                        "stderr": stderr, "stopped": self.stopped})

    def stop(self):
        if not self.running:
            return False
        self.stopped = True
        for req in list(self._pending.values()):
            req._decide("cancel")
        if self.thread_id and self.turn_id:
            self._call("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id}, "interrupt")
            QTimer.singleShot(3000, self, self._terminate)
        else:
            self._kill_tree()
        return True
