# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.08 — контекстные панели инструментов, которые объявляют студии."""
import pytest
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QToolBar

import samples as S
from dkpreadeditor.core.events import BUS
from dkpreadeditor.shell.contextual import ContextualToolbars
from dkpreadeditor.toolbars import REGISTRY


def shown(window, bar_id):
    d = next(d for d in window.context_bars.declarations() if d.bar_id == bar_id)
    if d.toolbar is not None:
        return not d.toolbar.isHidden()
    return all(a.isVisible() for a in d.actions)


def test_pdf_studio_declares_its_toolbars(main_window):
    decl = {d.bar_id: d for d in main_window.context_bars.declarations()}
    assert {"pdf.annot", "pdf.props", "pdf.main.tools"} <= set(decl)
    assert all(decl[i].studio == "pdf" and decl[i].kinds == {"pdf"} for i in ("pdf.annot", "pdf.props"))
    assert decl["pdf.main.tools"].actions == tuple(main_window.pdf_tb_actions)


def test_toolbars_switch_when_tab_changes(main_window, tmp_path):
    assert main_window.context_bars.visible() == []          # стартовый экран: панелей студий нет
    pdf = main_window.open_path(S.make(tmp_path, ".pdf"))
    assert main_window.context_bars.visible() == ["pdf.annot", "pdf.props", "pdf.main.tools"]
    assert shown(main_window, "pdf.annot") and shown(main_window, "pdf.main.tools")
    txt = main_window.open_path(S.make(tmp_path, ".txt"))
    assert main_window.context_bars.visible() == []
    assert not shown(main_window, "pdf.annot") and not shown(main_window, "pdf.props")
    assert not shown(main_window, "pdf.main.tools")
    main_window.tabs.setCurrentWidget(pdf)
    assert shown(main_window, "pdf.annot")
    main_window.tabs.setCurrentWidget(txt)
    assert not shown(main_window, "pdf.annot")


def test_new_studio_toolbar_without_touching_main_window(main_window, tmp_path):
    """Gate 1: студия подключает свою панель объявлением, без правки оболочки."""
    tb = QToolBar("Test studio")
    main_window.addToolBar(tb)
    act = QAction("Plain-only action", main_window)
    main_window.context_bars.declare("test.plain", kinds={"plain", "rich"}, toolbar=tb, studio="test")
    main_window.context_bars.declare("test.plain.shared", kinds={"plain"}, actions=[act], studio="test")
    assert tb.isHidden()
    main_window.open_path(S.make(tmp_path, ".txt"))
    assert not tb.isHidden() and act.isVisible()
    main_window.open_path(S.make(tmp_path, ".pdf"))
    assert tb.isHidden() and not act.isVisible()
    main_window.open_path(S.make(tmp_path, ".docx"))
    assert not tb.isHidden() and not act.isVisible()
    with pytest.raises(ValueError):
        main_window.context_bars.declare("test.plain", kinds={"plain"}, toolbar=tb)


def test_user_hidden_bar_stays_hidden_and_applies_immediately(main_window, tmp_path):
    main_window.open_path(S.make(tmp_path, ".pdf"))
    try:
        REGISTRY.set_bar_visible("pdf.props", False)          # настройка пользователя применяется сразу
        assert not shown(main_window, "pdf.props") and shown(main_window, "pdf.annot")
        main_window.open_path(S.make(tmp_path, ".pdf", name="second"))
        assert not shown(main_window, "pdf.props")
    finally:
        REGISTRY.set_bar_visible("pdf.props", True)
    assert shown(main_window, "pdf.props")


def test_fullscreen_hides_studio_bars_and_restores_by_kind(main_window, tmp_path):
    main_window.open_path(S.make(tmp_path, ".pdf"))
    main_window.act_fullscreen.trigger()  # включить
    assert not shown(main_window, "pdf.annot")
    main_window.act_fullscreen.trigger()  # выключить
    assert shown(main_window, "pdf.annot")
    main_window.open_path(S.make(tmp_path, ".txt"))
    main_window.act_fullscreen.trigger()  # включить
    main_window.act_fullscreen.trigger()  # выключить
    assert not shown(main_window, "pdf.annot")              # выход из полноэкранного режима — по виду вкладки


def test_toolbars_changed_event(main_window, tmp_path):
    got = []
    with BUS.subscribe("shell.toolbars_changed", got.append):
        main_window.open_path(S.make(tmp_path, ".pdf"))
        main_window.open_path(S.make(tmp_path, ".txt"))
    assert got[-1].data == {"kind": "plain", "visible": []}
    assert any(e.data["kind"] == "pdf" and "pdf.annot" in e.data["visible"] for e in got)


def test_manager_validates_declarations(app):
    bars = ContextualToolbars()
    with pytest.raises(ValueError):
        bars.declare("empty", kinds={"pdf"})
    tb = QToolBar()
    bars.declare("x", kinds={"latex"}, toolbar=tb)
    assert bars.sync("latex") == ["x"] and bars.sync(None) == []
    assert bars.sync("latex", bars_allowed=False) == []
