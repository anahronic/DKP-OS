# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Внешние изменения открытых файлов (ИИ-агент, другая программа): обновление без правок, конфликт при
правках, автосохранение не перезаписывает чужие изменения (решение координатора к Phase 2)."""
import os

from PySide6.QtGui import QTextCursor, QTextDocument
from PySide6.QtWidgets import QMessageBox, QPlainTextEdit

from dkpreadeditor.core.autosave import SAVED
from dkpreadeditor.core.diskstate import CHANGED, MISSING, SAME, DiskVersion
from dkpreadeditor.core.events import BUS
from dkpreadeditor.texttab import replace_text_minimal

_tick = [1_900_000_000 * 10**9]


def external_write(path, text):
    """Запись «другой программой»; время изменения заведомо новое (точность часов ФС не мешает)."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    _tick[0] += 10**9
    os.utime(path, ns=(_tick[0], _tick[0]))


def read(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


# ---------------------------------------------------------------------- модель версии на диске
def test_disk_version_states(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("one", encoding="utf-8")
    d = DiskVersion()
    assert d.check() == SAME          # ещё ничего не запомнено
    d.remember(str(f))
    assert d.check() == SAME
    os.utime(f, ns=(5 * 10**18, 5 * 10**18))
    assert d.check() == SAME          # «тронут», содержимое прежнее
    external_write(str(f), "two")
    assert d.check() == CHANGED
    d.acknowledge()
    assert d.check() == SAME          # пользователь оставил свою версию
    external_write(str(f), "three")
    assert d.check() == CHANGED       # новая внешняя версия — снова конфликт
    f.unlink()
    assert d.check() == MISSING
    d.acknowledge()
    assert d.check() == SAME
    f.write_text("back", encoding="utf-8")
    d.remember()
    assert d.check() == SAME


def test_replace_text_minimal_keeps_cursor_and_is_undoable(app):
    ed = QPlainTextEdit()
    doc = ed.document()
    ed.setPlainText("😀 head\nmiddle old\ntail line\n")
    doc.setModified(False)
    c = ed.textCursor()
    c.setPosition(doc.find("tail").position())
    ed.setTextCursor(c)
    tail_pos = ed.textCursor().position()
    assert replace_text_minimal(doc, "😀 head\nmiddle NEW text\ntail line\n")
    assert doc.toPlainText() == "😀 head\nmiddle NEW text\ntail line\n"
    assert ed.textCursor().position() == tail_pos + len(" NEW text") - len(" old")
    assert not replace_text_minimal(doc, doc.toPlainText())
    doc.undo()
    assert doc.toPlainText() == "😀 head\nmiddle old\ntail line\n"


# ---------------------------------------------------------------------- вкладки
def test_unmodified_code_tab_reloads(main_window, tmp_path):
    w = main_window
    f = tmp_path / "mod.py"
    f.write_text("a = 1\nb = 2\n", encoding="utf-8")
    tab = w.code.open_file(str(f))
    events = []
    sub = BUS.subscribe("document.reloaded", lambda ev: events.append(ev.data["path"]))
    try:
        assert w.diskwatch.check(tab) == SAME
        external_write(str(f), "a = 1\nb = 20\nc = 3\n")
        assert w.diskwatch.check(tab) == "reloaded"
    finally:
        sub.cancel()
    assert tab.editor.toPlainText() == "a = 1\nb = 20\nc = 3\n"
    assert not tab.modified
    assert events == [tab.path]
    tab.editor.document().undo()  # перечитывание можно отменить
    assert tab.editor.toPlainText() == "a = 1\nb = 2\n"


def test_modified_tab_conflict_autosave_does_not_overwrite(main_window, tmp_path):
    w = main_window
    f = tmp_path / "mod.py"
    f.write_text("x = 1\n", encoding="utf-8")
    tab = w.code.open_file(str(f))
    tab.editor.moveCursor(QTextCursor.End)
    tab.editor.insertPlainText("mine = True\n")
    assert tab.modified
    external_write(str(f), "x = 1\nagent = True\n")
    assert w.diskwatch.check(tab) == CHANGED
    assert tab.disk_bar is not None and not tab.disk_bar.isHidden()
    res = w.autosave_result(tab)
    assert not res.saved
    assert read(str(f)) == "x = 1\nagent = True\n"          # изменение агента на месте
    assert "mine = True" in tab.editor.toPlainText()        # правки пользователя на месте
    tab.keep_my_version()
    assert tab.disk_bar.isHidden()
    assert w.autosave_result(tab).outcome == SAVED
    assert read(str(f)).replace("\r\n", "\n") == "x = 1\nmine = True\n"
    assert w.diskwatch.check(tab) == SAME


def test_manual_save_asks_before_overwriting_external_change(main_window, tmp_path, dialogs):
    w = main_window
    f = tmp_path / "notes.py"
    f.write_text("v = 1\n", encoding="utf-8")
    tab = w.code.open_file(str(f))
    tab.editor.insertPlainText("# mine\n")
    external_write(str(f), "v = 2\n")
    dialogs.answer = QMessageBox.No          # «Нет» — показать различия
    assert w.save() is False
    assert read(str(f)) == "v = 2\n"
    assert any("изменён другой программой" in q for q in dialogs.kinds("question"))
    dialogs.answer = QMessageBox.Yes
    assert w.save() is True
    assert "# mine" in read(str(f))


def test_load_disk_version_and_diff(main_window, tmp_path):
    w = main_window
    f = tmp_path / "t.txt"
    f.write_text("base\n", encoding="utf-8")
    tab = w.open_path(str(f))
    tab.editor.insertPlainText("user ")
    external_write(str(f), "agent version\n")
    assert w.diskwatch.check(tab) == CHANGED
    dlg = tab.show_disk_diff()
    assert "agent version" in dlg.view.toPlainText() and "user base" in dlg.view.toPlainText()
    dlg.close()
    assert tab.load_disk_version()
    assert tab.editor.toPlainText() == "agent version\n" and not tab.modified
    assert tab.disk_bar.isHidden()


def test_deleted_file_is_not_recreated_by_autosave(main_window, tmp_path):
    w = main_window
    f = tmp_path / "gone.py"
    f.write_text("y = 1\n", encoding="utf-8")
    tab = w.code.open_file(str(f))
    tab.editor.insertPlainText("# edit\n")
    f.unlink()
    assert w.diskwatch.check(tab) == MISSING
    assert not w.autosave_result(tab).saved
    assert not f.exists()


def test_rich_document_reloads(main_window, tmp_path):
    w = main_window
    f = tmp_path / "page.html"
    f.write_text("<html><body><p>Первая версия</p></body></html>", encoding="utf-8")
    tab = w.open_path(str(f))
    assert tab.rich
    external_write(str(f), "<html><body><p>Вторая версия агента</p></body></html>")
    assert w.diskwatch.check(tab) == "reloaded"
    assert "Вторая версия агента" in tab.editor.toPlainText()
    assert not tab.modified


def test_latex_project_files(main_window, tmp_path, monkeypatch):
    from dkpreadeditor.latextab import LatexTab
    monkeypatch.setattr(LatexTab, "compile", lambda self, auto=False: None)
    w = main_window
    main = tmp_path / "main.tex"
    main.write_text("\\documentclass{article}\n\\begin{document}\nA\n\\end{document}\n", encoding="utf-8")
    tab = w.open_path(str(main))
    assert isinstance(tab, LatexTab)
    external_write(str(main), "\\documentclass{article}\n\\begin{document}\nB agent\n\\end{document}\n")
    assert w.diskwatch.check(tab) == "reloaded"
    assert "B agent" in tab.editor.toPlainText()
    tab.editor.insertPlainText("% user\n")
    external_write(str(main), "\\documentclass{article}\n\\begin{document}\nC agent\n\\end{document}\n")
    assert w.diskwatch.check(tab) == CHANGED
    assert not w.autosave_result(tab).saved
    assert "C agent" in read(str(main))


def test_own_save_is_not_an_external_change(main_window, tmp_path):
    w = main_window
    f = tmp_path / "own.py"
    f.write_text("z = 0\n", encoding="utf-8")
    tab = w.code.open_file(str(f))
    tab.editor.insertPlainText("# own\n")
    assert w.save() is True
    assert w.diskwatch.check(tab) == SAME
    assert tab.disk_bar is None or tab.disk_bar.isHidden()


def test_disk_text_of_rich_document(main_window, tmp_path):
    f = tmp_path / "doc.html"
    f.write_text("<p>Текст на диске</p>", encoding="utf-8")
    tab = main_window.open_path(str(f))
    assert "Текст на диске" in tab.disk_text()
    assert isinstance(tab.editor.document(), QTextDocument)
