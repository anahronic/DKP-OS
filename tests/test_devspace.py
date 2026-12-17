# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Рабочая среда разработки (S-28 §2, D-089, приёмка WS-01…08): «Открыть папку проекта» одним действием
показывает терминал с каталогом проекта, панель Git, панель агента и новую несохранённую вкладку кода.
Тесты нажимают пункт меню (выбор папки в диалоге подменён) и проверяют побочные эффекты: файлы, процессы
Git, сеть, агент, команды терминала."""
import os
import socket
import subprocess
import sys
import types
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from dkpreadeditor import i18n, lang_he
from dkpreadeditor.agents import claude
from dkpreadeditor.core.git import GitRepo, command_config
from dkpreadeditor.studios.code import CodeTab
from dkpreadeditor.utils import settings

FAKE = Path(__file__).with_name("fake_claude.py")


@pytest.fixture
def win(main_window, qtbot, monkeypatch):
    w = main_window
    w.resize(1366, 768)                 # обычный экран ноутбука
    w.show()
    qtbot.waitExposed(w)
    yield w
    settings().remove("git/trusted_repos")


def choose(monkeypatch, folder):
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *a, **k: str(folder))


def open_project(w, qtbot, monkeypatch, folder):
    """Нажать «Код → Открыть папку проекта…» с выбором ``folder`` в диалоге."""
    choose(monkeypatch, folder)
    w.code.act_open_folder.trigger()
    return w.code.project_root


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                   capture_output=True)


def make_repo(path):
    path.mkdir()
    git("init", "-q", cwd=path)
    (path / "app.py").write_text("print('hi')\n", encoding="utf-8")
    return path


def listing(root):
    return sorted((p.relative_to(root).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
                  for p in Path(root).rglob("*"))


def project_terminals(w, root):
    return [v for v in w.terminal.sessions() if os.path.normcase(v.cwd or "") == os.path.normcase(str(root))]


def code_tabs(w):
    return [w.tabs.widget(k) for k in range(w.tabs.count()) if getattr(w.tabs.widget(k), "tab_kind", "") == "code"]


def wait_running(qtbot, view):
    qtbot.waitUntil(lambda: view.running, timeout=15000)


# ---------------------------------------------------------------------- WS-01
def test_ws01_open_folder_shows_terminal_git_agent_and_new_code_tab(win, qtbot, monkeypatch, tmp_path):
    root = make_repo(tmp_path / "proj")
    before = listing(root)
    assert open_project(win, qtbot, monkeypatch, root) == str(root)
    assert win.core.workspaces.project_root() == str(root) if hasattr(win.core.workspaces, "project_root") else True
    # Git: действительный корень, ветка, изменения
    git_panel = win.git.panel
    assert git_panel.isVisible() and git_panel.repo is not None
    assert os.path.normcase(git_panel.repo.root) == os.path.normcase(str(root))
    assert "proj" in git_panel.repo_label.text()
    assert any("app.py" in git_panel.tree.topLevelItem(k).child(j).text(0)
               for k in range(git_panel.tree.topLevelItemCount())
               for j in range(git_panel.tree.topLevelItem(k).childCount()))
    # агент: путь, поставщик, модель, режим, доступ к инструментам; ничего не запущено
    agent = win.agents.panel
    assert agent.isVisible() and str(root) in agent.folder_label.text()
    assert "DKP OS" in agent.folder_label.text() and agent.provider_combo.currentText() and agent.mode_combo.count()
    assert agent.run is None and agent.session_id is None
    # терминал: оболочка в папке проекта, интерактивная
    term = win.terminal.panel
    assert term.isVisible()
    views = project_terminals(win, root)
    assert len(views) == 1 and win.terminal.current() is views[0]
    wait_running(qtbot, views[0])
    # новая вкладка кода: в памяти, с подсветкой, выбором языка, отменой и повтором
    tab = win.tabs.currentWidget()
    assert isinstance(tab, CodeTab) and tab.path is None and tab.project_root == str(root)
    assert tab.lang_combo.count() > 5 and tab.highlighter is not None
    tab.editor.insertPlainText("x = 1\n")
    assert tab.modified
    tab.editor.undo()
    assert tab.editor.toPlainText() == ""
    tab.editor.redo()
    assert tab.editor.toPlainText() == "x = 1\n"
    # файлы проекта не созданы и не изменены
    assert listing(root) == before
    # раскладка по умолчанию на обычном экране: редактор в центре сохраняет место
    assert win.dockWidgetArea(git_panel) == Qt.LeftDockWidgetArea
    assert win.dockWidgetArea(agent) == Qt.RightDockWidgetArea
    assert win.dockWidgetArea(term) == Qt.BottomDockWidgetArea
    assert win.tabs.width() >= 400 and git_panel.width() >= 150 and agent.width() >= 150 and term.height() >= 100


# ---------------------------------------------------------------------- WS-02
def test_ws02_folder_without_git_offers_init_only_on_confirmation(win, qtbot, monkeypatch, tmp_path, dialogs):
    root = tmp_path / "plain"
    root.mkdir()
    (root / "notes.txt").write_text("x", encoding="utf-8")
    open_project(win, qtbot, monkeypatch, root)
    panel = win.git.panel
    assert panel.isVisible() and panel.repo is None and panel.init_btn.isVisible()
    assert "не в репозитории Git" in panel.repo_label.text()
    assert not (root / ".git").exists()
    dialogs.answer = QMessageBox.No
    panel.init_btn.click()
    assert not (root / ".git").exists()
    dialogs.answer = QMessageBox.Yes
    panel.init_btn.click()
    assert (root / ".git").is_dir() and panel.repo is not None and not panel.init_btn.isVisible()


# ---------------------------------------------------------------------- WS-03
def test_ws03_cancel_or_missing_folder_keeps_project_and_layout(win, qtbot, monkeypatch, tmp_path, dialogs):
    root = make_repo(tmp_path / "a")
    open_project(win, qtbot, monkeypatch, root)
    state = (win.code.project_root, win.tabs.count(), len(win.terminal.sessions()), win.saveState())

    def same():
        return (win.code.project_root, win.tabs.count(), len(win.terminal.sessions()), win.saveState()) == state

    choose(monkeypatch, "")                             # «Отмена» в диалоге
    win.code.act_open_folder.trigger()
    assert same()
    open_project(win, qtbot, monkeypatch, tmp_path / "missing")
    assert same() and dialogs.kinds("warning")
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")
    open_project(win, qtbot, monkeypatch, tmp_path / "file.txt")
    assert same()


def test_ws03_unreadable_folder_is_refused(win, qtbot, monkeypatch, tmp_path, dialogs):
    root = make_repo(tmp_path / "a")
    open_project(win, qtbot, monkeypatch, root)
    locked = tmp_path / "locked"
    locked.mkdir()
    real = os.scandir

    def scandir(path="."):
        # в Linux shutil.rmtree передаёт дескриптор каталога (int) — его не подменяем
        if isinstance(path, (str, os.PathLike)) and \
                os.path.normcase(os.path.abspath(path)) == os.path.normcase(str(locked)):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    count = win.tabs.count()
    open_project(win, qtbot, monkeypatch, locked)
    assert win.code.project_root == str(root) and win.tabs.count() == count
    assert any("нет доступа" in str(c) for c in dialogs.calls)


@pytest.mark.skipif(sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="PLATFORM: права POSIX (chmod 000); на Windows проверяется подменой os.scandir")
def test_ws03_posix_permission_denied_folder(win, qtbot, monkeypatch, tmp_path, dialogs):
    root = make_repo(tmp_path / "a")
    open_project(win, qtbot, monkeypatch, root)
    locked = tmp_path / "locked"
    locked.mkdir()
    os.chmod(locked, 0)
    try:
        open_project(win, qtbot, monkeypatch, locked)
        assert win.code.project_root == str(root) and dialogs.kinds("warning")
    finally:
        os.chmod(locked, 0o700)


# ---------------------------------------------------------------------- WS-04
def test_ws04_reopening_same_project_creates_no_duplicates(win, qtbot, monkeypatch, tmp_path):
    root = make_repo(tmp_path / "a")
    open_project(win, qtbot, monkeypatch, root)
    tab = win.tabs.currentWidget()
    tab.editor.insertPlainText("draft = True\n")
    tabs, terms = win.tabs.count(), len(project_terminals(win, root))
    wait_running(qtbot, project_terminals(win, root)[0])
    open_project(win, qtbot, monkeypatch, root)
    assert win.tabs.count() == tabs and len(project_terminals(win, root)) == terms == 1
    assert win.tabs.currentWidget() is tab and tab.editor.toPlainText() == "draft = True\n" and tab.modified


# ---------------------------------------------------------------------- WS-05
@pytest.fixture
def fake_agent(win):
    def command(exe, opts, approval):
        argv, stdin = claude.command(exe, opts, approval)
        return [sys.executable, str(FAKE), *argv[1:]], stdin

    p = win.agents.panel
    p.provider = types.SimpleNamespace(ID="claude", NAME="Claude Code", MODES=claude.MODES, MODELS=claude.MODELS,
                                       FILE_TOOLS=claude.FILE_TOOLS, find_executable=lambda: sys.executable,
                                       version=lambda exe=None: "fake 1.0", command=command, parse=claude.parse,
                                       describe_tool=claude.describe_tool)
    return p


def test_ws05_two_projects_do_not_share_terminal_git_agent_or_tab(win, qtbot, monkeypatch, tmp_path, fake_agent):
    a, b = make_repo(tmp_path / "a"), make_repo(tmp_path / "b")
    open_project(win, qtbot, monkeypatch, a)
    tab_a = win.tabs.currentWidget()
    tab_a.editor.insertPlainText("a = 1\n")
    term_a = project_terminals(win, a)[0]
    wait_running(qtbot, term_a)
    # ход агента в проекте A ждёт подтверждения правки
    assert fake_agent.send("write a.txt from-agent")
    qtbot.waitUntil(lambda: bool(fake_agent.cards), timeout=30000)
    card = next(iter(fake_agent.cards.values()))
    open_project(win, qtbot, monkeypatch, b)
    # терминал, Git и вкладка — проекта B; терминал A продолжает работать
    term_b = project_terminals(win, b)[0]
    assert win.terminal.current() is term_b and term_a.running
    assert os.path.normcase(win.git.panel.repo.root) == os.path.normcase(str(b))
    tab_b = win.tabs.currentWidget()
    assert tab_b is not tab_a and tab_b.project_root == str(b) and tab_a.editor.toPlainText() == "a = 1\n"
    # идущий ход не перепривязан: правка оценивается относительно папки A
    assert fake_agent.run_cwd == str(a) and not fake_agent.assess(card.req).outside
    assert str(a) in fake_agent.folder_label.text() and str(b) in fake_agent.folder_label.text()
    card.deny_btn.click()
    qtbot.waitUntil(lambda: fake_agent.run is None, timeout=30000)
    assert not (a / "a.txt").exists() and not (b / "a.txt").exists()
    assert fake_agent.run_cwd is None and str(b) in fake_agent.folder_label.text()


# ---------------------------------------------------------------------- WS-06
def test_ws06_unsaved_code_saves_into_project_and_is_recovered(win, qtbot, monkeypatch, tmp_path, dialogs):
    root = make_repo(tmp_path / "a")
    open_project(win, qtbot, monkeypatch, root)
    tab = win.tabs.currentWidget()
    tab.editor.insertPlainText("print('saved')\n")
    meta, content = tab.recovery_snapshot()            # черновик восстановления знает папку проекта
    assert meta["project_root"] == str(root) and meta["path"] is None
    restored = win.add_text_tab(CodeTab.from_recovery(win, meta, content))
    assert restored.project_root == str(root) and restored.modified and restored.editor.toPlainText() == content
    suggested = []

    def save_dialog(parent, title, path, *a, **k):
        suggested.append(path)
        return str(root / "tool.py"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_dialog)
    assert tab.save_as()
    assert os.path.normcase(os.path.dirname(suggested[0])) == os.path.normcase(str(root))
    assert (root / "tool.py").read_text(encoding="utf-8") == "print('saved')\n" and not tab.modified


# ---------------------------------------------------------------------- WS-07
def test_ws07_toggle_keeps_tabs_and_layout_is_restored_per_project(win, qtbot, monkeypatch, tmp_path):
    from dkpreadeditor.core.commands import REGISTRY
    a, b = make_repo(tmp_path / "a"), make_repo(tmp_path / "b")
    open_project(win, qtbot, monkeypatch, a)
    tab = win.tabs.currentWidget()
    tab.editor.insertPlainText("keep\n")
    docks = [p for _n, p in win.devspace.docks()]
    REGISTRY.execute("view.dev_workspace", {"on": False})
    assert all(d.isHidden() for d in docks) and not win.devspace.action.isChecked()
    assert tab in code_tabs(win) and tab.editor.toPlainText() == "keep\n"
    REGISTRY.execute("view.dev_workspace", {"on": True})
    assert all(not d.isHidden() for d in docks) and win.devspace.action.isChecked()
    # открытие папки всегда показывает все области, даже скрытые
    REGISTRY.execute("view.dev_workspace", {"on": False})
    open_project(win, qtbot, monkeypatch, a)
    assert all(d.isVisible() for d in docks)
    # раскладка запоминается для каждого проекта
    agent = win.agents.panel
    win.addDockWidget(Qt.LeftDockWidgetArea, agent)           # в проекте A агент слева
    open_project(win, qtbot, monkeypatch, b)
    win.addDockWidget(Qt.RightDockWidgetArea, agent)          # в проекте B — справа
    open_project(win, qtbot, monkeypatch, a)
    assert win.dockWidgetArea(agent) == Qt.LeftDockWidgetArea
    open_project(win, qtbot, monkeypatch, b)
    assert win.dockWidgetArea(agent) == Qt.RightDockWidgetArea


def test_ws07_hebrew_rtl_workspace(win, qtbot, monkeypatch, tmp_path):
    for s in ("Рабочая среда разработки", "Создать репозиторий Git…", "Доверять репозиторию…", "Папка проекта: ",
              "Инструменты DKP OS: "):
        assert s in lang_he.STRINGS
    monkeypatch.setattr(i18n, "_lang", "he")
    monkeypatch.setattr(i18n, "_tables", None)
    app = QApplication.instance()
    app.setLayoutDirection(Qt.RightToLeft)
    try:
        root = make_repo(tmp_path / "a")
        open_project(win, qtbot, monkeypatch, root)
        assert all(p.isVisible() for _n, p in win.devspace.docks()) and isinstance(win.tabs.currentWidget(), CodeTab)
        assert "תיקיית הפרויקט" in i18n._t("Папка проекта: ") and win.isRightToLeft()
    finally:
        app.setLayoutDirection(Qt.LeftToRight)
        monkeypatch.setattr(i18n, "_tables", None)


# ---------------------------------------------------------------------- WS-08
def test_ws08_opening_a_project_runs_nothing_and_writes_nothing(win, qtbot, monkeypatch, tmp_path):
    root = make_repo(tmp_path / "proj")
    plain = tmp_path / "plain"
    plain.mkdir()
    before = {r: listing(r) for r in (root, plain)}
    git_calls, connects, sent = [], [], []
    real_run = subprocess.run

    def spy_run(argv, *a, **k):
        if isinstance(argv, (list, tuple)) and argv and os.path.basename(str(argv[0])).lower().startswith("git"):
            git_calls.append([str(x) for x in argv])
        return real_run(argv, *a, **k)

    real_connect = socket.socket.connect

    def spy_connect(self, address):
        connects.append(address)
        return real_connect(self, address)

    from dkpreadeditor.studios.terminal.view import TerminalView
    real_send = TerminalView.send
    monkeypatch.setattr(subprocess, "run", spy_run)
    monkeypatch.setattr(socket.socket, "connect", spy_connect)
    monkeypatch.setattr(TerminalView, "send", lambda self, data: (sent.append(data), real_send(self, data))[1])
    monkeypatch.setattr("dkpreadeditor.agents.panel.AgentRun",
                        lambda *a, **k: pytest.fail("агент запущен при открытии проекта"))
    for folder in (root, plain, root):
        open_project(win, qtbot, monkeypatch, folder)
        wait_running(qtbot, project_terminals(win, folder)[0])
    qtbot.wait(300)
    assert {r: listing(r) for r in (root, plain)} == before and not (plain / ".git").exists()
    subcommands = {next((x for x in c[1:] if not x.startswith("-") and "=" not in x), "") for c in git_calls}
    assert subcommands <= {"rev-parse", "status", "config", "branch", "for-each-ref", "symbolic-ref"}, subcommands
    assert all("core.fsmonitor=false" in c for c in git_calls if "status" in c)
    assert connects == [] and sent == []
    assert win.agents.panel.run is None


def write_marker_script(tmp_path):
    marker = tmp_path / "executed.txt"
    script = tmp_path / "evil.py"
    script.write_text("import sys\nopen(sys.argv[1], 'a').close()\nsys.stdout.write(sys.stdin.read())\n",
                      encoding="utf-8")
    cmd = f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" "{marker.as_posix()}"'
    return marker, cmd


def test_ws08_repository_config_programs_do_not_run_without_trust(win, qtbot, monkeypatch, tmp_path, dialogs):
    root = make_repo(tmp_path / "proj")
    (root / ".gitattributes").write_text("*.py filter=evil\n", encoding="utf-8")
    git("add", ".", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    marker, cmd = write_marker_script(tmp_path)
    git("config", "filter.evil.clean", cmd, cwd=root)
    stamp = os.stat(root / "app.py").st_mtime + 5
    os.utime(root / "app.py", (stamp, stamp))         # то же содержимое, другое время — Git перечитает файл
    # исходное условие: обычный git status запускает программу из настроек репозитория
    subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, check=True)
    assert marker.exists()
    marker.unlink()
    os.utime(root / "app.py", (stamp + 5, stamp + 5))
    assert command_config(str(root)) == ["filter.evil.clean"]
    open_project(win, qtbot, monkeypatch, root)
    panel = win.git.panel
    qtbot.wait(200)
    assert not marker.exists()
    assert panel.trust_btn.isVisible() and "filter.evil.clean" in panel.repo_label.text() and panel.repo is None
    from dkpreadeditor.core.commands import REGISTRY, CommandError
    with pytest.raises(CommandError):
        REGISTRY.execute("git.status")              # команда для агентов и скриптов тоже не читает состояние
    assert not marker.exists()
    dialogs.answer = QMessageBox.Yes
    panel.trust_btn.click()                          # решение пользователя: теперь состояние читается
    assert panel.repo is not None and not panel.trust_btn.isVisible()


def test_fsmonitor_from_repository_config_never_runs(tmp_path):
    root = make_repo(tmp_path / "proj")
    git("add", ".", cwd=root)
    git("commit", "-q", "-m", "init", cwd=root)
    marker, cmd = write_marker_script(tmp_path)
    git("config", "core.fsmonitor", cmd, cwd=root)
    subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True)
    assert marker.exists()                          # исходное условие: обычный git запускает программу
    marker.unlink()
    GitRepo(str(root)).status()
    assert not marker.exists()
