# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""dkpgraphics.io.atomic — атомарная запись файлов пользователя (контракт ``core/safefile`` DKP OS).

* временный файл с непредсказуемым именем — в каталоге цели (та же файловая система, замена атомарна);
* запись, ``fsync`` данных, затем замена цели; права прежнего файла сохраняются;
* цель — символическая ссылка или точка повторной обработки Windows (reparse point) — отказ, запись по
  ссылке не выполняется;
* при любой ошибке до замены прежний файл не меняется, временный файл удаляется.

Модуль не импортирует пакет DKP OS: Graphics Studio работает и в DKP OS, и отдельно.
"""
from __future__ import annotations

import os
import stat
import tempfile


class SaveError(OSError):
    """Запись отклонена или не выполнена; прежний файл не изменён."""


def is_link_or_reparse(path: str) -> bool:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def write_atomic(path: str, writer, *, overwrite: bool = True) -> str:
    """``writer(tmp_path)`` пишет содержимое во временный файл; затем он атомарно заменяет ``path``."""
    path = os.path.abspath(path)
    if is_link_or_reparse(path):
        raise SaveError(f"цель — ссылка или точка повторной обработки, запись отклонена: {path}")
    if not overwrite and os.path.exists(path):
        raise SaveError(f"файл уже существует: {path}")
    folder = os.path.dirname(path) or "."
    if not os.path.isdir(folder):
        raise SaveError(f"нет каталога: {folder}")
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".~dkpg-", suffix=".part")
    os.close(fd)
    try:
        writer(tmp)
        with open(tmp, "rb+") as f:
            os.fsync(f.fileno())
        if os.path.exists(path):
            try:
                os.chmod(tmp, stat.S_IMODE(os.stat(path).st_mode))
            except OSError:
                pass
        if is_link_or_reparse(path):        # подмена цели во время записи
            raise SaveError(f"цель стала ссылкой во время записи: {path}")
        os.replace(tmp, path)
        tmp = None
        if os.name != "nt":
            dfd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass
    return path


def write_bytes(path: str, data: bytes, *, overwrite: bool = True) -> str:
    def _w(tmp):
        with open(tmp, "wb") as f:
            f.write(data)
    return write_atomic(path, _w, overwrite=overwrite)
