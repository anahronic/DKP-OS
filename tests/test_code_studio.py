# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Code Studio (Phase 2, DKP-DEV-002.02): редактор исходного кода и папка проекта."""
import os

import pytest
from PySide6.QtCore import QFile, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.core.formats import REGISTRY as FORMATS
from dkpreadeditor.studios.code import CodeTab, languages
from dkpreadeditor.texttab import TextDocTab

PY = 'def greet(name):\n    """Приветствие.\n    многострочная строка\n    """\n    return "Привет, " + name  # комментарий\n'


def write(tmp_path, name, text, newline="\n", encoding="utf-8"):
    p = tmp_path / name
    p.write_bytes(text.replace("\n", newline).encode(encoding))
    return p


def formats_at(tab, line):
    block = tab.editor.document().findBlockByNumber(line)
    return [(r.start, r.length, r.format.foreground().color().name(), r.format.fontItalic())
            for r in block.layout().formats()]


def type_keys(editor, keys):
    for k in keys:
        if isinstance(k, str):
            QTest.keyClicks(editor, k)  # только ASCII (CLAUDE.md)
        else:
            QTest.keyClick(editor, *k) if isinstance(k, tuple) else QTest.keyClick(editor, k)


def test_source_files_open_in_code_studio_text_files_do_not(main_window, tmp_path):
    p = write(tmp_path, "app.py", PY)
    tab = main_window.open_path(str(p))
    assert isinstance(tab, CodeTab) and tab.tab_kind == "code" and tab.language.id == "python"
    assert tab.editor.toPlainText() == PY and not tab.modified
    assert "Python" in tab.status_text()
    t = main_window.open_path(str(write(tmp_path, "notes.txt", "текст\n")))
    assert type(t) is TextDocTab and t.tab_kind == "plain"           # прежнее поведение читалки
    for name, lang in (("a.js", "javascript"), ("b.ts", "typescript"), ("c.json", "json"), ("d.yaml", "yaml"),
                       ("e.toml", "toml"), ("f.sh", "bash"), ("g.ps1", "powershell"), ("h.c", "c"), ("i.cpp", "cpp"),
                       ("j.css", "css"), ("k.rs", "rust"), ("l.go", "go")):
        assert FORMATS.detect(str(write(tmp_path, name, "x\n"))).format.id == "source", name
        assert languages.for_path(name).id == lang
    assert languages.for_path("Dockerfile").id == "docker" and languages.for_path("Makefile").id == "make"


def test_syntax_highlighting_with_multiline_state(main_window, tmp_path):
    tab = main_window.open_path(str(write(tmp_path, "app.py", PY)))
    kw = formats_at(tab, 0)
    assert kw and kw[0][:2] == (0, 3)                                  # «def» подсвечено
    opening = formats_at(tab, 1)
    inner = formats_at(tab, 2)                                         # строка внутри """ … """
    assert inner == [(0, len("    многострочная строка"), opening[-1][2], False)]  # состояние перенесено
    last = formats_at(tab, 4)
    assert any(f[3] for f in last)                                     # комментарий — курсивом
    js = main_window.open_path(str(write(tmp_path, "a.js", "/* начало\n   середина\n*/\nlet x = 1;\n")))
    mid = formats_at(js, 1)
    assert mid and mid[0][:2] == (0, len("   середина"))               # многострочный комментарий
    code = formats_at(js, 3)
    assert code and code[0][:2] == (0, 3)                              # «let» после комментария — код


def test_auto_indent_brackets_and_tab(main_window, tmp_path):
    tab = main_window.code.new_file("python")
    ed = tab.editor
    ed.setFocus()
    type_keys(ed, ["def f(x", Qt.Key_Right, ":", Qt.Key_Return, "return x"])
    assert ed.toPlainText() == "def f(x):\n    return x"              # «(» закрыта, «)» перепрыгнута
    type_keys(ed, [Qt.Key_Return])
    assert ed.toPlainText().endswith("\n    ")                         # отступ сохраняется
    type_keys(ed, [Qt.Key_Backspace])
    assert ed.toPlainText().endswith("return x\n")                     # Backspace снимает уровень
    js = main_window.code.new_file("javascript")
    e2 = js.editor
    e2.setFocus()
    type_keys(e2, ["if (a) {", Qt.Key_Return, "b();"])
    assert e2.toPlainText() == "if (a) {\n    b();\n}"                 # закрывающая скобка — на своей строке
    e2.selectAll()
    type_keys(e2, [Qt.Key_Tab])
    assert e2.toPlainText() == "    if (a) {\n        b();\n    }"
    e2.selectAll()
    type_keys(e2, [Qt.Key_Backtab])
    assert e2.toPlainText() == "if (a) {\n    b();\n}"


