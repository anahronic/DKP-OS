# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.14 — граница PDF/MuPDF-движка (ADR-0007)."""
import ast
from pathlib import Path

import samples as S
from dkpreadeditor import pdfengine

PKG = Path(__file__).resolve().parents[2] / "dkpreadeditor"


def modules():
    for py in PKG.rglob("*.py"):
        yield py, ast.parse(py.read_text(encoding="utf-8"))


def test_only_pdfengine_imports_pymupdf():
    offenders = []
    for py, tree in modules():
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            if any(n.split(".")[0] in ("pymupdf", "fitz") for n in names) and py.name != "pdfengine.py":
                offenders.append(py.relative_to(PKG).as_posix())
    assert offenders == [], offenders


def test_mupdf_objects_used_only_by_declared_studios():
    users = set()
    for py, tree in modules():
        if py.name == "pdfengine.py":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "fitz":
                users.add(py.stem)
    assert users <= set(pdfengine.MUPDF_STUDIOS), users - set(pdfengine.MUPDF_STUDIOS)
    assert "latextab" not in users                     # предпросмотр LaTeX — через функции фасада


def test_engine_info_and_helpers(tmp_path):
    i = pdfengine.info()
    assert i["version"] and "AGPL" in i["license"]
    path = S.make_pdf(str(tmp_path / "a.pdf"), pages=2)
    data = open(path, "rb").read()
    with pdfengine.open_document(data=data) as doc:
        samples, w, h, stride = pdfengine.render_rgb(doc[0], 0.5)
        assert w > 0 and h > 0 and len(samples) == stride * h
    with pdfengine.open_document(path) as doc:
        assert len(doc) == 2
