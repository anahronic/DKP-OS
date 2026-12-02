# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Языковые серверы (2D): клиент LSP, подключение вкладок кода, диагностика, подсказки, переход к
определению, дополнение, панель «Проблемы».

Логика клиента проверяется на поддельном сервере ``fake_lsp.py`` (детерминированный протокол);
``test_real_pylsp_*`` — настоящий python-lsp-server из окружения DKP OS (pyflakes, Jedi)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QProcess, Qt
from PySide6.QtGui import QTextCursor

from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.studios.code import lsp
from dkpreadeditor.studios.code.editor import DIAG_PROP
from dkpreadeditor.utils import settings

FAKE = Path(__file__).with_name("fake_lsp.py")
WAIT = 20000


@pytest.fixture
def fake_server(tmp_path):
    """Включить LSP с поддельным сервером Python; журнал методов клиента — ``log``."""
    log = tmp_path / "lsp-log.jsonl"
    settings().setValue("lsp/server/python", f'"{sys.executable}" "{FAKE}" "{log}"')
    settings().setValue("lsp/enabled", True)
    yield log
    settings().remove("lsp/server/python")
    settings().setValue("lsp/enabled", False)


def logged(log):
    if not log.exists():
        return []
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]


def methods(log):
    return [e.get("method") for e in logged(log) if e.get("method")]


def open_code(main_window, path, text):
    path.write_text(text, encoding="utf-8", newline="\n")
    return main_window.code.open_file(str(path))


def diag_selections(editor):
    return [s for s in editor.extraSelections() if s.format.hasProperty(DIAG_PROP)]


# ---------------------------------------------------------------------------- без процесса
def test_response_helpers():
    assert lsp.hover_text({"contents": {"kind": "markdown", "value": " def f() "}}) == "def f()"
    assert lsp.hover_text({"contents": ["a", {"language": "python", "value": "b"}, ""]}) == "a\n\nb"
    assert lsp.hover_text(None) == "" and lsp.hover_text({"contents": []}) == ""
    uri = lsp.path_to_uri(str(Path("x.py").resolve()))
    loc = {"uri": uri, "range": {"start": {"line": 3, "character": 4}, "end": {"line": 3, "character": 7}}}
    link = {"targetUri": uri, "targetRange": {"start": {"line": 1, "character": 0}},
            "targetSelectionRange": {"start": {"line": 2, "character": 5}}}
    assert lsp.locations(loc) == [(str(Path("x.py").resolve()), 3, 4)]
    assert lsp.locations([loc, link])[1] == (str(Path("x.py").resolve()), 2, 5)
    assert lsp.locations(None) == [] and lsp.locations(["bad"]) == []
    items = {"items": [{"label": "f(x)", "insertText": "f"}, {"label": "f"}, {"label": "g"}, "bad"]}
    assert lsp.completion_labels(items) == ["f", "g"]
    assert lsp.completion_labels([{"label": "h"}]) == ["h"] and lsp.completion_labels(None) == []


def test_command_line_with_spaces_and_language_ids():
    if sys.platform == "win32":
        assert lsp.split_command(r'"C:\Program Files\srv\srv.exe" --stdio') == [r"C:\Program Files\srv\srv.exe",
                                                                                "--stdio"]
    else:
        assert lsp.split_command("'/opt/my srv/srv' --stdio") == ["/opt/my srv/srv", "--stdio"]
    assert lsp.LSP_LANGUAGE_ID["bash"] == "shellscript"


def test_frames_split_merged_and_damaged(app, qtbot):
    client = lsp.LspClient(["none"], ".", "python")
    got = []
    client.diagnostics.connect(lambda path, diags: got.append((Path(path).name, len(diags))))

    def frame(obj):
        body = json.dumps(obj).encode("utf-8")
        return b"Content-Length: %d\r\n\r\n" % len(body) + body

    uri = lsp.path_to_uri(str(Path("a.py").resolve()))
    note = frame({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                  "params": {"uri": uri, "diagnostics": [{"message": "m"}]}})
    client.feed(note[:7])
    client.feed(note[7:30])
    assert got == []
    client.feed(note[30:] + note)                       # конец первого кадра и целый второй
    assert got == [("a.py", 1), ("a.py", 1)]
    client.feed(b"Content-Length: x\r\n\r\n" + frame({"jsonrpc": "2.0", "id": 99, "result": 1}))  # повреждённый
    client.feed(b"Content-Length: 3\r\n\r\n{{{")         # не JSON
    client.feed(note)
    assert got[-1] == ("a.py", 1) and len(got) == 3
    answers = []
    client._callbacks[5] = lambda r, e: answers.append((r, e))
    client.feed(frame({"jsonrpc": "2.0", "id": 5, "result": {"ok": True}}))
    assert answers == [({"ok": True}, None)]


