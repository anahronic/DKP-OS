# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Работа с репозиторием Git через официальный ``git`` (2C часть 2).

Только вызовы ``git`` (без библиотек привязки): статус (``--porcelain=v2``), различия, подготовка,
отмена изменений, коммит, ветки, история, получение, забор и отправка, конфликты. Хуки репозитория
выполняются как обычно (``--no-verify`` не используется): в репозитории DKP OS отправка проходит
через ``tools/verify.py pre-push-hook``. Интерактивные запросы пароля в терминале отключены
(``GIT_TERMINAL_PROMPT=0``): учётные данные — через диспетчер учётных данных Git.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BRANCH_NAME = re.compile(r"^(?![/-])(?!.*//)(?!.*\.\.)(?!.*@\{)(?!.*[\\~^:?*\[\s])(?!.*\.lock$)[^\x00-\x20\x7f]+(?<![/.])$")


class GitError(RuntimeError):
    def __init__(self, args, code, out, err):
        self.args_ = args
        self.code = code
        self.out = out
        self.err = err
        super().__init__((err or out or f"git {' '.join(args)} → {code}").strip())


@dataclass
class Entry:
    path: str
    index: str = "."          # X: состояние в индексе (M, A, D, R, C, U, .)
    worktree: str = "."       # Y: состояние в рабочей копии
    kind: str = "ordinary"    # ordinary, renamed, unmerged, untracked
    orig: str = ""            # прежнее имя (переименование)

    @property
    def staged(self):
        return self.kind not in ("untracked", "unmerged") and self.index != "."

    @property
    def unstaged(self):
        return self.kind == "untracked" or (self.kind != "unmerged" and self.worktree != ".")


@dataclass
class Status:
    branch: str = ""          # пусто — отделённый HEAD
    head: str = ""            # коммит HEAD ("(initial)" — нет коммитов)
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    entries: list = field(default_factory=list)

    @property
    def staged(self):
        return [e for e in self.entries if e.staged]

    @property
    def unstaged(self):
        return [e for e in self.entries if e.unstaged]

    @property
    def conflicts(self):
        return [e for e in self.entries if e.kind == "unmerged"]

    @property
    def clean(self):
        return not self.entries


@dataclass
class Commit:
    hash: str
    short: str
    author: str
    date: str
    subject: str


