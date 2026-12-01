# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Безопасная атомарная запись (core/safefile.py, QA-001-001). Только искусственные файлы."""
import os
import sys
import threading
from pathlib import Path

import pytest

from dkpreadeditor.core import safefile

PKG = Path(__file__).resolve().parents[2] / "dkpreadeditor"


def symlink_or_skip(link: Path, target: Path):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError) as e:  # Windows без прав разработчика
        pytest.skip(f"PLATFORM: символические ссылки недоступны: {e}")


def leftovers(folder: Path):
    return [p.name for p in folder.iterdir() if p.name.endswith(safefile.TEMP_SUFFIX)]


def test_update_replaces_atomically_and_cleans_up(tmp_path):
    target = tmp_path / "doc.txt"
    target.write_bytes(b"old")
    safefile.write_bytes(target, b"new")
    assert target.read_bytes() == b"new" and leftovers(tmp_path) == []


def test_writer_failure_keeps_original_and_leaves_nothing(tmp_path):
    target = tmp_path / "doc.bin"
    target.write_bytes(b"ORIGINAL")

    def broken(tmp):
        Path(tmp).write_bytes(b"half")
        raise OSError("диск отключён")

    called = []
    with pytest.raises(OSError):
        safefile.write_atomic(target, broken, before_replace=lambda: called.append(1))
    assert target.read_bytes() == b"ORIGINAL" and leftovers(tmp_path) == [] and called == []


def test_predictable_old_temp_names_are_never_opened(tmp_path):
    """Файл или ссылка на месте прежнего предсказуемого имени не открывается и не удаляется."""
    target = tmp_path / "doc.txt"
    planted = tmp_path / "doc.txt.~tmp"
    planted.write_bytes(b"planted by someone else")
    safefile.write_text(target, "content")
    assert target.read_text() == "content"
    assert planted.read_bytes() == b"planted by someone else"   # чужой файл не тронут и не удалён


def test_planted_symlink_at_temp_name_does_not_redirect_write(tmp_path):
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"VICTIM")
    target = tmp_path / "doc.txt"
    symlink_or_skip(tmp_path / "doc.txt.~tmp", victim)
    safefile.write_text(target, "content")
    assert victim.read_bytes() == b"VICTIM"
    assert target.is_file() and not target.is_symlink()


def test_target_symlink_is_refused(tmp_path):
    real = tmp_path / "real.txt"
    real.write_bytes(b"REAL")
    link = tmp_path / "link.txt"
    symlink_or_skip(link, real)
    with pytest.raises(safefile.SafeWriteError):
        safefile.write_bytes(link, b"new")
    assert link.is_symlink() and real.read_bytes() == b"REAL" and leftovers(tmp_path) == []


def test_directory_target_is_refused(tmp_path):
    (tmp_path / "d").mkdir()
    with pytest.raises(safefile.SafeWriteError):
        safefile.write_bytes(tmp_path / "d", b"x")


def test_hard_link_other_name_keeps_old_content(tmp_path):
    """Замена создаёт новый файл: другое имя той же жёсткой ссылки сохраняет прежнее содержимое."""
    target = tmp_path / "doc.txt"
    target.write_bytes(b"old")
    other = tmp_path / "other-name.txt"
    os.link(target, other)
    safefile.write_bytes(target, b"new")
    assert target.read_bytes() == b"new" and other.read_bytes() == b"old"


def test_create_without_overwrite(tmp_path):
    target = tmp_path / "new.txt"
    safefile.write_bytes(target, b"first", overwrite=False)
    with pytest.raises(FileExistsError):
        safefile.write_bytes(target, b"second", overwrite=False)
    assert target.read_bytes() == b"first" and leftovers(tmp_path) == []


def test_create_without_overwrite_on_fs_without_hard_links(tmp_path, monkeypatch):
    def no_links(*a, **k):
        raise OSError("hard links are not supported")
    monkeypatch.setattr(os, "link", no_links)
    target = tmp_path / "new.txt"
    safefile.write_bytes(target, b"first", overwrite=False)
    with pytest.raises(FileExistsError):
        safefile.write_bytes(target, b"second", overwrite=False)
    assert target.read_bytes() == b"first" and leftovers(tmp_path) == []


def test_concurrent_writers_never_corrupt(tmp_path):
    target = tmp_path / "shared.txt"
    payloads = [bytes([65 + i]) * 200_000 for i in range(8)]
    errors = []

    def run(data):
        try:
            safefile.write_bytes(target, data)
        except PermissionError as e:  # Windows: замена одновременно с другой заменой может быть отклонена
            errors.append(e)

    threads = [threading.Thread(target=run, args=(p,)) for p in payloads]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert target.read_bytes() in payloads                     # целиком одна из версий, без смешения
    assert leftovers(tmp_path) == []
    if sys.platform != "win32":
        assert errors == []


@pytest.mark.skipif(sys.platform == "win32", reason="PLATFORM: права доступа POSIX")
def test_permissions_preserved_on_update(tmp_path):
    target = tmp_path / "doc.txt"
    target.write_bytes(b"old")
    os.chmod(target, 0o640)
    safefile.write_bytes(target, b"new")
    assert (target.stat().st_mode & 0o777) == 0o640


def test_no_predictable_temp_files_or_renames_outside_safefile():
    """Во всём пакете нет предсказуемых временных имён и прямых os.replace/os.rename вне safefile."""
    bad = []
    for py in PKG.rglob("*.py"):
        if py.name == "safefile.py":
            continue
        text = py.read_text(encoding="utf-8")
        for needle in ('+ ".~tmp"', '+ ".~sig"', "os.replace(", "os.rename("):
            if needle in text:
                bad.append(f"{py.relative_to(PKG).as_posix()}: {needle}")
    assert bad == [], bad
