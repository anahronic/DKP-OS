# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Встроенный Git (2C часть 2): модуль репозитория и панель «Git» на временных репозиториях."""
import os
import shutil
import subprocess

import pytest
from PySide6.QtWidgets import QMessageBox

from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.studios.git.repo import GitError, GitRepo, find_root

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="PLATFORM: git не установлен")


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_repo(path, name="repo"):
    root = path / name
    root.mkdir()
    sh(root, "init", "-q", "-b", "main")
    sh(root, "config", "user.name", "Tester")
    sh(root, "config", "user.email", "tester@example.com")
    sh(root, "config", "core.autocrlf", "false")
    (root / "a.txt").write_bytes(b"one\n")
    (root / "b.txt").write_bytes(b"bee\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", "init")
    return root


# ---------------------------------------------------------------------- модуль репозитория
def test_status_parsing(tmp_path):
    root = make_repo(tmp_path)
    repo = GitRepo(str(root))
    assert find_root(str(root / ".")) == os.path.abspath(str(root))
    st = repo.status()
    assert st.branch == "main" and st.clean and len(st.head) == 40
    (root / "a.txt").write_bytes(b"one\ntwo\n")
    (root / "new dir").mkdir()
    (root / "new dir" / "n.txt").write_bytes(b"n\n")
    sh(root, "mv", "b.txt", "bee.txt")
    (root / "staged.txt").write_bytes(b"s\n")
    sh(root, "add", "staged.txt")
    st = repo.status()
    by = {e.path: e for e in st.entries}
    assert by["a.txt"].worktree == "M" and not by["a.txt"].staged and by["a.txt"].unstaged
    assert by["new dir/n.txt"].kind == "untracked"
    assert by["bee.txt"].kind == "renamed" and by["bee.txt"].orig == "b.txt" and by["bee.txt"].staged
    assert by["staged.txt"].index == "A"
    assert sorted(e.path for e in st.staged) == ["bee.txt", "staged.txt"]


def test_diff_stage_unstage_discard(tmp_path):
    root = make_repo(tmp_path)
    repo = GitRepo(str(root))
    (root / "a.txt").write_bytes(b"one\nchanged\n")
    (root / "fresh.txt").write_bytes(b"hello\n")
    assert "+changed" in repo.diff("a.txt")
    assert "+hello" in repo.diff(str(root / "fresh.txt"))       # новый файл: различия с пустым
    repo.stage(["a.txt"])
    assert repo.diff("a.txt") == "" and "+changed" in repo.diff("a.txt", staged=True)
    repo.unstage(["a.txt"])
    assert "+changed" in repo.diff("a.txt")
    removed = []
    done = repo.discard(["a.txt", "fresh.txt"], remove=lambda p: removed.append(p) or os.remove(p) or True)
    assert sorted(done) == ["a.txt", "fresh.txt"]
    assert (root / "a.txt").read_bytes() == b"one\n" and not (root / "fresh.txt").exists()
    assert repo.status().clean


def test_commit_amend_and_log(tmp_path):
    root = make_repo(tmp_path)
    repo = GitRepo(str(root))
    with pytest.raises(ValueError):
        repo.commit("   ")
    (root / "a.txt").write_bytes(b"v2\n")
    sha = repo.commit("Update a\n\nДлинное описание", all_changes=True)
    log = repo.log(5)
    assert log[0].hash == sha and log[0].subject == "Update a" and log[1].subject == "init"
    (root / "a.txt").write_bytes(b"v3\n")
    repo.stage(["a.txt"])
    sha2 = repo.commit("Update a (fixed)", amend=True)
    assert sha2 != sha and len(repo.log(5)) == 2 and repo.log(1)[0].subject == "Update a (fixed)"
    assert "+v3" in repo.show(sha2)
    assert [c.subject for c in repo.log(5, "b.txt")] == ["init"]


