# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Черновики восстановления несохранённых документов (ТЗ S-15 §4, §6).

Документ, который нельзя сохранить автоматически (нет имени файла, сохранение требует
подтверждения или грозит потерей данных), записывается черновиком в каталог профиля:
``<root>/<сеанс>/<документ>.json``. Исходный файл пользователя не трогается.

* Каждый запущенный экземпляр программы — отдельный сеанс (каталог). При нормальном выходе каталог
  сеанса удаляется. Каталоги, владелец которых не работает (аварийное завершение), предлагаются для
  восстановления при следующем запуске. Жив ли владелец, решает вызывающий код (``is_alive``):
  оболочка держит в каталоге сеанса блокировку ``QLockFile``.
* Черновик записывается атомарно через ``core/safefile.py``; содержимое без изменений повторно не
  пишется.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import safefile

FORMAT = 1
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass
class Draft:
    session: str
    doc_id: str
    meta: dict
    content: str
    path: Path


class RecoveryStore:
    def __init__(self, root: Path, session: str | None = None):
        self.root = Path(root)
        self.session = session or f"{int(time.time())}-{uuid.uuid4().hex[:12]}"
        self.dir = self.root / self.session
        self._digests: dict[str, str] = {}

    @staticmethod
    def _check_id(doc_id: str) -> str:
        if not _ID.match(doc_id or ""):
            raise ValueError(f"недопустимый идентификатор черновика: {doc_id!r}")
        return doc_id

    def open(self) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        return self.dir

    # ------------------------------------------------------------ свой сеанс
    def write(self, doc_id: str, meta: dict, content: str) -> bool:
        """Записать черновик. False — содержимое не изменилось с прошлой записи (файл не трогается)."""
        self._check_id(doc_id)
        digest = hashlib.sha256(json.dumps(meta, sort_keys=True, ensure_ascii=False).encode("utf-8")
                                + b"\0" + content.encode("utf-8")).hexdigest()
        if self._digests.get(doc_id) == digest and (self.dir / f"{doc_id}.json").exists():
            return False
        self.open()
        data = {"format": FORMAT, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "meta": meta, "content": content}
        safefile.write_text(self.dir / f"{doc_id}.json", json.dumps(data, ensure_ascii=False), encoding="utf-8",
                            newline="\n")
        self._digests[doc_id] = digest
        return True

    def remove(self, doc_id: str) -> None:
        self._check_id(doc_id)
        self._digests.pop(doc_id, None)
        try:
            (self.dir / f"{doc_id}.json").unlink()
        except FileNotFoundError:
            pass

    def drafts_of_session(self) -> list[str]:
        return sorted(p.stem for p in self.dir.glob("*.json")) if self.dir.is_dir() else []

    def close(self) -> None:
        """Нормальный выход: черновики больше не нужны."""
        self._digests.clear()
        shutil.rmtree(self.dir, ignore_errors=True)

    # ------------------------------------------------------------ чужие (аварийные) сеансы
    def orphaned(self, is_alive) -> list[Draft]:
        """Черновики сеансов, владелец которых не работает. ``is_alive(session_dir) -> bool``."""
        out = []
        if not self.root.is_dir():
            return out
        for sdir in sorted(p for p in self.root.iterdir() if p.is_dir() and p.name != self.session):
            if is_alive(sdir):
                continue
            for f in sorted(sdir.glob("*.json")):
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if data.get("format") != FORMAT or not isinstance(data.get("content"), str):
                        continue
                    out.append(Draft(sdir.name, f.stem, dict(data.get("meta") or {}), data["content"], f))
                except (OSError, ValueError):
                    continue
        return out

    def discard_session(self, session: str) -> None:
        if session == self.session or "/" in session or "\\" in session or session in ("", ".", ".."):
            raise ValueError(f"нельзя удалить сеанс {session!r}")
        shutil.rmtree(self.root / session, ignore_errors=True)
