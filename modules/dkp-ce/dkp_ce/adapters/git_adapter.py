# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реальный локальный Git-адаптер DKP-CE (ТЗ §8).

Свойства:
* git через subprocess с валидацией аргументов (без shell), списком путей
  и запрещённых конфигураций. Хуки и ``core.fsmonitor`` выключены у **каждой команды**
  (``-c core.hooksPath=<пустой каталог>``), включая ``worktree add`` (CE-F08): настройки
  репозитория пользователя не меняются (прежняя запись ``core.hooksPath`` в рабочей копии
  попадала в общий конфиг и выключала хуки всего репозитория, CE-F25);
* коммит — от имени пользователя (``user.name``/``user.email`` его Git), не фиксированной
  подписью (CE-F12). Хуки в рабочей копии CE не выполняются: в ней недоверенное содержимое
  вклада, а хук исполнялся бы вне песочницы (S-26). Отправки в CE нет: в репозиторий DKP OS
  изменения попадают только через Git Service хоста, где действуют его хуки (pre-push → verify);
* отдельный worktree и ветка на задачу; основной репозиторий и ветка
  пользователя не изменяются;
* пин базового коммита (verify_base), чистый diff относительно базы;
* защита путей: read/write только внутри worktree, без ``..``, без symlink;
* репозиторий — локальный git-адаптер, отдельный от remote-провайдера
  (GitHub — другой адаптер).
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from typing import Optional

from dkp_ce.domain.errors import DomainErrorCode, Error
from dkp_ce.ports import GitDiff, GitPort, GitWorktree

SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_NO_HOOKS_DIR: Optional[str] = None


def _no_hooks_dir() -> str:
    """Собственный пустой каталог для ``core.hooksPath`` (хуков в нём нет)."""
    global _NO_HOOKS_DIR
    if _NO_HOOKS_DIR is None or not os.path.isdir(_NO_HOOKS_DIR):
        _NO_HOOKS_DIR = tempfile.mkdtemp(prefix="dkp-ce-no-hooks-")
    return _NO_HOOKS_DIR


def _clean_identity(value: str) -> str:
    value = (value or "").strip()
    if len(value) > 200 or any(ord(ch) < 32 for ch in value) or value.startswith("-"):
        return ""
    return value
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")


class GitError(Error):
    def __init__(self, message: str, details: Optional[dict] = None):
        super().__init__(DomainErrorCode.GIT_FAILED, message, details)


def _validate_branch(branch: str) -> str:
    if not BRANCH_RE.match(branch) or branch.startswith(("-", "/")) or ".." in branch:
        raise GitError(f"Недопустимое имя ветки: {branch!r}")
    return branch


def _validate_sha(sha: str) -> str:
    if not SHA_RE.match(sha):
        raise GitError(f"Недопустимый SHA: {sha!r}")
    return sha