def find_root(path):
    """Корень репозитория, содержащего ``path``, или None."""
    try:
        r = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, capture_output=True, text=True,
                           timeout=15, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return os.path.abspath(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None


def git_env():
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"})
    for k in ("CLAUDECODE", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(k, None)
    return env


class GitRepo:
    def __init__(self, root):
        self.root = os.path.abspath(root)

    # ------------------------------------------------------------------ вызов git
    def argv(self, *args):
        return ["git", "-c", "core.quotepath=off", "-c", "color.ui=false", *args]

    def run(self, *args, input=None, check=True, timeout=120, ok_codes=(0,)):
        try:
            r = subprocess.run(self.argv(*args), cwd=self.root, input=input, capture_output=True, timeout=timeout,
                               env=git_env(), creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise GitError(args, -1, "", f"git {args[0]}: превышено время ожидания") from e
        except OSError as e:
            raise GitError(args, -1, "", f"git не найден: {e}") from e
        out = r.stdout.decode("utf-8", errors="replace")
        err = r.stderr.decode("utf-8", errors="replace")
        if check and r.returncode not in ok_codes:
            raise GitError(args, r.returncode, out, err)
        return out

    def _abs(self, rel):
        return os.path.join(self.root, rel.replace("/", os.sep))

    def _rel(self, path):
        return os.path.relpath(os.path.abspath(path), self.root).replace("\\", "/")

    def _paths(self, paths):
        return [self._rel(p) if os.path.isabs(p) else p for p in paths]

    # ------------------------------------------------------------------ состояние
    def status(self):
        out = self.run("status", "--porcelain=v2", "--branch", "-z", "--untracked-files=all")
        st = Status()
        items = out.split("\0")
        i = 0
        while i < len(items):
            line = items[i]
            i += 1
            if not line:
                continue
            if line.startswith("# branch.oid "):
                st.head = line[13:]
            elif line.startswith("# branch.head "):
                b = line[14:]
                st.branch = "" if b == "(detached)" else b
            elif line.startswith("# branch.upstream "):
                st.upstream = line[18:]
            elif line.startswith("# branch.ab "):
                m = re.match(r"# branch\.ab \+(\d+) -(\d+)", line)
                if m:
                    st.ahead, st.behind = int(m.group(1)), int(m.group(2))
            elif line.startswith("1 "):
                parts = line.split(" ", 8)
                st.entries.append(Entry(parts[8], parts[1][0], parts[1][1]))
            elif line.startswith("2 "):
                parts = line.split(" ", 9)
                orig = items[i] if i < len(items) else ""
                i += 1
                st.entries.append(Entry(parts[9], parts[1][0], parts[1][1], "renamed", orig))
            elif line.startswith("u "):
                parts = line.split(" ", 10)
                st.entries.append(Entry(parts[10], parts[1][0], parts[1][1], "unmerged"))
            elif line.startswith("? "):
                st.entries.append(Entry(line[2:], "?", "?", "untracked"))
        return st

    def has_commits(self):
        return self.run("rev-parse", "--verify", "-q", "HEAD", check=False).strip() != ""

    # ------------------------------------------------------------------ различия
    def diff(self, path, staged=False):
        rel = self._paths([path])[0]
        st = {e.path: e for e in self.status().entries}
        e = st.get(rel)
        if e is not None and e.kind == "untracked":
            # новый файл: различия с пустым файлом (код 1 — различия есть)
            return self.run("diff", "--no-index", "--", "/dev/null", rel, ok_codes=(0, 1))
        args = ["diff", "--cached"] if staged else ["diff"]
        return self.run(*args, "--", rel)

    def diff_all(self, staged=False):
        return self.run(*(["diff", "--cached"] if staged else ["diff"]))

    # ------------------------------------------------------------------ подготовка и отмена
    def stage(self, paths):
        return self.run("add", "--", *self._paths(paths))

    def stage_all(self):
        return self.run("add", "-A")

    def unstage(self, paths):
        rels = self._paths(paths)
        if self.has_commits():
            return self.run("restore", "--staged", "--", *rels)
        return self.run("rm", "--cached", "-r", "-q", "--", *rels)

    def discard(self, paths, remove=None):
        """Отменить изменения в рабочей копии. Неотслеживаемые файлы удаляет ``remove(path)``
        (интерфейс — в корзину). Возвращает обработанные пути."""
        st = {e.path: e for e in self.status().entries}
        tracked, done = [], []
        for rel in self._paths(paths):
            e = st.get(rel)
            if e is None:
                continue
            if e.kind == "untracked":
                if remove is not None and remove(self._abs(rel)):
                    done.append(rel)
            else:
                tracked.append(rel)
        if tracked:
            self.run("restore", "--worktree", "--", *tracked)
            done += tracked
        return done

    # ------------------------------------------------------------------ коммит
    def commit(self, message, amend=False, all_changes=False):
        if not message.strip() and not amend:
            raise ValueError("пустое сообщение коммита")
        args = ["commit", "-F", "-"]
        if amend:
            args.append("--amend")
            if not message.strip():
                args = ["commit", "--amend", "--no-edit"]
        if all_changes:
            self.stage_all()
        self.run(*args, input=message.encode("utf-8") if "-F" in args else None)
        return self.run("rev-parse", "HEAD").strip()

    def identity(self):
        name = self.run("config", "user.name", check=False).strip()
        email = self.run("config", "user.email", check=False).strip()
        return name, email

    # ------------------------------------------------------------------ ветки
    def branches(self):
        """[(имя, текущая, upstream)] локальных веток."""
        out = self.run("branch", "--format=%(HEAD)%00%(refname:short)%00%(upstream:short)")
        res = []
        for line in out.splitlines():
            head, name, up = (line.split("\0") + ["", "", ""])[:3]
            if name:
                res.append((name, head == "*", up))
        return res

    def remote_branches(self):
        out = self.run("branch", "-r", "--format=%(refname:short)")
        return [b for b in out.split() if not b.endswith("/HEAD")]

    def create_branch(self, name, checkout=True, start=None):
        if not BRANCH_NAME.match(name or ""):
            raise ValueError(f"недопустимое имя ветки: {name!r}")
        if checkout:
            return self.run("switch", "-c", name, *([start] if start else []))
        return self.run("branch", name, *([start] if start else []))

    def checkout(self, name):
        return self.run("switch", name)

    def delete_branch(self, name):
        return self.run("branch", "-d", name)   # только слитые ветки (без -D)

    # ------------------------------------------------------------------ история
    def log(self, n=200, path=None):
        args = ["log", f"-n{int(n)}", "--date=format:%Y-%m-%d %H:%M", "--format=%H%x00%h%x00%an%x00%ad%x00%s"]
        if path:
            args += ["--", self._paths([path])[0]]
        if not self.has_commits():
            return []
        out = self.run(*args)
        return [Commit(*(line.split("\0") + [""] * 5)[:5]) for line in out.splitlines() if line]

    def show(self, rev):
        return self.run("show", "--stat", "--patch", "--format=%H%n%an <%ae>%n%ad%n%n%B", rev)

    # ------------------------------------------------------------------ удалённые репозитории
    def remotes(self):
        return self.run("remote").split()

    def network_argv(self, op, set_upstream=False):
        """Команда сетевой операции (выполняется отдельным процессом с выводом в панель)."""
        if op == "fetch":
            return self.argv("fetch", "--prune")
        if op == "pull":
            return self.argv("pull", "--ff-only")
        if op == "push":
            return self.argv("push", *(["-u", "origin", "HEAD"] if set_upstream else []))
        raise ValueError(op)

    # ------------------------------------------------------------------ слияние и конфликты
    def merging(self):
        gitdir = self.run("rev-parse", "--git-dir").strip()
        gitdir = gitdir if os.path.isabs(gitdir) else os.path.join(self.root, gitdir)
        return any(os.path.exists(os.path.join(gitdir, f)) for f in ("MERGE_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD"))

    def mark_resolved(self, paths):
        rels = self._paths(paths)
        for rel in rels:
            with open(self._abs(rel), "rb") as f:
                data = f.read()
            if re.search(rb"^(<{7}|>{7})( |$)", data, re.M):
                raise ValueError(f"в файле {rel} остались метки конфликта")
        return self.run("add", "--", *rels)

    def abort_merge(self):
        return self.run("merge", "--abort")