# ---------------------------------------------------------------------------- поддельный сервер
def test_diagnostics_underlines_problems_panel_and_command(main_window, tmp_path, qtbot, fake_server):
    p = tmp_path / "m.py"
    tab = open_code(main_window, p, "x = 1\nBAD here\n\U0001F600 WARN\n")
    ed = tab.editor
    assert ed.lsp is main_window.code.lsp
    qtbot.waitUntil(lambda: len(ed.diagnostics) == 2, timeout=WAIT)
    texts = sorted(c.selectedText() for c, *_ in ed.diagnostics)
    assert texts == ["BAD", "WARN"]                      # колонки UTF-16: эмодзи — две единицы
    assert len(diag_selections(ed)) == 2
    tab._mark([])                                        # подсветка поиска не стирает подчёркивания
    ed.setTextCursor(QTextCursor(ed.document()))         # текущая строка и скобки — тоже
    assert len(diag_selections(ed)) == 2
    c = ed.diagnostics[0][0]
    assert ed.diagnostics_at(c.selectionStart() + 1)[0].endswith("bad token (fake)")

    main_window.code.toggle_problems(True)
    panel = main_window.code.problems
    assert panel.tree.topLevelItemCount() == 2 and "1" in panel.windowTitle()
    probs = REGISTRY.execute("code.diagnostics", {"path": str(p)})
    assert [(x["line"], x["column"], x["severity"]) for x in probs] == [(2, 1, "error"), (3, 4, "warning")]

    ed.setPlainText("x = 1\nok\n\U0001F600 WARN\n")       # правка → didChange (с задержкой)
    qtbot.waitUntil(lambda: len(ed.diagnostics) == 1, timeout=WAIT)
    assert panel.tree.topLevelItemCount() == 1

    main_window.code.open_file(str(tmp_path / "m.py"))   # уже открыт — та же вкладка
    item = panel.tree.topLevelItem(0)
    panel._open(item)
    cur = ed.textCursor()
    assert (cur.blockNumber(), cur.positionInBlock()) == (2, 3)

    cfg = [e["configuration"] for e in logged(fake_server) if "configuration" in e]
    assert cfg == [[{"enabled": True}]]                  # ответ на workspace/configuration


def test_definition_hover_and_completion(main_window, tmp_path, qtbot, fake_server):
    tab = open_code(main_window, tmp_path / "d.py", "def foo():\n    pass\n\nfoo()")
    ed = tab.editor
    qtbot.waitUntil(lambda: "textDocument/didOpen" in methods(fake_server), timeout=WAIT)

    c = QTextCursor(ed.document().findBlockByNumber(3))
    c.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, 1)
    ed.setTextCursor(c)
    assert REGISTRY.execute("code.go_to_definition") is True
    qtbot.waitUntil(lambda: ed.textCursor().blockNumber() == 0, timeout=WAIT)
    assert ed.textCursor().positionInBlock() == 4

    hovered = []
    assert main_window.code.lsp.hover(tab, 3, 1, hovered.append)
    qtbot.waitUntil(lambda: hovered == ["doc:foo"], timeout=WAIT)

    ed.moveCursor(QTextCursor.End)
    qtbot.keyClicks(ed, ".")                             # символ-триггер сервера
    popup = ed.completer.popup()
    qtbot.waitUntil(lambda: ed._model.stringList() == ["alpha", "beta", "gamma"], timeout=WAIT)
    assert ed._completion_source == "lsp"
    qtbot.keyClicks(ed, "b")                             # список сужается без нового запроса
    assert ed.completer.completionCount() == 1
    if popup.isVisible():
        qtbot.keyClick(ed, Qt.Key_Return)
    else:                                                # платформа без всплывающих окон
        ed._insert_completion(ed.completer.currentCompletion())
    assert ed.toPlainText().endswith("foo().beta")


