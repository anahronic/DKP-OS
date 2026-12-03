# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракты 9 «Git Service» 1.1 и 7 «Workspace Manager» (A5): CT-GIT-001…004, CT-WSP-001…005."""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.git import GitRepo
from dkpreadeditor.core.tasks import TaskContext
from dkpreadeditor.core.git import task_runner
from dkpreadeditor.core.workspaces import WorkspaceManager

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="PLATFORM: git не установлен")


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.org")
    git(root, "config", "user.name", "T")
    git(root, "config", "commit.gpgsign", "false")
    (root / "a.txt").write_text("one\n", encoding="utf-8")
    git(root, "add", "a.txt")
    git(root, "commit", "-q", "-m", "init")
    return root


def add_hook(repo, name, marker):
    hooks = Path(repo) / ".git" / "hooks"
    hook = hooks / name
    hook.write_text(f"#!/bin/sh\necho ran >> '{Path(marker).as_posix()}'\n", encoding="utf-8", newline="\n")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return hook


def test_ct_git_001_porcelain_v2_status(repo):
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    (repo / "new.txt").write_text("n\n", encoding="utf-8")
    st = GitRepo(str(repo)).status()
    assert st.branch == "main" and {e.path for e in st.unstaged} == {"a.txt", "new.txt"}


def test_ct_git_002_commit_runs_repository_hooks(repo, tmp_path):
    marker = tmp_path / "pre-commit.txt"
    add_hook(repo, "pre-commit", marker)
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    GitRepo(str(repo)).commit("change", all_changes=True)
    assert marker.exists(), "хук pre-commit должен выполняться для операций пользователя"


def test_ct_git_003_worktree_without_hooks(repo, tmp_path):
    marker = tmp_path / "post-checkout.txt"
    add_hook(repo, "post-checkout", marker)
    GitRepo(str(repo)).worktree_add(str(tmp_path / "wt-hooks"), "with-hooks", run_hooks=True)
    assert marker.exists(), "контроль: хук post-checkout работает"
    marker.unlink()
    GitRepo(str(repo)).worktree_add(str(tmp_path / "wt"), "no-hooks")
    assert (tmp_path / "wt" / "a.txt").exists() and not marker.exists()
    # и команды в такой копии тоже без хуков
    wt = GitRepo(str(tmp_path / "wt"), hooks=False)
    add_hook(repo, "pre-commit", marker)
    (tmp_path / "wt" / "a.txt").write_text("x\n", encoding="utf-8")
    wt.commit("in worktree", all_changes=True)
    assert not marker.exists()


@pytest.mark.parametrize("name", ["", "a..b", "-x", "a b", "x.lock", "a~1", "a:b", "@{x}"])
def test_ct_git_004_invalid_branch_names(repo, tmp_path, name):
    with pytest.raises(ValueError):
        GitRepo(str(repo)).create_branch(name)
    with pytest.raises(ValueError):
        GitRepo(str(repo)).worktree_add(str(tmp_path / "w"), name)


def test_git_in_task_context_is_cancellable_runner(repo):
    ctx = TaskContext.inline()
    st = GitRepo(str(repo), runner=task_runner(ctx)).status()
    assert st.branch == "main"


@pytest.fixture
def wsm(tmp_path):
    return WorkspaceManager(tmp_path / "data" / "workspaces")


def test_ct_wsp_001_worktree_in_managed_dir(repo, wsm, tmp_path):
    ws = wsm.create_worktree(str(repo), "agent/task-1", owner="agent:claude", label="задача")
    root = Path(ws.root)
    assert wsm.base in root.parents and repo not in root.parents and root.parent != repo.parent
    assert ws.kind == "worktree" and ws.repo == str(repo) and ws.branch == "agent/task-1" and len(ws.base_commit) == 40
    assert (root / "a.txt").read_text(encoding="utf-8") == "one\n"
    # реестр переживает перезапуск
    again = WorkspaceManager(wsm.base)
    assert again.get(ws.id).root == ws.root


def test_ct_wsp_002_post_checkout_hook_not_executed(repo, wsm, tmp_path):
    marker = tmp_path / "hook.txt"
    add_hook(repo, "post-checkout", marker)
    wsm.create_worktree(str(repo), "agent/t2")
    assert not marker.exists()


