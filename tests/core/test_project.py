# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.16 — модель ресурсов и манифест проекта."""
import json

import pytest

import samples as S
from dkpreadeditor.core.project import (MANIFEST_NAME, SCHEMA_VERSION, Project, ProjectError, migrate)


@pytest.fixture
def prj(tmp_path):
    p = Project(tmp_path, "Проект ✓ שלום")
    a = p.add_file(S.make(tmp_path, ".pdf", name="scan"))
    b = p.add_file(S.make(tmp_path, ".docx", name="report"))
    p.link(b.id, a.id, "uses")
    return p, a, b


def test_resources_reference_files_without_conversion(prj, tmp_path):
    p, a, b = prj
    assert (a.format, b.format) == ("pdf", "docx")
    assert a.path == "scan.pdf" and len(a.sha256) == 64
    assert sorted(x.name for x in tmp_path.iterdir()) == ["report.docx", "scan.pdf"]   # ничего не скопировано
    assert p.add_file(tmp_path / "scan.pdf") is a                                       # повторное добавление


def test_save_load_roundtrip_unicode(prj, tmp_path):
    p, a, b = prj
    p.settings["lang"] = "he"
    path = p.save()
    assert path.name == MANIFEST_NAME
    q = Project.load(path)
    assert q.name == "Проект ✓ שלום" and q.settings == {"lang": "he"}
    assert q.resources[a.id].to_dict() == a.to_dict() and q.links == p.links
    assert [r.id for r in q.dependents(a.id)] == [b.id]
    assert json.loads(path.read_text(encoding="utf-8"))["schema_version"] == SCHEMA_VERSION


def test_integrity_detects_tampering(prj):
    p, a, _ = prj
    path = p.save()
    d = json.loads(path.read_text(encoding="utf-8"))
    d["resources"][0]["path"] = "evil.pdf"
    path.write_text(json.dumps(d), encoding="utf-8")
    with pytest.raises(ProjectError, match="целостности"):
        Project.load(path)


def test_external_change_and_missing_files_detected(prj, tmp_path):
    p, a, b = prj
    (tmp_path / "report.docx").write_bytes(b"changed")
    (tmp_path / "scan.pdf").unlink()
    ch = p.changed_resources()
    assert [r.id for r in ch["changed"]] == [b.id] and [r.id for r in ch["missing"]] == [a.id]
    p.refresh(b.id)
    assert p.changed_resources()["changed"] == []


def test_links_validation_and_removal(prj):
    p, a, b = prj
    with pytest.raises(ProjectError, match="вид связи"):
        p.link(a.id, b.id, "loves")
    with pytest.raises(ProjectError, match="нет ресурса"):
        p.link(a.id, "nope", "uses")
    p.remove(a.id)
    assert p.links == [] and a.id not in p.resources


def test_migration_from_schema_0_and_future_schema_refused(tmp_path):
    old = {"schema_version": 0, "name": "старый", "files": ["a.txt", "b/c.pdf"]}
    d = migrate(old)
    assert d["schema_version"] == SCHEMA_VERSION and [r["path"] for r in d["resources"]] == ["a.txt", "b/c.pdf"]
    assert all(r["id"] for r in d["resources"]) and old["schema_version"] == 0   # исходник не изменён
    (tmp_path / MANIFEST_NAME).write_text(json.dumps(old), encoding="utf-8")
    assert len(Project.load(tmp_path / MANIFEST_NAME).resources) == 2
    with pytest.raises(ProjectError, match="более новой"):
        migrate({"schema_version": SCHEMA_VERSION + 1})


def test_save_is_atomic(prj, tmp_path, monkeypatch):
    p, _, _ = prj
    path = p.save()
    before = path.read_bytes()
    import os
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("сбой")))
    with pytest.raises(OSError):
        p.save()
    assert path.read_bytes() == before and not list(tmp_path.glob("*.~tmp"))


def test_resource_outside_root_keeps_absolute_path(tmp_path):
    inner, outer = tmp_path / "prj", tmp_path / "elsewhere"
    inner.mkdir()
    outer.mkdir()
    p = Project(inner)
    r = p.add_file(S.make(outer, ".txt"))
    assert r.path.endswith("sample.txt") and (tmp_path / "elsewhere").as_posix() in r.path.replace("\\", "/")