def test_unstage_in_repo_without_commits(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    sh(root, "init", "-q")
    (root / "x.txt").write_bytes(b"x")
    repo = GitRepo(str(root))
    repo.stage(["x.txt"])
    assert repo.status().staged and not repo.has_commits() and repo.log() == []
    repo.unstage(["x.txt"])
    assert repo.status().entries[0].kind == "untracked"


def test_branches(tmp_path):
    root = make_repo(tmp_path)
    repo = GitRepo(str(root))
    for bad in ("", "a b", "x..y", "-x", "a~1", "end.", "with:colon", "a/.lock" + ".lock"):
        with pytest.raises(ValueError):
            repo.create_branch(bad)
    repo.create_branch("agent/task-1")
    assert repo.status().branch == "agent/task-1"
    assert ("agent/task-1", True, "") in repo.branches()
    repo.checkout("main")
    repo.delete_branch("agent/task-1")
    assert [b[0] for b in repo.branches()] == ["main"]


def test_conflict_resolution(tmp_path):
    root = make_repo(tmp_path)
    repo = GitRepo(str(root))
    repo.create_branch("other")
    (root / "a.txt").write_bytes(b"from other\n")
    repo.commit("other", all_changes=True)
    repo.checkout("main")
    (root / "a.txt").write_bytes(b"from main\n")
    repo.commit("main", all_changes=True)
    with pytest.raises(GitError):
        repo.run("merge", "other")
    st = repo.status()
    assert [e.path for e in st.conflicts] == ["a.txt"] and repo.merging()
    with pytest.raises(ValueError):
        repo.mark_resolved(["a.txt"])            # метки конфликта ещё в файле
    (root / "a.txt").write_bytes(b"merged\n")
    repo.mark_resolved(["a.txt"])
    assert not repo.status().conflicts
    repo.abort_merge()
    assert not repo.merging() and (root / "a.txt").read_bytes() == b"from main\n"


def test_ahead_behind_and_push_argv(tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    root = make_repo(tmp_path)
    sh(root, "remote", "add", "origin", str(remote))
    repo = GitRepo(str(root))
    assert repo.network_argv("push", set_upstream=True)[-3:] == ["-u", "origin", "HEAD"]
    subprocess.run(repo.network_argv("push", set_upstream=True), cwd=root, check=True, capture_output=True)
    (root / "a.txt").write_bytes(b"ahead\n")
    repo.commit("ahead", all_changes=True)
    st = repo.status()
    assert st.upstream == "origin/main" and st.ahead == 1 and st.behind == 0
    assert repo.remotes() == ["origin"] and "--ff-only" in repo.network_argv("pull")


# ---------------------------------------------------------------------- панель
@pytest.fixture
def git_panel(main_window, tmp_path):
    root = make_repo(tmp_path)
    w = main_window
    w.code.open_folder(str(root))
    w.git.toggle(True)
    panel = w.git.panel
    panel.set_root_from_project()
    yield panel, root
    w.code.close_folder()


def tree_text(panel):
    out = []
    for k in range(panel.tree.topLevelItemCount()):
        top = panel.tree.topLevelItem(k)
        out.append(top.text(0))
        out += ["  " + top.child(j).text(0) for j in range(top.childCount())]
    return "\n".join(out)


def test_panel_stage_commit_branch_history(git_panel, dialogs):
    panel, root = git_panel
    assert panel.repo is not None and "main" in panel.branch_combo.currentText()
    (root / "a.txt").write_bytes(b"one\npanel\n")
    (root / "c.txt").write_bytes(b"c\n")
    panel.refresh()
    text = tree_text(panel)
    assert "Изменения (2)" in text and "M  a.txt" in text and "?  c.txt" in text
    panel.stage(["a.txt"])
    assert "Подготовлено к коммиту (1)" in tree_text(panel)
    dlg = panel.show_diff(panel.tree.topLevelItem(0).child(0))
    assert "+panel" in dlg.view.toPlainText()
    dlg.close()
    panel.message.setPlainText("Panel commit")
    sha = panel.commit()
    assert sha and GitRepo(str(root)).log(1)[0].subject == "Panel commit"
    assert "?  c.txt" in tree_text(panel)                      # неподготовленный файл остался
    journal = panel.studio.win.agents.panel.journal.read()
    assert any(r["kind"] == "git_commit" and r["commit"] == sha for r in journal)
    assert panel.new_branch("feature/x") == "feature/x" and panel.repo.status().branch == "feature/x"
    dialogs.answer = QMessageBox.Yes
    assert panel.switch_branch("main") is not None and panel.repo.status().branch == "main"
    hist = panel.show_history()
    assert hist.commits[0].subject == "Panel commit" and "+panel" in hist.view.toPlainText()
    hist.close()


def test_panel_commit_all_when_nothing_staged(git_panel, dialogs):
    panel, root = git_panel
    (root / "b.txt").write_bytes(b"bee 2\n")
    panel.refresh()
    dialogs.answer = QMessageBox.Yes
    assert panel.commit("All changes")
    assert panel.repo.status().clean


def test_panel_discard_takes_snapshot(git_panel, dialogs):
    panel, root = git_panel
    (root / "a.txt").write_bytes(b"lost?\n")
    panel.refresh()
    dialogs.answer = QMessageBox.Yes
    assert panel.discard(["a.txt"]) == ["a.txt"]
    assert (root / "a.txt").read_bytes() == b"one\n"
    store = panel.studio.win.agents.panel.snapshots
    snap = store.load(str(root), store.list(str(root))[-1])
    assert store.original(snap, "a.txt") == b"lost?\n"           # отменённую правку можно вернуть


def test_panel_push_to_remote(git_panel, qtbot, dialogs, tmp_path):
    panel, root = git_panel
    remote = tmp_path / "srv.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    sh(root, "remote", "add", "origin", str(remote))
    dialogs.answer = QMessageBox.Yes
    assert panel.network("push")
    qtbot.waitUntil(lambda: not panel.busy, timeout=60000)
    assert "Готово." in panel.output.toPlainText()
    assert sh(remote, "log", "--format=%s", "-1").strip() == "init"
    assert panel.repo.status().upstream == "origin/main"


def test_git_commands(git_panel):
    panel, root = git_panel
    st = REGISTRY.execute("git.status")
    assert st["branch"] == "main" and st["unstaged"] == []
    assert REGISTRY.execute("git.create_branch", {"name": "agent/demo"}) == "agent/demo"
    (root / "d.txt").write_bytes(b"d\n")
    assert REGISTRY.execute("git.stage", {"paths": ["d.txt"]}) is True
    assert "+d" in REGISTRY.execute("git.diff", {"path": "d.txt", "staged": True})
    sha = REGISTRY.execute("git.commit", {"message": "Add d"})
    assert len(sha) == 40 and REGISTRY.execute("git.log", {"n": 1})[0]["subject"] == "Add d"
    assert REGISTRY.execute("git.checkout", {"branch": "main"}) is True


def test_panel_without_repository(main_window, tmp_path):
    w = main_window
    plain = tmp_path / "plain"
    plain.mkdir()
    w.code.open_folder(str(plain))
    w.git.toggle(True)
    w.git.panel.set_root_from_project()
    assert w.git.panel.repo is None and "не в репозитории Git" in w.git.panel.repo_label.text()
    w.code.close_folder()
