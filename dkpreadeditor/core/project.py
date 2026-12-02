# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Версионированная модель ресурсов и манифест проекта DKP (DKP-DEV-001.16, ТЗ §17–§18).

Минимальная модель, на которую опираются будущие студии. Спецификация формата — docs/PROJECT_FORMAT.md.

* **Проект** — именованный набор ресурсов с корневым каталогом. Манифест — ``dkp-project.json``.
* **Ресурс** — стабильный ``id`` (UUID), путь (относительный внутри корня), распознанный формат,
  SHA-256 содержимого на момент добавления, метаданные. Исходные файлы **не преобразуются и не
  копируются** — проект хранит ссылки (ТЗ §18: «не требуй обязательного преобразования»).
* **Связи** — типизированные ссылки между ресурсами (``uses``, ``derived_from``, ``embeds``…). Основа
  межмодульных ссылок: видео использует изображение и звук, изменение источника обнаруживается.
* **Версия схемы** — ``schema_version``; более старые манифесты обновляются цепочкой ``MIGRATIONS``;
  манифест более новой версии не открывается (без потери данных).
* **Целостность** — ``integrity`` = SHA-256 канонического JSON содержимого; повреждение или ручная
  правка обнаруживаются при загрузке. Для актуальной схемы поле обязательно (QA-001-003); манифесты
  старых схем загружаются через миграцию и при сохранении получают ``integrity``. SHA-256 — контроль
  **целостности**, а не подлинности: кто может изменить манифест, может и пересчитать хеш.
  ``changed_resources()`` сообщает об изменённых и пропавших файлах.
* **Проверка структуры** — версия схемы, поля ресурсов и связей, уникальность ``id``, ссылки связей на
  существующие ресурсы, относительные пути без выхода из корня. Ошибка — ``ProjectError``.
* **Атомарная запись** — временный файл и замена.

