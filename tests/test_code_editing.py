# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code Studio 2B (S-23 §2): сворачивание (в том числе вложенное) и мультикурсор с множественным выделением;
отмена и повтор, совместимость с сохранением, подсветкой и правками извне."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication, QTextCursor
from PySide6.QtTest import QTest

from dkpreadeditor.studios.code import folding
from dkpreadeditor.studios.code.languages import BY_ID

PY = """class A:
    def one(self):
        x = 1
        if x:
            return 2
        return 3

    def two(self):
        return 4


def free():
    pass
"""


def lines(text):
    return text.split("\n")


# ---------------------------------------------------------------------- области
def test_indent_regions_are_nested():
    r = folding.regions(lines(PY), "python")
    assert r[0] == 8            # class A — до последней непустой строки класса
    assert r[1] == 5 and r[3] == 4 and r[7] == 8 and r[11] == 12
    assert 9 not in r and 2 not in r


def test_brace_regions_skip_strings_and_comments():
    js = ['function f() {', '  const s = "}{";  // } comment', '  /* { */', '  if (a) {', '    g([', '      1,',
          '    ]);', '  }', '}']
    r = folding.regions(js, BY_ID["javascript"])
    assert r[0] == 7 and r[3] == 6 and r[4] == 5      # закрывающая строка остаётся видимой


def test_json_and_mismatched_brackets():
    r = folding.regions(['{', '  "a": [', '    1', '  ]', '}'], BY_ID["json"])
    assert r == {0: 3, 1: 2}
    # лишняя закрывающая скобка не ломает остальные области
    r = folding.regions(['{', ')', '  x', '}'], BY_ID["c"])
    assert r == {0: 2}


def test_markdown_regions_ignore_code_fences():
    md = ["# Title", "text", "## Sub", "a", "```", "# not a heading", "```", "## Sub2", "b", "", "# Next", "c"]
    r = folding.regions(md, "markdown")
    assert r == {0: 8, 2: 6, 7: 8, 10: 11}


# ---------------------------------------------------------------------- сворачивание в редакторе
@pytest.fixture
def py_tab(main_window, tmp_path):
    f = tmp_path / "a.py"
    f.write_text(PY, encoding="utf-8")
    tab = main_window.code.open_file(str(f))
    yield tab, f


def visible(ed, n):
    return ed.document().findBlockByNumber(n).isVisible()


def test_fold_unfold_keeps_text_and_saves_everything(py_tab):
    tab, f = py_tab
    ed = tab.editor
    assert ed.fold(1)
    assert not visible(ed, 2) and not visible(ed, 5) and visible(ed, 1) and visible(ed, 7)
    assert ed.toPlainText() == PY and ed.folded_lines() == [1]
    ed.textCursor()
    c = ed.textCursor()
    c.setPosition(ed.document().findBlockByNumber(8).position() + len("        return "))
    c.insertText("40 + ")
    assert tab.save()
    assert "return 40 + 4" in f.read_text(encoding="utf-8") and "if x:" in f.read_text(encoding="utf-8")
    assert ed.unfold(1) and all(visible(ed, n) for n in range(ed.blockCount()))


def test_nested_folds_survive_unfolding_the_outer(py_tab):
    ed = py_tab[0].editor
    assert ed.fold(3) and ed.fold(0)
    assert not visible(ed, 1) and not visible(ed, 4)
    assert ed.unfold(0)
    assert visible(ed, 1) and visible(ed, 3) and not visible(ed, 4)   # внутренняя осталась свёрнутой
    assert ed.unfold(3) and visible(ed, 4)


def test_edit_inside_folded_region_unfolds_it(py_tab, qtbot):
    ed = py_tab[0].editor
    ed.fold(1)
    c = QTextCursor(ed.document().findBlockByNumber(4))
    c.insertText("# changed\n")           # правка извне (замена, языковой сервер, отмена)
    qtbot.waitUntil(lambda: visible(ed, 4), timeout=2000)
    assert ed.folded_lines() == []


