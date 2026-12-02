# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Версия файла на диске, которую видел редактор (внешние изменения: ИИ-агент, другая программа).

``DiskVersion`` запоминает время изменения, размер и хэш содержимого файла после открытия и после
каждой записи программой. ``check()`` сообщает, изменился ли файл с тех пор:

* ``SAME`` — файл тот же (или только «тронут»: время другое, содержимое прежнее);
* ``CHANGED`` — содержимое изменено другой программой;
* ``MISSING`` — файл удалён или перемещён.

Хэш считается, только если изменились время или размер. Пользователь может оставить свою версию
поверх внешней (``acknowledge``): эта внешняя версия больше не считается конфликтом.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

SAME, CHANGED, MISSING = "same", "changed", "missing"
_MISSING_ACK = "<missing>"


@dataclass(frozen=True)
class Stamp:
    mtime_ns: int
    size: int
    digest: str = ""

    def same_stat(self, other: "Stamp") -> bool:
        return other is not None and self.mtime_ns == other.mtime_ns and self.size == other.size


def read_stamp(path, digest=True):
    """Отметка файла (``None`` — файла нет или он недоступен)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not digest:
        return Stamp(st.st_mtime_ns, st.st_size)
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return Stamp(st.st_mtime_ns, st.st_size, h.hexdigest())


class DiskVersion:
    def __init__(self, path=None):
        self.path = path
        self.known = None
        self.ack = None

    def remember(self, path=None):
        """Файл прочитан или записан программой: текущая версия на диске — «своя»."""
        if path:
            self.path = os.path.abspath(path)
        self.known = read_stamp(self.path) if self.path else None
        self.ack = None
        return self.known

    def check(self):
        if not self.path or self.known is None:
            return SAME
        cur = read_stamp(self.path, digest=False)
        if cur is None:
            return SAME if self.ack == _MISSING_ACK else MISSING
        if cur.same_stat(self.known):
            return SAME
        full = read_stamp(self.path)
        if full is None:
            return SAME if self.ack == _MISSING_ACK else MISSING
        if full.digest == self.known.digest:
            self.known = full   # время изменилось, содержимое нет
            return SAME
        if isinstance(self.ack, Stamp) and self.ack.digest == full.digest:
            return SAME
        return CHANGED

    def acknowledge(self):
        """Пользователь оставляет свою версию: текущая внешняя версия не считается конфликтом."""
        cur = read_stamp(self.path) if self.path else None
        self.ack = cur if cur is not None else _MISSING_ACK
