# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционные тесты реального локального Git-адаптера (ТЗ §8; сценарий
приёмки 2: worktree от пинного коммита, чистый diff, оригиналы неизменны)."""
import os

import pytest

from dkp_ce.adapters.git_adapter import (GitError, LocalGitAdapter,
                                          _validate_rel_path, _validate_branch,
                                          _validate_sha)
from dkp_ce.ports import GitWorktree


@pytest.fixture()
def git():
    adapter = LocalGitAdapter()
    if not adapter.available():
        pytest.skip("PLATFORM: git недоступен в этой среде")
    return adapter


def make_worktree(git, synth_repo):
    return git.create_worktree(synth_repo["path"], "ce-test-branch",
                                synth_repo["base"])


class TestWorktree:
    def test_create_and_diff(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        assert os.path.isdir(wt.path)
        assert os.path.exists(os.path.join(wt.path, "app.py"))
        # изменения в worktree не затрагивают оригинал
        with open(os.path.join(wt.path, "app.py"), "w", encoding="utf-8") as fh:
            fh.write("VALUE = 2\n")
        original = open(synth_repo["app_py"], encoding="utf-8").read()
        assert original == "VALUE = 1\n", "оригинальный файл изменён!"
        diff = git.diff(wt)
        assert any(f["path"] == "app.py" for f in diff.files)
        assert "VALUE = 2" in diff.patch_text

    def test_base_commit_pinned(self, git, synth_repo):
        assert git.verify_base(synth_repo["path"], synth_repo["base"])
        assert not git.verify_base(synth_repo["path"], "f" * 40)

    def test_write_and_read_file(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        git.write_file(wt, "docs/new.md", "# test")
        assert git.read_file(wt, "docs/new.md") == "# test"


class TestPathSafety:
    def test_rel_path_validation(self):
        assert _validate_rel_path("a/b.txt") == "a/b.txt"
        for bad in ("../x", "/abs", "a/../../x", "", "a/./b"):
            with pytest.raises(GitError):
                _validate_rel_path(bad)

    def test_branch_validation(self):
        for bad in ("--upload-pack", "a;b", "x..y", "/x", "-bad"):
            with pytest.raises(GitError):
                _validate_branch(bad)

    def test_sha_validation(self):
        with pytest.raises(GitError):
            _validate_sha("rm -rf /")

    def test_read_outside_worktree_rejected(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        with pytest.raises(GitError):
            git.read_file(wt, "../../etc/passwd")
        with pytest.raises(GitError):
            git.write_file(wt, "/etc/evil", "x")


class TestPatch:
    def test_apply_valid_patch(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        patch = ("--- a/app.py\n"
                 "+++ b/app.py\n"
                 "@@ -1 +1 @@\n"
                 "-VALUE = 1\n"
                 "+VALUE = 42\n")
        git.apply_patch(wt, patch)
        assert "VALUE = 42" in git.read_file(wt, "app.py")

    def test_apply_malicious_patch_rejected(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        patch = ("--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-x\n"
                 "+y\n\\ No newline at end of file\x00")
        with pytest.raises(GitError):
            git.apply_patch(wt, patch)

    def test_empty_patch_rejected(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        with pytest.raises(GitError):
            git.apply_patch(wt, "")

    def test_commit_in_worktree_branch(self, git, synth_repo, monkeypatch):
        for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL"):
            monkeypatch.delenv(name, raising=False)
        synth_repo["git"]("config", "user.name", "Test Author")
        synth_repo["git"]("config", "user.email", "author@example.org")
        wt = make_worktree(git, synth_repo)
        git.write_file(wt, "app.py", "VALUE = 9\n")
        sha = git.commit(wt, "[DKP-CE] Test contribution")
        assert len(sha) == 40
        # HEAD в ветке работы, не в main
        branch = git._run(["rev-parse", "--abbrev-ref", "HEAD"],
                          cwd=wt.path).stdout.strip()
        assert branch.startswith("ce/")
        # CE-F12: автор — пользователь, не фиксированная подпись DKP-CE
        author = git._run(["log", "-1", "--format=%an <%ae>"], cwd=wt.path).stdout.strip()
        assert author == "Test Author <author@example.org>"


class TestHooksAndUserConfig:
    """CE-F08/CE-F25: хуки не выполняются в рабочей копии CE, конфиг репозитория не меняется."""

    def _hook(self, synth_repo, name):
        hooks = os.path.join(synth_repo["path"], ".git", "hooks")
        marker = os.path.join(synth_repo["path"], f"{name}.ran")
        script = os.path.join(hooks, name)
        with open(script, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(f"#!/bin/sh\necho ran > '{marker.replace(os.sep, '/')}'\n")
        os.chmod(script, 0o755)
        return marker

    def test_no_hooks_and_repository_config_untouched(self, git, synth_repo, monkeypatch):
        for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL"):
            monkeypatch.delenv(name, raising=False)
        synth_repo["git"]("config", "user.name", "Test Author")
        synth_repo["git"]("config", "user.email", "author@example.org")
        config = os.path.join(synth_repo["path"], ".git", "config")
        before = open(config, encoding="utf-8").read()
        markers = [self._hook(synth_repo, n) for n in ("post-checkout", "pre-commit", "commit-msg")]
        wt = make_worktree(git, synth_repo)
        git.write_file(wt, "app.py", "VALUE = 5\n")
        git.commit(wt, "[DKP-CE] hooks")
        assert [m for m in markers if os.path.exists(m)] == []
        # общий конфиг пользователя не изменён: его хуки продолжают работать в основном репозитории
        assert open(config, encoding="utf-8").read() == before
        assert "hookspath" not in before.lower()

    def test_commit_without_identity_refused(self, git, synth_repo, monkeypatch):
        monkeypatch.setattr(git, "user_identity", lambda path: ("", ""))
        wt = make_worktree(git, synth_repo)
        git.write_file(wt, "app.py", "VALUE = 6\n")
        with pytest.raises(GitError):
            git.commit(wt, "[DKP-CE] no identity")


class TestWorktreeHash:
    def test_hash_changes_with_content(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        h1 = git.worktree_hash(wt)
        git.write_file(wt, "app.py", "VALUE = 100\n")
        h2 = git.worktree_hash(wt)
        assert h1 != h2 and len(h1) == 64

    def test_symlink_in_workspace_rejected(self, git, synth_repo):
        wt = make_worktree(git, synth_repo)
        link = os.path.join(wt.path, "evil_link")
        try:
            os.symlink("/etc/passwd", link)
        except OSError as exc:   # DKP OS: Windows без прав разработчика (WinError 1314)
            pytest.skip(f"PLATFORM: символические ссылки недоступны: {exc}")
        try:
            with pytest.raises(GitError):
                git.worktree_hash(wt)
        finally:
            os.unlink(link)
