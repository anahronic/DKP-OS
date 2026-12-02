# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Совместимость импорта: служба Git перенесена в ``core/git.py`` (контракт 9, A5)."""
from ...core.git import (BRANCH_NAME, Commit, Entry, GitError, GitRepo, Status, find_root, git_env,
                         no_hooks_args, task_runner)

__all__ = ["BRANCH_NAME", "Commit", "Entry", "GitError", "GitRepo", "Status", "find_root", "git_env",
           "no_hooks_args", "task_runner"]
