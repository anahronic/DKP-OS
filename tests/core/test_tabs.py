# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.05 — единая модель вкладки."""
import pymupdf as fitz
import pytest

import samples as S
from dkpreadeditor.core.events import BUS
from dkpreadeditor.core.tabs import TabProtocol, capabilities, conforms, tab_info

EXPECTED = {
    ".pdf": ("pdf", {"save", "save_as", "undo", "redo"}),
    ".docx": ("rich", {"save", "save_as", "print", "export_pdf", "undo", "redo", "copy", "select_all", "find",
                       "replace", "zoom"}),
    ".txt": ("plain", {"save", "save_as", "print", "undo", "find", "replace"}),
    ".tex": ("latex", {"save", "save_as", "print", "export_pdf", "find", "replace"}),
    ".epub": ("book", {"save_as", "print", "export_pdf", "find", "copy", "zoom"}),
}


@pytest.mark.parametrize("ext", list(EXPECTED))
def test_every_tab_kind_conforms(main_window, tmp_path, ext):
    tab = main_window.open_path(S.make(tmp_path, ext))
    kind, must_have = EXPECTED[ext]
    assert conforms(tab) == [], conforms(tab)
    assert isinstance(tab, TabProtocol)
    assert tab.tab_kind == kind
    assert must_have <= capabilities(tab), must_have - capabilities(tab)
    info = tab_info(tab)
    assert info["kind"] == kind and info["path"] == tab.path and info["modified"] is False


def test_pdf_tab_save_through_protocol(main_window, tmp_path):
    path = S.make_pdf(str(tmp_path / "p.pdf"), pages=2)
    tab = main_window.open_path(path)
    tab.insert_blank(0)
    assert tab.modified
    assert tab.save()
    assert not tab.modified
    with fitz.open(path) as d:
        assert len(d) == 3


def test_replace_action_follows_capabilities(main_window, tmp_path):
    main_window.open_path(S.make(tmp_path, ".pdf"))
    assert not main_window.act_replace.isEnabled()
    main_window.open_path(S.make(tmp_path, ".txt"))
    assert main_window.act_replace.isEnabled()


def test_tab_activated_event(main_window, tmp_path):
    got = []
    with BUS.subscribe("tab.activated", got.append):
        a = main_window.open_path(S.make(tmp_path, ".txt", name="a"))
        main_window.open_path(S.make(tmp_path, ".pdf", name="b"))
        main_window.tabs.setCurrentWidget(a)
    kinds = [e.data["kind"] for e in got]
    assert kinds[-1] == "plain" and "pdf" in kinds
    assert all("text" not in e.data for e in got)  # содержимое документа в событие не попадает


def test_conforms_reports_problems():
    class Bad:
        tab_kind = "spreadsheet"

    assert conforms(Bad())
    assert capabilities(None) == frozenset() and tab_info(None) is None
