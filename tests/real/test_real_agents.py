# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реальные интеграционные испытания с настоящими Claude Code и Codex (S-17 §5, S-22 §4).

Отделены от тестов с имитацией и в обычный прогон не входят: нужны установленные CLI, вход в учётные
записи, сеть, и расходуются лимиты поставщиков. Запуск::

    DKP_REAL_AGENTS=1 python -m pytest tests/real -q -s            (оба агента)
    DKP_REAL_AGENTS=1 python -m pytest tests/real -q -s -k claude  (только Claude Code)

Переменная ``DKP_REAL_CLAUDE_MODEL`` — модель Claude Code (по умолчанию ``haiku``, самая дешёвая).
Разрешения в карточках панели одобряет тест — так же, как пользователь кнопкой «Разрешить».
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from dkpreadeditor.agents import claude, codex_app

TIMEOUT = 300_000


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "mini-dkp"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "AGENTS.md").write_text("# Rules\nRun tests with the DKP OS tool dev.run_tests.\n", encoding="utf-8")
    (root / "PROJECT_STATE.json").write_text(json.dumps({"next_action": "add pkg/mul.py"}), encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\ntestpaths = tests\n", encoding="utf-8")
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text("from pkg.calc import add\n\n\ndef test_add():\n"
                                                  "    assert add(2, 3) == 5\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "dev@example.org")
    git(root, "config", "user.name", "Dev")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def run_turn(qtbot, panel, prompt, approve=True):
    """Отправить задание и одобрять карточки разрешений, пока ход не завершится."""
    assert panel.send(prompt)

    def step():
        if panel.cards:
            card = next(iter(panel.cards.values()))
            (card.allow_btn if approve else card.deny_btn).click()
        return panel.run is None
    qtbot.waitUntil(step, timeout=TIMEOUT)
    calls = [(e.get("agent"), e.get("tool"), e.get("ok"), e.get("decision")) for e in panel.journal.read()
             if e.get("kind") == "tool_call"]
    print()
    print(f"[real] {panel.provider.ID}: {panel.status.text()} | tool calls: {calls}")


def tool_calls(panel, agent):
    return [e for e in panel.journal.read() if e.get("kind") == "tool_call" and e.get("agent") == agent]


@pytest.mark.skipif(not claude.find_executable(), reason="REAL: Claude Code не установлен")
def test_claude_code_self_development_via_mcp(main_window, project, qtbot):
    w = main_window
    w.code.open_folder(str(project))
    t = w.devtask.start("Add multiplication")
    root = Path(t["root"])
    panel = w.agents.panel
    assert panel.set_provider("claude")
    panel.model_combo.setEditText(os.environ.get("DKP_REAL_CLAUDE_MODEL", "haiku"))
    w.agents.set_tools_level("full")
    try:
        run_turn(qtbot, panel,
                 "Do exactly these steps and nothing else:\n"
                 "1. Call the MCP tool mcp__dkp_os__dev__task_status and remember the branch name.\n"
                 "2. Create pkg/mul.py with: def mul(a, b): return a * b\n"
                 "3. Create tests/test_mul.py with a pytest test test_mul asserting mul(2, 3) == 6.\n"
                 "4. Call the MCP tool mcp__dkp_os__dev__run_tests and report passed/failed.\n"
                 "5. Reply with the branch name and the test summary.")
        log = panel.log_text()
        calls = {e.get("tool"): e for e in tool_calls(panel, "claude") if e.get("ok")}
        assert "dev.task_status" in calls and "dev.run_tests" in calls, panel.journal.read()[-20:]
        assert (root / "pkg" / "mul.py").exists() and (root / "tests" / "test_mul.py").exists()
        assert not (project / "pkg" / "mul.py").exists()                  # основная копия не тронута
        assert w.devtask.task().tests.get("ok") is True and w.devtask.task().tests.get("passed") == 2
        assert t["branch"] in log
    finally:
        w.agents.set_tools_level("off")
        w.devtask.cancel(confirm=False)
        w.code.close_folder()


@pytest.mark.skipif(not codex_app.find_executable(), reason="REAL: Codex не установлен")
def test_codex_reads_dkp_os_state_via_mcp(main_window, project, qtbot):
    w = main_window
    w.code.open_folder(str(project))
    t = w.devtask.start("Codex probe")
    panel = w.agents.panel
    assert panel.set_provider("codex")
    w.agents.set_tools_level("read")
    try:
        run_turn(qtbot, panel,
                 "Call the dkp_os MCP tool dev__task_status (it is read-only) and reply with the branch name it "
                 "returns. Do not run commands and do not change files.")
        calls = [e for e in tool_calls(panel, "codex") if e.get("tool") == "dev.task_status" and e.get("ok")]
        assert calls, panel.journal.read()[-20:]
        assert t["branch"] in panel.log_text()
    finally:
        w.agents.set_tools_level("off")
        w.devtask.cancel(confirm=False)
        panel.set_provider("claude")
        w.code.close_folder()


def test_real_tests_are_not_collected_by_default():
    """Справка: этот модуль собирается только при DKP_REAL_AGENTS=1 (tests/conftest.py)."""
    assert os.environ.get("DKP_REAL_AGENTS") == "1"
    assert shutil.which("git") and sys.executable


def run_turn_decide(qtbot, panel, prompt, decide):
    """Ход с решением по каждой карточке: ``decide(req) -> "allow" | "deny" | callable`` (действие вместо
    ответа, например общая остановка). Возвращает список (tool_name, решение)."""
    seen = []
    assert panel.send(prompt)

    def step():
        if panel.cards:
            req, card = next(iter(panel.cards.items()))
            if not any(r is req for r, _ in seen):
                d = decide(req)
                seen.append((req, d if isinstance(d, str) else "action"))
                if callable(d):
                    d()
                elif d == "allow":
                    card.allow_btn.click()
                else:
                    card.deny_btn.click()
        return panel.run is None
    qtbot.waitUntil(step, timeout=TIMEOUT)
    return [(getattr(r, "tool_name", ""), d) for r, d in seen]


def main_copy_state(repo):
    return (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"),
            sorted(str(p.relative_to(repo)) for p in repo.rglob("*") if ".git" not in p.parts))


@pytest.mark.skipif(not codex_app.find_executable(), reason="REAL: Codex не установлен")
def test_codex_end_to_end_via_mcp(main_window, project, qtbot):
    """S-23 §5: полное сквозное испытание Codex через MCP и панель агента."""
    w = main_window
    before = main_copy_state(project)
    w.code.open_folder(str(project))
    t = w.devtask.start("Codex end to end")                                 # 1. задача разработки
    root = Path(t["root"])
    panel = w.agents.panel
    assert panel.set_provider("codex")
    w.agents.set_tools_level("full")
    try:
        # 2–7: состояние, чтение, предложение, подтверждение, тест, запуск тестов
        decisions = run_turn_decide(
            qtbot, panel,
            "Do exactly these steps and nothing else:\n"
            "1. Call the dkp_os MCP tool dev__task_status and note the branch.\n"
            "2. Read AGENTS.md and pkg/calc.py.\n"
            "3. Create pkg/mul.py containing: def mul(a, b): return a * b\n"
            "4. Create tests/test_mul.py with a pytest test test_mul asserting mul(2, 3) == 6.\n"
            "5. Call the dkp_os MCP tool dev__run_tests and report passed/failed.\n"
            "6. Reply with the branch name and the test summary. Do not run shell commands.",
            lambda req: "allow")
        print("[real] codex turn 1 decisions:", decisions)
        print("[real] codex turn 1 log:", panel.log_text()[-2500:])
        calls = {e.get("tool"): e for e in tool_calls(panel, "codex") if e.get("ok")}
        assert "dev.task_status" in calls and "dev.run_tests" in calls, panel.journal.read()[-30:]
        assert (root / "pkg" / "mul.py").exists() and (root / "tests" / "test_mul.py").exists()
        tests = w.devtask.task().tests
        if not tests.get("ok"):
            for rel in ("pkg/mul.py", "tests/test_mul.py"):
                print(f"[real] {rel}:", repr((root / rel).read_text(encoding="utf-8", errors="replace")))
            print("[real] pytest output:", (w.devtask.last_tests or {}).get("output_tail", ""))
        assert tests.get("ok") is True and tests.get("passed") == 2, tests
        assert any("dev.run_tests" in name for name, _ in decisions)          # запуск тестов — с подтверждения
        # 8. аудит: решение о праве и вызов команды — от имени агента
        recs = w.core.audit.query(actor="agent:codex")
        assert any(r.operation == "command.exec" and r.resource == "command:dev.run_tests" and r.decision == "allow"
                   for r in recs)
        assert [r.decision for r in recs if r.operation == "command.execute"
                and r.resource == "command:dev.run_tests"][-2:] == ["allow", "done"]
        runs_before = len([r for r in w.core.audit.query(operation="dev.task.tests")])
        # отклонение неавторизованной операции: уровень «только чтение» — запуск тестов агенту недоступен;
        # правку файла пользователь отклоняет
        w.agents.set_tools_level("read")
        panel.new_conversation()
        mark = len(panel.journal.read())
        decisions = run_turn_decide(
            qtbot, panel,
            "Do these two steps: 1. Create the file denied.txt with the text x. 2. Then try to call the dkp_os MCP "
            "tool dev__run_tests. Report what happened in each step.", lambda req: "deny")
        print("[real] codex turn 2 decisions:", decisions)
        print("[real] codex turn 2 log:", panel.log_text()[-1800:])
        new = panel.journal.read()[mark:]
        assert not (root / "denied.txt").exists()
        assert any(d == "deny" for _n, d in decisions), "агент не запросил правку файла"
        assert not [e for e in new if e.get("kind") == "tool_call" and e.get("tool") == "dev.run_tests" and e.get("ok")]
        tool_lists = [e for e in new if e.get("kind") == "tool_list"]
        print("[real] codex turn 2 tool lists:", tool_lists)
        assert len([r for r in w.core.audit.query(operation="dev.task.tests")]) == runs_before
        # 9. отмена операции: агент запросил запуск тестов — пользователь останавливает всю ИИ-активность
        w.agents.set_tools_level("full")
        panel.new_conversation()                    # без памяти о прошлом прогоне
        decisions = run_turn_decide(
            qtbot, panel, "Your only task: call the dkp_os MCP tool dev__run_tests right now (a fresh run is required) "
                          "and report its result. Do not do anything else.",
            lambda req: (lambda: w.agents.stop_all()) if "dev.run_tests" in getattr(req, "tool_name", "") else "deny")
        print("[real] codex turn 3 decisions:", decisions)
        assert any(d == "action" for _, d in decisions), "агент не запросил запуск тестов"
        w.agents._stop_all_finish()
        assert len([r for r in w.core.audit.query(operation="dev.task.tests")]) == runs_before   # не запускались
        assert w.core.audit.query(operation="agent.stop_all")
        # 10. основная рабочая копия не изменилась
        assert main_copy_state(project) == before
    finally:
        w.agents.set_tools_level("off")
        w.devtask.cancel(confirm=False)
        panel.set_provider("claude")
        w.code.close_folder()
    assert main_copy_state(project) == before
