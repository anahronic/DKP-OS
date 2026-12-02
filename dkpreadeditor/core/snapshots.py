# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Снимки рабочей папки: откат изменений ИИ-агента независимо от Git.

Перед каждым ходом агента DKP OS делает снимок папки проекта. Хранилище адресуется по содержимому
(SHA-256): одинаковые файлы хранятся один раз, а индекс (время изменения и размер) позволяет не
перечитывать неизменённые файлы. Поэтому повторный снимок дешёв: читаются только изменённые файлы.

* ``take`` — снимок (манифест: относительный путь → хэш, размер, время);
* ``changes`` — что изменилось с момента снимка (изменено, добавлено, удалено);
* ``restore`` — вернуть файлы к снимку: изменённые и удалённые восстанавливаются атомарной записью
  (``core/safefile``), добавленные после снимка удаляются переданной функцией (интерфейс — в корзину).

Не входят в снимок: служебные каталоги (``.git``, окружения, кэши, ``node_modules``), вложенные
репозитории и рабочие деревья Git (каталог с ``.git``), файлы больше ``max_file`` (перечисляются в
``skipped``). Модуль не импортирует Qt.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field

from . import safefile

SKIP_DIRS = {"__pycache__", ".git", ".hg", ".svn", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache",
             ".tox", ".venv", "venv", ".idea", ".vs", ".dkp-profile", ".stable"}
SKIP_FILES = {".dkp-history.sqlite", ".dkp-history.sqlite-journal"}
MAX_FILE = 20 * 1024 * 1024
KEEP = 60   # снимков на папку (старые удаляются, их блоки — если больше нигде не нужны)


@dataclass
class Snapshot:
    id: str
    workspace: str
    created: float
    label: str = ""
    files: dict = field(default_factory=dict)     # rel -> [hash, size, mtime_ns]
    skipped: list = field(default_factory=list)   # rel файлов, не вошедших в снимок
    new_bytes: int = 0                            # записано в хранилище этим снимком


def _key(path):
    return os.path.normcase(os.path.abspath(path))


def _rel(root, path):
    return os.path.relpath(path, root).replace("\\", "/")


def walk(workspace, max_file=MAX_FILE):
    """(rel, абсолютный путь, stat) файлов папки по правилам снимка; список пропущенных больших файлов."""
    root = os.path.abspath(workspace)
    files, skipped = [], []
    for d, dirs, names in os.walk(root):
        keep = []
        for x in dirs:
            p = os.path.join(d, x)
            if x in SKIP_DIRS or os.path.islink(p) or os.path.exists(os.path.join(p, ".git")):
                continue
            keep.append(x)
        dirs[:] = sorted(keep)
        for name in sorted(names):
            if name in SKIP_FILES:
                continue
            p = os.path.join(d, name)
            try:
                st = os.stat(p, follow_symlinks=False)
            except OSError:
                continue
            if not os.path.isfile(p) or os.path.islink(p):
                continue
            rel = _rel(root, p)
            if st.st_size > max_file:
                skipped.append(rel)
                continue
            files.append((rel, p, st))
    return files, skipped


