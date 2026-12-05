# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий самостоятельной разработки (2J, S-17 §4, S-11 §24) — воспроизводимый автоматический тест.

Агент — поддельный CLI (``tests/fake_claude.py``) в той же роли и с тем же протоколом, что настоящий
Claude Code: запросы разрешений идут через MCP-сервер подтверждений DKP OS. Проект — маленький
репозиторий с AGENTS.md, PROJECT_STATE.json, кодом и тестами. Испытание с настоящими агентами —
отдельно (``tests/integration/``, метка ``real_agent``)."""
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from dkpreadeditor.agents import claude
from dkpreadeditor.agents import policy as risk_policy
from dkpreadeditor.core.commands import REGISTRY, USER

FAKE = Path(__file__).with_name("fake_claude.py")
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="PLATFORM: git не установлен")


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "mini-dkp"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "AGENTS.md").write_text("# Правила\nТесты: python -m pytest\n", encoding="utf-8")
    (root / "PROJECT_STATE.json").write_text(json.dumps({"next_action": "add mul"}), encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\npythonpath = .\ntestpaths = tests\n", encoding="utf-8")
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "tests" / "test_calc.py").write_text("from pkg.calc import add\n\n\ndef test_add():\n"
                                                  "    assert add(2, 3) == 5\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "dev@example.org")
    git(root, "config", "user.name", "Dev")
    git(root, "config", "core.autocrlf", "false")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


@pytest.fixture
def fake_agent():
    def command(exe, opts, approval):
        argv, stdin = claude.command(exe, opts, approval)
        return [sys.executable, str(FAKE), *argv[1:]], stdin
    return types.SimpleNamespace(ID="claude", NAME="Claude Code", MODES=claude.MODES, MODELS=claude.MODELS,
                                 FILE_TOOLS=claude.FILE_TOOLS, find_executable=lambda: sys.executable,
                                 version=lambda exe=None: "fake 1.0", command=command, parse=claude.parse,
                                 describe_tool=claude.describe_tool)


@pytest.fixture
def studio(main_window, project, fake_agent):
    w = main_window
    w.code.open_folder(str(project))
    w.agents.panel.provider = fake_agent
    yield w
    if w.devtask.task() is not None:
        w.devtask.cancel(confirm=False)
    w.code.close_folder()


def snapshot_main(repo):
    return (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"),
            sorted(p.name for p in repo.iterdir()), (repo / "pkg" / "calc.py").read_bytes())


def run_cmd(qtbot, cmd, params=None):
    out = []
    REGISTRY.submit(cmd, params or {}, caller=USER, on_done=lambda ok, v: out.append((ok, v)))
    qtbot.waitUntil(lambda: bool(out), timeout=120000)
    ok, value = out[0]
    assert ok, value
    return value


def agent_turn(qtbot, panel, prompt, allow=True):
    assert panel.send(prompt)
    n = len([ln for ln in prompt.splitlines() if ln.strip()])
    for _ in range(n):
        qtbot.waitUntil(lambda: bool(panel.cards), timeout=30000)
        card = next(iter(panel.cards.values()))
        (card.allow_btn if allow else card.deny_btn).click()
        qtbot.waitUntil(lambda c=card: c not in panel.cards.values(), timeout=10000)
    qtbot.waitUntil(lambda: panel.run is None, timeout=30000)


def test_self_development_scenario(studio, project, qtbot):
    w = studio
    panel = w.agents.panel
    before = snapshot_main(project)
    # 1–4: открыть репозиторий, задача, отдельная ветка и рабочая копия, начальное задание агенту
    t = w.devtask.start("Добавить умножение")
    root = Path(t["root"])
    assert t["branch"].startswith("dev/dobavit-umnozhenie-")
    assert Path(w.core.workspaces.base) in root.parents and project not in root.parents
    assert w.code.project_root == str(root) and panel.cwd() == str(root)
    prompt = panel.input.toPlainText()
    assert "AGENTS.md" in prompt and "PROJECT_STATE.json" in prompt and t["branch"] in prompt
    # 5–7: агент вносит изменения — каждое с подтверждения, различия до применения
    agent_turn(qtbot, panel, "write pkg/mul.py def mul(a, b): return a * b\n"
                             "write tests/test_mul.py def test_mul(): from pkg.mul import mul; assert mul(2, 3) == 6")
    assert (root / "pkg" / "mul.py").exists() and not (project / "pkg" / "mul.py").exists()
    st = run_cmd(qtbot, "dev.task_status")
    assert st["active"] and set(st["changed"]) == {"pkg/mul.py", "tests/test_mul.py"}
    assert w.devtask.show_changes()
    # 8–9: тесты в копии задачи — в фоне, результат виден
    res = run_cmd(qtbot, "dev.run_tests")
    assert res["ok"] and res["passed"] == 2 and res["failed"] == 0, (res["summary"], res["output_tail"][-1500:])
    assert "Тесты задачи: пройдены" in panel.log_text()
    # провал теста тоже виден
    (root / "tests" / "test_mul.py").write_text("def test_mul():\n    assert 2 * 3 == 7\n", encoding="utf-8")
    res = run_cmd(qtbot, "dev.task_tests")
    assert not res["ok"] and res["failed"] == 1 and any("test_mul" in f for f in res["failed_tests"])
    (root / "tests" / "test_mul.py").write_text("from pkg.mul import mul\n\n\ndef test_mul():\n"
                                                "    assert mul(2, 3) == 6\n", encoding="utf-8")
    # 10: коммит встроенным Git — в ветке задачи
    sha = run_cmd(qtbot, "git.commit", {"message": "Add mul", "all": True})
    assert git(root, "rev-parse", "HEAD").strip() == sha
    assert git(project, "log", "--oneline", t["branch"]).count("\n") == 2
    assert snapshot_main(project) == before                       # основная копия не изменилась
    assert run_cmd(qtbot, "dev.task_status")["commits"] == 1
    # 11: полный откат — копия и ветка удалены, основная копия прежняя
    assert w.devtask.cancel(confirm=False)
    assert not root.exists() and t["branch"] not in git(project, "branch")
    assert snapshot_main(project) == before and w.code.project_root == str(project)
    assert w.devtask.task() is None
    ops = [r.operation for r in w.core.audit.query(operation="dev.task")]
    assert ops[:1] == ["dev.task.started"] and "dev.task.tests" in ops and ops[-1] == "dev.task.cancelled"


def test_finish_keeps_branch_and_agent_change_can_be_reverted(studio, project, qtbot):
    w = studio
    panel = w.agents.panel
    t = w.devtask.start("Обратимая задача")
    root = Path(t["root"])
    calc = root / "pkg" / "calc.py"
    original = calc.read_bytes()
    agent_turn(qtbot, panel, "write pkg/calc.py def add(a, b): return a - b")
    assert calc.read_bytes() != original
    # отмена изменения агента до коммита: прежнее содержимое восстановлено (новые файлы агента уходят в
    # корзину ОС — на серверах CI без корзины это не проверяется)
    assert panel.revert(str(calc))
    assert calc.read_bytes() == original
    agent_turn(qtbot, panel, "write CHANGES.md documented")      # обновление документации
    with pytest.raises(ValueError):
        w.devtask.finish()                                       # незафиксированное — не теряется молча
    run_cmd(qtbot, "git.commit", {"message": "Document", "all": True})
    out = w.devtask.finish()
    assert out["branch"] == t["branch"] and not root.exists()
    assert "CHANGES.md" in git(project, "show", "--stat", "--format=", t["branch"])
    assert not (project / "CHANGES.md").exists() and w.devtask.task() is None


def test_denied_change_is_not_applied(studio, qtbot):
    w = studio
    t = w.devtask.start("Отказ")
    agent_turn(qtbot, w.agents.panel, "write bad.py import os", allow=False)
    assert not (Path(t["root"]) / "bad.py").exists()


def test_broken_development_copy_is_fixed_from_stable(studio, project, qtbot):
    """Development (копия задачи) перестаёт запускаться, а работающая DKP OS исправляет её."""
    w = studio
    t = w.devtask.start("Починить сломанное")
    root = Path(t["root"])
    calc = root / "pkg" / "calc.py"
    calc.write_text("def add(a, b)\n    return a + b\n", encoding="utf-8")       # синтаксическая ошибка
    probe = [sys.executable, "-c", "import pkg.calc; print(pkg.calc.add(1, 2))"]
    broken = subprocess.run(probe, cwd=root, capture_output=True, text=True)
    assert broken.returncode != 0 and "SyntaxError" in broken.stderr
    tab = w.code.open_file(str(calc))
    tab.editor.setPlainText("def add(a, b):\n    return a + b\n")
    assert tab.save()
    fixed = subprocess.run(probe, cwd=root, capture_output=True, text=True)
    assert fixed.returncode == 0 and fixed.stdout.strip() == "3"
    assert (project / "pkg" / "calc.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"


def test_only_one_active_task_and_repository_required(main_window, tmp_path):
    w = main_window
    w.code.open_folder(str(tmp_path))
    with pytest.raises(ValueError):
        w.devtask.start("Без репозитория")
    w.code.close_folder()


def test_running_dkp_os_files_are_protected():
    """Агент, работающий в копии задачи, не меняет файлы работающей DKP OS без явного разрешения."""
    from dkpreadeditor.agents.panel import APP_ROOT
    target = str(Path(APP_ROOT) / "dkpreadeditor" / "mainwindow.py")
    risk = risk_policy.assess("Write", {"file_path": target, "content": "x"}, str(Path.home() / "task-copy"),
                              protected=(APP_ROOT,))
    assert risk.dangerous and any("работающей DKP OS" in r for r in risk.reasons)
    risk = risk_policy.assess("Bash", {"command": f'echo x > "{target}"'}, str(Path.home() / "task-copy"),
                              protected=(APP_ROOT,))
    assert risk.dangerous
    # пользователь сам открыл папку работающей программы — правка ожидаема, отдельной метки нет
    risk = risk_policy.assess("Write", {"file_path": target, "content": "x"}, APP_ROOT, protected=(APP_ROOT,))
    assert not any("работающей DKP OS" in r for r in risk.reasons)


def test_agent_sees_dev_tools_via_mcp_levels():
    from dkpreadeditor.agents import tools
    from dkpreadeditor.core.permissions import visible_commands
    read = {c.id for c in visible_commands(REGISTRY, tools.policy_for("claude", "read"))}
    full = {c.id for c in visible_commands(REGISTRY, tools.policy_for("claude", "full"))}
    assert "dev.task_status" in read and "dev.run_tests" not in read
    assert "dev.run_tests" in full
    assert not {"dev.start_task", "dev.cancel_task", "dev.finish_task"} & full   # только пользователь


# ---------------------------------------------------------------------- безопасный промежуточный режим (S-23 §4)
def _link_dir(link, target):
    import os
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if r.returncode != 0:
            pytest.skip("PLATFORM: ни символическая ссылка, ни точка соединения не создаются")


def task_denials(panel):
    return [e for e in panel.journal.read() if e.get("decision") == "task_denied"]


def test_strict_mode_denies_writes_outside_the_task_copy(studio, project, qtbot):
    w = studio
    panel = w.agents.panel
    t = w.devtask.start("Строгий режим")
    root = Path(t["root"])
    _link_dir(root / "mainlink", project)                 # ссылка из копии задачи на основную копию
    assert panel.send("write ../escape.txt x\nwrite mainlink/evil.txt x")
    qtbot.waitUntil(lambda: panel.run is None, timeout=30000)
    assert not panel.cards                                 # пользователя не спрашивали — отказ сразу
    assert not (root.parent / "escape.txt").exists() and not (project / "evil.txt").exists()
    reasons = [e["reason"] for e in task_denials(panel)]
    assert len(reasons) == 2 and all("вне копии задачи" in r for r in reasons)
    denied = [r for r in w.core.audit.query(operation="agent.tool_request") if r.decision == "deny"]
    assert len(denied) >= 2
    assert "Отклонено (задача разработки)" in panel.log_text()


def test_strict_mode_denies_shell_access_to_the_main_copy(studio, project, qtbot):
    w = studio
    panel = w.agents.panel
    w.devtask.start("Команда наружу")
    target = project / "pkg" / "calc.py"
    assert panel.send(f'bash type "{target}"')
    qtbot.waitUntil(lambda: panel.run is None, timeout=30000)
    assert not panel.cards and task_denials(panel) and "вне копии задачи" in task_denials(panel)[-1]["reason"]


def test_modes_without_confirmation_are_refused_during_a_task(studio):
    w = studio
    panel = w.agents.panel
    w.devtask.start("Режимы")
    k = panel.mode_combo.findData("acceptEdits")
    panel.mode_combo.setCurrentIndex(k)
    assert panel.send("write a.txt x") is False
    assert "только в режиме с подтверждением" in panel.log_text()
    panel.mode_combo.setCurrentIndex(panel.mode_combo.findData("default"))


def test_task_tests_run_with_sanitized_environment(studio, project, qtbot, monkeypatch):
    w = studio
    monkeypatch.setenv("DKP_FAKE_API_TOKEN", "should-not-leak")
    monkeypatch.setenv("GITHUB_TOKEN", "should-not-leak")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    t = w.devtask.start("Окружение тестов")
    real_home = str(Path.home())
    (Path(t["root"]) / "tests" / "test_env.py").write_text(
        "import os\n\n\ndef test_env():\n"
        "    assert 'DKP_FAKE_API_TOKEN' not in os.environ and 'GITHUB_TOKEN' not in os.environ\n"
        "    assert 'SSH_AUTH_SOCK' not in os.environ and 'DKP_PROFILE_DIR' not in os.environ\n"
        f"    assert os.path.expanduser('~') != {real_home!r}\n"
        "    assert os.environ.get('APPDATA', os.environ['HOME']) == os.path.expanduser('~')\n",
        encoding="utf-8")
    res = run_cmd(qtbot, "dev.run_tests")
    assert res["ok"] and res["passed"] == 2, res.get("output_tail")


def test_strict_mode_allows_system_programs_in_commands(tmp_path):
    """Ложное срабатывание из испытания Codex: путь к самой оболочке (``powershell.exe``) — не обращение
    к данным пользователя."""
    import os
    task_root = tmp_path / "task"
    task_root.mkdir()
    shell = sys.executable                           # существующая программа вне копии задачи и вне охраны
    guarded = (str(tmp_path / "main"), str(tmp_path / "home"))
    ok = risk_policy.task_violation("Bash", {"command": f'"{shell}" -c "print(1)" > out.txt'}, str(task_root),
                                    guarded=guarded)
    assert ok == ""
    (tmp_path / "main").mkdir()
    (tmp_path / "main" / "secret.txt").write_text("x", encoding="utf-8")
    bad = risk_policy.task_violation("Bash", {"command": f'type "{tmp_path / "main" / "secret.txt"}"'},
                                     str(task_root), guarded=guarded)
    assert "вне копии задачи" in bad
    edit = risk_policy.task_violation("Write", {"file_path": os.path.join(shell, "x")}, str(task_root),
                                      guarded=guarded)
    assert "правка вне копии" in edit                # правки — строго: всё вне копии задачи