def test_undo_restores_text_and_unfolds_changed_region(py_tab, qtbot):
    ed = py_tab[0].editor
    c = QTextCursor(ed.document().findBlockByNumber(2))
    c.movePosition(QTextCursor.EndOfBlock)
    c.insertText("  # note")
    ed.fold(1)
    ed.undo()
    qtbot.waitUntil(lambda: visible(ed, 2), timeout=2000)
    assert ed.toPlainText() == PY
    ed.redo()
    assert "# note" in ed.toPlainText()


def test_go_to_line_inside_fold_unfolds(py_tab):
    ed = py_tab[0].editor
    ed.fold(1)
    assert ed.go_to_line(5)
    assert visible(ed, 4) and ed.textCursor().blockNumber() == 4


def test_arrow_down_skips_folded_region(py_tab):
    ed = py_tab[0].editor
    ed.fold(1)
    ed.setFocus()
    c = ed.textCursor()
    c.setPosition(ed.document().findBlockByNumber(1).position())
    ed.setTextCursor(c)
    QTest.keyClick(ed, Qt.Key_Down)
    assert ed.textCursor().blockNumber() == 6 and ed.folded_lines() == [1]
    QTest.keyClick(ed, Qt.Key_Up)
    assert ed.textCursor().blockNumber() == 1 and ed.folded_lines() == [1]


def test_header_that_stops_being_a_header_is_unfolded(py_tab, qtbot):
    ed = py_tab[0].editor
    ed.fold(11)
    assert not visible(ed, 12)
    c = QTextCursor(ed.document().findBlockByNumber(12))
    c.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
    c.removeSelectedText()                # тело функции удалено — областей больше нет
    qtbot.waitUntil(lambda: ed.folded_lines() == [], timeout=2000)
    assert all(visible(ed, n) for n in range(ed.blockCount()))


def test_fold_all_and_gutter_click(py_tab):
    ed = py_tab[0].editor
    assert ed.fold_all() == 5
    assert visible(ed, 0) and visible(ed, 11) and not visible(ed, 1)
    assert ed.unfold_all() == 5
    x_fold = ed.numbers.width() - ed.gutter_fold_width + 2
    ed.gutter_pressed(11, x_fold)
    assert ed.is_folded(11)
    ed.gutter_pressed(11, x_fold)
    assert not ed.is_folded(11)


def test_highlighting_unaffected_by_folding(py_tab):
    ed = py_tab[0].editor
    before = [r.format.foreground().color().name() for r in ed.document().findBlockByNumber(4).layout().formats()]
    ed.fold(1)
    ed.unfold(1)
    after = [r.format.foreground().color().name() for r in ed.document().findBlockByNumber(4).layout().formats()]
    assert before == after and before


def test_fold_commands(py_tab, main_window):
    from dkpreadeditor.core.commands import REGISTRY
    ed = py_tab[0].editor
    c = ed.textCursor()
    c.setPosition(ed.document().findBlockByNumber(7).position())
    ed.setTextCursor(c)
    REGISTRY.execute("code.fold")
    assert ed.is_folded(7)
    REGISTRY.execute("code.unfold")
    assert not ed.is_folded(7)
    REGISTRY.execute("code.fold_all")
    assert len(ed.folded_lines()) == 5
    REGISTRY.execute("code.unfold_all")
    assert ed.folded_lines() == []


# ---------------------------------------------------------------------- мультикурсор
@pytest.fixture
def txt_tab(main_window, tmp_path):
    f = tmp_path / "m.py"
    f.write_text("foo = 1\nfoo = 2\nfoo = 3\nbar = foo\n", encoding="utf-8")
    tab = main_window.code.open_file(str(f))
    tab.editor.setFocus()
    yield tab


