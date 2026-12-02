# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Изменения файлов, сделанные агентом: предпросмотр до применения, список, различия, отмена.

* Предпросмотр: по запросу подтверждения (``Write``, ``Edit``, ``MultiEdit``) вычисляется, каким станет
  файл, — пользователь видит различия до того, как агент их применит.
* Исходное содержимое файла запоминается при подтверждении правки (до записи). Если правка прошла без
  подтверждения (режим «Разрешать правки файлов»), исходная версия берётся из снимка Git, сделанного
  в начале сеанса (``git stash create`` — рабочая копия и индекс не меняются). Без Git и без
  подтверждения исходная версия неизвестна: файл показывается в списке, но отменить правку нельзя.
* Отмена возвращает исходное содержимое атомарной записью (``core/safefile``); файл, созданный
  агентом, удаляется функцией, которую передаёт интерфейс (в корзину).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import os
import subprocess

from ..core import safefile
from ..studios.code.diff import unified_diff

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _Marker:
    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name


NEW_FILE = _Marker("NEW_FILE")   # до правки файла не было
UNKNOWN = _Marker("UNKNOWN")     # исходная версия неизвестна


def _read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return NEW_FILE


def _text(data):
    if not isinstance(data, (bytes, bytearray)):
        return ""
    return bytes(data).decode("utf-8", errors="replace").replace("\r\n", "\n")


def preview(tool_name, tool_input):
    """(путь, текст до, текст после) для правки файла или None, если это не правка файла."""
    inp = tool_input if isinstance(tool_input, dict) else {}
    path = inp.get("file_path")
    if not path or tool_name not in ("Write", "Edit", "MultiEdit"):
        return None
    before = _text(_read_bytes(path))
    if tool_name == "Write":
        return path, before, str(inp.get("content", "")).replace("\r\n", "\n")
    edits = inp.get("edits") if tool_name == "MultiEdit" else [inp]
    after = before
    for e in edits or []:
        if not isinstance(e, dict):
            continue
        old = str(e.get("old_string", "")).replace("\r\n", "\n")
        new = str(e.get("new_string", "")).replace("\r\n", "\n")
        if old and old in after:
            after = after.replace(old, new) if e.get("replace_all") else after.replace(old, new, 1)
    return path, before, after


def edit_paths(tool_name, tool_input):
    """Файлы, которые меняет запрос (для запоминания исходных версий до правки)."""
    inp = tool_input if isinstance(tool_input, dict) else {}
    paths = [inp.get(k) for k in ("file_path", "notebook_path") if inp.get(k)]
    paths += [c.get("path") for c in inp.get("changes") or [] if isinstance(c, dict) and c.get("path")]
    return paths


def preview_diff(tool_name, tool_input):
    """Текст различий для карточки подтверждения (пустая строка — не правка файла)."""
    if tool_name == "Patch":   # Codex: различия готовы в самом запросе
        parts = []
        for c in (tool_input or {}).get("changes") or []:
            head = f"--- {c.get('path', '')} ({c.get('kind', '')})"
            parts.append(head + "\n" + (c.get("diff") or ""))
        return "\n".join(parts) or "(список изменений пуст)"
    p = preview(tool_name, tool_input)
    if p is None:
        return ""
    path, before, after = p
    name = os.path.basename(path)
    text, _a, _r = unified_diff(before, after, name + " (сейчас)", name + " (после правки)")
    return text or "(содержимое файла не изменится)"


