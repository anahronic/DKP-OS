# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.06 — действия меню выполняются через реестр команд."""
import pytest
from PySide6.QtGui import QAction

import samples as S
from dkpreadeditor.core.commands import REGISTRY, Caller, CommandError
from dkpreadeditor.shell.commands_ui import PROPERTY

COMMAND_MENUS = ("&Файл", "&Правка", "&Вид", "&Страницы", "&Справка")
DYNAMIC_SUBMENUS = ("Недавние файлы",)


def menu_actions(mw, title):
    menu = next(a.menu() for a in mw.menuBar().actions() if a.text() == title)
    out = []

    def walk(m):
        for a in m.actions():
            if a.isSeparator():
                continue
            if a.menu() is not None:
                if a.text() not in DYNAMIC_SUBMENUS:
                    walk(a.menu())
                continue
            out.append(a)
    walk(menu)
    return out


@pytest.mark.parametrize("title", COMMAND_MENUS)
def test_every_menu_action_is_a_registered_command(main_window, title):
    actions = menu_actions(main_window, title)
    assert actions
    missing = [a.text() for a in actions if not a.property(PROPERTY)]
    assert missing == [], f"{title}: без команды {missing}"
    for a in actions:
        cmd = REGISTRY.get(a.property(PROPERTY))
        assert cmd is not None and cmd.title, a.text()


def test_command_ids_are_unique_per_action(main_window):
    ids = [a.property(PROPERTY) for a in main_window.findChildren(QAction) if a.property(PROPERTY)]
    assert len(ids) == len(set(ids))
    assert len(ids) >= 60


def test_menu_and_registry_share_one_implementation(main_window, tmp_path):
    path = S.make(tmp_path, ".txt")
    tab = main_window.open_path(path)
    tab.editor.appendPlainText("через реестр ✓")
    assert tab.modified
    REGISTRY.execute("file.save")           # как из палитры или скрипта
    assert not tab.modified
    tab.editor.appendPlainText("через меню")
    n = len(REGISTRY.journal)
    main_window.act_save.trigger()           # меню
    assert not tab.modified
    last = list(REGISTRY.journal)[n:]
    assert [(e.command_id, e.caller_kind, e.ok) for e in last] == [("file.save", "ui", True)]


def test_checkable_command_syncs_action(main_window):
    REGISTRY.execute("view.sidebar", {"on": False})
    assert not main_window.act_sidebar.isChecked()
    REGISTRY.execute("view.sidebar")         # без параметра — переключить
    assert main_window.act_sidebar.isChecked()


def test_context_blocks_pdf_commands_without_pdf_tab(main_window, tmp_path):
    with pytest.raises(CommandError) as e:
        REGISTRY.execute("pdf.pages.insert_blank")
    assert e.value.code == "context_unavailable"
    tab = main_window.open_path(S.make_pdf(str(tmp_path / "a.pdf"), pages=2))
    REGISTRY.execute("pdf.pages.insert_blank")
    assert len(tab.doc) == 3
    REGISTRY.execute("pdf.pages.rotate_cw")
    assert tab.doc[tab.current_page].rotation == 90


def test_agent_needs_permissions(main_window, tmp_path):
    main_window.open_path(S.make(tmp_path, ".txt"))
    reader = Caller("agent", "test-agent", permissions={"read"})
    with pytest.raises(CommandError) as e:
        REGISTRY.execute("file.save", caller=reader)
    assert e.value.code == "permission_denied"
    visible = {c.id for c in REGISTRY.available(reader)}
    assert "edit.copy" in visible and "file.save" not in visible and "file.open" not in visible