def test_close_save_as_and_language_change(main_window, tmp_path, qtbot, fake_server, dialogs):
    tab = open_code(main_window, tmp_path / "a.py", "BAD\n")
    qtbot.waitUntil(lambda: len(tab.editor.diagnostics) == 1, timeout=WAIT)
    dialogs.save_path = str(tmp_path / "b.py")
    assert tab.save_as()
    qtbot.waitUntil(lambda: methods(fake_server).count("textDocument/didOpen") == 2, timeout=WAIT)
    entries = logged(fake_server)
    closed = [e["params"]["textDocument"]["uri"] for e in entries if e.get("method") == "textDocument/didClose"]
    opened = [e["params"]["textDocument"]["uri"] for e in entries if e.get("method") == "textDocument/didOpen"]
    assert closed[-1].endswith("/a.py") and opened[-1].endswith("/b.py")
    assert main_window.code.lsp.all_problems(str(tmp_path / "a.py")) == []
    qtbot.waitUntil(lambda: len(main_window.code.lsp.all_problems(str(tmp_path / "b.py"))) == 1, timeout=WAIT)

    tab.editor.insertPlainText("x")
    assert main_window.save()
    qtbot.waitUntil(lambda: "textDocument/didSave" in methods(fake_server), timeout=WAIT)

    from dkpreadeditor.studios.code import languages
    tab.set_language(languages.BY_ID["javascript"])      # для JavaScript сервер не настроен
    assert tab.editor.lsp is None and tab.editor.diagnostics == []
    assert main_window.code.lsp.all_problems() == []
    tab.set_language(languages.BY_ID["python"])
    assert tab.editor.lsp is not None

    main_window.close_tab(main_window.tabs.indexOf(tab))
    qtbot.waitUntil(lambda: methods(fake_server).count("textDocument/didClose") == 3, timeout=WAIT)
    assert main_window.code.lsp.docs == {}


def test_server_crash_detaches_and_restart(main_window, tmp_path, qtbot, fake_server):
    tab = open_code(main_window, tmp_path / "c.py", "x = 1\n")
    qtbot.waitUntil(lambda: "textDocument/didOpen" in methods(fake_server), timeout=WAIT)
    tab.editor.setPlainText("x = 1\nCRASH\n")
    qtbot.waitUntil(lambda: tab.editor.lsp is None, timeout=WAIT)
    assert any("crashed on purpose" in r for r in main_window.code.lsp.status.values())
    assert main_window.code.lsp.clients == {}
    tab.editor.setPlainText("x = 1\nBAD\n")
    assert REGISTRY.execute("code.lsp_restart") == 1
    assert tab.editor.lsp is not None
    qtbot.waitUntil(lambda: len(tab.editor.diagnostics) == 1, timeout=WAIT)


def test_toggle_setting_and_language_without_server(main_window, tmp_path, qtbot, fake_server):
    settings().setValue("lsp/enabled", False)
    tab = open_code(main_window, tmp_path / "t.py", "BAD\n")
    assert tab.editor.lsp is None and main_window.code.lsp.clients == {}
    main_window.code.act_lsp.trigger()                   # включить из меню «Код»
    assert settings().value("lsp/enabled", type=bool) and tab.editor.lsp is not None
    qtbot.waitUntil(lambda: len(tab.editor.diagnostics) == 1, timeout=WAIT)
    procs = [c.proc for c in main_window.code.lsp.clients.values()]
    main_window.code.act_lsp.trigger()                   # выключить
    assert tab.editor.lsp is None and tab.editor.diagnostics == [] and main_window.code.lsp.clients == {}
    assert all(p.state() == QProcess.NotRunning for p in procs)

    js = open_code(main_window, tmp_path / "s.js", "f();\n")
    assert js.editor.lsp is None
    assert js.editor.go_to_definition() is False
    assert "нет языкового сервера" in main_window.status.currentMessage()


# ---------------------------------------------------------------------------- настоящий сервер
@pytest.mark.skipif(importlib.util.find_spec("pylsp") is None, reason="python-lsp-server не установлен")
def test_real_pylsp_diagnostics_definition_completion(main_window, tmp_path, qtbot):
    settings().remove("lsp/server/python")
    settings().setValue("lsp/enabled", True)
    try:
        src = "import os\n\n\ndef helper(x):\n    return x\n\n\nhelper(1)\nundefined_name\nos.pa"
        tab = open_code(main_window, tmp_path / "real.py", src)
        ed = tab.editor
        assert ed.lsp is not None
        qtbot.waitUntil(lambda: any("undefined_name" in m for _c, _s, m, _src in ed.diagnostics), timeout=60000)
        probs = main_window.code.diagnostics(str(tmp_path / "real.py"))
        assert any(p["line"] == 9 and p["source"] == "pyflakes" for p in probs)

        c = QTextCursor(ed.document().findBlockByNumber(7))
        ed.setTextCursor(c)
        ed.go_to_definition()
        qtbot.waitUntil(lambda: ed.textCursor().blockNumber() == 3, timeout=60000)

        hovered = []
        main_window.code.lsp.hover(tab, 7, 1, hovered.append)
        qtbot.waitUntil(lambda: bool(hovered), timeout=60000)
        assert "helper" in hovered[0]

        labels = []
        main_window.code.lsp.complete(tab, 9, 5, labels.append)
        qtbot.waitUntil(lambda: bool(labels), timeout=60000)
        assert "path" in labels[0] or "pardir" in labels[0]
    finally:
        settings().setValue("lsp/enabled", False)
