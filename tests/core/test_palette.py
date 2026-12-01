# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""DKP-DEV-001.09 — палитра команд."""
from PySide6.QtCore import Qt

import samples as S
from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.shell.palette import matching_commands, score


def ids(cmds):
    return [c.id for c in cmds]


def test_score_prefers_prefix_and_requires_all_words():
    assert score("сохр", "Сохранить", "file.save") > score("ранить", "Сохранить", "file.save") > 0
    assert score("save", "Сохранить", "file.save") > 0          # по идентификатору
    assert score("сохр печать", "Сохранить", "file.save") == 0  # все слова обязательны
    assert score("", "x", "a.b") == 1


def test_palette_hides_commands_unavailable_in_context(main_window, tmp_path):
    assert "pdf.pages.rotate_cw" not in ids(matching_commands(""))
    assert "app.command_palette" not in ids(matching_commands(""))
    main_window.open_path(S.make_pdf(str(tmp_path / "a.pdf"), pages=2))
    assert "pdf.pages.rotate_cw" in ids(matching_commands("повернуть"))


def test_palette_executes_through_registry(main_window, tmp_path, qtbot):
    tab = main_window.open_path(S.make_pdf(str(tmp_path / "a.pdf"), pages=2))
    REGISTRY.execute("app.command_palette")
    pal = main_window._palette
    # QTest.keyClicks синтезирует только ASCII-клавиши (на кириллице Qt завершает процесс через qFatal),
    # поэтому русский запрос задаётся напрямую; реальный ввод с клавиатуры это не затрагивает
    pal.search.setText("вставить пустую")
    assert pal.list.currentItem().data(Qt.UserRole) == "pdf.pages.insert_blank"
    n = len(REGISTRY.journal)
    qtbot.keyClick(pal.search, Qt.Key_Return)
    assert len(tab.doc) == 3
    entry = list(REGISTRY.journal)[n]
    assert (entry.command_id, entry.caller_kind, entry.ok) == ("pdf.pages.insert_blank", "palette", True)


def test_palette_arrow_navigation(main_window, qtbot):
    pal = main_window.show_command_palette()
    assert pal.list.count() > 3
    qtbot.keyClick(pal, Qt.Key_Down)
    assert pal.list.currentRow() == 1
    qtbot.keyClick(pal, Qt.Key_Up)
    qtbot.keyClick(pal, Qt.Key_Up)
    assert pal.list.currentRow() == 0
    pal.close()


def test_palette_items_show_title_and_id_without_elision(main_window):
    """Пункт — две строки (название и идентификатор команды); высота строки вмещает обе (найдено на
    снимке интерфейса в 1.15: вторая строка обрезалась, к названию добавлялось «…»)."""
    pal = main_window.show_command_palette()
    it = pal.list.item(0)
    title, cmd_id = it.text().split("\n")
    assert title and cmd_id == it.data(Qt.UserRole)
    assert it.sizeHint().height() >= 2 * pal.list.fontMetrics().lineSpacing()
    pal.close()
