# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""KL-002 (формулы Word OMML) и KL-003 (UTF-16 без BOM) — DKP-QA-001, итерация 1 (§8).

KL-002: формулы не теряются молча — содержимое показывается линейной записью, пользователь
предупреждён, исходный DOCX не перезаписывается без подтверждения. KL-003: UTF-16 без BOM
распознаётся по старшим байтам (C0) и строгому декодированию; при сомнении — UTF-8/CP1251 и ручной выбор.
"""
import docx
import pytest
from lxml import etree
from PySide6.QtWidgets import QMessageBox

import samples as S
from dkpreadeditor import officeio

M = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _omml_docx(path, xml_formulas):
    d = docx.Document()
    for xml in xml_formulas:
        p = d.add_paragraph("Формула: ")
        p._p.append(etree.fromstring(f"<m:oMath xmlns:m='{M}'>{xml}</m:oMath>"))
    d.add_paragraph("Обычный текст после формул.")
    d.save(str(path))
    return str(path)


def r(t):
    return f"<m:r><m:t>{t}</m:t></m:r>"


STRUCTURED = [
    f"<m:f><m:num>{r('a+b')}</m:num><m:den>{r('2')}</m:den></m:f>",
    f"<m:sSup><m:e>{r('x')}</m:e><m:sup>{r('2')}</m:sup></m:sSup>{r('+')}"
    f"<m:sSub><m:e>{r('y')}</m:e><m:sub>{r('i')}</m:sub></m:sSub>",
    f"<m:rad><m:radPr><m:degHide m:val='1'/></m:radPr><m:deg/><m:e>{r('x')}</m:e></m:rad>",
    f"<m:nary><m:naryPr><m:chr m:val='∑'/></m:naryPr><m:sub>{r('i=1')}</m:sub><m:sup>{r('n')}</m:sup>"
    f"<m:e>{r('i')}</m:e></m:nary>",
    f"<m:d><m:e>{r('a')}</m:e><m:e>{r('b')}</m:e></m:d>",
]


def test_kl002_structured_formulas_become_linear_text(app, tmp_path):
    path = _omml_docx(tmp_path / "f.docx", STRUCTURED)
    items, meta = officeio.read_docx(path)
    assert meta["omml_formulas"] == len(STRUCTURED)
    from PySide6.QtGui import QTextDocument
    doc = QTextDocument()
    officeio.load_rich(path, doc)
    text = doc.toPlainText()
    for expected in ("(a+b)/2", "x^2+y_i", "√x", "∑_(i=1)^n i", "(a,b)", "Обычный текст после формул."):
        assert expected in text, (expected, text)


def test_kl002_no_formulas_no_flag(app, tmp_path):
    path = S.make_docx(str(tmp_path / "plain.docx"))
    assert "omml_formulas" not in officeio.read_docx(path)[1]


def test_kl002_user_warned_and_overwrite_needs_confirmation(main_window, tmp_path, dialogs):
    path = _omml_docx(tmp_path / "f.docx", STRUCTURED[:1])
    original = open(path, "rb").read()
    tab = main_window.open_path(path)
    assert tab.omml_formulas == 1
    assert tab.banner.isVisibleTo(tab) and "формулы Word" in tab.banner.text()
    tab.editor.textCursor().insertText("правка ")
    dialogs.answer = QMessageBox.Cancel                  # отмена — файл не меняется
    assert main_window.save() is False
    assert open(path, "rb").read() == original
    dialogs.answer = QMessageBox.No                      # «Нет» — сохранить в новый файл
    copy = tmp_path / "copy.docx"
    dialogs.save_path = str(copy)
    assert main_window.save()
    assert open(path, "rb").read() == original and copy.exists()
    assert any("формулы Word" in str(c) for c in dialogs.calls if c[0] == "question")


def test_kl002_confirmed_overwrite_clears_flag(main_window, tmp_path, dialogs):
    path = _omml_docx(tmp_path / "f.docx", STRUCTURED[:1])
    tab = main_window.open_path(path)
    tab.editor.textCursor().insertText("правка ")
    dialogs.answer = QMessageBox.Yes
    assert main_window.save()
    assert tab.omml_formulas == 0                        # в сохранённом файле формул OMML больше нет
    saved = "\n".join(p.text for p in docx.Document(path).paragraphs)
    assert "(a+b)/2" in saved                            # содержимое формулы сохранено как текст


def test_kl002_autosave_never_overwrites_formulas(main_window, tmp_path, dialogs):
    # автосохранение (по умолчанию каждые 5 с) не должно молча заменять формулы текстом
    path = _omml_docx(tmp_path / "f.docx", STRUCTURED[:1])
    original = open(path, "rb").read()
    tab = main_window.open_path(path)
    assert "Автосохранение" in tab.banner.text()         # пользователь знает, что оно отключено
    tab.editor.textCursor().insertText("правка ")
    assert main_window.autosave_tab(tab) is False
    main_window._autosave_tick()
    assert open(path, "rb").read() == original
    assert not any(c[0] == "question" for c in dialogs.calls)  # автосохранение ничего не спрашивает
    # после «Сохранить как» в новый файл формул в нём нет — автосохранение снова работает
    dialogs.answer = QMessageBox.No
    copy = tmp_path / "copy.docx"
    dialogs.save_path = str(copy)
    assert main_window.save()
    assert tab.omml_formulas == 0
    tab.editor.textCursor().insertText("ещё ")
    assert main_window.autosave_tab(tab)
    assert open(path, "rb").read() == original
    assert "ещё" in "\n".join(p.text for p in docx.Document(str(copy)).paragraphs)


TEXTS = {
    "ru": "\n".join([S.TITLE_RU, S.SAMPLE_RU, "Ещё строка: ёжик — АБВГДЕЖЗИЙКЛМНОП"]) + "\n",
    "el": "Δικαιοσύνη (δίκη) — Ελληνικό κείμενο για τον έλεγχο.\n",
    "he": "פרוטוקול זמן: כל אדם רשאי לקרוא וללמוד.\n",
    "en": "Plain Latin text for the UTF-16 check.\n",
}


@pytest.mark.parametrize("lang", sorted(TEXTS))
@pytest.mark.parametrize("enc", ["utf-16-le", "utf-16-be"])
def test_kl003_utf16_without_bom_detected(tmp_path, lang, enc):
    p = tmp_path / f"{lang}.txt"
    p.write_bytes(TEXTS[lang].encode(enc))
    got, detected, _ = officeio.read_text(str(p))
    assert detected == enc and got == TEXTS[lang]


@pytest.mark.parametrize("enc", ["utf-8", "cp1251"])
def test_kl003_8bit_cyrillic_not_mistaken_for_utf16(tmp_path, enc):
    p = tmp_path / "ru8.txt"
    p.write_bytes(TEXTS["ru"].encode(enc))
    got, detected, _ = officeio.read_text(str(p))
    assert detected == enc and got == TEXTS["ru"]


def test_kl003_ambiguous_data_falls_back_without_utf16(tmp_path):
    """Нечётная длина и «мусор» — не UTF-16; пользователь выбирает кодировку вручную."""
    odd = TEXTS["ru"].encode("utf-16-le") + b"\x04"
    assert officeio.guess_utf16(odd) is None
    assert officeio.guess_utf16(bytes(range(256)) * 4) is None