def _validate_rel_path(rel_path: str) -> str:
    """Относительный путь внутри worktree: без выхода, без абсолютных, без symlink-компонентов."""
    if not rel_path or rel_path.startswith(("/", "\\")) or os.path.isabs(rel_path):
        raise GitError(f"Путь должен быть относительным: {rel_path!r}")
    parts = rel_path.replace("\\", "/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise GitError(f"Недопустимые компоненты пути: {rel_path!r}")
    return "/".join(parts)


class LocalGitAdapter(GitPort):
    """Локальный Git через subprocess. ``repo_path`` — рабочий репозиторий пользователя."""

    def __init__(self, git_binary: str = "git", timeout_seconds: int = 120,
                 worktree_root: Optional[str] = None):
        self._git = git_binary
        self._timeout = timeout_seconds
        # DKP OS: рабочие копии вкладов — в каталоге данных CE, иначе песочница DKP OS их не примет
        # (вход сеанса — только каталоги модуля); без него — рядом с репозиторием (.ce_worktrees)
        self.worktree_root = worktree_root

    # -- базовые запуск git ---------------------------------------------------

    def _run(self, args: list[str], cwd: Optional[str] = None, check: bool = True,
             stdin_text: Optional[str] = None) -> subprocess.CompletedProcess:
        """Запуск git без shell, с блокировкой интерактивных подсказок."""
        env = dict(os.environ)
        env.update({
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "LC_ALL": "C",
        })
        guard = ["-c", f"core.hooksPath={_no_hooks_dir()}", "-c", "core.fsmonitor=false"]
        try:
            proc = subprocess.run(
                [self._git, *guard, *args], cwd=cwd, capture_output=True, text=True,
                timeout=self._timeout, env=env, input=stdin_text, check=False)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise GitError(f"git {args[0]}: {exc}") from exc
        if check and proc.returncode != 0:
            stderr = proc.stderr.strip()[:500]
            raise GitError(f"git {' '.join(args[:2])} завершился с кодом {proc.returncode}: {stderr}",
                           details={"returncode": proc.returncode, "stderr": stderr})
        return proc

    def available(self) -> bool:
        try:
            return self._run(["--version"]).returncode == 0
        except Error:
            return False

    # -- операции ------------------------------------------------------------

    def verify_base(self, repo_path: str, base_commit: str) -> bool:
        """Базовый коммит существует в локальном репозитории (пин)."""
        _validate_sha(base_commit)
        proc = self._run(["cat-file", "-t", base_commit], cwd=repo_path, check=False)
        return proc.returncode == 0 and proc.stdout.strip() == "commit"

    def create_worktree(self, repo_path: str, branch: str, base_commit: str) -> GitWorktree:
        """Создать отдельный worktree+ветку от пина. main/оригинал не трогаем."""
        _validate_branch(branch)
        _validate_sha(base_commit)
        if not self.verify_base(repo_path, base_commit):
            raise GitError(f"Базовый коммит не найден в репозитории: {base_commit}")
        worktree_root = self.worktree_root or os.path.join(
            os.path.dirname(os.path.abspath(repo_path)), ".ce_worktrees")
        os.makedirs(worktree_root, exist_ok=True)
        worktree_path = tempfile.mkdtemp(prefix=f"ce_{branch.replace('/', '_')}_",
                                         dir=worktree_root)
        # хуки выключены у самой команды (_run): post-checkout не выполняется уже при создании
        proc = self._run(["worktree", "add", "--detach", worktree_path, base_commit],
                         cwd=repo_path, check=False)
        if proc.returncode != 0:
            # возможен конфликт «already registered» — пробуем принудительно
            proc = self._run(["worktree", "add", "--force", "--detach", worktree_path,
                              base_commit], cwd=repo_path, check=False)
            if proc.returncode != 0:
                raise GitError(f"Не удалось создать worktree: {proc.stderr.strip()[:300]}")
        # отдельная локальная ветка от базового коммита (без checkout main)
        branch_name = f"ce/{branch}" if not branch.startswith("ce/") else branch
        self._run(["switch", "-c", branch_name], cwd=worktree_path, check=False)
        return GitWorktree(worktree_id=os.path.basename(worktree_path), path=worktree_path,
                           branch=branch_name, base_commit=base_commit)

    def remove_worktree(self, worktree: GitWorktree, force: bool = False) -> None:
        args = ["worktree", "remove", "--force" if force else "", worktree.path]
        self._run([a for a in args if a], cwd=None, check=False)

    def diff(self, worktree: GitWorktree) -> GitDiff:
        """Чистый diff рабочей копии относительно пинного базового коммита."""
        self._run(["add", "-A"], cwd=worktree.path)
        numstat = self._run(["diff", "--cached", "--numstat", worktree.base_commit],
                            cwd=worktree.path)
        files = []
        for line in numstat.stdout.strip().splitlines():
            if not line.strip():
                continue
            add, delete, path = line.split("\t")
            files.append({"path": path,
                          "status": "modified",
                          "additions": 0 if add == "-" else int(add),
                          "deletions": 0 if delete == "-" else int(delete)})
        patch = self._run(["diff", "--cached", worktree.base_commit], cwd=worktree.path)
        return GitDiff(base_commit=worktree.base_commit, files=files,
                       patch_text=patch.stdout)

    def _resolve_inside(self, worktree: GitWorktree, rel_path: str) -> str:
        rel = _validate_rel_path(rel_path)
        absolute = os.path.realpath(os.path.join(worktree.path, rel))
        root = os.path.realpath(worktree.path)
        if absolute != root and not absolute.startswith(root + os.sep):
            raise GitError(f"Путь вне worktree: {rel_path!r}")
        if os.path.islink(os.path.join(worktree.path, rel)):
            raise GitError(f"Символические ссылки в workspace запрещены: {rel_path!r}")
        return absolute

    def read_file(self, worktree: GitWorktree, rel_path: str, base: bool = False) -> str:
        path = self._resolve_inside(worktree, rel_path)
        if base:
            proc = self._run(["show", f"{worktree.base_commit}:{rel_path}"], cwd=worktree.path)
            return proc.stdout
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except OSError as exc:
            raise GitError(f"Не удалось прочитать {rel_path!r}: {exc}") from exc

    def write_file(self, worktree: GitWorktree, rel_path: str, content: str) -> None:
        path = self._resolve_inside(worktree, rel_path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)

    def apply_patch(self, worktree: GitWorktree, patch_text: str) -> None:
        """Применить патч в worktree через git apply (без shell)."""
        if not patch_text.strip():
            raise GitError("Пустой патч")
        if "\x00" in patch_text:
            raise GitError("Патч содержит NUL-байты")
        proc = self._run(["apply", "--check", "-"], cwd=worktree.path, stdin_text=patch_text,
                         check=False)
        if proc.returncode != 0:
            raise GitError(f"Патч не применяется: {proc.stderr.strip()[:300]}")
        self._run(["apply", "-"], cwd=worktree.path, stdin_text=patch_text)

    def user_identity(self, path: str) -> tuple[str, str]:
        """Имя и адрес автора из Git пользователя (переменные GIT_AUTHOR_*, конфиг репозитория и
        глобальный). Чтение конфига программ не запускает."""
        values = []
        for key, env_name in (("user.name", "GIT_AUTHOR_NAME"), ("user.email", "GIT_AUTHOR_EMAIL")):
            value = os.environ.get(env_name, "")
            if not value:
                try:
                    proc = subprocess.run([self._git, "config", "--get", key], cwd=path,
                                          capture_output=True, text=True, timeout=self._timeout,
                                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, check=False)
                    value = proc.stdout if proc.returncode == 0 else ""
                except (subprocess.TimeoutExpired, OSError):
                    value = ""
            values.append(_clean_identity(value))
        return values[0], values[1]

    def commit(self, worktree: GitWorktree, message: str) -> str:
        """Коммит в ветке worktree от имени пользователя (CE-F12). Возвращает SHA. Сообщение —
        одна строка. Нечего фиксировать — возвращается текущий HEAD."""
        name, email = self.user_identity(worktree.path)
        if not name or not email:
            raise GitError("В Git не заданы имя и адрес автора (user.name, user.email): коммит вклада "
                           "делается от имени пользователя")
        safe_message = " ".join(message.split())[:500]
        self._run(["add", "-A"], cwd=worktree.path)
        proc = self._run(["-c", f"user.name={name}", "-c", f"user.email={email}",
                          "commit", "-m", safe_message, "--no-gpg-sign"],
                         cwd=worktree.path, check=False)
        if proc.returncode != 0 and "nothing to commit" not in (proc.stdout + proc.stderr):
            raise GitError(f"git commit завершился с кодом {proc.returncode}: "
                           f"{(proc.stderr or proc.stdout).strip()[:300]}")
        proc = self._run(["rev-parse", "HEAD"], cwd=worktree.path)
        return proc.stdout.strip()

    # -- вспомогательное для песочницы ----------------------------------------

    def worktree_hash(self, worktree: GitWorktree) -> str:
        """SHA-256 фактического содержимого рабочих файлов (для привязки доказательств)."""
        import hashlib
        digest = hashlib.sha256()
        for root, dirs, files in os.walk(worktree.path):
            dirs[:] = sorted(d for d in dirs if d != ".git")
            for name in sorted(files):
                fpath = os.path.join(root, name)
                rel = os.path.relpath(fpath, worktree.path)
                if os.path.islink(fpath):
                    raise GitError(f"Символическая ссылка в workspace: {rel}")
                digest.update(rel.replace(os.sep, "/").encode("utf-8"))
                with open(fpath, "rb") as fh:
                    digest.update(fh.read())
        return digest.hexdigest()
