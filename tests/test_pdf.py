# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""PDF: открытие, поиск, операции со страницами, аннотации, отмена, сохранение, пароль,
цифровая подпись, экспорт в DOCX.
"""
import pymupdf as fitz
import pytest

import samples as S
from dkpreadeditor import digsig, officeio
from dkpreadeditor.canvas import Tool
from dkpreadeditor.doctab import DocumentTab


def open_pdf(main_window, tmp_path, pages=3, name="doc.pdf"):
    path = S.make_pdf(str(tmp_path / name), pages=pages)
    tab = main_window.open_path(path)
    assert isinstance(tab, DocumentTab)
    return path, tab


def test_search_latin_and_cyrillic(main_window, tmp_path):
    _, tab = open_pdf(main_window, tmp_path)
    assert tab.search("Searchable") == 3
    assert tab.search("французских") == 3
    assert tab.search_step(True) == (1, 3)
    assert tab.search("searchable", case=True) == 0
    tab.clear_search()


def test_page_operations_annotations_save_reopen(main_window, tmp_path):
    path, tab = open_pdf(main_window, tmp_path)
    tab.rotate_pages([0], 90)
    tab.insert_blank(0)                      # пустая после 1-й → 4 страницы
    assert len(tab.doc) == 4
    tab.delete_pages([3])                    # подтверждение — «Да» (заглушка)
    assert len(tab.doc) == 3
    page = tab.doc.load_page(2)
    rects = page.search_for("Searchable")
    tab.canvas.add_markup(2, Tool.HIGHLIGHT, rects)
    tab.canvas.add_freetext(2, fitz.Rect(72, 300, 300, 340), "DKP note")
    assert tab.modified
    assert main_window.save()
    assert not tab.modified

    main_window.close_tab(main_window.tabs.indexOf(tab))
    with fitz.open(path) as doc:
        assert len(doc) == 3
        assert doc[0].rotation == 90
        assert doc[1].get_text().strip() == ""          # вставленная пустая страница
        kinds = sorted(a.type[1] for a in doc[2].annots())
        assert kinds == ["FreeText", "Highlight"]
        assert doc.metadata["title"] == S.TITLE_RU


def test_undo_redo_structure(main_window, tmp_path):
    _, tab = open_pdf(main_window, tmp_path)
    tab.insert_blank(0)
    assert len(tab.doc) == 4
    tab.undo()
    assert len(tab.doc) == 3
    tab.redo()
    assert len(tab.doc) == 4


def page_text(doc, i):
    return doc[i].get_text().replace("\xa0", " ")


def test_move_page(main_window, tmp_path):
    _, tab = open_pdf(main_window, tmp_path)
    tab.move_page(0, 1)
    assert "Страница 2" in page_text(tab.doc, 0)
    assert "Страница 1" in page_text(tab.doc, 1)


def test_cannot_delete_all_pages(main_window, tmp_path, dialogs):
    _, tab = open_pdf(main_window, tmp_path, pages=2)
    tab.delete_pages([0, 1])
    assert len(tab.doc) == 2
    assert dialogs.kinds("warning")


def make_encrypted(tmp_path, pw="пароль1", name="secret.pdf"):
    src = S.make_pdf(str(tmp_path / ("plain_" + name)), pages=1)
    enc = str(tmp_path / name)
    with fitz.open(src) as d:
        d.save(enc, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=pw, owner_pw=pw)
    return enc


def test_password_protected_pdf_opens(main_window, tmp_path, dialogs):
    """KL-004: в 1.4 окно пароля повторялось бесконечно (needs_pass не сбрасывается в PyMuPDF 1.28)."""
    enc = make_encrypted(tmp_path)
    dialogs.inputs["Защищённый"] = ("пароль1", True)
    tab = main_window.open_path(enc)
    assert isinstance(tab, DocumentTab) and tab.password == "пароль1"
    assert len(dialogs.kinds("input")) == 1


def test_wrong_password_then_cancel(main_window, tmp_path, dialogs):
    enc = make_encrypted(tmp_path)
    answers = iter([("неверный", True), ("", False)])
    from PySide6.QtWidgets import QInputDialog
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    mp.setattr(QInputDialog, "getText", lambda *a, **k: next(answers))
    try:
        assert main_window.open_path(enc) is None
    finally:
        mp.undo()
    assert dialogs.kinds("warning")            # «Неверный пароль»


def test_edit_keeps_encryption_on_save(main_window, tmp_path, dialogs):
    """KL-006: снимок для отмены (tobytes) снимал шифрование, и сохранение удаляло пароль."""
    enc = make_encrypted(tmp_path)
    dialogs.inputs["Защищённый"] = ("пароль1", True)
    tab = main_window.open_path(enc)
    tab.insert_blank(0)
    tab.canvas.add_freetext(0, fitz.Rect(72, 72, 300, 120), "DKP")
    tab.undo()
    tab.redo()
    assert len(tab.doc) == 2
    assert main_window.save()
    main_window.close_tab(main_window.tabs.indexOf(tab))
    with fitz.open(enc) as d:
        assert d.needs_pass                    # шифрование сохранено
        assert d.authenticate("пароль1")
        assert len(d) == 2
        assert [a.type[1] for a in d[0].annots()] == ["FreeText"]


class _FakeProtectDialog:
    def __init__(self, parent=None):
        from PySide6.QtWidgets import QLineEdit
        self.user, self.owner = QLineEdit("копия"), QLineEdit("")

    def exec(self):
        return True

    def permissions(self):
        return -1


def test_protected_copy_does_not_encrypt_original(main_window, tmp_path, dialogs, monkeypatch):
    """KL-007: после «Сохранить защищённую копию» обычное сохранение шифровало оригинал."""
    from dkpreadeditor.studios.pdf import files as pdf_files  # студия PDF (DKP-DEV-001.07)
    monkeypatch.setattr(pdf_files, "ProtectDialog", _FakeProtectDialog)
    path, tab = open_pdf(main_window, tmp_path)
    copy = str(tmp_path / "copy.pdf")
    dialogs.save_path = copy
    main_window.pdf.save_protected()
    tab.insert_blank(0)
    assert main_window.save()
    with fitz.open(copy) as c:
        assert c.needs_pass and c.authenticate("копия")
    with fitz.open(path) as o:
        assert not o.needs_pass
        assert len(o) == 4


def test_optimized_copy_keeps_encryption(main_window, tmp_path, dialogs):
    enc = make_encrypted(tmp_path)
    dialogs.inputs["Защищённый"] = ("пароль1", True)
    tab = main_window.open_path(enc)
    out = str(tmp_path / "small.pdf")
    dialogs.save_path = out
    main_window.pdf.save_optimized()
    with fitz.open(out) as c:
        assert c.needs_pass and c.authenticate("пароль1")
    tab.insert_blank(0)
    assert main_window.save()
    with fitz.open(enc) as d:
        assert d.needs_pass


def test_digital_signature_sign_and_verify(tmp_path):
    pfx = str(tmp_path / "test.pfx")
    digsig.create_self_signed_pfx(pfx, "Тестовый Подписант", password="pw")
    src = S.make_pdf(str(tmp_path / "s.pdf"), pages=1)
    out = str(tmp_path / "signed.pdf")
    with open(src, "rb") as f:
        digsig.sign_pdf(f.read(), out, pfx, "pw", page_index=0, box=(72, 600, 272, 680),
                        reason="Проверка", location="Тест")
    with open(out, "rb") as f:
        data = f.read()
    names = digsig.existing_signature_names(data)
    assert names and names[0][1] is True
    results = digsig.verify_pdf(data)
    assert len(results) == 1
    r = results[0]
    assert "error" not in r, r
    assert r["intact"] and r["valid"]
    assert not r["trusted"]                    # самоподписанный сертификат не доверенный
    assert r["reason"] == "Проверка"


def test_signed_pdf_open_detects_signature(main_window, tmp_path):
    pfx = str(tmp_path / "t.pfx")
    digsig.create_self_signed_pfx(pfx, "Подписант", password="pw")
    src = S.make_pdf(str(tmp_path / "s.pdf"), pages=1)
    out = str(tmp_path / "signed.pdf")
    with open(src, "rb") as f:
        digsig.sign_pdf(f.read(), out, pfx, "pw", page_index=0, box=None)
    tab = main_window.open_path(out)
    assert tab.has_signatures()


def test_pdf_to_docx_export(app, tmp_path):
    from PySide6.QtGui import QTextDocument
    src = S.make_pdf(str(tmp_path / "x.pdf"), pages=2)
    with fitz.open(src) as doc:
        qd = QTextDocument()
        officeio.build(qd, officeio.items_from_pdf(doc), {"font": ("Calibri", 11)})
    out = str(tmp_path / "x.docx")
    officeio.write_docx(qd, out)
    back = QTextDocument()
    officeio.load_rich(out, back)
    assert "французских" in back.toPlainText()
    assert "Страница 2" in back.toPlainText()


def test_export_text_format_as_in_1_4(main_window, tmp_path, dialogs):
    """Экспорт текста PDF: текст каждой страницы + перевод строки + разрыв страницы (\f); запись атомарная."""
    _, tab = open_pdf(main_window, tmp_path, pages=3)
    out = tmp_path / "text.txt"
    dialogs.save_path = str(out)
    main_window.pdf.export_text()
    data = out.read_text(encoding="utf-8")
    assert data.count("\f") == 3
    assert "Страница 3" in data.replace("\xa0", " ")
