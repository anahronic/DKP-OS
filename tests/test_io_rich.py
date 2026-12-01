# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Форматированные документы (DOCX, ODT, RTF, HTML): чтение, запись, перекрёстная конвертация.

Проверяется сохранность Unicode (русский, иврит, математические символы, эмодзи вне BMP, CJK),
полужирного начертания и таблиц.
"""
import re
import zipfile

import pytest
from PySide6.QtGui import QTextCursor, QTextDocument

import samples as S
from dkpreadeditor import officeio

RICH = [".docx", ".odt", ".rtf", ".html"]
HAS_TABLE = {".docx", ".odt", ".html"}  # RTF-образец создаётся без таблицы
EDIT_MARK = "Добавлено тестом ✓ שלום 😀"


def load(path):
    doc = QTextDocument()
    meta = officeio.load_rich(str(path), doc)
    return doc, meta


def has_bold(doc, text):
    b = doc.begin()
    while b.isValid():
        it = b.begin()
        while not it.atEnd():
            fr = it.fragment()
            if fr.isValid() and text in fr.text() and fr.charFormat().fontWeight() >= 600:
                return True
            it += 1
        b = b.next()
    return False


def has_table(doc):
    from PySide6.QtGui import QTextTable
    for fr in doc.rootFrame().childFrames():
        if isinstance(fr, QTextTable):
            return True
    return False


@pytest.mark.parametrize("ext", RICH)
def test_read_preserves_unicode_bold_tables(app, tmp_path, ext):
    doc, _ = load(S.make(tmp_path, ext))
    txt = doc.toPlainText()
    for line in S.ALL_LINES:
        assert line in txt, f"{ext}: потеряна строка {line!r}"
    assert has_bold(doc, S.BOLD_RU), f"{ext}: потерян полужирный"
    if ext in HAS_TABLE:
        assert has_table(doc), f"{ext}: потеряна таблица"
        assert S.CELL_RU in txt and S.CELL_HE in txt and S.CELL_MATH in txt


@pytest.mark.parametrize("dst", RICH)
@pytest.mark.parametrize("src", RICH)
def test_edit_save_reload_roundtrip(app, tmp_path, src, dst):
    src_path = S.make(tmp_path, src, name="src")
    doc, _ = load(src_path)
    cur = QTextCursor(doc)
    cur.movePosition(QTextCursor.End)
    cur.insertBlock()
    cur.insertText(EDIT_MARK)

    out = tmp_path / ("out" + dst)
    template = src_path if (src == dst == ".docx") else None  # так делает приложение при «Сохранить»
    officeio.save_rich(doc, str(out), template)

    doc2, _ = load(out)
    txt = doc2.toPlainText()
    for line in S.ALL_LINES:
        assert line in txt, f"{src}->{dst}: потеряна строка {line!r}"
    assert EDIT_MARK in txt
    assert has_bold(doc2, S.BOLD_RU), f"{src}->{dst}: потерян полужирный"
    if src in HAS_TABLE:
        assert has_table(doc2), f"{src}->{dst}: потеряна таблица"
        assert S.CELL_HE in txt


def test_docx_output_is_valid_package(app, tmp_path):
    doc, _ = load(S.make(tmp_path, ".html"))
    out = tmp_path / "o.docx"
    officeio.save_rich(doc, str(out))
    with zipfile.ZipFile(out) as z:
        names = set(z.namelist())
        assert {"[Content_Types].xml", "word/document.xml"} <= names
        assert z.testzip() is None


def test_plain_export_from_rich(app, tmp_path):
    doc, _ = load(S.make(tmp_path, ".docx"))
    out = tmp_path / "o.txt"
    officeio.save_rich(doc, str(out))
    txt, enc, nl = officeio.read_text(str(out))
    assert S.SAMPLE_HE in txt and S.SAMPLE_EMOJI in txt
    assert enc == "utf-8" and nl == "\r\n"


def test_export_pdf_contains_text(app, tmp_path):
    import pymupdf as fitz
    doc, _ = load(S.make(tmp_path, ".docx"))
    out = tmp_path / "o.pdf"
    officeio.export_pdf(doc, str(out))
    with fitz.open(str(out)) as pdf:
        assert len(pdf) >= 1
        text = "".join(p.get_text() for p in pdf)
    assert S.TITLE_RU in text
    assert "французских" in text


def test_docx_rtl_paragraph_direction_preserved(app, tmp_path):
    """KL-001 (было до реорганизации, исправлено в DKP-DEV-001.11): флаг w:bidi сохраняется."""
    src = S.make_docx(str(tmp_path / "rtl.docx"), with_bidi=True)
    doc, _ = load(src)
    out = tmp_path / "rtl_out.docx"
    officeio.save_rich(doc, str(out), src)
    xml = zipfile.ZipFile(out).read("word/document.xml").decode("utf-8")
    paras = re.findall(r"<w:p[ >].*?</w:p>", xml, re.S)
    he = [p for p in paras if "שלום" in p and "<w:tbl" not in p]
    assert he and "<w:bidi" in he[0]


@pytest.mark.preexisting
@pytest.mark.xfail(reason="PRE-EXISTING (KL-002): формулы Word (OMML, m:oMath) теряются при импорте DOCX")
def test_docx_omml_equation_text_kept(app, tmp_path):
    src = S.make_docx(str(tmp_path / "m.docx"), with_omml=True)
    doc, _ = load(src)
    assert "E=mc2" in doc.toPlainText()


def _rtl_blocks(doc):
    from PySide6.QtCore import Qt
    out = []
    b = doc.begin()
    while b.isValid():
        if b.blockFormat().layoutDirection() == Qt.RightToLeft:
            out.append(b.text().strip())
        b = b.next()
    return out


@pytest.mark.parametrize("dst", [".docx", ".odt", ".rtf"])
@pytest.mark.parametrize("src", [".docx", ".html"])
def test_rtl_direction_roundtrip(app, tmp_path, src, dst):
    """KL-001: направление RTL читается (DOCX w:bidi, HTML dir=rtl) и сохраняется в DOCX/ODT/RTF."""
    doc, _ = load(S.make(tmp_path, src, name="src"))
    assert S.SAMPLE_HE in _rtl_blocks(doc)
    assert S.SAMPLE_RU not in " ".join(_rtl_blocks(doc))  # русские абзацы остаются LTR
    out = tmp_path / ("rtl" + dst)
    officeio.save_rich(doc, str(out))
    doc2, _ = load(out)
    assert S.SAMPLE_HE in _rtl_blocks(doc2), f"{src}->{dst}: потерян RTL"
    assert S.TITLE_RU not in _rtl_blocks(doc2)