Модуль не импортирует Qt.
"""
from __future__ import annotations

import copy
import datetime
import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import safefile

SCHEMA_VERSION = 1
MANIFEST_NAME = "dkp-project.json"
LINK_KINDS = {"uses", "derived_from", "embeds", "references", "exports_to"}


class ProjectError(Exception):
    pass


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def file_sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Resource:
    id: str
    path: str                  # относительный к корню проекта (с «/») или абсолютный — вне корня
    format: str | None = None
    title: str = ""
    sha256: str | None = None
    meta: dict = field(default_factory=dict)
    added: str = field(default_factory=_now)

    def to_dict(self):
        return {"id": self.id, "path": self.path, "format": self.format, "title": self.title, "sha256": self.sha256,
                "meta": self.meta, "added": self.added}


@dataclass(frozen=True)
class Link:
    source: str
    target: str
    kind: str

    def to_dict(self):
        return {"source": self.source, "target": self.target, "kind": self.kind}


# ------------------------------------------------------------------ миграции схемы
def _migrate_0_to_1(d: dict) -> dict:
    """Схема 0 (черновая): ресурсы — список путей, без id и связей."""
    out = {"schema_version": 1, "name": d.get("name", ""), "created": d.get("created", _now()),
           "resources": [], "links": [], "settings": d.get("settings", {})}
    for p in d.get("files", []):
        out["resources"].append({"id": str(uuid.uuid4()), "path": p, "format": None, "title": Path(p).name,
                                 "sha256": None, "meta": {}, "added": out["created"]})
    return out


MIGRATIONS = {0: _migrate_0_to_1}


def schema_version_of(d) -> int:
    if not isinstance(d, dict):
        raise ProjectError("манифест должен быть объектом JSON")
    v = d.get("schema_version", 0)
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ProjectError(f"недопустимая версия схемы: {v!r}")
    return v


def migrate(d: dict) -> dict:
    v = schema_version_of(d)
    if v > SCHEMA_VERSION:
        raise ProjectError(f"манифест создан более новой версией DKP OS (схема {v} > {SCHEMA_VERSION})")
    d = copy.deepcopy(d)
    while v < SCHEMA_VERSION:
        if v not in MIGRATIONS:
            raise ProjectError(f"нет миграции со схемы {v}")
        d = MIGRATIONS[v](d)
        v = d["schema_version"]
    return d


def _content_digest(d: dict) -> str:
    body = {k: v for k, v in d.items() if k != "integrity"}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


_HEX64 = set("0123456789abcdef")


def verify_integrity_of(d: dict) -> None:
    """Обязательная проверка целостности манифеста актуальной схемы (QA-001-003)."""
    integ = d.get("integrity")
    if integ is None:
        raise ProjectError("в манифесте нет поля integrity (контрольная сумма обязательна для актуальной схемы)")
    if not isinstance(integ, dict) or set(integ) != {"algorithm", "digest"}:
        raise ProjectError("поле integrity имеет неверную структуру (нужно {algorithm, digest})")
    if integ["algorithm"] != "sha256":
        raise ProjectError(f"неподдерживаемый алгоритм контроля целостности: {integ['algorithm']!r}")
    digest = integ["digest"]
    if not isinstance(digest, str) or len(digest) != 64 or not set(digest) <= _HEX64:
        raise ProjectError("контрольная сумма integrity.digest имеет неверный формат")
    if digest != _content_digest(d):
        raise ProjectError("контроль целостности манифеста не пройден (файл повреждён или изменён вручную)")


def _check_structure(d: dict) -> None:
    """Типы полей, уникальность id, связи на существующие ресурсы, пути без выхода из корня."""
    if not isinstance(d.get("name", ""), str) or not isinstance(d.get("settings", {}), dict):
        raise ProjectError("поля name/settings имеют неверный тип")
    resources, links = d.get("resources", []), d.get("links", [])
    if not isinstance(resources, list) or not isinstance(links, list):
        raise ProjectError("resources и links должны быть списками")
    ids = set()
    for r in resources:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not isinstance(r.get("path"), str):
            raise ProjectError("ресурс должен содержать строковые id и path")
        if r["id"] in ids:
            raise ProjectError(f"повторяющийся id ресурса: {r['id']}")
        ids.add(r["id"])
        p = Path(r["path"])
        if not p.is_absolute() and (".." in p.parts or r["path"].startswith(("/", "\\"))):
            raise ProjectError(f"относительный путь ресурса выходит из корня проекта: {r['path']}")
        if not isinstance(r.get("meta", {}), dict):
            raise ProjectError(f"meta ресурса {r['id']} должно быть объектом")
    for l in links:
        if not isinstance(l, dict) or not all(isinstance(l.get(k), str) for k in ("source", "target", "kind")):
            raise ProjectError("связь должна содержать строковые source, target, kind")
        if l["kind"] not in LINK_KINDS:
            raise ProjectError(f"неизвестный вид связи {l['kind']!r}")
        if l["source"] not in ids or l["target"] not in ids:
            raise ProjectError(f"связь ссылается на несуществующий ресурс: {l['source']} → {l['target']}")


class Project:
    def __init__(self, root, name: str = ""):
        self.root = Path(root).resolve()
        self.name = name or self.root.name
        self.created = _now()
        self.resources: dict[str, Resource] = {}
        self.links: list[Link] = []
        self.settings: dict = {}

    # ---------------------------------------------------------- ресурсы
    def _rel(self, path) -> str:
        p = Path(path).resolve()
        try:
            return p.relative_to(self.root).as_posix()
        except ValueError:
            return str(p)

    def abspath(self, res: Resource) -> Path:
        p = Path(res.path)
        return p if p.is_absolute() else self.root / p

    def find(self, path) -> Resource | None:
        rel = self._rel(path)
        return next((r for r in self.resources.values() if r.path == rel), None)

    def add_file(self, path, title: str = "", meta: dict | None = None) -> Resource:
        p = Path(path)
        if not p.is_file():
            raise ProjectError(f"нет файла: {path}")
        existing = self.find(p)
        if existing is not None:
            return existing
        from .formats import REGISTRY as FORMATS
        det = FORMATS.detect(str(p))
        res = Resource(str(uuid.uuid4()), self._rel(p), det.format.id if det else None, title or p.name,
                       file_sha256(p), dict(meta or {}))
        self.resources[res.id] = res
        return res

    def remove(self, res_id: str):
        self.resources.pop(res_id, None)
        self.links = [l for l in self.links if res_id not in (l.source, l.target)]

    def link(self, source: str, target: str, kind: str) -> Link:
        if kind not in LINK_KINDS:
            raise ProjectError(f"неизвестный вид связи {kind!r}; допустимо: {sorted(LINK_KINDS)}")
        for rid in (source, target):
            if rid not in self.resources:
                raise ProjectError(f"нет ресурса {rid}")
        lk = Link(source, target, kind)
        if lk not in self.links:
            self.links.append(lk)
        return lk

    def dependents(self, res_id: str) -> list[Resource]:
        """Ресурсы, которые используют данный (их нужно обновить при его изменении)."""
        return [self.resources[l.source] for l in self.links if l.target == res_id]

    def changed_resources(self) -> dict:
        """{'changed': [...], 'missing': [...]} — внешние изменения файлов с момента добавления."""
        out = {"changed": [], "missing": []}
        for r in self.resources.values():
            p = self.abspath(r)
            if not p.is_file():
                out["missing"].append(r)
            elif r.sha256 and file_sha256(p) != r.sha256:
                out["changed"].append(r)
        return out

    def refresh(self, res_id: str):
        r = self.resources[res_id]
        r.sha256 = file_sha256(self.abspath(r))

    # ---------------------------------------------------------- сериализация
    def to_dict(self) -> dict:
        d = {"schema_version": SCHEMA_VERSION, "name": self.name, "created": self.created,
             "resources": [r.to_dict() for r in self.resources.values()],
             "links": [l.to_dict() for l in self.links], "settings": self.settings}
        d["integrity"] = {"algorithm": "sha256", "digest": _content_digest(d)}
        return d

    @classmethod
    def from_dict(cls, d: dict, root, verify_integrity: bool = True) -> "Project":
        v = schema_version_of(d)
        if verify_integrity and v == SCHEMA_VERSION:
            verify_integrity_of(d)   # актуальная схема: контрольная сумма обязательна (QA-001-003)
        elif verify_integrity and v < SCHEMA_VERSION and "integrity" in d:
            raise ProjectError("манифест старой схемы не может содержать integrity — файл подделан или повреждён")
        d = migrate(d)
        _check_structure(d)
        prj = cls(root, d.get("name", ""))
        prj.created = d.get("created", prj.created)
        prj.settings = d.get("settings", {})
        for r in d.get("resources", []):
            prj.resources[r["id"]] = Resource(r["id"], r["path"], r.get("format"), r.get("title", ""),
                                              r.get("sha256"), r.get("meta", {}), r.get("added", _now()))
        for l in d.get("links", []):
            prj.links.append(Link(l["source"], l["target"], l["kind"]))
        return prj

    def save(self, path=None) -> Path:
        path = Path(path) if path else self.root / MANIFEST_NAME
        data = json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n"
        safefile.write_text(path, data, encoding="utf-8", newline="\n")  # QA-001-001
        return path

    @classmethod
    def load(cls, path, verify_integrity: bool = True) -> "Project":
        path = Path(path)
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ProjectError(f"не удалось прочитать манифест: {e}") from e
        return cls.from_dict(d, path.parent, verify_integrity)
