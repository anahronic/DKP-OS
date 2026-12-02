# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.12 — прототип рабочей среды: панели, журнал, сеанс."""
import os

import pytest

import samples as S
from dkpreadeditor.core.commands import REGISTRY, CommandError
from dkpreadeditor.utils import settings


def test_panels_are_commands_and_toggle(main_window):
    ws = main_window.workspace
    REGISTRY.execute("view.panel_files", {"on": True})
    REGISTRY.execute("view.panel_log", {"on": True})
    assert ws.files.isVisibleTo(main_window) and ws.log.isVisibleTo(main_window)
    REGISTRY.execute("view.panel_files")  # переключение
    assert not ws.files.isVisibleTo(main_window)


def test_files_panel_follows_document_and_opens_files(main_window, tmp_path, qtbot):
    ws = main_window.workspace
    a = S.make(tmp_path, ".txt", name="first")
    b = S.make(tmp_path, ".docx", name="second")
    main_window.open_path(a)
    assert os.path.normcase(ws.files.root) == os.path.normcase(str(tmp_path))
    idx = ws.files.model.index(b)
    ws.files.open_index(idx)
    assert main_window.tabs.count() == 2
    assert os.path.normcase(main_window.tabs.currentWidget().path) == os.path.normcase(b)


def test_open_path_command_validates_params(main_window, tmp_path):
    with pytest.raises(CommandError) as e:
        REGISTRY.execute("file.open_path", {})
    assert e.value.code == "invalid_params"
    assert REGISTRY.execute("file.open_path", {"path": S.make(tmp_path, ".pdf")}) is True


def test_log_panel_receives_events(main_window, tmp_path, qtbot):
    log = main_window.workspace.log
    main_window.open_path(S.make(tmp_path, ".txt"))
    REGISTRY.execute("view.zoom_in")
    items = [log.list.item(i).text() for i in range(log.list.count())]
    assert any(t.startswith("document.opened") for t in items)
    assert any("command.executed" in t and "view.zoom_in" in t for t in items)
    assert all("Съешь" not in t for t in items)  # содержимое документов в журнал не попадает


def test_session_save_and_restore(main_window, tmp_path, app, qtbot):
    from dkpreadeditor.mainwindow import MainWindow
    a = S.make(tmp_path, ".txt", name="a")
    b = S.make(tmp_path, ".pdf", name="b")
    main_window.open_path(a)
    main_window.open_path(b)
    main_window.tabs.setCurrentIndex(0)
    main_window.workspace.save()
    s = settings()
    assert [os.path.normcase(p) for p in s.value("session/tabs", type=list)] == [os.path.normcase(a), os.path.normcase(b)]
    s.setValue("session/restore", True)
    try:
        w2 = MainWindow()
        qtbot.addWidget(w2)
        w2.workspace.startup()
        assert w2.tabs.count() == 2
        assert os.path.normcase(w2.tabs.currentWidget().path) == os.path.normcase(a)
        for i in reversed(range(w2.tabs.count())):
            w2.close_tab(i)
    finally:
        s.setValue("session/restore", False)
        from dkpreadeditor.core.commands import REGISTRY as R
        R.services["main_window"] = main_window


def test_restore_disabled_by_default_and_missing_files_skipped(main_window, tmp_path):
    s = settings()
    assert s.value("session/restore", False, type=bool) is False
    s.setValue("session/tabs", [str(tmp_path / "gone.pdf")])
    assert main_window.workspace.restore_session() == 0


def test_dock_layout_persisted(main_window):
    REGISTRY.execute("view.panel_log", {"on": True})
    main_window.workspace.save()
    assert settings().value("workspace/state") is not None
