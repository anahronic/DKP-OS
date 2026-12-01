# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Простой текст: кодировки, переводы строк, распознавание текста/двоичных файлов."""
import pytest

import samples as S
from dkpreadeditor import officeio

RU_ONLY = "\n".join([S.TITLE_RU, S.SAMPLE_RU, "Ещё строка: ёжик"]) + "\n"


@pytest.mark.parametrize("newline", ["\r\n", "\n"])
@pytest.mark.parametrize("encoding,text", [
    ("utf-8", S.plain_text()),
    ("utf-8-sig", S.plain_text()),
    ("utf-16", S.plain_text()),          # с BOM
    ("cp1251", RU_ONLY),                 # устаревшая кириллическая кодировка
])
def test_text_roundtrip_keeps_encoding_and_newlines(tmp_path, encoding, text, newline):
    path = S.make_txt(str(tmp_path / "t.txt"), encoding=encoding, newline=newline, text=text)
    got, enc, nl = officeio.read_text(path)
    assert got == text
    assert enc == encoding
    assert nl == newline

    officeio.write_text(path, got + "добавлено ✓\n", enc, nl)
    got2, enc2, nl2 = officeio.read_text(path)
    assert got2 == text + ("добавлено ✓\n" if encoding != "cp1251" else "добавлено ?\n")
    assert (enc2, nl2) == (enc, nl)


def test_utf16le_without_bom_ascii_detected(tmp_path):
    text = "Plain ASCII text in UTF-16LE without BOM\nsecond line\n"
    path = S.make_txt(str(tmp_path / "u16.txt"), encoding="utf-16-le", newline="\n", text=text)
    got, enc, _ = officeio.read_text(path)
    assert enc == "utf-16-le"
    assert got == text


@pytest.mark.preexisting
@pytest.mark.xfail(reason="PRE-EXISTING (KL-003): UTF-16 без BOM с преимущественно кириллическим текстом "
                          "не распознаётся (эвристика ищет нулевые байты ASCII)")
def test_utf16le_without_bom_cyrillic_detected(tmp_path):
    path = S.make_txt(str(tmp_path / "u16ru.txt"), encoding="utf-16-le", newline="\n", text=RU_ONLY)
    got, enc, _ = officeio.read_text(path)
    assert got == RU_ONLY


def test_looks_like_text(tmp_path):
    t = S.make_txt(str(tmp_path / "a.txt"))
    b = tmp_path / "b.bin"
    b.write_bytes(bytes(range(256)) * 10)
    assert officeio.looks_like_text(t)
    assert not officeio.looks_like_text(str(b))


@pytest.mark.parametrize("name,expected", [
    ("a.docx", True), ("a.ODT", True), ("a.rtf", True), ("a.html", True), ("a.doc", True),
    ("a.py", True), ("a.md", True), ("a.pdf", False), ("a.epub", False), ("a.png", False),
])
def test_is_document(name, expected):
    assert officeio.is_document(name) is expected


def test_doc_is_read_only_format():
    assert not officeio.can_write("x.doc")
    assert officeio.can_write("x.docx")
