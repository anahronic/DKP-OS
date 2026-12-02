# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""LaTeX: открытие проекта, подсветка, компиляция встроенным Tectonic, SyncTeX."""
import os

import pymupdf as fitz
import pytest

import samples as S
from dkpreadeditor.latextab import LatexTab, find_tectonic


def test_open_detects_main_file(main_window, tmp_path):
    path = S.make_tex(str(tmp_path / "main.tex"))
    S.make_tex(str(tmp_path / "chapter.tex"), "\\section{Глава}\nТекст главы: ∑ α\n")
    tab = main_window.open_path(path)
    assert isinstance(tab, LatexTab)
    assert os.path.normcase(tab.main_file) == os.path.normcase(path)
    assert "\\documentclass" in tab.editor.toPlainText()


@pytest.mark.slow
@pytest.mark.network
@pytest.mark.timeout(300)
def test_compile_with_tectonic(main_window, tmp_path, qtbot):
    if not find_tectonic():
        pytest.skip("Tectonic не найден (приложение скачивает его при первой компиляции)")
    path = S.make_tex(str(tmp_path / "main.tex"))
    tab = main_window.open_path(path)
    tab.compile()
    qtbot.waitUntil(lambda: tab.process is None, timeout=280_000)
    pdf = tmp_path / "main.pdf"
    assert pdf.exists(), tab.log.toPlainText()[-2000:]
    with fitz.open(str(pdf)) as d:
        assert "Hello DKP" in d[0].get_text().replace("\xa0", " ")
    assert tab.pdf_path and os.path.normcase(tab.pdf_path) == os.path.normcase(str(pdf))
    assert tab.synctex is not None


def test_closing_tab_with_preview_does_not_touch_closed_pdf(main_window, tmp_path, qtbot):
    """KL-020 (было до реорганизации): таймер предпросмотра рисовал закрытый PDF после закрытия вкладки."""
    tex = S.make_tex(str(tmp_path / "main.tex"))
    S.make_pdf(str(tmp_path / "main.pdf"), pages=3)   # уже скомпилированный PDF показывается в предпросмотре
    tab = main_window.open_path(tex)
    assert tab.preview.doc is not None and len(tab.preview.doc) == 3
    main_window.close_tab(main_window.tabs.indexOf(tab))
    qtbot.wait(100)                                    # даём сработать отложенным таймерам
