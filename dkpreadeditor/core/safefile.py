# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Безопасная атомарная запись файлов для всей платформы (QA-001-001; DKP-DEV-001.18).

Прежняя схема ``<цель>.~tmp`` → ``os.replace`` была небезопасна: предсказуемое имя временного файла
позволяло заранее подложить на его место символическую ссылку, и запись уходила в чужой файл.

Правила этого модуля:
1. Временное содержимое пишется в **собственный каталог** со случайным именем, созданный
   эксклюзивно (``tempfile.mkdtemp``: имя непредсказуемо, каталог создаётся заново, на POSIX — права
   0700) **в той же папке, что и цель**, — значит, в той же файловой системе, и замена атомарна.
   Заранее существующие файлы и ссылки с «похожими» именами никогда не открываются.
2. Цель, которая сама является символической ссылкой, не записывается: ``SafeWriteError``.
   Запись не уходит по ссылке, а ссылка не подменяется обычным файлом незаметно.
3. Обновление существующего файла (``overwrite=True``) — ``os.replace``: атомарно; при сбое
   прежний файл не меняется. Права доступа прежнего файла сохраняются. Жёсткие ссылки: замена
   создаёт новый файл; другие имена прежнего файла сохраняют **прежнее** содержимое (не портятся).
4. Создание нового файла без перезаписи (``overwrite=False``) — ``os.link``: атомарно и без
   перезаписи; если цель уже есть — ``FileExistsError``. На файловых системах без жёстких ссылок —
   эксклюзивное создание ``O_CREAT|O_EXCL`` и копирование (без перезаписи, но не атомарно).
5. Удаляется только собственный временный каталог текущей операции.
6. ``before_replace`` вызывается после успешной записи и до замены — например, закрыть документ,
   который держит цель открытой (Windows не заменяет открытые файлы).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import errno
import os
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Callable

TEMP_SUFFIX = ".~tmp"  # окончание имени временного КАТАЛОГА (по нему тесты ищут остатки)
_O_BINARY = getattr(os, "O_BINARY", 0)
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _default_mode() -> int:
    if os.name == "nt":
        return 0o666
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


_NEW_FILE_MODE = _default_mode()


class SafeWriteError(OSError):
    """Запись отклонена правилами безопасности (цель — символическая ссылка, каталог и т.п.)."""


def check_target(path) -> Path:
    """Абсолютный путь цели; отказ, если цель — символическая ссылка или каталог."""
    path = Path(os.path.abspath(path))
    if path.is_symlink():
        raise SafeWriteError(errno.ELOOP, "цель записи — символическая ссылка; запись отклонена", str(path))
    if path.exists() and not path.is_file():
        raise SafeWriteError(errno.EISDIR, "цель записи не является обычным файлом", str(path))
    if not path.parent.is_dir():
        raise FileNotFoundError(errno.ENOENT, "нет папки для записи", str(path.parent))
    return path


def _fsync(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | _O_BINARY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _copy_exclusive(src: Path, dst: Path) -> None:
    """Создать dst эксклюзивно (без перезаписи) и скопировать содержимое src."""
    fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY | _O_NOFOLLOW, _NEW_FILE_MODE)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as inp:
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        try:
            os.remove(dst)  # файл создан этой операцией — удаляем только его
        except OSError:
            pass
        raise


def write_atomic(path, writer: Callable[[str], object], *, overwrite: bool = True,
                 before_replace: Callable[[], object] | None = None) -> Path:
    """Записать файл через ``writer(tmp_path)`` и атомарно поставить его на место ``path``.

    ``writer`` получает путь к новому файлу внутри собственного временного каталога и должен
    полностью записать туда содержимое (библиотеки, умеющие сохранять только по пути: PyMuPDF,
    python-docx, zipfile, …). Возвращает абсолютный путь цели.
    """
    target = check_target(path)
    workdir = Path(tempfile.mkdtemp(prefix=f".{target.name}.", suffix=TEMP_SUFFIX, dir=target.parent))
    try:
        tmp = workdir / ("content" + target.suffix)  # расширение сохраняется: некоторые писатели смотрят на него
        writer(str(tmp))
        if tmp.is_symlink() or not tmp.is_file():
            raise SafeWriteError(errno.EINVAL, "писатель не создал обычный файл", str(tmp))
        _fsync(tmp)
        if overwrite:
            if target.exists():
                try:
                    os.chmod(tmp, stat.S_IMODE(target.stat().st_mode))
                except OSError:
                    pass
            else:
                os.chmod(tmp, _NEW_FILE_MODE)
            if before_replace is not None:
                before_replace()
            check_target(target)  # цель могли подменить ссылкой, пока шла запись
            os.replace(tmp, target)
        else:
            os.chmod(tmp, _NEW_FILE_MODE)
            if before_replace is not None:
                before_replace()
            try:
                os.link(tmp, target)  # атомарно и без перезаписи: FileExistsError, если цель уже есть
            except FileExistsError:
                raise
            except OSError:
                _copy_exclusive(tmp, target)  # ФС без жёстких ссылок
        return target
    finally:
        shutil.rmtree(workdir, ignore_errors=True)  # только собственный каталог этой операции


def write_bytes(path, data: bytes, **kw) -> Path:
    def w(tmp):
        with open(tmp, "xb") as f:
            f.write(data)
    return write_atomic(path, w, **kw)


def write_text(path, text: str, encoding: str = "utf-8", newline: str | None = None, **kw) -> Path:
    """Текст: ``newline=None`` — переводы строк платформы (как ``open(path, "w")``), ``"\\n"`` — без
    преобразования."""
    def w(tmp):
        with open(tmp, "x", encoding=encoding, newline=newline) as f:
            f.write(text)
    return write_atomic(path, w, **kw)


def is_link(path) -> bool:
    """Символическая ссылка или точка соединения Windows (junction)."""
    p = os.fspath(path)
    if os.path.islink(p):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(p))


def move_dir(src, dst) -> None:
    """Переместить каталог в пределах одного тома одним переименованием (восстановление данных из копии).

    ``src`` — каталог, не ссылка; ``dst`` не существует (ничего не перезаписывается). При ошибке ОС ничего
    не меняется — вызывающий откатывает уже выполненные перемещения."""
    s, d = os.fspath(src), os.fspath(dst)
    if is_link(s) or not os.path.isdir(s):
        raise NotADirectoryError(s)
    if os.path.lexists(d):
        raise FileExistsError(d)
    os.rename(s, d)


def remove_links_inside(root) -> int:
    """Удалить все символические ссылки и точки соединения внутри ``root``, **не заходя по ним**.

    Вызывается перед удалением каталога внешними программами: ``git worktree remove --force`` проходит
    по точке соединения и удаляет содержимое её цели (S-23 §4, анализ угроз 2J). Цели ссылок не меняются.
    Возвращает число удалённых ссылок."""
    n = 0
    root = os.fspath(root)
    if is_link(root):
        return 0   # сам корень — ссылка: его удаляет вызывающий как ссылку, внутрь не заходим
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        for name in list(dirnames):
            full = os.path.join(dirpath, name)
            if is_link(full):
                try:
                    os.rmdir(full)          # ссылка на каталог и точка соединения удаляются без цели
                except OSError:
                    os.unlink(full)
                dirnames.remove(name)
                n += 1
        for name in filenames:
            full = os.path.join(dirpath, name)
            if is_link(full):
                os.unlink(full)
                n += 1
    return n
