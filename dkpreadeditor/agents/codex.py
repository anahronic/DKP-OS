# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Адаптер OpenAI Codex (2G): официальный CLI ``codex exec --json`` (события JSONL).

* Задание — через стандартный ввод (``-``); продолжение разговора — ``codex exec … resume <id> -``.
* В режиме ``exec`` Codex не спрашивает разрешения на каждое действие: его ограничивает песочница
  (``-s workspace-write`` — запись только в папке проекта, ``-s read-only`` — только чтение). Режим
  без песочницы DKP OS не предлагает. Изменения файлов видны и отменяются в панели по снимку Git.
* Вход и тариф — как у самого Codex (``codex login``); DKP OS их не читает и не хранит.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess

from .events import ERROR, INFO, RESULT, SESSION, TEXT, TOOL, TOOL_RESULT, AgentEvent, ApprovalEndpoint, RunOptions

ID = "codex"
NAME = "Codex"
MODES = (
    ("workspace-write", "Правки в папке проекта (песочница)"),
    ("read-only", "Только чтение"),
)
MODELS = (("", "Модель по умолчанию"),)
FILE_TOOLS = ("Write", "Edit")
APPROVALS = False      # разрешения задаёт песочница, а не запросы пользователю
MAX_OUTPUT_CHARS = 4000
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_executable():
    return shutil.which("codex")


def launcher(exe):
    """Начало команды запуска. Обёртку npm (codex.cmd) заменяет прямой запуск node — без cmd.exe и его
    правил кавычек."""
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        js = os.path.join(os.path.dirname(exe), "node_modules", "@openai", "codex", "bin", "codex.js")
        node = shutil.which("node")
        if node and os.path.exists(js):
            return [node, js]
        return [os.environ.get("COMSPEC") or "cmd.exe", "/c", exe]
    return [exe]


def version(exe=None):
    exe = exe or find_executable()
    if not exe:
        return ""
    try:
        out = subprocess.run([*launcher(exe), "--version"], capture_output=True, text=True, timeout=30,
                             creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip()


def args(opts: RunOptions):
    """Аргументы ``codex`` для одного хода."""
    sandbox = opts.mode if opts.mode in dict(MODES) else MODES[0][0]  # другие режимы (и без песочницы) не передаются
    a = ["exec", "--json", "-s", sandbox, "--skip-git-repo-check", "-C", opts.cwd]
    if opts.model:
        a += ["-m", opts.model]
    if opts.resume:
        a += ["resume", opts.resume]
    a.append("-")
    return a


def command(exe, opts: RunOptions, approval: ApprovalEndpoint | None = None):
    return [*launcher(exe), *args(opts)], opts.prompt


def describe_tool(name, inp):
    inp = inp if isinstance(inp, dict) else {}
    if name == "Bash":
        return f"Команда: {inp.get('command', '')}"
    path = inp.get("file_path", "")
    base = os.path.basename(path) or path
    return {"Write": f"Создаёт файл {base}", "Edit": f"Изменяет {base}",
            "Delete": f"Удаляет {base}"}.get(name, name)


def _cut(text):
    text = text or ""
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + "\n…"


def _item_events(kind, item):
    it = item.get("type")
    iid = item.get("id")
    if it == "agent_message":
        text = item.get("text") or ""
        return [AgentEvent(TEXT, text)] if kind == "item.completed" and text.strip() else []
    if it == "command_execution":
        if kind == "item.started":
            inp = {"command": item.get("command", "")}
            return [AgentEvent(TOOL, describe_tool("Bash", inp), {"id": iid, "name": "Bash", "input": inp})]
        if kind == "item.completed":
            code = item.get("exit_code")
            failed = item.get("status") == "failed" or (code not in (0, None))
            return [AgentEvent(TOOL_RESULT, _cut(item.get("aggregated_output")), {"id": iid, "error": failed})]
        return []
    if it == "file_change" and kind == "item.completed":
        out = []
        for ch in item.get("changes") or []:
            name = {"add": "Write", "delete": "Delete"}.get(ch.get("kind"), "Edit")
            inp = {"file_path": ch.get("path", "")}
            out.append(AgentEvent(TOOL, describe_tool(name, inp), {"id": iid, "name": name, "input": inp}))
        if item.get("status") == "failed":
            out.append(AgentEvent(TOOL_RESULT, "", {"id": iid, "error": True}))
        return out
    if it == "mcp_tool_call" and kind == "item.started":
        name = f"MCP: {item.get('server', '')}.{item.get('tool', '')}"
        return [AgentEvent(TOOL, name, {"id": iid, "name": name, "input": item.get("arguments") or {}})]
    if it == "web_search" and kind == "item.started":
        return [AgentEvent(TOOL, f"Ищет в интернете: {item.get('query', '')}",
                           {"id": iid, "name": "WebSearch", "input": {"query": item.get("query", "")}})]
    if it == "error":
        return [AgentEvent(ERROR, str(item.get("message") or ""))]
    return []


def parse(line):
    line = line.strip()
    if not line:
        return []
    try:
        m = json.loads(line)
    except ValueError:
        return [AgentEvent(INFO, line[:500])]
    if not isinstance(m, dict):
        return []
    t = m.get("type")
    if t == "thread.started":
        return [AgentEvent(SESSION, data={"session_id": m.get("thread_id"), "model": None, "mode": None})]
    if t in ("item.started", "item.completed", "item.updated"):
        return _item_events(t, m.get("item") or {})
    if t == "turn.completed":
        return [AgentEvent(RESULT, "", {"ok": True, "subtype": "success", "usage": m.get("usage") or {},
                                        "denials": [], "errors": []})]
    if t == "turn.failed":
        msg = str((m.get("error") or {}).get("message") or "")
        return [AgentEvent(RESULT, msg, {"ok": False, "subtype": "error", "errors": [msg] if msg else [],
                                         "denials": []})]
    if t == "error":
        return [AgentEvent(ERROR, str(m.get("message") or m))]
    return []
