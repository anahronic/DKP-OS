# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Адаптер Claude Code (2F): официальный CLI ``claude`` в режиме ``-p`` с выводом ``stream-json``.

* Задание передаётся через стандартный ввод, вывод — построчный JSON (``system/init``, ``assistant``,
  ``user``, ``result`` и служебные события).
* Подтверждения: ``--permission-prompt-tool mcp__dkp_os_approval__approve`` и MCP-сервер
  ``approval_server.py``, который передаёт запрос пользователю DKP OS.
* Продолжение разговора: ``--resume <session_id>`` из события ``result`` предыдущего хода.
* Авторизация, тарифы и лимиты — как у самого Claude Code (DKP OS их не обходит и ключей не хранит).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

from .approval_server import SERVER_NAME, TOOL_NAME
from .events import (DENIED, ERROR, INFO, LIMITS, RESULT, RETRY, SESSION, TEXT, TOOL, TOOL_RESULT, AgentEvent,
                     ApprovalEndpoint, RunOptions)

ID = "claude"
NAME = "Claude Code"
PROMPT_TOOL = f"mcp__{SERVER_NAME}__{TOOL_NAME}"

# режимы разрешений, которые предлагает DKP OS (обход всех проверок намеренно не предлагается)
MODES = (
    ("default", "Спрашивать разрешение"),
    ("acceptEdits", "Разрешать правки файлов"),
    ("plan", "Только план (без изменений)"),
)
MODELS = (("", "Модель по умолчанию"), ("opus", "Opus"), ("sonnet", "Sonnet"), ("haiku", "Haiku"),
          ("fable", "Fable"))

FILE_TOOLS = ("Write", "Edit", "MultiEdit", "NotebookEdit")
MAX_RESULT_CHARS = 4000


def find_executable():
    return shutil.which("claude")


def version(exe=None):
    exe = exe or find_executable()
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip()


TOOLS_SERVER = "dkp_os"           # MCP-сервер инструментов DKP OS (agents/mcp_server.py)
TOOLS_PREFIX = f"mcp__{TOOLS_SERVER}__"


def mcp_config(approval: ApprovalEndpoint):
    env = {"DKP_APPROVAL_PORT": str(approval.port), "DKP_APPROVAL_TOKEN": approval.token}
    servers = {SERVER_NAME: {"type": "stdio", "command": approval.python, "args": ["-I", approval.server_script],
                             "env": env}}
    if approval.tools_script:
        servers[TOOLS_SERVER] = {"type": "stdio", "command": approval.python, "args": ["-I", approval.tools_script],
                                 "env": {**env, "DKP_MCP_AGENT": "claude"}}
    return {"mcpServers": servers}


def command(exe, opts: RunOptions, approval: ApprovalEndpoint | None):
    """(argv, текст для стандартного ввода)."""
    argv = [exe, "-p", "--output-format", "stream-json", "--verbose", "--permission-mode", opts.mode or "default"]
    if opts.model:
        argv += ["--model", opts.model]
    if opts.resume:
        argv += ["--resume", opts.resume]
    if opts.max_turns:
        argv += ["--max-turns", str(int(opts.max_turns))]
    if opts.max_budget_usd:
        argv += ["--max-budget-usd", f"{float(opts.max_budget_usd):g}"]
    if approval is not None:
        argv += ["--mcp-config", json.dumps(mcp_config(approval)), "--permission-prompt-tool", PROMPT_TOOL]
        if not opts.user_mcp:
            argv.append("--strict-mcp-config")
    return argv, opts.prompt


def _short(path):
    return os.path.basename(path.rstrip("\\/")) or path


def describe_tool(name, inp):
    """Краткое описание вызова инструмента для журнала и карточки подтверждения."""
    inp = inp if isinstance(inp, dict) else {}
    path = inp.get("file_path") or inp.get("notebook_path") or inp.get("path") or ""
    if name == "Read":
        return f"Читает {_short(path)}"
    if name == "Write":
        return f"Записывает файл {_short(path)}"
    if name in ("Edit", "MultiEdit", "NotebookEdit"):
        return f"Изменяет {_short(path)}"
    if name in ("Bash", "PowerShell"):
        return f"Команда: {inp.get('command', '')}"
    if name == "Glob":
        return f"Ищет файлы: {inp.get('pattern', '')}"
    if name == "Grep":
        return f"Ищет в файлах: {inp.get('pattern', '')}"
    if name == "WebFetch":
        return f"Открывает {inp.get('url', '')}"
    if name == "WebSearch":
        return f"Ищет в интернете: {inp.get('query', '')}"
    if name in ("Task", "Agent"):
        return f"Подзадача: {inp.get('description', '') or inp.get('prompt', '')[:80]}"
    if name == "TodoWrite":
        return "Обновляет список задач"
    return name


def _result_text(content):
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    else:
        text = ""
    return text if len(text) <= MAX_RESULT_CHARS else text[:MAX_RESULT_CHARS] + "\n…"


def parse(line):
    """События одной строки вывода ``stream-json``."""
    line = line.strip()
    if not line:
        return []
    try:
        m = json.loads(line)
    except ValueError:
        return [AgentEvent(INFO, line[:500])]
    if not isinstance(m, dict):
        return []
    t, st = m.get("type"), m.get("subtype")
    nested = bool(m.get("parent_tool_use_id"))
    if t == "system":
        if st == "init":
            return [AgentEvent(SESSION, data={"session_id": m.get("session_id"), "model": m.get("model"),
                                              "mode": m.get("permissionMode"), "cwd": m.get("cwd"),
                                              "version": m.get("claude_code_version")})]
        if st == "api_retry":
            return [AgentEvent(RETRY, data=m)]
        if st == "permission_denied":
            return [AgentEvent(DENIED, data=m)]
        return []
    if t == "rate_limit_event":
        return [AgentEvent(LIMITS, data=m.get("rate_limit_info") or {})]
    if t in ("assistant", "user"):
        content = (m.get("message") or {}).get("content")
        if isinstance(content, str):
            return [AgentEvent(TEXT, content, nested=nested)] if t == "assistant" and content.strip() else []
        out = []
        for b in content or []:
            if not isinstance(b, dict):
                continue
            bt = b.get("type")
            if bt == "text" and t == "assistant" and b.get("text", "").strip():
                out.append(AgentEvent(TEXT, b["text"], nested=nested))
            elif bt == "tool_use":
                out.append(AgentEvent(TOOL, describe_tool(b.get("name"), b.get("input")),
                                      {"id": b.get("id"), "name": b.get("name"), "input": b.get("input") or {}},
                                      nested=nested))
            elif bt == "tool_result":
                out.append(AgentEvent(TOOL_RESULT, _result_text(b.get("content")),
                                      {"id": b.get("tool_use_id"), "error": bool(b.get("is_error"))}, nested=nested))
        return out
    if t == "result":
        return [AgentEvent(RESULT, m.get("result") or "", {
            "ok": not m.get("is_error") and m.get("subtype") == "success", "subtype": m.get("subtype"),
            "session_id": m.get("session_id"), "cost": m.get("total_cost_usd"), "turns": m.get("num_turns"),
            "duration_ms": m.get("duration_ms"), "denials": m.get("permission_denials") or [],
            "errors": m.get("errors") or []})]
    if t == "error":
        return [AgentEvent(ERROR, str(m.get("message") or m))]
    return []
