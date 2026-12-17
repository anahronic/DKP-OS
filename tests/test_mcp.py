# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""MCP поверх реестра команд (2H, S-21 §5): настоящий процесс ``mcp_server.py`` ⇄ мост ⇄ ``ToolHost``.

Проверяется весь путь, по которому ходит агент: уровни доступа (по умолчанию ничего), видимость,
аннотации, подтверждение пользователя, отказ, проверка прав непосредственно перед исполнением,
проверка параметров, отмена, ограничение объёма, скрытие секретов, аудит."""
import json
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest
from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer

from dkpreadeditor.agents import claude, codex_app, tools
from dkpreadeditor.agents.events import ApprovalEndpoint, RunOptions
from dkpreadeditor.core.commands import REGISTRY, Command, Work
from dkpreadeditor.core.schema import object_schema
from dkpreadeditor.core.tasks import TASKS

WAIT = 20000
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="PLATFORM: git не установлен")


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_repo(path):
    root = path / "repo"
    root.mkdir()
    sh(root, "init", "-q", "-b", "main")
    sh(root, "config", "user.name", "Tester")
    sh(root, "config", "user.email", "tester@example.com")
    sh(root, "config", "core.autocrlf", "false")
    (root / "a.txt").write_bytes(b"one\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", "init")
    return root


class McpClient:
    """Агент для теста: запускает ``mcp_server.py`` как это делает Claude Code и говорит с ним по stdio."""

    def __init__(self, qtbot, endpoint, agent="claude"):
        self.qtbot = qtbot
        self.proc = QProcess()
        env = QProcessEnvironment.systemEnvironment()
        env.insert("DKP_APPROVAL_PORT", str(endpoint.port))
        env.insert("DKP_APPROVAL_TOKEN", endpoint.token)
        env.insert("DKP_MCP_AGENT", agent)
        self.proc.setProcessEnvironment(env)
        self.buf = b""
        self.replies = {}
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.start(endpoint.python, ["-I", endpoint.tools_script])
        assert self.proc.waitForStarted(15000)
        self.next = 0

    def _read(self):
        self.buf += bytes(self.proc.readAllStandardOutput())
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            msg = json.loads(line)
            self.replies[msg.get("id")] = msg

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not notify:
            self.next += 1
            msg["id"] = self.next
        self.proc.write((json.dumps(msg) + "\n").encode("utf-8"))
        return msg.get("id")

    def wait(self, mid):
        self.qtbot.waitUntil(lambda: mid in self.replies, timeout=WAIT)
        return self.replies.pop(mid)

    def call(self, method, params=None):
        return self.wait(self.send(method, params))

    def tools(self):
        return {t["name"]: t for t in self.call("tools/list")["result"]["tools"]}

    def close(self):
        self.proc.closeWriteChannel()
        if not self.proc.waitForFinished(3000):
            self.proc.kill()
            self.proc.waitForFinished(2000)


@pytest.fixture
def mcp(main_window, qtbot, tmp_path):
    panel = main_window.agents.panel
    ep = panel.ensure_bridge().endpoint(tools=True)
    client = McpClient(qtbot, ep)
    assert client.call("initialize", {"protocolVersion": "2025-06-18"})["result"]["serverInfo"]["name"] == "dkp_os"
    client.send("notifications/initialized", notify=True)
    yield main_window, panel, client
    client.close()
    main_window.agents.set_tools_level("off")


def journal_kinds(panel):
    return [e.get("kind") for e in panel.journal.read()]


def test_default_level_shows_nothing_and_levels_filter_tools(mcp):
    w, panel, client = mcp
    assert tools.level() == "off" and client.tools() == {}
    w.agents.set_tools_level("read")
    t = client.tools()
    assert {"git__status", "git__diff", "git__log", "code__diagnostics", "debug__state"} <= set(t)
    assert not any(n.startswith("agent__") for n in t)                    # агент не управляет агентами
    assert "git__commit" not in t and "debug__evaluate" not in t          # только чтение
    assert all(x["annotations"]["readOnlyHint"] for x in t.values())
    w.agents.set_tools_level("full")
    t = client.tools()
    assert {"git__commit", "debug__evaluate", "terminal__run"} <= set(t)
    ev = t["debug__evaluate"]
    assert ev["annotations"]["readOnlyHint"] is False and ev["annotations"]["destructiveHint"] is True
    assert "подтверждения" in ev["description"]
    assert not any(n.startswith(("edit__", "file__", "pdf__", "view__", "agent__")) for n in t)
    assert "tool_list" in journal_kinds(panel)


@needs_git
def test_read_call_confirmed_write_denied_write_and_hidden_tool(mcp, tmp_path, qtbot):
    w, panel, client = mcp
    root = make_repo(tmp_path)
    w.code.open_folder(str(root))
    w.git.panel.set_root_from_project()
    w.agents.set_tools_level("full")
    # чтение — без вопроса
    r = client.call("tools/call", {"name": "git__status", "arguments": {}})["result"]
    assert r["isError"] is False and r["structuredContent"]["branch"] == "main"
    # запись — карточка подтверждения в панели; пользователь разрешает
    (root / "n.txt").write_bytes(b"n\n")
    mid = client.send("tools/call", {"name": "git__commit", "arguments": {"message": "agent commit", "all": True}})
    qtbot.waitUntil(lambda: any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
    req = next(r for r in panel.cards if isinstance(r, tools.ToolCallRequest))
    assert req.cmd.id == "git.commit" and not req.risk.flagged
    panel.approve(req)
    r = client.wait(mid)["result"]
    assert r["isError"] is False and len(r["content"][0]["text"].strip('"')) >= 7
    assert "agent commit" in sh(root, "log", "-1", "--format=%s")
    # пользователь отклоняет
    mid = client.send("tools/call", {"name": "git__create_branch", "arguments": {"name": "agent/x"}})
    qtbot.waitUntil(lambda: any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
    panel.deny(next(r for r in panel.cards if isinstance(r, tools.ToolCallRequest)), "не сейчас")
    r = client.wait(mid)["result"]
    assert r["isError"] and r["content"][0]["text"].startswith("permission_denied") and "не сейчас" in r["content"][0]["text"]
    assert "agent/x" not in sh(root, "branch")
    # скрытая команда и неверные параметры
    r = client.call("tools/call", {"name": "agent__send", "arguments": {"prompt": "x"}})["result"]
    assert r["isError"] and r["content"][0]["text"].startswith("unknown_command")
    r = client.call("tools/call", {"name": "git__log", "arguments": {"n": 0}})["result"]
    assert r["isError"] and r["content"][0]["text"].startswith("invalid_params")
    entries = [e for e in panel.journal.read() if e.get("kind") == "tool_call"]
    assert {e.get("tool") for e in entries} >= {"git.status", "git.commit", "git.create_branch", "agent.send"}
    assert any(e.get("decision") == "deny" for e in entries) and any(e.get("decision") == "confirmed" for e in entries)
    w.code.close_folder()


@needs_git
def test_permission_rechecked_right_before_execution_and_cancel(mcp, tmp_path, qtbot):
    w, panel, client = mcp
    root = make_repo(tmp_path)
    w.code.open_folder(str(root))
    w.git.panel.set_root_from_project()
    w.agents.set_tools_level("full")
    (root / "s.txt").write_bytes(b"s\n")
    mid = client.send("tools/call", {"name": "git__stage", "arguments": {"paths": ["s.txt"]}})
    qtbot.waitUntil(lambda: any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
    req = next(r for r in panel.cards if isinstance(r, tools.ToolCallRequest))
    w.agents.set_tools_level("read")             # пока карточка ждала, пользователь понизил уровень
    panel.approve(req)
    r = client.wait(mid)["result"]
    # грант уровня «full» отозван при понижении — решение принимается заново и записывается в аудит
    assert r["isError"] and r["content"][0]["text"].startswith("permission_denied")
    assert sh(root, "diff", "--cached", "--name-only").strip() == ""
    denied = [a for a in w.core.audit.query(operation="command.write") if a.resource == "command:git.stage"]
    assert denied and denied[-1].decision == "deny"
    # отмена агентом, пока ждёт подтверждения
    w.agents.set_tools_level("full")
    mid = client.send("tools/call", {"name": "git__stage", "arguments": {"paths": ["s.txt"]}})
    qtbot.waitUntil(lambda: any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
    client.send("notifications/cancelled", {"requestId": mid}, notify=True)
    r = client.wait(mid)["result"]
    assert r["isError"] and r["content"][0]["text"].startswith("cancelled")
    qtbot.waitUntil(lambda: not any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
    w.code.close_folder()


def test_dangerous_tool_is_flagged_and_cannot_be_allowed_for_the_conversation(mcp, qtbot):
    from dkpreadeditor.agents.panel import ApprovalCard
    w, panel, client = mcp
    w.agents.set_tools_level("full")
    mid = client.send("tools/call", {"name": "debug__evaluate", "arguments": {"expression": "1+1"}})
    qtbot.waitUntil(lambda: any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
    req = next(r for r in panel.cards if isinstance(r, tools.ToolCallRequest))
    card = panel.cards[req]
    assert isinstance(card, ApprovalCard) and req.risk.flagged and card.always_btn.isHidden()
    panel.approve(req, remember=True)                    # «на весь разговор» для опасного — не запоминается
    r = client.wait(mid)["result"]
    assert r["isError"] and r["content"][0]["text"].startswith("context_unavailable")   # отладка не на паузе
    assert panel.rule_key(req) not in panel.rules


def test_result_limit_and_secret_redaction():
    kind = "RSA " + "PRIVATE KEY"          # синтетический ключ; заголовок собран, чтобы не задеть secret_scan
    pem = f"-----BEGIN {kind}-----\nzzz\n-----END {kind}-----"
    text, structured, truncated = tools.render({"token": "abc", "nested": {"api_key": "k", "x": 1}, "pem": pem})
    assert "abc" not in text and '"k"' not in text and "zzz" not in text and structured["nested"]["x"] == 1
    text, structured, truncated = tools.render("x" * (tools.MAX_RESULT_CHARS + 10))
    assert truncated and structured is None and "обрезан" in text


def test_claude_and_codex_get_the_tools_server(tmp_path):
    ep = ApprovalEndpoint(4321, "tok", sys.executable, "approval.py", "C:\\Program Files\\dkp\\mcp_server.py")
    argv, _ = claude.command("claude", RunOptions(prompt="x", cwd=str(tmp_path)), ep)
    cfg = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]
    assert cfg["dkp_os"]["args"] == ["-I", ep.tools_script] and cfg["dkp_os"]["env"]["DKP_MCP_AGENT"] == "claude"
    assert "dkp_os_approval" in cfg
    no_tools = ApprovalEndpoint(4321, "tok", sys.executable, "approval.py")
    assert "dkp_os" not in claude.mcp_config(no_tools)["mcpServers"]
    args = codex_app.mcp_args(ep)
    conf = tomllib.loads("\n".join(a.replace("mcp_servers.dkp_os.", "") for a in args[1::2]))
    assert conf["command"] == sys.executable and conf["args"] == ["-I", ep.tools_script]
    assert conf["env"] == {"DKP_APPROVAL_PORT": "4321", "DKP_APPROVAL_TOKEN": "tok", "DKP_MCP_AGENT": "codex"}
    assert codex_app.mcp_args(no_tools) == []


def test_claude_prompt_for_dkp_tool_is_host_enforced(main_window):
    panel = main_window.agents.panel
    calls = []
    req = type("R", (), {"tool_name": "mcp__dkp_os__git__status", "input": {}, "allow": lambda self: calls.append(1)})()
    panel._on_request(req)
    assert calls == [1] and not panel.cards
    assert any(e.get("decision") == "host_enforced" for e in panel.journal.read())


# ---------------------------------------------------------------------- неблокирующие вызовы (S-22 §2, §4)
TREE = str(Path(__file__).parent / "contracts" / "proc_tree.py")


@pytest.fixture
def slow_tool(tmp_path):
    """Временная команда группы ``git.*`` с длительной фоновой частью (дочерний процесс)."""
    pidfile = tmp_path / "slow.txt"

    def handler(ctx, p):
        return Work(lambda t: t.run_process([sys.executable, TREE, str(pidfile), "0", str(p["seconds"])]).returncode,
                    lambda code: f"exit {code}")
    REGISTRY.register(Command("git.test_slow", "Slow test", handler, permissions={"read"}, result={"type": "string"},
                              params=object_schema({"seconds": {"type": "number"}}, required=["seconds"])))
    yield pidfile
    REGISTRY.unregister("git.test_slow")


def _pids(path):
    try:
        return [int(x) for x in Path(path).read_text(encoding="ascii").split()]
    except OSError:
        return []


def test_gui_stays_responsive_during_long_tool_call(mcp, slow_tool, qtbot):
    w, panel, client = mcp
    w.agents.set_tools_level("read")
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(20)
    t0 = time.monotonic()
    mid = client.send("tools/call", {"name": "git__test_slow", "arguments": {"seconds": 1.5}})
    r = client.wait(mid)["result"]
    timer.stop()
    elapsed = time.monotonic() - t0
    assert not r["isError"] and r["content"][0]["text"] == "exit 0"
    assert elapsed >= 1.4
    # цикл событий интерфейса работал всё время вызова: ни одной паузы дольше 0.5 с
    gaps = [b - a for a, b in zip(ticks, ticks[1:])]
    assert len(ticks) > 30 and max(gaps) < 0.5, max(gaps)


def test_cancel_long_running_tool_call_kills_process(mcp, slow_tool, qtbot):
    from dkpreadeditor.core import platform as P
    w, panel, client = mcp
    w.agents.set_tools_level("read")
    mid = client.send("tools/call", {"name": "git__test_slow", "arguments": {"seconds": 60}})
    qtbot.waitUntil(lambda: len(_pids(slow_tool)) == 1, timeout=WAIT)
    assert any(t.ai and t.owner == "agent:claude" for t in TASKS.active())
    t0 = time.monotonic()
    client.send("notifications/cancelled", {"requestId": mid}, notify=True)
    r = client.wait(mid)["result"]
    assert r["isError"] and r["content"][0]["text"].startswith("cancelled")
    assert time.monotonic() - t0 < 10
    pid = _pids(slow_tool)[0]
    qtbot.waitUntil(lambda: P.process_start_time(pid) is None, timeout=10000)


def test_two_agents_work_in_parallel(mcp, slow_tool, qtbot):
    w, panel, client = mcp
    w.agents.set_tools_level("read")
    ep = panel.ensure_bridge().endpoint(tools=True)
    other = McpClient(qtbot, ep, agent="codex")
    try:
        other.call("initialize", {"protocolVersion": "2025-06-18"})
        other.send("notifications/initialized", notify=True)
        t0 = time.monotonic()
        a = client.send("tools/call", {"name": "git__test_slow", "arguments": {"seconds": 1.2}})
        b = other.send("tools/call", {"name": "git__test_slow", "arguments": {"seconds": 1.2}})
        ra, rb = client.wait(a)["result"], other.wait(b)["result"]
        assert not ra["isError"] and not rb["isError"]
        elapsed = time.monotonic() - t0
        calls = [e for e in panel.journal.read() if e.get("tool") == "git.test_slow" and e.get("ok")]
        assert {e.get("agent") for e in calls} == {"claude", "codex"}
        # выполнялись одновременно: общее время заметно меньше суммы длительностей вызовов (устойчиво к нагрузке)
        total = sum(e["ms"] for e in calls[-2:]) / 1000
        assert elapsed < total - 0.4, (elapsed, total)
    finally:
        other.close()


def test_qa_002_001_lowering_level_cancels_running_full_level_call(mcp, tmp_path, qtbot):
    """Изменение разрешений во время выполнения: вызов уровня «чтение и изменения» уже идёт — понижение
    уровня отменяет его фоновую часть вместе с процессом."""
    from dkpreadeditor.core import platform as P
    w, panel, client = mcp
    pidfile = tmp_path / "exec.txt"

    def handler(ctx, p):
        return Work(lambda t: t.run_process([sys.executable, TREE, str(pidfile), "0", "60"]).returncode)
    REGISTRY.register(Command("git.test_exec", "Exec test", handler, permissions={"exec"}))
    try:
        w.agents.set_tools_level("full")
        mid = client.send("tools/call", {"name": "git__test_exec", "arguments": {}})
        qtbot.waitUntil(lambda: any(isinstance(r, tools.ToolCallRequest) for r in panel.cards), timeout=WAIT)
        panel.approve(next(r for r in panel.cards if isinstance(r, tools.ToolCallRequest)))
        qtbot.waitUntil(lambda: len(_pids(pidfile)) == 1, timeout=WAIT)
        w.agents.set_tools_level("read")                 # права отозваны во время выполнения
        r = client.wait(mid)["result"]
        assert r["isError"] and r["content"][0]["text"].startswith("cancelled")
        pid = _pids(pidfile)[0]
        qtbot.waitUntil(lambda: P.process_start_time(pid) is None, timeout=10000)
        assert any(e.get("state") == "revoked" for e in panel.journal.read() if e.get("kind") == "tool_cancel")
    finally:
        REGISTRY.unregister("git.test_exec")