class SnapshotStore:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.blobs = os.path.join(self.root, "blobs")

    # ------------------------------------------------------------------ места хранения
    def _ws_dir(self, workspace):
        h = hashlib.sha256(_key(workspace).encode("utf-8")).hexdigest()[:16]
        return os.path.join(self.root, "ws", h)

    def _blob_path(self, digest):
        return os.path.join(self.blobs, digest[:2], digest)

    def _read_json(self, path, default):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _write_json(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        safefile.write_text(path, json.dumps(data, ensure_ascii=False), newline="\n")

    def _store_blob(self, path):
        with open(path, "rb") as f:
            data = f.read()
        digest = hashlib.sha256(data).hexdigest()
        bp = self._blob_path(digest)
        written = 0
        if not os.path.exists(bp):
            os.makedirs(os.path.dirname(bp), exist_ok=True)
            try:
                safefile.write_bytes(bp, data, overwrite=False)
                written = len(data)
            except FileExistsError:
                pass
        return digest, written

    def blob(self, digest):
        with open(self._blob_path(digest), "rb") as f:
            return f.read()

    # ------------------------------------------------------------------ снимки
    def _new_id(self, workspace):
        """Идентификатор, который упорядочивает снимки по времени (и внутри одной секунды)."""
        ns = time.time_ns()
        last = self.list(workspace)
        sid = time.strftime("%Y%m%d-%H%M%S", time.localtime(ns / 1e9)) + f"-{ns % 1_000_000_000:09d}"
        if last and sid <= last[-1]:
            sid = last[-1][:-9] + f"{int(last[-1][-9:]) + 1:09d}"   # часы не убывают в списке снимков
        return sid

    def take(self, workspace, label="", max_file=MAX_FILE):
        ws = os.path.abspath(workspace)
        wdir = self._ws_dir(ws)
        index_path = os.path.join(wdir, "index.json")
        index = self._read_json(index_path, {})
        files, skipped = walk(ws, max_file)
        snap = Snapshot(id=self._new_id(ws), workspace=ws, created=time.time(), label=label, skipped=skipped)
        new_index = {}
        recent = time.time_ns() - 2_000_000_000   # файл, изменённый только что, перечитывается всегда
        for rel, path, st in files:
            old = index.get(rel)
            if (old and old[1] == st.st_size and old[2] == st.st_mtime_ns and st.st_mtime_ns < recent
                    and os.path.exists(self._blob_path(old[0]))):
                digest = old[0]
            else:
                try:
                    digest, written = self._store_blob(path)
                except OSError:
                    snap.skipped.append(rel)
                    continue
                snap.new_bytes += written
            entry = [digest, st.st_size, st.st_mtime_ns]
            snap.files[rel] = entry
            new_index[rel] = entry
        self._write_json(index_path, new_index)
        self._write_json(os.path.join(wdir, "snapshots", snap.id + ".json"),
                         {"id": snap.id, "workspace": ws, "created": snap.created, "label": label,
                          "files": snap.files, "skipped": snap.skipped})
        self.prune(ws)
        return snap

    def load(self, workspace, snap_id):
        data = self._read_json(os.path.join(self._ws_dir(workspace), "snapshots", snap_id + ".json"), None)
        if data is None:
            raise KeyError(snap_id)
        return Snapshot(id=data["id"], workspace=data["workspace"], created=data["created"],
                        label=data.get("label", ""), files=data["files"], skipped=data.get("skipped", []))

    def list(self, workspace):
        d = os.path.join(self._ws_dir(workspace), "snapshots")
        try:
            names = sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json"))
        except OSError:
            return []
        return names

    def prune(self, workspace, keep=KEEP):
        """Оставить последние ``keep`` снимков папки; блоки, на которые никто не ссылается, удалить."""
        ids = self.list(workspace)
        if len(ids) <= keep:
            return 0
        d = os.path.join(self._ws_dir(workspace), "snapshots")
        for sid in ids[:-keep]:
            try:
                os.remove(os.path.join(d, sid + ".json"))
            except OSError:
                pass
        return self.collect_garbage()

    def collect_garbage(self):
        used = set()
        wsroot = os.path.join(self.root, "ws")
        for w in (os.listdir(wsroot) if os.path.isdir(wsroot) else []):
            sd = os.path.join(wsroot, w, "snapshots")
            for n in (os.listdir(sd) if os.path.isdir(sd) else []):
                data = self._read_json(os.path.join(sd, n), {})
                used.update(v[0] for v in (data.get("files") or {}).values())
            idx = self._read_json(os.path.join(wsroot, w, "index.json"), {})
            used.update(v[0] for v in idx.values())
        removed = 0
        for sub in (os.listdir(self.blobs) if os.path.isdir(self.blobs) else []):
            sd = os.path.join(self.blobs, sub)
            for digest in os.listdir(sd):
                if digest not in used:
                    try:
                        os.remove(os.path.join(sd, digest))
                        removed += 1
                    except OSError:
                        pass
        return removed

    # ------------------------------------------------------------------ сравнение и откат
    def changes(self, snap: Snapshot):
        """{"modified": [...], "added": [...], "deleted": [...]} — относительные пути с момента снимка."""
        files, _skipped = walk(snap.workspace)
        now = {rel: (path, st) for rel, path, st in files}
        modified, added = [], []
        for rel, (path, st) in now.items():
            old = snap.files.get(rel)
            if old is None:
                if rel not in snap.skipped:
                    added.append(rel)
                continue
            if old[1] == st.st_size and old[2] == st.st_mtime_ns:
                continue
            try:
                with open(path, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                continue
            if digest != old[0]:
                modified.append(rel)
        deleted = [rel for rel in snap.files if rel not in now]
        return {"modified": sorted(modified), "added": sorted(added), "deleted": sorted(deleted)}

    def original(self, snap: Snapshot, rel):
        """Байты файла в снимке или None, если его в снимке не было."""
        entry = snap.files.get(rel.replace("\\", "/"))
        return self.blob(entry[0]) if entry else None

    def restore(self, snap: Snapshot, rels=None, remove=None):
        """Вернуть файлы к снимку. ``rels`` — только эти пути (по умолчанию все изменения).
        ``remove(path)`` удаляет файлы, появившиеся после снимка. Возвращает список восстановленных."""
        ch = self.changes(snap)
        wanted = None if rels is None else {r.replace("\\", "/") for r in rels}
        done = []
        for rel in ch["modified"] + ch["deleted"]:
            if wanted is not None and rel not in wanted:
                continue
            path = os.path.join(snap.workspace, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            safefile.write_bytes(path, self.blob(snap.files[rel][0]))
            done.append(rel)
        for rel in ch["added"]:
            if wanted is not None and rel not in wanted:
                continue
            if remove is not None and remove(os.path.join(snap.workspace, rel)):
                done.append(rel)
        return done