def test_vertical_cursors_type_and_single_undo(txt_tab):
    ed = txt_tab.editor
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(0)))
    QTest.keyClick(ed, Qt.Key_Down, Qt.ControlModifier | Qt.AltModifier)
    QTest.keyClick(ed, Qt.Key_Down, Qt.ControlModifier | Qt.AltModifier)
    assert ed.cursor_count() == 3
    QTest.keyClicks(ed, "x_")
    assert ed.toPlainText() == "x_foo = 1\nx_foo = 2\nx_foo = 3\nbar = foo\n"
    ed.undo()                       # нажатие клавиши всеми курсорами — один шаг отмены сразу для всех
    assert ed.toPlainText() == "xfoo = 1\nxfoo = 2\nxfoo = 3\nbar = foo\n"
    ed.undo()
    assert ed.toPlainText() == "foo = 1\nfoo = 2\nfoo = 3\nbar = foo\n"
    ed.redo()
    ed.redo()
    assert ed.toPlainText().count("x_foo") == 3


def test_ctrl_d_next_occurrence_is_taken_from_the_pdf_shortcut(txt_tab, main_window):
    ed = txt_tab.editor
    c = QTextCursor(ed.document())
    c.setPosition(0)
    c.setPosition(3, QTextCursor.KeepAnchor)
    ed.setTextCursor(c)
    QTest.keyClick(ed, Qt.Key_D, Qt.ControlModifier)   # Ctrl+D у меню — «Свойства PDF»; в редакторе — вхождение
    assert ed.cursor_count() == 2 and ed.textCursor().blockNumber() == 1
    QTest.keyClicks(ed, "baz")
    assert ed.toPlainText().splitlines()[:3] == ["baz = 1", "baz = 2", "foo = 3"]
    ed.undo()                                       # последний символ — у обоих вхождений сразу
    assert ed.toPlainText().splitlines()[:2] == ["ba = 1", "ba = 2"]
    ed.undo()
    ed.undo()                                       # первое нажатие заменило оба выделения — один шаг
    assert ed.toPlainText().splitlines()[:3] == ["foo = 1", "foo = 2", "foo = 3"]


def test_select_all_occurrences_backspace_and_escape(txt_tab):
    ed = txt_tab.editor
    c = QTextCursor(ed.document())
    c.setPosition(1)
    ed.setTextCursor(c)
    QTest.keyClick(ed, Qt.Key_L, Qt.ControlModifier | Qt.ShiftModifier)
    assert ed.cursor_count() == 4
    QTest.keyClick(ed, Qt.Key_Backspace)
    assert ed.toPlainText() == " = 1\n = 2\n = 3\nbar = \n"
    QTest.keyClick(ed, Qt.Key_Escape)
    assert ed.cursor_count() == 1


def test_copy_paste_distributes_lines_and_moves_all(txt_tab):
    ed = txt_tab.editor
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(0)))
    ed.add_cursor_vertical(1)
    ed.add_cursor_vertical(1)
    QTest.keyClick(ed, Qt.Key_End, Qt.ShiftModifier)          # выделить строки всеми курсорами
    QTest.keyClick(ed, Qt.Key_C, Qt.ControlModifier)
    assert QGuiApplication.clipboard().text() == "foo = 1\nfoo = 2\nfoo = 3"
    QTest.keyClick(ed, Qt.Key_End)
    QTest.keyClicks(ed, " #")
    QTest.keyClick(ed, Qt.Key_V, Qt.ControlModifier)          # по строке буфера на курсор
    assert ed.toPlainText().splitlines()[:3] == ["foo = 1 #foo = 1", "foo = 2 #foo = 2", "foo = 3 #foo = 3"]


def test_enter_delete_and_tab_with_cursors(txt_tab):
    ed = txt_tab.editor
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(0)))
    ed.add_cursor_vertical(1)
    QTest.keyClick(ed, Qt.Key_Delete)
    QTest.keyClick(ed, Qt.Key_Tab)
    assert ed.toPlainText().splitlines()[:2] == ["    oo = 1", "    oo = 2"]
    QTest.keyClick(ed, Qt.Key_Return)
    assert ed.toPlainText().splitlines()[:4] == ["    ", "    oo = 1", "    ", "    oo = 2"]


