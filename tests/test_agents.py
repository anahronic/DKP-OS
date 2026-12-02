# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""ИИ-агенты (Phase 2, 2E/2F): адаптер Claude Code, MCP-сервер и мост подтверждений, учёт изменений,
панель «Агент». Настоящий CLI не вызывается: поддельный ``tests/fake_claude.py`` повторяет его формат и
обращается за разрешениями к настоящему MCP-серверу DKP OS."""
import json
import os
import shutil
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from dkpreadeditor.agents import approval_server, claude
from dkpreadeditor.agents.changes import NEW_FILE, UNKNOWN, ChangeTracker, preview, preview_diff
from dkpreadeditor.agents.events import (DENIED, LIMITS, RESULT, RETRY, SESSION, TEXT, TOOL, TOOL_RESULT,
                                         ApprovalEndpoint, RunOptions)
from dkpreadeditor.core.commands import REGISTRY

FAKE = Path(__file__).with_name("fake_claude.py")

# строки, снятые с настоящего Claude Code 2.1.319 (сокращены)
REAL_LINES = [
    '{"type":"system","subtype":"init","session_id":"9b121e20-4571","model":"claude-haiku-5-5",'
    '"permissionMode":"default","cwd":"C:/w","claude_code_version":"2.1.319","tools":["Write"]}',
    '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"toolu_01","name":"Write",'
    '"input":{"file_path":"C:/w/hello.txt","content":"hi"},"caller":{"type":"direct"}}]},"parent_tool_use_id":null}',
    '{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning","rateLimitType":"five_hour",'
    '"utilization":0.94}}',
    '{"type":"user","message":{"content":[{"tool_use_id":"toolu_01","type":"tool_result",'
    '"content":"File created successfully"}]}}',
    '{"type":"assistant","message":{"content":[{"type":"text","text":"I created `hello.txt`."}]}}',
    '{"type":"result","subtype":"success","is_error":false,"session_id":"9b121e20-4571","total_cost_usd":0.0067,'
    '"num_turns":2,"duration_ms":2742,"result":"I created `hello.txt`.","permission_denials":[]}',
]


# ---------------------------------------------------------------------- адаптер Claude Code
def test_parse_real_stream_json():
    events = [ev for line in REAL_LINES for ev in claude.parse(line)]
    kinds = [ev.kind for ev in events]
    assert kinds == [SESSION, TOOL, LIMITS, TOOL_RESULT, TEXT, RESULT]
    assert events[0].data["session_id"] == "9b121e20-4571" and events[0].data["mode"] == "default"
    assert events[1].data["name"] == "Write" and events[1].text == "Записывает файл hello.txt"
    assert events[2].data["utilization"] == 0.94
    assert events[3].data == {"id": "toolu_01", "error": False}
    r = events[5].data
    assert r["ok"] and r["cost"] == 0.0067 and r["turns"] == 2 and r["session_id"] == "9b121e20-4571"


def test_parse_other_events():
    assert claude.parse("") == []
    assert claude.parse("not json")[0].text == "not json"
    assert claude.parse('{"type":"system","subtype":"api_retry","attempt":1,"max_retries":5}')[0].kind == RETRY
    assert claude.parse('{"type":"system","subtype":"permission_denied","tool_name":"Bash"}')[0].kind == DENIED
    nested = claude.parse('{"type":"assistant","parent_tool_use_id":"toolu_9",'
                          '"message":{"content":[{"type":"text","text":"sub"}]}}')
    assert nested[0].nested
    err = claude.parse('{"type":"result","subtype":"error_max_turns","is_error":true,"session_id":"s",'
                       '"permission_denials":[{"tool_name":"Bash"}]}')[0]
    assert not err.data["ok"] and err.data["denials"][0]["tool_name"] == "Bash"


def test_describe_tool():
    assert claude.describe_tool("Bash", {"command": "pytest -q"}) == "Команда: pytest -q"
    assert claude.describe_tool("Edit", {"file_path": "/p/a.py"}) == "Изменяет a.py"
    assert claude.describe_tool("Grep", {"pattern": "TODO"}) == "Ищет в файлах: TODO"
    assert claude.describe_tool("Mystery", {}) == "Mystery"


def test_command_line():
    ep = ApprovalEndpoint(4321, "tok", "python", "server.py")
    argv, stdin = claude.command("claude", RunOptions("do it", "/w", mode="acceptEdits", model="opus",
                                                      resume="sid-1", max_turns=5, max_budget_usd=0.5), ep)
    assert stdin == "do it"
    s = " ".join(argv)
    assert argv[:2] == ["claude", "-p"] and "--output-format stream-json --verbose" in s
    assert "--permission-mode acceptEdits" in s and "--model opus" in s and "--resume sid-1" in s
    assert "--max-turns 5" in s and "--max-budget-usd 0.5" in s
    assert argv[argv.index("--permission-prompt-tool") + 1] == "mcp__dkp_os_approval__approve"
    assert "--strict-mcp-config" in argv  # по умолчанию агенту доступен только сервер подтверждений
    cfg = json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]["dkp_os_approval"]
    assert cfg["args"] == ["-I", "server.py"] and cfg["env"] == {"DKP_APPROVAL_PORT": "4321",
                                                                 "DKP_APPROVAL_TOKEN": "tok"}
    argv2, _ = claude.command("claude", RunOptions("x", "/w", user_mcp=True), ep)
    assert "--strict-mcp-config" not in argv2 and "--model" not in argv2


# ---------------------------------------------------------------------- MCP-сервер подтверждений
def test_approval_server_protocol():
    init = approval_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"protocolVersion": "2025-03-26"}})
    assert init["result"]["protocolVersion"] == "2025-03-26" and "tools" in init["result"]["capabilities"]
    tools = approval_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in tools] == ["approve"]
    assert approval_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert approval_server.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"})["error"]["code"] == -32601
    assert approval_server.normalize({"behavior": "allow", "updatedInput": {"a": 1}}) == \
        {"behavior": "allow", "updatedInput": {"a": 1}}
    assert approval_server.normalize({"behavior": "maybe"})["behavior"] == "deny"
    assert approval_server.normalize(None)["behavior"] == "deny"


def test_approval_server_denies_when_host_unreachable():
    with pytest.raises(OSError):
        approval_server.ask_host({"tool_name": "Write"}, port=1, token="t", timeout=2)


def test_bridge_round_trip_and_token(app, qtbot):
    from dkpreadeditor.agents.bridge import ApprovalBridge
    bridge = ApprovalBridge()
    got, answers = [], []
    bridge.requested.connect(lambda r: (got.append(r), r.allow() if r.tool_name == "Write" else r.deny("нет")))

    def ask(tool, token):
        answers.append(approval_server.ask_host({"tool_name": tool, "input": {"x": 1}}, port=bridge.port,
                                                token=token))

    for tool, token in (("Write", bridge.token), ("Bash", bridge.token), ("Write", "wrong-token")):
        t = threading.Thread(target=ask, args=(tool, token), daemon=True)
        t.start()
        qtbot.waitUntil(lambda n=len(answers): len(answers) > n, timeout=10000)
    assert answers[0] == {"behavior": "allow"}
    assert answers[1] == {"behavior": "deny", "message": "нет"}
    assert answers[2]["behavior"] == "deny" and len(got) == 2   # неверный токен — без вопроса пользователю
    assert got[0].input == {"x": 1}
    bridge.close()


def test_approval_server_process_end_to_end(app, qtbot):
    """Настоящий процесс MCP-сервера (python -I), как его запускает Claude Code."""
    from dkpreadeditor.agents.bridge import ApprovalBridge, console_python
    bridge = ApprovalBridge()
    bridge.requested.connect(lambda r: r.allow())
    ep = bridge.endpoint()
    env = dict(os.environ, DKP_APPROVAL_PORT=str(ep.port), DKP_APPROVAL_TOKEN=ep.token)
    p = subprocess.Popen([console_python(), "-I", ep.server_script], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         env=env)
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
             "params": {"name": "approve", "arguments": {"tool_name": "Write", "input": {}}}}]
    p.stdin.write(("\n".join(json.dumps(m) for m in msgs) + "\n").encode())
    p.stdin.flush()
    lines = []
    reader = threading.Thread(target=lambda: lines.extend([p.stdout.readline(), p.stdout.readline()]), daemon=True)
    reader.start()
    qtbot.waitUntil(lambda: len(lines) == 2, timeout=20000)
    p.stdin.close()
    p.wait(timeout=10)
    replies = {m["id"]: m for m in (json.loads(x) for x in lines)}
    assert json.loads(replies[2]["result"]["content"][0]["text"]) == {"behavior": "allow"}
    bridge.close()


# ---------------------------------------------------------------------- изменения
def test_preview_of_file_edits(tmp_path):
    f = tmp_path / "a.py"
    f.write_text("x = 1\ny = 2\n", encoding="utf-8")
    assert preview("Edit", {"file_path": str(f), "old_string": "y = 2", "new_string": "y = 3"})[2] == "x = 1\ny = 3\n"
    multi = preview("MultiEdit", {"file_path": str(f), "edits": [{"old_string": "x", "new_string": "z"},
                                                                 {"old_string": "1", "new_string": "9"}]})
    assert multi[2] == "z = 9\ny = 2\n"
    new = tmp_path / "new.txt"
    assert preview("Write", {"file_path": str(new), "content": "hello"})[1:] == ("", "hello")
    d = preview_diff("Edit", {"file_path": str(f), "old_string": "y = 2", "new_string": "y = 3"})
    assert "-y = 2" in d and "+y = 3" in d
    assert preview_diff("Bash", {"command": "ls"}) == ""


def test_tracker_without_git(tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("original", encoding="utf-8")
    t = ChangeTracker(str(tmp_path))
    assert not t.start() or t.git_root is not None
    t.capture(str(f))
    t.touch(str(f))
    f.write_text("agent", encoding="utf-8")
    other = tmp_path / "other.txt"
    other.write_text("unknown original", encoding="utf-8")
    t.touch(str(other))  # правка без подтверждения: исходная версия неизвестна
    files = [os.path.normcase(p) for p in t.files()]
    assert os.path.normcase(str(f)) in files and os.path.normcase(str(other)) in files
    assert t.original(str(other)) is UNKNOWN and not t.can_revert(str(other))
    assert "+agent" in t.diff(str(f))[0]
    assert t.revert(str(f)) and f.read_text(encoding="utf-8") == "original"
    created = tmp_path / "created.txt"
    t.capture(str(created))
    assert t.original(str(created)) is NEW_FILE
    created.write_text("new", encoding="utf-8")
    removed = []
    assert t.revert(str(created), remove=lambda p: removed.append(p) or os.remove(p) or True)
    assert not created.exists() and removed


@pytest.mark.skipif(shutil.which("git") is None, reason="PLATFORM: git не установлен")
def test_tracker_with_git_snapshot(tmp_path):
    def g(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=tmp_path,
                       check=True, capture_output=True)

    g("init", "-q")
    (tmp_path / "Mod.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "keep.txt").write_text("user untracked\n", encoding="utf-8")
    g("add", "Mod.py")
    g("commit", "-q", "-m", "init")
    (tmp_path / "Mod.py").write_text("a = 1\nb = 2\n", encoding="utf-8")  # правка пользователя до сеанса
    t = ChangeTracker(str(tmp_path))
    assert t.start() and t.git_base
    assert subprocess.run(["git", "status", "--porcelain"], cwd=tmp_path, capture_output=True,
                          text=True).stdout.strip() != ""  # снимок не меняет рабочую копию
    (tmp_path / "Mod.py").write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")   # агент без подтверждения
    (tmp_path / "new.py").write_text("print(1)\n", encoding="utf-8")
    names = sorted(os.path.basename(p) for p in t.files())
    assert names == ["Mod.py", "new.py"]   # keep.txt был до сеанса — не правка агента
    mod = next(p for p in t.files() if p.endswith("Mod.py"))
    assert mod.endswith("Mod.py")          # исходный регистр букв в пути
    assert "+c = 3" in t.diff(mod)[0] and "-b = 2" not in t.diff(mod)[0]
    assert t.revert(mod)
    assert (tmp_path / "Mod.py").read_text(encoding="utf-8") == "a = 1\nb = 2\n"


# ---------------------------------------------------------------------- панель «Агент»
@pytest.fixture
def fake(monkeypatch):
    def command(exe, opts, approval):
        argv, stdin = claude.command(exe, opts, approval)
        return [sys.executable, str(FAKE), *argv[1:]], stdin

    return types.SimpleNamespace(ID="claude", NAME="Claude Code", MODES=claude.MODES, MODELS=claude.MODELS,
                                 find_executable=lambda: sys.executable, version=lambda exe=None: "fake 1.0",
                                 command=command, parse=claude.parse)


@pytest.fixture
def panel(main_window, fake, tmp_path):
    w = main_window
    w.code.open_folder(str(tmp_path))
    p = w.agents.panel
    p.provider = fake
    w.agents.toggle(True)
    yield p
    w.code.close_folder()


def wait_done(qtbot, panel):
    qtbot.waitUntil(lambda: panel.run is None, timeout=30000)


def test_panel_echo_and_session(panel, qtbot):
    assert panel.send("hello")
    wait_done(qtbot, panel)
    log = panel.log_text()
    assert "echo: hello resume=None" in log and "Готово" in log
    sid = panel.session_id
    assert sid and "лимит 5 ч 25%" in panel.status.text() and "$0.0012" in panel.status.text()
    assert panel.send("again")
    wait_done(qtbot, panel)
    assert f"echo: again resume={sid}" in panel.log_text()   # следующий ход продолжает разговор


def test_panel_approval_allow_writes_file_and_tracks_change(panel, qtbot, tmp_path):
    assert panel.send("write hello.txt hi there")
    qtbot.waitUntil(lambda: bool(panel.cards), timeout=30000)
    card = next(iter(panel.cards.values()))
    assert "hi there" in card.detail.toPlainText()          # различия видны до применения
    assert not (tmp_path / "hello.txt").exists()
    card.allow_btn.click()
    wait_done(qtbot, panel)
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "hi there"
    assert not panel.cards
    dlg = panel.show_changes()
    assert dlg.files and dlg.files[0].endswith("hello.txt")
    assert dlg.revert_btn.isEnabled()
    dlg.close()


def test_panel_deny_keeps_file_untouched(panel, qtbot, tmp_path):
    assert panel.send("write secret.txt nope")
    qtbot.waitUntil(lambda: bool(panel.cards), timeout=30000)
    card = next(iter(panel.cards.values()))
    card.reason.setText("not now")
    card.deny_btn.click()
    wait_done(qtbot, panel)
    assert not (tmp_path / "secret.txt").exists()
    log = panel.log_text()
    assert "not now" in log and "Отклонено действий: 1" in log


def test_panel_always_rule_approves_next_edits(panel, qtbot, tmp_path):
    assert panel.send("write a.txt one\nwrite b.txt two")
    qtbot.waitUntil(lambda: bool(panel.cards), timeout=30000)
    next(iter(panel.cards.values())).always_btn.click()
    wait_done(qtbot, panel)
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()
    assert ("edit",) in panel.rules


def test_panel_stop_and_continue(panel, qtbot):
    assert panel.send("slow")
    qtbot.waitUntil(lambda: "working slowly" in panel.log_text(), timeout=30000)
    sid = panel.session_id
    assert sid and panel.stop()
    wait_done(qtbot, panel)
    assert "Остановлено пользователем" in panel.log_text()
    assert panel.send("after stop")
    wait_done(qtbot, panel)
    assert f"resume={sid}" in panel.log_text()


def test_panel_revert_restores_open_file(panel, qtbot, tmp_path, main_window):
    f = tmp_path / "note.txt"
    f.write_text("before", encoding="utf-8")
    tab = main_window.open_path(str(f))
    assert panel.send("write note.txt after agent")
    qtbot.waitUntil(lambda: bool(panel.cards), timeout=30000)
    next(iter(panel.cards.values())).allow_btn.click()
    wait_done(qtbot, panel)
    assert tab.editor.toPlainText() == "after agent"   # открытая вкладка обновилась сама
    assert panel.revert(str(f))
    assert f.read_text(encoding="utf-8") == "before"
    assert tab.editor.toPlainText() == "before"


def test_new_conversation_and_resume_previous(panel, qtbot):
    assert panel.send("first")
    wait_done(qtbot, panel)
    sid = panel.session_id
    panel.new_conversation()
    assert panel.session_id is None and panel.resume_btn.isVisibleTo(panel)
    panel.resume_previous()
    assert panel.session_id == sid


def test_missing_cli_is_reported(panel):
    panel.provider.find_executable = lambda: None
    assert not panel.send("anything")
    assert "не найден" in panel.log_text()


def test_agent_send_command(panel, qtbot):
    assert REGISTRY.execute("agent.send", {"prompt": "via command"}) is True
    wait_done(qtbot, panel)
    assert "echo: via command" in panel.log_text()


def test_cli_in_terminal_uses_project_folder(main_window, monkeypatch, tmp_path):
    w = main_window
    w.code.open_folder(str(tmp_path))
    calls = []
    monkeypatch.setattr(w.terminal, "run_program", lambda argv, cwd=None, title=None, **k: calls.append((argv, cwd, title)) or object())
    assert REGISTRY.execute("agent.claude_terminal") is True
    assert REGISTRY.execute("agent.claude_terminal_continue") is True
    assert REGISTRY.execute("agent.codex_terminal") is True
    assert calls == [(["claude"], str(tmp_path), "Claude Code"), (["claude", "--continue"], str(tmp_path), "Claude Code"),
                     (["codex"], str(tmp_path), "Codex")]
    w.code.close_folder()
