# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Рабочие области (контракт 7 «Workspace Manager», A5).

Изолированные области работы: папка проекта пользователя (``project``), отдельная рабочая копия Git
для задачи агента (``worktree``), временная область (``scratch``). Снимки и откат — без Git
(``core/snapshots``). Содержимым файлов служба не управляет.

* Worktree и временные области создаются **только** в управляемом каталоге
  ``data_dir("workspaces")`` — не рядом с репозиторием пользователя (CT-WSP-001); хуки репозитория
  при создании worktree не выполняются (CT-WSP-002, ``core/git``).
* ``resolve(ws_id, путь)`` — единственный способ получить путь внутри области: ``..``, абсолютные пути
  и символические ссылки за её пределы отклоняются (CT-WSP-004). Права на ``fs:<id>/…``
  (``core/grants``) проверяются через неё — так рабочие области изолированы друг от друга.
* ``dispose`` удаляет только саму рабочую копию или временную область в управляемом каталоге;
  основная рабочая копия, её файлы и ветки не меняются (CT-WSP-005). Область проекта не удаляется.
* Реестр областей — ``registry.json`` в управляемом каталоге (атомарная запись).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from . import safefile
from .api import ContractError
from .audit import utc_now
from .events import new_id
from .git import GitRepo, find_root
from .snapshots import SnapshotStore
from .storage import inside

CONTRACT_VERSION = "1.0"
KINDS = ("project", "worktree", "scratch")
PROJECT_ID = "project"


@dataclass(frozen=True)
class Workspace:
    id: str
    root: str
    kind: str
    owner: str
    repo: str | None = None
    branch: str | None = None
    base_commit: str | None = None
    created: str = ""
    label: str = ""


class WorkspaceManager:
    def __init__(self, base_dir, snapshots: SnapshotStore | None = None):
        self.base = Path(os.path.abspath(base_dir))
        self.snapshots = snapshots or SnapshotStore(str(self.base / "snapshots"))
        self._lock = threading.RLock()
        self._items: dict[str, Workspace] = {}
        self._project: Workspace | None = None
        self._load()

    # ------------------------------------------------------------------ реестр
    @property
    def registry_path(self) -> Path:
        return self.base / "registry.json"

    def _load(self):
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for rec in data.get("workspaces", []):
            try:
                ws = Workspace(**rec)
            except TypeError:
                continue
            if ws.kind in ("worktree", "scratch") and os.path.isdir(ws.root):
                self._items[ws.id] = ws

    def _save(self):
        self.base.mkdir(parents=True, exist_ok=True)
        data = {"version": 1, "workspaces": [asdict(w) for w in self._items.values()]}
        safefile.write_text(self.registry_path, json.dumps(data, ensure_ascii=False, indent=1) + "\n", newline="\n")

    def _managed(self, path) -> bool:
        real = Path(os.path.realpath(path))
        base = Path(os.path.realpath(self.base))
        return base in real.parents

    # ------------------------------------------------------------------ области
    def set_project(self, root: str | None, owner: str = "user") -> Workspace | None:
        """Папка проекта пользователя (задаёт Code Studio)."""
        with self._lock:
            if not root:
                self._project = None
            else:
                root = os.path.abspath(root)
                self._project = Workspace(PROJECT_ID, root, "project", owner, repo=find_root(root), created=utc_now())
            return self._project

    def project(self) -> Workspace | None:
        return self._project

    def get(self, ws_id: str) -> Workspace:
        if ws_id == PROJECT_ID and self._project is not None:
            return self._project
        ws = self._items.get(ws_id)
        if ws is None:
            raise ContractError("not_found", f"рабочая область {ws_id!r} неизвестна")
        return ws

    def list(self, owner: str | None = None) -> list[Workspace]:
        items = ([self._project] if self._project else []) + list(self._items.values())
        return [w for w in items if owner is None or w.owner == owner]

    def create_worktree(self, repo: str, branch: str, base: str = "HEAD", owner: str = "user",
                        label: str = "", runner=None) -> Workspace:
        root = find_root(repo)
        if root is None:
            raise ContractError("invalid_params", f"не репозиторий Git: {repo}")
        ws_id = new_id()[:16]
        path = self.base / "wt" / ws_id
        path.parent.mkdir(parents=True, exist_ok=True)
        git = GitRepo(root, runner=runner)
        try:
            git.worktree_add(str(path), branch, base, run_hooks=False)
        except ValueError as e:
            raise ContractError("invalid_params", str(e)) from None
        commit = GitRepo(str(path), hooks=False, runner=runner).run("rev-parse", "HEAD").strip()
        ws = Workspace(ws_id, str(path), "worktree", owner, repo=root, branch=branch, base_commit=commit,
                       created=utc_now(), label=label)
        with self._lock:
            self._items[ws_id] = ws
            self._save()
        return ws

    def create_scratch(self, owner: str = "user", label: str = "") -> Workspace:
        ws_id = new_id()[:16]
        path = self.base / "scratch" / ws_id
        path.mkdir(parents=True)
        ws = Workspace(ws_id, str(path), "scratch", owner, created=utc_now(), label=label)
        with self._lock:
            self._items[ws_id] = ws
            self._save()
        return ws

    def resolve(self, ws_id: str, rel: str = ".") -> str:
        """Абсолютный путь внутри области; выход за её пределы — ``permission_denied``."""
        ws = self.get(ws_id)
        if rel in ("", "."):
            return ws.root
        return str(inside(Path(ws.root), rel))

    # ------------------------------------------------------------------ снимки
    def snapshot(self, ws_id: str, label: str = "") -> str:
        return self.snapshots.take(self.get(ws_id).root, label=label).id

    def changes(self, ws_id: str, snapshot_id: str) -> dict:
        ws = self.get(ws_id)
        return self.snapshots.changes(self.snapshots.load(ws.root, snapshot_id))

    def restore(self, ws_id: str, snapshot_id: str, paths: list[str] | None = None) -> list[str]:
        ws = self.get(ws_id)
        for p in paths or []:
            self.resolve(ws_id, p)   # только пути внутри области

        def remove(full):
            os.remove(full)
            return True
        return self.snapshots.restore(self.snapshots.load(ws.root, snapshot_id), paths, remove=remove)

    # ------------------------------------------------------------------ удаление
    def dispose(self, ws_id: str, runner=None) -> None:
        ws = self.get(ws_id)
        if ws.kind == "project":
            raise ContractError("permission_denied", "область проекта не удаляется")
        if not self._managed(ws.root) or safefile.is_link(ws.root):
            raise ContractError("permission_denied", "область вне управляемого каталога")
        # ссылки и точки соединения внутри области (их мог создать агент) снимаются, не заходя по ним:
        # иначе удаление области прошло бы по ним в основную копию или к данным пользователя
        if os.path.isdir(ws.root):
            safefile.remove_links_inside(ws.root)
        if ws.kind == "worktree" and ws.repo and os.path.isdir(ws.repo):
            try:
                GitRepo(ws.repo, runner=runner).worktree_remove(ws.root, force=True)
            except Exception:
                pass   # рабочая копия повреждена — удаляется как каталог, затем prune
        if os.path.isdir(ws.root) and not os.path.islink(ws.root):
            shutil.rmtree(ws.root, ignore_errors=True)
        if ws.kind == "worktree" and ws.repo and os.path.isdir(ws.repo):
            GitRepo(ws.repo, runner=runner).run("worktree", "prune", check=False)
        with self._lock:
            self._items.pop(ws_id, None)
            self._save()
