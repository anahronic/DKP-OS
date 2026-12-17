# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Снимки рабочей папки: откат изменений агента без Git (решение координатора, раздел 2)."""
import os

from dkpreadeditor.core.snapshots import SnapshotStore, walk


def make(tmp_path):
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "a.py").write_bytes("a = 1\n".encode())
    (ws / "notes.txt").write_bytes("notes\n".encode())
    (ws / ".git").mkdir()
    (ws / ".git" / "HEAD").write_bytes("ref".encode())
    (ws / ".venv" / "lib").mkdir(parents=True)
    (ws / ".venv" / "lib" / "x.py").write_bytes("venv".encode())
    (ws / "nested").mkdir()
    (ws / "nested" / ".git").write_bytes("gitdir: elsewhere".encode())   # вложенное рабочее дерево
    (ws / "nested" / "inner.txt").write_bytes("inner".encode())
    return ws, SnapshotStore(str(tmp_path / "store"))


def test_walk_skips_service_and_nested_repos(tmp_path):
    ws, _ = make(tmp_path)
    (ws / "big.bin").write_bytes(b"x" * 2000)
    files, skipped = walk(str(ws), max_file=1000)
    rels = sorted(r for r, _p, _s in files)
    assert rels == ["notes.txt", "src/a.py"]
    assert skipped == ["big.bin"]


def test_take_changes_restore(tmp_path):
    ws, store = make(tmp_path)
    snap = store.take(str(ws), label="before")
    assert set(snap.files) == {"notes.txt", "src/a.py"} and snap.new_bytes > 0
    (ws / "src" / "a.py").write_bytes("a = 2\n".encode())
    (ws / "notes.txt").unlink()
    (ws / "src" / "new.py").write_bytes("new\n".encode())
    (ws / ".venv" / "lib" / "x.py").write_bytes("changed venv".encode())   # не отслеживается
    ch = store.changes(snap)
    assert ch == {"modified": ["src/a.py"], "added": ["src/new.py"], "deleted": ["notes.txt"]}
    assert store.original(snap, "src/a.py") == b"a = 1\n"
    removed = []
    done = store.restore(snap, remove=lambda p: removed.append(p) or os.remove(p) or True)
    assert sorted(done) == ["notes.txt", "src/a.py", "src/new.py"]
    assert (ws / "src" / "a.py").read_text(encoding="utf-8") == "a = 1\n"
    assert (ws / "notes.txt").exists() and not (ws / "src" / "new.py").exists()
    assert store.changes(snap) == {"modified": [], "added": [], "deleted": []}


def test_restore_selected_paths_only(tmp_path):
    ws, store = make(tmp_path)
    snap = store.take(str(ws))
    (ws / "src" / "a.py").write_bytes("changed".encode())
    (ws / "notes.txt").write_bytes("changed too".encode())
    assert store.restore(snap, rels=["notes.txt"]) == ["notes.txt"]
    assert (ws / "src" / "a.py").read_bytes() == b"changed"


def test_second_snapshot_reuses_blobs(tmp_path):
    ws, store = make(tmp_path)
    first = store.take(str(ws))
    old = os.path.getmtime(ws / "notes.txt") - 10
    for p in (ws / "notes.txt", ws / "src" / "a.py"):
        os.utime(p, (old, old))          # «старые» файлы: индексу можно доверять
    store.take(str(ws))
    second = store.take(str(ws))
    assert second.new_bytes == 0 and second.files.keys() == first.files.keys()
    (ws / "notes.txt").write_bytes("other".encode())
    third = store.take(str(ws))
    assert third.new_bytes == len(b"other")
    assert store.list(str(ws))[-1] == third.id and store.load(str(ws), third.id).files == third.files


def test_prune_and_garbage_collection(tmp_path):
    ws, store = make(tmp_path)
    for k in range(4):
        (ws / "notes.txt").write_bytes(f"v{k}".encode())
        store.take(str(ws))
    assert len(store.list(str(ws))) == 4
    store.prune(str(ws), keep=1)
    assert len(store.list(str(ws))) == 1
    blobs = [f for d in os.listdir(store.blobs) for f in os.listdir(os.path.join(store.blobs, d))]
    assert len(blobs) == 2   # последняя версия notes.txt и a.py


def test_tracker_uses_snapshot_without_git(tmp_path):
    from dkpreadeditor.agents.changes import NEW_FILE, ChangeTracker
    ws, store = make(tmp_path)
    t = ChangeTracker(str(ws), store=store)
    assert t.start() and t.baseline is not None and t.git_base is None or t.baseline is not None
    (ws / "src" / "a.py").write_bytes("agent edit\n".encode())
    (ws / "created.txt").write_bytes("by agent".encode())
    files = sorted(os.path.basename(p) for p in t.files())
    assert files == ["a.py", "created.txt"]
    # путь другого регистра букв (Windows) — тот же файл, а не «новый»
    upper = os.path.join(str(ws), "SRC", "A.PY") if os.name == "nt" else os.path.join(str(ws), "src", "a.py")
    assert t.original(upper) == b"a = 1\n"
    assert t.original(str(ws / "created.txt")) is NEW_FILE
    assert t.original(str(ws / "nested" / "inner.txt")) is not NEW_FILE   # вложенный репозиторий не «новый»
    assert t.revert(str(ws / "src" / "a.py"))
    assert (ws / "src" / "a.py").read_text(encoding="utf-8") == "a = 1\n"
