# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Электронные книги (FB2, FBZ, EPUB, CBZ): чтение, метаданные, главы, запись и повторное чтение."""
import io
import zipfile

import pytest
from PySide6.QtGui import QTextCursor, QTextDocument

import samples as S
from dkpreadeditor import bookio

EDIT_MARK = "Правка в книге ✓ עברית"


def load(path):
    doc = QTextDocument()
    meta = bookio.load_book(str(path), doc)
    return doc, meta


@pytest.mark.parametrize("ext", [".fb2", ".epub"])
def test_read_book_text_and_meta(app, tmp_path, ext):
    doc, meta = load(S.make(tmp_path, ext))
    assert meta["title"] == S.BOOK_TITLE
    assert any("Автор" in a for a in meta["authors"]), meta["authors"]
    txt = doc.toPlainText()
    for line in S.ALL_LINES:
        assert line in txt, f"{ext}: потеряна строка {line!r}"
    assert "Глава вторая" in txt
    assert len(bookio.chapters(doc)) >= 2


@pytest.mark.parametrize("dst", [".epub", ".fb2", ".fbz"])
@pytest.mark.parametrize("src", [".fb2", ".epub"])
def test_book_roundtrip(app, tmp_path, src, dst):
    doc, meta = load(S.make(tmp_path, src, name="src"))
    cur = QTextCursor(doc)
    cur.movePosition(QTextCursor.End)
    cur.insertBlock()
    cur.insertText(EDIT_MARK)
    out = tmp_path / ("out" + dst)
    if dst == ".epub":
        bookio.write_epub(doc, str(out), meta)
    else:
        bookio.write_fb2(doc, str(out), meta)

    doc2, meta2 = load(out)
    assert meta2["title"] == S.BOOK_TITLE
    assert any("Автор" in a for a in meta2["authors"]), meta2["authors"]
    txt = doc2.toPlainText()
    for line in S.ALL_LINES:
        assert line in txt, f"{src}->{dst}: потеряна строка {line!r}"
    assert EDIT_MARK in txt
    assert len(bookio.chapters(doc2)) >= 2


def test_epub_output_structure(app, tmp_path):
    doc, meta = load(S.make(tmp_path, ".fb2"))
    out = tmp_path / "o.epub"
    bookio.write_epub(doc, str(out), meta)
    with zipfile.ZipFile(out) as z:
        first = z.infolist()[0]
        assert first.filename == "mimetype" and first.compress_type == zipfile.ZIP_STORED
        assert z.read("mimetype") == b"application/epub+zip"
        assert "META-INF/container.xml" in z.namelist()


def test_cbz_comic_opens(app, tmp_path):
    from PIL import Image
    path = tmp_path / "comic.cbz"
    with zipfile.ZipFile(path, "w") as z:
        for k, color in enumerate(("red", "blue")):
            buf = io.BytesIO()
            Image.new("RGB", (120, 160), color).save(buf, "PNG")
            z.writestr(f"{k:03}.png", buf.getvalue())
    doc, meta = load(path)
    assert meta["title"] == "comic"
    assert "<img" in doc.toHtml()


@pytest.mark.parametrize("name,expected", [
    ("a.epub", ".epub"), ("a.fb2", ".fb2"), ("a.fb2.zip", ".fbz"), ("a.fbz", ".fbz"),
    ("a.mobi", ".mobi"), ("a.azw3", ".azw3"), ("a.cbz", ".cbz"),
])
def test_book_ext(name, expected):
    assert bookio.book_ext(name) == expected
    assert bookio.is_book(name)