def test_ct_wsp_003_snapshot_and_restore_without_git(wsm):
    ws = wsm.create_scratch("agent:claude")
    p = Path(ws.root) / "doc.txt"
    p.write_text("v1", encoding="utf-8")
    sid = wsm.snapshot(ws.id, "before")
    p.write_text("v2", encoding="utf-8")
    (Path(ws.root) / "added.txt").write_text("new", encoding="utf-8")
    ch = wsm.changes(ws.id, sid)
    assert ch["modified"] == ["doc.txt"] and ch["added"] == ["added.txt"]
    wsm.restore(ws.id, sid)
    assert p.read_text(encoding="utf-8") == "v1" and not (Path(ws.root) / "added.txt").exists()


def test_ct_wsp_004_paths_outside_are_rejected(wsm, tmp_path):
    ws = wsm.create_scratch("agent:claude")
    for bad in ("../x", "a/../../x", str(tmp_path / "abs.txt"), "C:/Windows/win.ini", "/etc/passwd"):
        with pytest.raises(ContractError) as e:
            wsm.resolve(ws.id, bad)
        assert e.value.code in ("permission_denied", "invalid_params"), bad
    assert wsm.resolve(ws.id, "sub/ok.txt") == str(Path(ws.root) / "sub" / "ok.txt")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = Path(ws.root) / "link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
        if r.returncode != 0:
            pytest.skip("PLATFORM: ни символическая ссылка, ни точка соединения не создаются")
    with pytest.raises(ContractError):
        wsm.resolve(ws.id, "link/secret.txt")


def test_ct_wsp_005_dispose_does_not_change_main_repo(repo, wsm):
    before = (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"), sorted(os.listdir(repo)),
              (repo / "a.txt").read_bytes())
    ws = wsm.create_worktree(str(repo), "agent/t5")
    (Path(ws.root) / "a.txt").write_text("agent edit\n", encoding="utf-8")
    GitRepo(ws.root, hooks=False).commit("agent work", all_changes=True)
    wsm.dispose(ws.id)
    after = (git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain"), sorted(os.listdir(repo)),
             (repo / "a.txt").read_bytes())
    assert before == after
    assert not Path(ws.root).exists()
    assert all(w["path"] != ws.root for w in GitRepo(str(repo)).worktrees())
    assert "agent/t5" in git(repo, "branch", "--list", "agent/t5")   # работа агента сохранена в ветке
    with pytest.raises(ContractError):
        wsm.get(ws.id)


def test_project_workspace_is_not_disposable(wsm, repo):
    wsm.set_project(str(repo))
    assert wsm.project().repo == str(repo)
    with pytest.raises(ContractError):
        wsm.dispose("project")


def _link_dir(link, target):
    try:
        os.symlink(target, link, target_is_directory=True)
        return
    except OSError:
        if os.name != "nt":
            raise
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("PLATFORM: ни символическая ссылка, ни точка соединения не создаются")


def test_ct_wsp_005_dispose_does_not_follow_links_into_the_main_repo(repo, wsm, tmp_path):
    """Найдено анализом угроз 2J (S-23 §4): ``git worktree remove --force`` проходит по точке соединения
    и удаляет содержимое цели. Перед удалением DKP OS снимает ссылки внутри области, не заходя по ним."""
    before = (git(repo, "rev-parse", "HEAD"), sorted(os.listdir(repo)), (repo / "a.txt").read_bytes())
    ws = wsm.create_worktree(str(repo), "agent/links")
    _link_dir(Path(ws.root) / "to_main", repo)
    outside = tmp_path / "user-data"
    outside.mkdir()
    (outside / "doc.txt").write_text("keep", encoding="utf-8")
    _link_dir(Path(ws.root) / "to_user", outside)
    wsm.dispose(ws.id)
    assert (git(repo, "rev-parse", "HEAD"), sorted(os.listdir(repo)), (repo / "a.txt").read_bytes()) == before
    assert (outside / "doc.txt").read_text(encoding="utf-8") == "keep"
    scratch = wsm.create_scratch("agent:claude")
    _link_dir(Path(scratch.root) / "to_user", outside)
    wsm.dispose(scratch.id)
    assert (outside / "doc.txt").read_text(encoding="utf-8") == "keep"