def test_alt_click_toggles_cursor_and_plain_click_clears(txt_tab):
    ed = txt_tab.editor
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(0)))
    r = ed.cursorRect(QTextCursor(ed.document().findBlockByNumber(2)))
    pt = QPoint(r.x() + 2, r.center().y())
    QTest.mouseClick(ed.viewport(), Qt.LeftButton, Qt.AltModifier, pt)
    assert ed.cursor_count() == 2
    QTest.mouseClick(ed.viewport(), Qt.LeftButton, Qt.AltModifier, pt)
    assert ed.cursor_count() == 1
    QTest.mouseClick(ed.viewport(), Qt.LeftButton, Qt.AltModifier, pt)
    QTest.mouseClick(ed.viewport(), Qt.LeftButton, Qt.NoModifier, pt)
    assert ed.cursor_count() == 1


def test_cursors_skip_folded_lines_and_reset_on_new_text(py_tab):
    ed = py_tab[0].editor
    ed.fold(1)
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(1)))
    ed.add_cursor_vertical(1)
    assert sorted(c.blockNumber() for c in ed.all_cursors()) == [1, 6]
    ed.setPlainText("new text\n")                 # перечитан файл с диска
    assert ed.cursor_count() == 1 and ed.folded_lines() == []


def test_multi_cursor_commands(txt_tab):
    from dkpreadeditor.core.commands import REGISTRY
    ed = txt_tab.editor
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(0)))
    REGISTRY.execute("code.add_cursor_below")
    REGISTRY.execute("code.add_cursor_above")
    assert ed.cursor_count() == 2
    REGISTRY.execute("code.clear_cursors")
    assert ed.cursor_count() == 1
    REGISTRY.execute("code.select_all_occurrences")
    assert ed.cursor_count() == 4


# ---------------------------------------------------------------------- совместимость с LSP и автосохранением
@pytest.fixture
def fake_lsp(tmp_path):
    import sys
    from pathlib import Path
    from dkpreadeditor.utils import settings
    fake = Path(__file__).with_name("fake_lsp.py")
    settings().setValue("lsp/server/python", f'"{sys.executable}" "{fake}" "{tmp_path / "lsp.jsonl"}"')
    settings().setValue("lsp/enabled", True)
    yield
    settings().remove("lsp/server/python")
    settings().setValue("lsp/enabled", False)


def test_folding_and_multicursor_with_language_server(main_window, tmp_path, qtbot, fake_lsp):
    f = tmp_path / "s.py"
    f.write_text("def f():\n    BAD\n    x = 1\n    y = 2\n", encoding="utf-8", newline="\n")
    tab = main_window.code.open_file(str(f))
    ed = tab.editor
    qtbot.waitUntil(lambda: len(ed.diagnostics) == 1, timeout=20000)
    assert ed.fold(0) and len(ed.diagnostics) == 1           # сворачивание не меняет текст для сервера
    ed.unfold(0)
    ed.setFocus()
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(2)))
    ed.add_cursor_vertical(1)
    QTest.keyClicks(ed, "WARN ")                             # правка двумя курсорами → didChange
    qtbot.waitUntil(lambda: len(ed.diagnostics) == 3, timeout=20000)
    sev = sorted(s for _c, s, _m, _src in ed.diagnostics)
    assert sev == [1, 2, 2]


def test_autosave_writes_full_text_with_folds_and_cursors(main_window, tmp_path, qtbot):
    f = tmp_path / "auto.py"
    f.write_text(PY, encoding="utf-8")
    tab = main_window.code.open_file(str(f))
    ed = tab.editor
    ed.fold(1)
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(7)))
    ed.add_cursor_vertical(1)
    ed.multi_insert("#")
    from dkpreadeditor.core.autosave import SAVED
    assert main_window.autosave_result(tab).outcome == SAVED   # то же, что делает таймер автосохранения
    text = f.read_text(encoding="utf-8")
    assert "#    def two" in text and "#        return 4" in text and "if x:" in text   # свёрнутое тоже сохранено