def git(root, *args):
    """Вывод git (байты) или None при ошибке."""
    try:
        r = subprocess.run(["git", "-c", "core.quotepath=off", *args], cwd=root, capture_output=True,
                           timeout=30, creationflags=_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _z(out):
    return [p for p in (out or b"").decode("utf-8", "replace").split("\0") if p]


def _skipped_dir(root, rel):
    """Файл лежит в каталоге, который снимки не охватывают (.git, окружения, кэши, вложенные
    репозитории): его отсутствие в снимке не значит, что агент его создал."""
    from ..core.snapshots import SKIP_DIRS
    parts = rel.split("/")[:-1]
    if any(part in SKIP_DIRS for part in parts):
        return True
    d = root
    for part in parts:
        d = os.path.join(d, part)
        if os.path.exists(os.path.join(d, ".git")):
            return True
    return False


class ChangeTracker:
    def __init__(self, root, store=None):
        self.root = os.path.abspath(root)
        self.store = store      # core.snapshots.SnapshotStore: откат без Git
        self.baseline = None    # снимок папки в начале разговора
        self._base_names = {}   # normcase(rel) -> rel снимка (регистр букв в Windows)
        self.originals = {}     # ключ пути -> исходные байты или NEW_FILE
        self.paths = {}         # ключ пути -> путь (как его назвал агент или git)
        self.touched = []       # ключи путей, которые правил агент (по порядку)
        self.git_base = None    # коммит-снимок начала сеанса
        self.git_root = None
        self.untracked_before = set()

    @staticmethod
    def _key(path):
        return os.path.normcase(os.path.abspath(path))

    def _remember(self, path):
        key = self._key(path)
        self.paths.setdefault(key, os.path.abspath(path))
        return key

    # ------------------------------------------------------------------ начало сеанса
    def start(self):
        """Снимки начала разговора: папки (если задано хранилище) и Git (если папка в репозитории).
        True — есть хотя бы один снимок."""
        if self.store is not None:
            self.set_baseline(self.store.take(self.root, label="начало разговора"))
        return self._start_git() or self.baseline is not None

    def set_baseline(self, snap):
        self.baseline = snap
        self._base_names = {os.path.normcase(r): r for r in (snap.files if snap else {})}
        if snap:
            self._base_names.update({os.path.normcase(r): r for r in snap.skipped})

    def _baseline_rel(self, path):
        """Относительный путь файла в снимке начала разговора (None — файл вне папки)."""
        real = self.paths.get(self._key(path), os.path.abspath(path))
        rel = os.path.relpath(real, self.root)
        if rel.startswith(".."):
            return None
        rel = rel.replace("\\", "/")
        return self._base_names.get(os.path.normcase(rel), rel)

    def _start_git(self):
        top = git(self.root, "rev-parse", "--show-toplevel")
        if top is None:
            return False
        self.git_root = os.path.abspath(top.decode("utf-8", "replace").strip())
        base = (git(self.git_root, "stash", "create") or b"").decode().strip()
        if not base:
            base = (git(self.git_root, "rev-parse", "HEAD") or b"").decode().strip()
        self.git_base = base or None
        self.untracked_before = {self._remember(os.path.join(self.git_root, p))
                                 for p in _z(git(self.git_root, "ls-files", "--others", "--exclude-standard", "-z"))}
        return self.git_base is not None

    # ------------------------------------------------------------------ правки
    def capture(self, path):
        """Запомнить файл до правки (вызывается, пока агент ждёт разрешения)."""
        key = self._remember(path)
        if key not in self.originals:
            self.originals[key] = _read_bytes(path)

    def touch(self, path):
        key = self._remember(path)
        if key not in self.touched:
            self.touched.append(key)

    def original(self, path):
        """Исходные байты файла, NEW_FILE (файла не было) или UNKNOWN."""
        key = self._key(path)
        if key in self.originals:
            return self.originals[key]
        if self.baseline is not None:
            rel = self._baseline_rel(path)
            if rel is not None and rel not in self.baseline.skipped:
                if rel in self.baseline.files:
                    return self.store.original(self.baseline, rel)
                if not _skipped_dir(self.root, rel):
                    return NEW_FILE   # файла не было в начале разговора
        if self.git_base and self.git_root and key not in self.untracked_before:
            real = self.paths.get(key, os.path.abspath(path))  # git различает регистр букв в путях
            rel = os.path.relpath(real, self.git_root).replace("\\", "/")
            data = git(self.git_root, "show", f"{self.git_base}:{rel}")
            return data if data is not None else NEW_FILE
        return UNKNOWN

    def files(self):
        """Пути файлов, которые сейчас отличаются от исходных (правки агента)."""
        keys = list(self.touched)
        if self.baseline is not None:
            ch = self.store.changes(self.baseline)
            for rel in ch["modified"] + ch["added"] + ch["deleted"]:
                key = self._remember(os.path.join(self.root, rel))
                if key not in keys:
                    keys.append(key)
        if self.git_base and self.git_root:
            changed = _z(git(self.git_root, "diff", "--name-only", "-z", self.git_base))
            new = _z(git(self.git_root, "ls-files", "--others", "--exclude-standard", "-z"))
            for rel in changed + new:
                key = self._remember(os.path.join(self.git_root, rel))
                if key not in keys and (rel in changed or key not in self.untracked_before):
                    keys.append(key)
        out = []
        for key in keys:
            orig = self.original(key)
            if orig is UNKNOWN or _read_bytes(key) != orig:
                out.append(self.paths.get(key, key))
        return out

    def diff(self, path):
        """(текст различий, добавлено, удалено) — исходная версия против текущей."""
        name = os.path.relpath(path, self.git_root or self.root)
        orig = self.original(path)
        if orig is UNKNOWN:
            return "", 0, 0
        return unified_diff(_text(orig), _text(_read_bytes(path)), "до: " + name, "сейчас: " + name)

    def can_revert(self, path):
        return self.original(path) is not UNKNOWN

    def revert(self, path, remove=None):
        """Вернуть исходное содержимое. ``remove(path)`` удаляет файл, созданный агентом."""
        orig = self.original(path)
        if orig is UNKNOWN:
            return False
        if orig is NEW_FILE:
            if os.path.exists(path):
                return bool(remove(path)) if remove else False
            return True
        safefile.write_bytes(path, orig)
        return True