def test_toggle_comment_per_language(main_window):
    py = main_window.code.new_file("python")
    py.editor.setPlainText("a = 1\n    b = 2\n")
    py.editor.selectAll()
    assert py.editor.toggle_comment()
    assert py.editor.toPlainText() == "# a = 1\n#     b = 2\n"
    py.editor.selectAll()
    py.editor.toggle_comment()
    assert py.editor.toPlainText() == "a = 1\n    b = 2\n"
    js = main_window.code.new_file("javascript")
    js.editor.setPlainText("x();")
    js.editor.toggle_comment()
    assert js.editor.toPlainText() == "// x();"
    css = main_window.code.new_file("css")
    css.editor.setPlainText("a { color: red; }")
    css.editor.toggle_comment()
    assert css.editor.toPlainText() == "/* a { color: red; } */"
    css.editor.toggle_comment()
    assert css.editor.toPlainText() == "a { color: red; }"


def test_completion_words_and_popup(main_window):
    tab = main_window.code.new_file("python")
    tab.editor.setPlainText("calculate_total = 1\nprint(calc")
    words = tab.editor.completion_words("calc")
    assert "calculate_total" in words and "calc" not in words
    assert "import" in tab.editor.completion_words("imp")              # ключевые слова языка
    tab.editor.moveCursor(QTextCursor.End)
    tab.editor._update_completion(True)
    tab.editor._insert_completion("calculate_total")
    assert tab.editor.toPlainText().endswith("print(calculate_total")


def test_save_keeps_encoding_and_line_endings(main_window, tmp_path):
    p = write(tmp_path, "w.py", "x = 'жёлтый'\n", newline="\r\n", encoding="cp1251")
    tab = main_window.open_path(str(p))
    assert tab.encoding == "cp1251" and tab.newline == "\r\n"
    tab.editor.moveCursor(QTextCursor.End)
    tab.editor.insertPlainText("y = 2\n")
    assert main_window.save()
    assert p.read_bytes() == "x = 'жёлтый'\r\ny = 2\r\n".encode("cp1251")
    assert not tab.modified


def test_diff_with_saved(main_window, tmp_path, dialogs):
    p = write(tmp_path, "m.py", "a = 1\nb = 2\n")
    tab = main_window.open_path(str(p))
    tab.editor.moveCursor(QTextCursor.End)
    tab.editor.insertPlainText("c = 3\n")
    text, added, removed = tab.diff_with_saved()
    assert (added, removed) == (1, 0) and "+c = 3" in text
    REGISTRY.execute("code.diff_saved", {})
    new = main_window.code.new_file()
    assert new.diff_with_saved() is None


def test_new_file_save_as_detects_language(main_window, tmp_path, dialogs):
    tab = main_window.code.new_file("python")
    assert tab.title == "Новый файл кода" and tab._untitled_file_name().endswith(".py")
    assert tab._save_filters().startswith("Python (*.py")
    tab.editor.setPlainText("console.log(1);\n")
    dialogs.save_path = str(tmp_path / "app.js")
    assert main_window.save_as()
    assert tab.language.id == "javascript" and (tmp_path / "app.js").read_text(encoding="utf-8") == "console.log(1);\n"


def test_open_as_code_and_commands(main_window, tmp_path):
    md = main_window.open_path(str(write(tmp_path, "README.md", "# Заголовок\n")))
    assert type(md) is TextDocTab
    tab = REGISTRY.execute("code.open_as_code", {}) and main_window.ctab
    assert isinstance(tab, CodeTab) and tab.language.id == "markdown"
    assert main_window.tabs.count() == 1                               # документ заменён вкладкой кода
    before = main_window.tabs.count()
    assert REGISTRY.execute("code.new_file", {})
    assert main_window.tabs.count() == before + 1 and main_window.ctab.tab_kind == "code"
    assert main_window.code.open_file(str(tmp_path / "README.md")) is tab   # уже открыт — не дублируется


