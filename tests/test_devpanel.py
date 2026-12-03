# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель управления разработкой (2K): задачи и статусы из PROJECT_STATE.json, ADR и передачи,
проверки, рабочие копии и агенты; сводка для агента (``dev.project_state``)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from dkpreadeditor.core import devstate
from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.studios.devtask import panel as panel_mod

ROOT = Path(__file__).resolve().parents[1]
needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="PLATFORM: git не установлен")


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / "docs" / "architecture" / "adr").mkdir(parents=True)
    (root / "docs" / "handoffs").mkdir(parents=True)
    state = {"project": "Demo", "active_phase": "phase-2", "next_action": "ship 2K",
             "handoffs": [{"task": "T-1", "file": "docs/handoffs/T-1_HANDOFF.md", "sha": "a" * 40}],
             "tasks": [{"id": "T-1", "title": "Done task", "status": "ACCEPTED", "assignee": "Claude Code",
                        "subtasks": []},
                       {"id": "T-2", "title": "Active task", "status": "IN_PROGRESS", "assignee": "Claude Code",
                        "depends_on": ["T-1"], "subtasks": [
                            {"id": "T-2.1", "title": "Part one", "status": "IMPLEMENTED", "note": "n"},
                            {"id": "T-2.2", "title": "Part two", "status": "ACCEPTED"}]}]}
    (root / "PROJECT_STATE.json").write_text(json.dumps(state), encoding="utf-8")
    (root / "docs" / "architecture" / "adr" / "README.md").write_text(
        "| № | Решение | Автор | Статус |\n|---|---|---|---|\n"
        "| [0001](0001-x.md) | Первое решение | Claude Code | ACCEPTED |\n", encoding="utf-8")
    (root / "docs" / "architecture" / "adr" / "0001-x.md").write_text("# ADR 0001\n", encoding="utf-8")
    (root / "docs" / "handoffs" / "T-1_HANDOFF.md").write_text("# HANDOFF\n", encoding="utf-8")
    (root / "docs" / "handoffs" / "TEMPLATE.md").write_text("# T\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "d@example.org")
    git(root, "config", "user.name", "D")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def test_state_of_this_repository_is_readable():
    s = devstate.load_state(ROOT)
    ids = {t["id"] for t in devstate.tasks(s)}
    assert "DKP-DEV-002" in ids
    numbers = [a["number"] for a in devstate.adrs(ROOT)]
    assert "0017" in numbers and all(Path(a["path"]).exists() for a in devstate.adrs(ROOT))
    assert any(h["name"].endswith("_HANDOFF") for h in devstate.handoffs(ROOT, s))


@needs_git
def test_summary_tasks_adrs_handoffs_and_verify_record(repo):
    head = git(repo, "rev-parse", "HEAD")
    rec_dir = repo / ".git" / "dkp-verify"
    rec_dir.mkdir()
    (rec_dir / f"{head}.json").write_text(json.dumps({"sha": head, "scope": "full", "ok": True, "clean": True,
                                                      "summary": {"passed": 7}}), encoding="utf-8")
    s = devstate.summary(repo, head)
    assert s["project"] == "Demo" and s["next_action"] == "ship 2K"
    assert [t["id"] for t in s["tasks"]] == ["T-2"]                 # только активные
    assert s["adrs"] == 1 and s["handoffs"] == 1
    assert s["verify"]["ok"] and s["verify"]["summary"]["passed"] == 7
    # рабочая копия (worktree) находит общий каталог Git
    wt = repo.parent / "wt"
    git(repo, "worktree", "add", "-q", "-b", "x", str(wt))
    assert devstate.verify_record(wt, head)["ok"]


def test_broken_state_does_not_break(tmp_path):
    (tmp_path / "PROJECT_STATE.json").write_text("{not json", encoding="utf-8")
    assert devstate.load_state(tmp_path) is None and devstate.tasks(None) == []
    assert devstate.summary(tmp_path)["has_state"] is False


@needs_git
def test_panel_shows_tasks_docs_checks_and_work(main_window, repo, qtbot, monkeypatch):
    w = main_window
    w.code.open_folder(str(repo))
    try:
        assert w.devtask.toggle_panel(True)
        p = w.devtask.panel
        tops = [p.tasks_tree.topLevelItem(k) for k in range(p.tasks_tree.topLevelItemCount())]
        assert [t.text(0) for t in tops] == ["T-2"] and tops[0].childCount() == 1   # принятые скрыты
        assert tops[0].text(1) == "IN_PROGRESS" and "T-1" in tops[0].toolTip(2)
        p.only_active.setChecked(False)
        assert p.tasks_tree.topLevelItemCount() == 2
        adr = p.docs_tree.topLevelItem(0).child(0)
        assert adr.text(0) == "ADR-0001" and adr.text(1) == "ACCEPTED"
        p.docs_tree.itemDoubleClicked.emit(adr, 0)
        assert w.ctab is not None and w.ctab.path.endswith("0001-x.md")
        assert p.docs_tree.topLevelItem(1).childCount() == 1                       # TEMPLATE не показывается
        assert "verify.py" in p.checks.toPlainText()
        assert "Demo" in p.header.text() and "ship 2K" in p.header.text()
        # задача разработки и рабочие копии видны
        t = w.devtask.start("Panel check")
        p.refresh()
        work = {p.work_tree.topLevelItem(k).text(0): p.work_tree.topLevelItem(k)
                for k in range(p.work_tree.topLevelItemCount())}
        assert work["Задача разработки"].text(1) == "активна" and t["branch"] in work["Задача разработки"].text(2)
        kinds = [work["Рабочие области"].child(k).text(0) for k in range(work["Рабочие области"].childCount())]
        assert "worktree" in kinds
        # без GitHub CLI — понятное сообщение, а не ошибка
        monkeypatch.setattr(panel_mod.shutil, "which", lambda name: None)
        p.fetch_github()
        assert "gh" in p.checks.toPlainText()
        state = REGISTRY.execute("dev.project_state")
        assert state["project"] == "Demo" and state["tasks"][0]["id"] == "T-2"
        w.devtask.cancel(confirm=False)
    finally:
        w.devtask.toggle_panel(False)
        w.code.close_folder()


def test_project_state_tool_visible_to_agents_at_read_level():
    from dkpreadeditor.agents import tools
    from dkpreadeditor.core.permissions import visible_commands
    read = {c.id for c in visible_commands(REGISTRY, tools.policy_for("claude", "read"))}
    assert "dev.project_state" in read and "dev.panel" not in read
