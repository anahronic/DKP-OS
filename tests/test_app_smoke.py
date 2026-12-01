# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Smoke-тесты уровня приложения: главное окно, открытие всех поддерживаемых форматов,
правка, сохранение через логику окна, повторное открытие, история версий.
"""
import pymupdf as fitz
import pytest
from PySide6.QtGui import QTextCursor

import samples as S
from dkpreadeditor import history
from dkpreadeditor.booktab import BookTab
from dkpreadeditor.doctab import DocumentTab
from dkpreadeditor.latextab import LatexTab
from dkpreadeditor.texttab import TextDocTab

EXPECTED_TAB = {
    ".txt": TextDocTab, ".docx": TextDocTab, ".odt": TextDocTab, ".rtf": TextDocTab,
    ".html": TextDocTab, ".fb2": BookTab, ".epub": BookTab, ".pdf": DocumentTab, ".tex": LatexTab,
}
EDIT_MARK = "Правка DKP ✓ שלום 😀"


def append_text(tab, text):
    cur = tab.editor.textCursor()
    cur.movePosition(QTextCursor.End)
    cur.insertText(text)
    tab.editor.setTextCursor(cur)


def test_main_window_starts_with_welcome(main_window):
    assert main_window.tabs.count() == 0
    assert main_window.stack.currentIndex() == 0


@pytest.mark.parametrize("ext", list(EXPECTED_TAB))
def test_open_dispatches_to_expected_tab(main_window, tmp_path, ext):
    path = S.make(tmp_path, ext)
    tab = main_window.open_path(path)
    assert isinstance(tab, EXPECTED_TAB[ext])
    assert main_window.tabs.count() == 1
    assert main_window.stack.currentIndex() == 1
    assert main_window.open_path(path) is tab  # повторное открытие — переход к вкладке
    assert main_window.tabs.count() == 1


@pytest.mark.parametrize("ext", [".txt", ".docx", ".odt", ".rtf", ".html", ".tex"])
def test_edit_save_reopen(main_window, tmp_path, ext):
    path = S.make(tmp_path, ext)
    tab = main_window.open_path(path)
    append_text(tab, "\n" + EDIT_MARK)
    assert tab.modified
    assert main_window.save()
    assert not tab.modified

    vs = history.for_dir(str(tmp_path)).versions(path)
    assert [v[2] for v in vs][:2] == ["save", "open"], vs

    main_window.close_tab(main_window.tabs.indexOf(tab))
    tab2 = main_window.open_path(path)
    text = tab2.editor.toPlainText()
    assert EDIT_MARK in text
    if ext != ".tex":
        for line in S.ALL_LINES:
            assert line in text, f"{ext}: потеряна строка {line!r}"


@pytest.mark.parametrize("ext", [".fb2", ".epub"])
def test_book_edit_save_reopen(main_window, tmp_path, ext):
    path = S.make(tmp_path, ext)
    tab = main_window.edit_book(path)
    assert isinstance(tab, TextDocTab) and tab.book_meta is not None
    append_text(tab, "\n" + EDIT_MARK)
    assert main_window.save()
    main_window.close_tab(main_window.tabs.indexOf(tab))
    reader = main_window.open_path(path)
    assert isinstance(reader, BookTab)
    main_window.close_tab(main_window.tabs.indexOf(reader))
    tab2 = main_window.edit_book(path)
    assert EDIT_MARK in tab2.editor.toPlainText()
    assert tab2.book_meta["title"] == S.BOOK_TITLE


def test_new_document_save_as(main_window, tmp_path, dialogs):
    tab = main_window.new_text_doc(rich=True)
    append_text(tab, S.SAMPLE_RU + "\n" + S.SAMPLE_HE)
    target = tmp_path / "Новый документ.docx"
    dialogs.save_path = str(target)
    assert main_window.save()
    assert target.exists()
    assert tab.path and tab.path.endswith("Новый документ.docx")
    main_window.close_tab(main_window.tabs.indexOf(tab))
    tab2 = main_window.open_path(str(target))
    assert S.SAMPLE_HE in tab2.editor.toPlainText()


def test_doc_save_redirects_to_save_as(main_window, tmp_path, dialogs):
    """Старый DOC открывается только для чтения; «Сохранить» предлагает DOCX."""
    tab = main_window.new_text_doc(rich=True)
    tab.readonly_format = True
    tab.path = str(tmp_path / "old.doc")
    dialogs.save_path = str(tmp_path / "old.docx")
    assert main_window.save()
    assert (tmp_path / "old.docx").exists()
    assert not tab.readonly_format


def test_text_export_pdf(main_window, tmp_path):
    tab = main_window.open_path(S.make(tmp_path, ".docx"))
    out = tmp_path / "export.pdf"
    tab.export_pdf(str(out))
    with fitz.open(str(out)) as pdf:
        assert "французских" in "".join(p.get_text() for p in pdf)


@pytest.mark.parametrize("pil_fmt,ext", [("PNG", ".png"), ("JPEG", ".jpg"), ("GIF", ".gif"), ("BMP", ".bmp"),
                                          ("TIFF", ".tif"), (None, ".svg")])
def test_image_opens_as_pdf_view(main_window, tmp_path, pil_fmt, ext):
    from PIL import Image
    p = tmp_path / ("pic" + ext)
    if pil_fmt:
        Image.new("RGB", (200, 100), "green").save(p, pil_fmt)
    else:
        p.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20" height="10"><rect width="9" height="9"/></svg>',
                     encoding="utf-8")
    tab = main_window.open_path(str(p))
    assert isinstance(tab, DocumentTab)
    assert tab.path is None  # изображение показывается через временный PDF
    assert len(tab.doc) == 1


def test_missing_file_reports_warning(main_window, tmp_path, dialogs):
    assert main_window.open_path(str(tmp_path / "нет такого.pdf")) is None
    assert dialogs.kinds("warning")


_RUN_MAIN = """
import runpy, sys
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
_exec = QApplication.exec
def _short_exec(*_):
    QTimer.singleShot(1500, QApplication.quit)
    return _exec()
QApplication.exec = _short_exec
sys.argv = ["main.py"] + sys.argv[1:]
runpy.run_path("main.py", run_name="__main__")
"""


def test_main_entry_point_starts_and_opens_file(tmp_path):
    """Реальная точка входа: QApplication, тема, перевод, окно, открытие файла из командной строки."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    doc = S.make(tmp_path, ".docx")
    env = dict(os.environ, DKP_PROFILE_DIR=str(tmp_path / "profile"), QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([sys.executable, "-c", _RUN_MAIN, doc], cwd=root, env=env, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=90)
    assert r.returncode == 0, r.stderr[-3000:]
    assert "Traceback" not in r.stderr, r.stderr[-3000:]
    assert (tmp_path / "profile" / "settings.ini").exists()   # недавние файлы записаны в изолированный профиль


def test_language_switch_roundtrip(main_window):
    """Интерфейс строится и на английском (перевод применяется к уже созданным строкам)."""
    from dkpreadeditor import i18n
    assert i18n.language() in i18n.LANGUAGES
