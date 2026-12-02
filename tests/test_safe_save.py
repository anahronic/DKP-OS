# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.18 — безопасное сохранение: сбой посреди записи не портит существующий файл
и не оставляет временных файлов. Сбой моделируется исключением внутри писателя."""
import os

import pymupdf as fitz
import pytest
from PySide6.QtGui import QTextDocument

import samples as S
from dkpreadeditor import bookio, digsig, officeio


def snapshot(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


def no_temp_files(folder):
    return [p.name for p in folder.iterdir() if p.name.endswith(".~tmp")] == []


@pytest.fixture
def rich_doc(app, tmp_path):
    doc = QTextDocument()
    officeio.load_rich(S.make(tmp_path, ".docx", name="src"), doc)
    return doc


@pytest.mark.parametrize("ext,patch_target", [
    (".docx", "docx.document.Document.save"),
    (".odt", "zipfile.ZipFile.writestr"),
    (".rtf", "dkpreadeditor.officeio._RtfWriter.write"),
    (".html", "PySide6.QtGui.QTextDocument.toHtml"),
    (".txt", "str.encode"),
])
def test_rich_writers_keep_original_on_failure(rich_doc, tmp_path, monkeypatch, ext, patch_target):
    target = tmp_path / ("existing" + ext)
    target.write_bytes(b"ORIGINAL CONTENT")
    before = snapshot(tmp_path)

    def boom(*a, **k):
        raise OSError("диск отключён посреди записи")

    if patch_target == "str.encode":
        monkeypatch.setattr(officeio, "_atomic_bytes",
                            lambda path, data: officeio._atomic(path, lambda tmp: (open(tmp, "wb").write(b"half"), boom())))
    else:
        mod, attr = patch_target.rsplit(".", 1)
        import importlib
        try:
            owner = importlib.import_module(mod)
        except ImportError:
            m2, cls = mod.rsplit(".", 1)
            owner = getattr(importlib.import_module(m2), cls)
        monkeypatch.setattr(owner, attr, boom)
    with pytest.raises(Exception):
        officeio.save_rich(rich_doc, str(target))
    assert target.read_bytes() == b"ORIGINAL CONTENT"
    assert snapshot(tmp_path) == before and no_temp_files(tmp_path)


@pytest.mark.parametrize("writer", ["epub", "fb2"])
def test_book_writers_keep_original_on_failure(app, tmp_path, monkeypatch, writer):
    doc = QTextDocument()
    meta = bookio.load_book(S.make(tmp_path, ".fb2", name="src"), doc)
    target = tmp_path / f"book.{writer}"
    target.write_bytes(b"ORIGINAL BOOK")
    import zipfile
    monkeypatch.setattr(zipfile.ZipFile, "writestr", lambda *a, **k: (_ for _ in ()).throw(OSError("сбой")))
    if writer == "fb2":
        monkeypatch.setattr(officeio, "_atomic_bytes",
                            lambda p, data: officeio._atomic(p, lambda tmp: (open(tmp, "wb").write(data[:10]),
                                                                            (_ for _ in ()).throw(OSError("x")))))
    with pytest.raises(Exception):
        (bookio.write_epub if writer == "epub" else bookio.write_fb2)(doc, str(target), meta)
    assert target.read_bytes() == b"ORIGINAL BOOK" and no_temp_files(tmp_path)


def test_save_pdf_atomic_keeps_original(tmp_path):
    target = tmp_path / "copy.pdf"
    target.write_bytes(b"%PDF-ORIGINAL")
    with fitz.open(S.make_pdf(str(tmp_path / "src.pdf"), pages=1)) as doc:
        class Broken:
            def save(self, path, **kw):
                with open(path, "wb") as f:
                    f.write(b"%PDF-partial")
                raise RuntimeError("сбой MuPDF")
        with pytest.raises(RuntimeError):
            officeio.save_pdf_atomic(Broken(), str(target))
        assert target.read_bytes() == b"%PDF-ORIGINAL" and no_temp_files(tmp_path)
        officeio.save_pdf_atomic(doc, str(target), garbage=3)
    with fitz.open(str(target)) as d:
        assert len(d) == 1


def test_pdf_tab_full_save_failure_keeps_original(main_window, tmp_path, monkeypatch):
    path = S.make_pdf(str(tmp_path / "doc.pdf"), pages=2)
    original = open(path, "rb").read()
    tab = main_window.open_path(path)
    tab.insert_blank(0)
    real_save = tab.doc.save

    def failing(target, **kw):
        if kw.get("incremental"):
            raise RuntimeError("инкремент недоступен")  # отключаем инкрементальный путь
        with open(target, "wb") as f:
            f.write(b"partial")
        raise RuntimeError("сбой записи")
    monkeypatch.setattr(tab.doc, "can_save_incrementally", lambda: False)
    monkeypatch.setattr(tab.doc, "save", failing)
    with pytest.raises(RuntimeError):
        tab.save_to(path)
    assert open(path, "rb").read() == original and no_temp_files(tmp_path)
    monkeypatch.setattr(tab.doc, "save", real_save)


def test_signed_pdf_written_atomically(tmp_path, monkeypatch):
    pfx = str(tmp_path / "t.pfx")
    digsig.create_self_signed_pfx(pfx, "Тест", password="pw")
    src = S.make_pdf(str(tmp_path / "s.pdf"), pages=1)
    data = open(src, "rb").read()
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("сбой при замене")))
    with pytest.raises(OSError):
        digsig.sign_pdf(data, src, pfx, "pw", page_index=0, box=None)  # подпись поверх исходного файла
    assert open(src, "rb").read() == data and no_temp_files(tmp_path)
