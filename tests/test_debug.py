# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Отладчик (2D, DAP): точки останова в редакторе кода, сеанс с настоящим адаптером debugpy
(точка останова, стек, переменные, вычисление, шаги, исключение, остановка), граница лицензии
(debugpy не импортируется в процесс DKP OS)."""
import ast
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from PySide6.QtGui import QKeySequence, QTextCursor

from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.utils import settings

ROOT = Path(__file__).resolve().parents[1]
WAIT = 60000
needs_debugpy = pytest.mark.skipif(importlib.util.find_spec("debugpy") is None, reason="debugpy не установлен")


def open_code(main_window, path, text):
    path.write_text(text, encoding="utf-8", newline="\n")
    return main_window.code.open_file(str(path))


def wait_debug(qtbot, d, pred, what):
    """Дождаться состояния отладки; при тайм-ауте — состояние и вывод для диагностики."""
    try:
        qtbot.waitUntil(lambda: bool(pred()), timeout=WAIT)
    except Exception as e:  # noqa: BLE001 — TimeoutError pytest-qt
        raise AssertionError(f"{what}: {d.state_dict()} reason={d.stop_reason!r} "
                             f"console={d.panel.console.toPlainText()[-800:]!r}") from e


def test_debugpy_is_never_imported_into_dkp_os():
    """pydevd внутри debugpy — EPL-1.0 (несовместима с GPL при связывании): только отдельный процесс."""
    for py in (ROOT / "dkpreadeditor").rglob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n == "debugpy" or n.startswith("debugpy.") or n.startswith("pydevd") for n in names), py


def test_breakpoints_toggle_shift_persist_and_closed_files(main_window, tmp_path):
    p = tmp_path / "b.py"
    tab = open_code(main_window, p, "a = 1\nb = 2\nc = 3\nd = 4\n")
    ed = tab.editor
    ed.setTextCursor(QTextCursor(ed.document().findBlockByNumber(2)))
    assert REGISTRY.execute("debug.toggle_breakpoint") is True           # F9
    assert ed.breakpoint_lines() == [3]
    ed.gutter_clicked(0)                                                 # щелчок по номеру строки 1
    assert ed.breakpoint_lines() == [1, 3]
    c = QTextCursor(ed.document())
    c.insertText("import os\n")                                          # строка сверху: точки сдвигаются
    assert ed.breakpoint_lines() == [2, 4]
    c = QTextCursor(ed.document().findBlockByNumber(2))
    c.movePosition(QTextCursor.Down, QTextCursor.KeepAnchor, 2)
    c.removeSelectedText()                                               # удалены строки 3–4 (с точкой на 4)
    assert ed.breakpoint_lines() == [2]
    saved = json.loads(settings().value("debug/breakpoints"))
    assert list(saved.values()) == [[2]]
    main_window.close_tab(main_window.tabs.indexOf(tab))
    other = tmp_path / "closed.py"
    other.write_text("x = 1\ny = 2\n", encoding="utf-8")
    assert REGISTRY.execute("debug.set_breakpoint", {"path": str(other), "line": 2}) == [2]
    reopened = main_window.code.open_file(str(other))
    assert reopened.editor.breakpoint_lines() == [2]
    assert main_window.debug.lines_for(str(other)) == [2] and main_window.debug.lines_for(str(p)) == [2]


def test_without_debugpy_debugging_is_disabled_and_the_rest_works(main_window, tmp_path, dialogs, monkeypatch):
    """debugpy — необязательный заменяемый компонент: без него отключается только отладка (S-21 §2)."""
    from dkpreadeditor.core import components
    monkeypatch.setattr(components.ExternalComponent, "available", lambda self: False)
    p = tmp_path / "nodbg.py"
    tab = open_code(main_window, p, "x = 1\n")
    assert main_window.debug.start() is False
    assert any("debugpy" in t for t in dialogs.kinds("warning"))
    assert main_window.debug.session is None
    assert REGISTRY.execute("debug.toggle_breakpoint") is True           # точки останова — без адаптера
    tab.editor.insertPlainText("y = 2\n")
    assert main_window.save() and p.read_text(encoding="utf-8").startswith("y = 2")


def test_debug_actions_follow_tab_kind(main_window, tmp_path):
    d = main_window.debug
    assert not d.act_start.isEnabled()                                   # нет вкладки кода
    open_code(main_window, tmp_path / "s.js", "f();\n")
    assert not d.act_start.isEnabled() and d.act_toggle.isEnabled()      # не Python
    open_code(main_window, tmp_path / "m.py", "x = 1\n")
    assert d.act_start.isEnabled() and not d.act_over.isEnabled() and not d.act_stop.isEnabled()


@needs_debugpy
def test_session_breakpoint_stack_variables_evaluate_steps(main_window, tmp_path, qtbot):
    src = ("def add(a, b):\n"
           "    total = a + b\n"
           "    return total\n"
           "\n"
           "x = add(2, 3)\n"
           "print('result', x)\n")
    p = tmp_path / "prog.py"
    tab = open_code(main_window, p, src)
    d = main_window.debug
    d.set_breakpoint(str(p), 2)
    assert tab.editor.breakpoint_lines() == [2]
    assert REGISTRY.execute("debug.start") is True                       # F5
    wait_debug(qtbot, d, lambda: d.paused and d.location and tab.editor.exec_line == 1, "breakpoint")
    st = REGISTRY.execute("debug.state")
    assert st["state"] == "paused" and st["reason"] == "breakpoint"
    assert st["location"]["line"] == 2 and Path(st["location"]["path"]).name == "prog.py"
    assert st["stack"][0]["name"] == "add"
    assert tab.editor.exec_line == 1
    assert QKeySequence("F11") not in main_window.act_fullscreen.shortcuts()   # F11 — шаг с заходом
    qtbot.waitUntil(lambda: any(v["name"] == "a" and v["value"] == "2" for v in d.state_dict()["variables"]),
                    timeout=WAIT)
    assert REGISTRY.execute("debug.evaluate", {"expression": "a * 10 + b"}) == "23"
    qtbot.waitUntil(lambda: d.panel.vars.topLevelItemCount() >= 1, timeout=WAIT)

    assert REGISTRY.execute("debug.step_over") is True                   # F10
    wait_debug(qtbot, d, lambda: d.paused and d.location and d.location[1] == 3 and tab.editor.exec_line == 2,
               "step over")
    assert REGISTRY.execute("debug.step_out") is True                    # Shift+F11
    wait_debug(qtbot, d, lambda: d.paused and d.location and d.location[1] == 5 and tab.editor.exec_line == 4,
               "step out")
    assert REGISTRY.execute("debug.start") is True                       # F5 на паузе — продолжить
    wait_debug(qtbot, d, lambda: d.session is None, "finish")
    assert "result 5" in d.panel.console.toPlainText()
    assert d.exit_code == 0 and tab.editor.exec_line is None
    assert QKeySequence("F11") in main_window.act_fullscreen.shortcuts()
    assert "debugpy" not in sys.modules


@needs_debugpy
def test_uncaught_exception_and_stop_running_program(main_window, tmp_path, qtbot):
    d = main_window.debug
    p = tmp_path / "boom.py"
    open_code(main_window, p, "x = 1\nraise ValueError('boom')\n")
    assert d.start(str(p))
    wait_debug(qtbot, d, lambda: d.paused and d.location is not None, "exception")
    assert d.stop_reason == "exception" and d.location[1] == 2
    assert "boom" in d.panel.console.toPlainText() or "boom" in d.panel.status.text()
    assert REGISTRY.execute("debug.stop") is True                        # Shift+F5
    assert d.session is None

    loop = tmp_path / "loop.py"
    loop.write_text("import time\nwhile True:\n    time.sleep(0.05)\n", encoding="utf-8")
    assert REGISTRY.execute("debug.run_file", {"path": str(loop)}) is True
    qtbot.waitUntil(lambda: d.state == "running", timeout=WAIT)
    session = d.session
    d.stop()
    assert d.session is None and not session.running