def test_project_folder_tree(main_window, tmp_path, dialogs, monkeypatch):
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    write(proj / "src", "main.py", "print(1)\n")
    write(proj, "README.md", "# p\n")
    root = main_window.code.open_folder(str(proj))
    files = main_window.workspace.files
    assert root == str(proj) and files.pinned == str(proj) and files.isVisibleTo(main_window)
    assert "proj" in files.windowTitle()
    (proj / "__pycache__").mkdir()
    assert not files.proxy.mapFromSource(files.model.index(str(proj / "__pycache__"))).isValid()  # скрыта
    assert files.proxy.mapFromSource(files.model.index(str(proj / "src"))).isValid()
    other = tmp_path / "elsewhere.txt"
    other.write_text("x", encoding="utf-8")
    main_window.open_path(str(other))
    main_window.workspace.follow(str(other))
    assert files.root == str(proj)                                     # закреплённая папка не меняется
    files.open_index(files.model.index(str(proj / "README.md")))
    assert isinstance(main_window.ctab, CodeTab) and main_window.ctab.path.endswith("README.md")
    dialogs.inputs = {"Новый файл": ("util.py", True)}
    created = main_window.code._new_entry(str(proj / "src"), False)
    assert os.path.isfile(created) and main_window.ctab.path == os.path.abspath(created)
    dialogs.inputs = {"Новая папка": ("pkg", True)}
    assert os.path.isdir(main_window.code._new_entry(str(proj), True))
    dialogs.inputs = {"Переименовать": ("notes.md", True)}
    renamed = main_window.code._rename(str(proj / "src" / "main.py"))
    assert renamed and os.path.isfile(renamed) and not (proj / "src" / "main.py").exists()
    trashed = []
    monkeypatch.setattr(QFile, "moveToTrash", lambda path: trashed.append(path) or True)
    dialogs.answer = QMessageBox.Yes
    assert main_window.code._trash(renamed) and trashed == [renamed]
    assert not main_window.code._trash(created)                        # файл открыт во вкладке — нельзя
    main_window.code.close_folder()
    assert files.pinned is None


def test_find_in_project(main_window, tmp_path):
    from dkpreadeditor.studios.code.search import search_files
    proj = tmp_path / "proj"
    (proj / "pkg").mkdir(parents=True)
    (proj / "__pycache__").mkdir()
    write(proj / "pkg", "a.py", "def total(x):\n    return x  # Total\n")
    write(proj, "b.md", "итог: total\n")
    write(proj / "__pycache__", "c.py", "total = 0\n")                 # служебная папка — пропускается
    (proj / "bin.dat").write_bytes(b"\x00\x01total\x00" * 10)           # двоичный файл — пропускается
    hits = search_files(str(proj), "total")
    assert sorted((os.path.relpath(h.path, proj), h.line) for h in hits) == [
        ("b.md", 1), (os.path.join("pkg", "a.py"), 1), (os.path.join("pkg", "a.py"), 2)]
    assert [h.line for h in search_files(str(proj), "Total", case=True)] == [2]
    assert len(search_files(str(proj), r"def \w+\(", regex=True)) == 1
    with pytest.raises(ValueError):
        search_files(str(proj), "")
    main_window.code.open_folder(str(proj))
    dlg = main_window.code.find_in_project()
    dlg.query.setText("return")
    assert len(dlg.run()) == 1
    item = dlg.results.topLevelItem(0).child(0)
    tab = dlg._open(item)
    assert isinstance(tab, CodeTab) and tab.editor.textCursor().blockNumber() == 1
    dlg.close()
    main_window.code.close_folder()


def test_code_autosave_and_recovery(main_window, tmp_path):
    clock = [0.0]
    main_window.autosaver.manager.clock = lambda: clock[0]
    p = write(tmp_path, "s.py", "a = 1\n")
    tab = main_window.open_path(str(p))
    tab.editor.moveCursor(QTextCursor.End)
    tab.editor.insertPlainText("b = 2\n")
    clock[0] = 300
    main_window._autosave_tick()
    assert p.read_text(encoding="utf-8") == "a = 1\nb = 2\n" and not tab.modified
    new = main_window.code.new_file("javascript")
    new.editor.insertPlainText("let draft = true;\n")  # setPlainText не помечает документ изменённым
    clock[0] = 400
    main_window._autosave_tick()
    clock[0] = 700
    main_window._autosave_tick()
    st = main_window.autosaver.store
    assert len(st.drafts_of_session()) == 1
    meta, content = new.recovery_snapshot()
    restored = CodeTab.from_recovery(main_window, meta, content)
    assert restored.language.id == "javascript" and restored.editor.toPlainText() == content and restored.modified
    restored.deleteLater()


def test_large_file_opens_without_highlighting(main_window, tmp_path, monkeypatch):
    from dkpreadeditor.studios.code import tab as code_tab
    p = write(tmp_path, "big.py", "x = 1\n" * 50)
    monkeypatch.setattr(code_tab.CodeTab, "open_file", code_tab.CodeTab.open_file)
    t = main_window.open_path(str(p))
    assert t.highlighter.enabled
    t.highlighter.enabled = False
    t.highlighter.rehighlight()
    assert formats_at(t, 0) == []


@pytest.mark.parametrize("lang", [lang.id for lang in languages.LANGUAGES])
def test_every_language_highlights_without_errors(app, lang):
    from PySide6.QtGui import QTextDocument
    from dkpreadeditor.studios.code.highlighter import CodeHighlighter
    doc = QTextDocument()
    doc.setPlainText("/* a\n b */ x = 'y' # z\n<!-- c\n d --> {\n  \"k\": [1, 2]\n}\n\"\"\"\ns\n\"\"\"\n")
    h = CodeHighlighter(doc, languages.BY_ID[lang])
    h.rehighlight()
    assert doc.blockCount() >= 9
