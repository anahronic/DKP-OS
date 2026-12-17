# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Аудит R1-6: DKP OS читает и пишет в каталоге модуля только по путям внутри него и не переходит по ссылкам,
точкам соединения и иным точкам повторного анализа, которые модуль в песочнице мог там создать
(``safefile.path_inside`` / ``open_inside`` / ``create_inside``)."""
import os
import sys

import pytest

from dkpreadeditor.core import safefile
from dkpreadeditor.core.safefile import SafeWriteError


def _link_dir(target, link):
    """Ссылка на каталог, которую может создать и модуль: точка соединения (Windows), символическая ссылка (POSIX)."""
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(str(target), str(link), target_is_directory=True)


def _unlink_dir(link):
    try:
        os.rmdir(link)            # точка соединения удаляется без цели
    except OSError:
        os.unlink(link)


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "state"
    r.mkdir()
    (r / "exports").mkdir()
    (r / "exports" / "mix.wav").write_bytes(b"RIFF mix")
    out = tmp_path / "outside"
    out.mkdir()
    (out / "secret.txt").write_bytes(b"PRIVATE KEY")
    return r


def test_paths_inside_the_root_only(root, tmp_path):
    assert safefile.path_inside(root, "exports/mix.wav") == root / "exports" / "mix.wav"
    assert safefile.path_inside(root, str(root / "exports" / "mix.wav")) == root / "exports" / "mix.wav"
    for bad in (str(tmp_path / "outside" / "secret.txt"), "../outside/secret.txt", "exports/../../outside/secret.txt",
                ".", ""):
        with pytest.raises(SafeWriteError):
            safefile.path_inside(root, bad)


def test_a_link_inside_the_root_is_never_followed(root, tmp_path):
    _link_dir(tmp_path / "outside", root / "j")
    try:
        assert os.path.isfile(root / "j" / "secret.txt")          # the link works for anyone who follows it
        with pytest.raises(SafeWriteError):
            safefile.path_inside(root, "j/secret.txt")
        with pytest.raises(SafeWriteError):
            safefile.open_inside(root, "j/secret.txt")
        with pytest.raises(SafeWriteError):
            safefile.open_inside(root, str(root / "j" / "secret.txt"))
    finally:
        _unlink_dir(root / "j")


@pytest.mark.skipif(sys.platform == "win32", reason="PLATFORM: symbolic links need developer rights on Windows")
def test_a_symbolic_link_to_a_file_is_never_followed(root, tmp_path):
    os.symlink(tmp_path / "outside" / "secret.txt", root / "exports" / "mix2.wav")
    with pytest.raises(OSError):
        safefile.open_inside(root, "exports/mix2.wav")


def test_open_inside_reads_one_regular_file(root, tmp_path):
    with safefile.open_inside(root, "exports/mix.wav") as f:
        assert f.read() == b"RIFF mix"
    with pytest.raises(OSError):
        safefile.open_inside(root, "exports")                      # a folder
    with pytest.raises(FileNotFoundError):
        safefile.open_inside(root, "exports/none.wav")
    # a hard link: the same file under two names (one of them could be outside the root)
    os.link(tmp_path / "outside" / "secret.txt", root / "exports" / "hard.wav")
    with pytest.raises(SafeWriteError):
        safefile.open_inside(root, "exports/hard.wav")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="PLATFORM: named pipes in the file system are POSIX")
def test_open_inside_does_not_hang_on_a_named_pipe(root):
    os.mkfifo(root / "exports" / "pipe.wav")
    with pytest.raises(SafeWriteError):
        safefile.open_inside(root, "exports/pipe.wav")


def test_create_inside_makes_a_new_file_and_folders(root):
    p = safefile.create_inside(root, "inbox", "a.wav", lambda f: f.write(b"data"))
    assert p == root / "inbox" / "a.wav" and p.read_bytes() == b"data"
    with pytest.raises(FileExistsError):
        safefile.create_inside(root, "inbox", "a.wav", lambda f: f.write(b"other"))
    assert p.read_bytes() == b"data"
    q = safefile.create_inside(root, None, "top.bin", lambda f: f.write(b"x"))
    assert q.read_bytes() == b"x"


def test_create_inside_refuses_a_linked_folder_and_bad_names(root, tmp_path):
    _link_dir(tmp_path / "outside", root / "inbox")
    try:
        with pytest.raises(OSError):
            safefile.create_inside(root, "inbox", "a.wav", lambda f: f.write(b"data"))
        assert sorted(os.listdir(tmp_path / "outside")) == ["secret.txt"]       # nothing written through the link
    finally:
        _unlink_dir(root / "inbox")
    for name in ("", ".", "..", "a/b", "a\\b", "a.wav:stream", "a\0b"):
        with pytest.raises(SafeWriteError):
            safefile.create_inside(root, "inbox", name, lambda f: f.write(b"x"))
    for rel in ("..", "../outside", str(tmp_path / "outside")):
        with pytest.raises(SafeWriteError):
            safefile.create_inside(root, rel, "a.wav", lambda f: f.write(b"x"))
    assert sorted(os.listdir(tmp_path / "outside")) == ["secret.txt"]


def test_create_inside_removes_its_file_when_writing_fails(root):
    def boom(f):
        f.write(b"half")
        raise RuntimeError("disk full")
    with pytest.raises(RuntimeError):
        safefile.create_inside(root, "inbox", "b.wav", boom)
    assert not (root / "inbox" / "b.wav").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="PLATFORM: the check-after-open path is the Windows one")
def test_a_folder_swapped_for_a_junction_while_opening_is_detected(root, tmp_path, monkeypatch):
    real_open = os.open
    swapped = []

    def racing_open(path, flags, *a, **k):
        if not swapped and str(path).endswith("mix.wav"):
            swapped.append(1)
            os.rename(root / "exports", root / "exports.old")
            _link_dir(tmp_path / "outside", root / "exports")
            (tmp_path / "outside" / "mix.wav").write_bytes(b"outside file")
        return real_open(path, flags, *a, **k)
    monkeypatch.setattr(safefile.os, "open", racing_open)
    try:
        with pytest.raises(SafeWriteError):
            safefile.open_inside(root, "exports/mix.wav")
    finally:
        monkeypatch.undo()
        _unlink_dir(root / "exports")
