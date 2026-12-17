# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Встроенный терминал (Phase 2, 2C часть 1): эмулятор VT, виджет, настоящий псевдотерминал, команды."""
import os
import sys

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from dkpreadeditor.core.commands import REGISTRY
from dkpreadeditor.studios.terminal import TerminalView, available_shells, program_argv
from dkpreadeditor.studios.terminal.pty import child_env
from dkpreadeditor.studios.terminal.view import encode_key
from dkpreadeditor.studios.terminal.vt import Parser, TerminalScreen

WIN = sys.platform == "win32"


def term(cols=40, lines=6, scrollback=100):
    s = TerminalScreen(cols, lines, scrollback)
    return s, Parser(s)


def text(s, n=0):
    return s.row_text(len(s.history) + n).rstrip()


# ---------------------------------------------------------------------- эмулятор
def test_colors_truecolor_and_reset():
    s, p = term()
    p.feed("\x1b[31mR\x1b[0m \x1b[38;2;255;193;7mT\x1b[48;5;21mB\x1b[0mN")
    row = s.buffer[0]
    assert row[0].fg == "red"
    assert row[2].fg == "ffc107"
    assert row[3].bg != "default"
    assert row[4].fg == "default" and row[4].bg == "default"


def test_extended_color_params_are_not_attributes():
    # 2 и 7 внутри 38;2;r;g;b — компоненты цвета, а не «приглушённый» и «инверсия»
    s, p = term()
    p.feed("\x1b[38;2;255;2;7mX")
    c = s.buffer[0][0]
    assert c.fg == "ff0207" and not c.reverse


def test_dim_attribute():
    s, p = term()
    p.feed("\x1b[2mD\x1b[22mN\x1b[2;31mR\x1b[0mZ")
    row = s.buffer[0]
    assert row[0].fg.startswith("~")
    assert row[1].fg == "default"
    assert row[2].fg == "~red"
    assert row[3].fg == "default"


def test_colon_subparameters():
    s, p = term()
    p.feed("\x1b[38:2::10:20:30mC\x1b[4mU\x1b[4:0mV")
    row = s.buffer[0]
    assert row[0].fg == "0a141e"
    assert row[1].underscore and not row[2].underscore
    assert text(s) == "CUV"


def test_unsupported_sequences_are_not_drawn():
    s, p = term()
    p.feed("A\x1b[<u\x1b[>1u\x1b[?u\x1b[>4;2m\x1bP+q544e\x1b\\B\x1b]8;;https://example.org\x1b\\L\x1b]8;;\x1b\\"
           "\x1b_apc\x1b\\\x1b[2 qC")
    assert text(s) == "ABLC"
    assert not s.buffer[0][0].underscore


def test_zero_width_characters_do_not_cut_output():
    s, p = term()
    p.feed("e\u0301 \u2714\ufe0f ok")
    assert text(s).endswith(" ok")
    assert s.buffer[0][0].data == "\u00e9"
    assert "\ufe0f" in s.buffer[0][2].data


def test_wide_characters_take_two_cells():
    s, p = term()
    p.feed("中x")
    assert s.buffer[0][0].data == "中" and s.buffer[0][1].data == "" and s.buffer[0][2].data == "x"


def test_scrollback_history_and_clear():
    s, p = term(lines=3)
    p.feed("\r\n".join(f"line{k}" for k in range(1, 7)))
    assert len(s.history) == 3
    assert s.row_text(0).rstrip() == "line1"
    assert text(s, 2) == "line6"
    p.feed("\x1b[3J")
    assert len(s.history) == 0 and s.history_dropped == 3


def test_alternate_screen_restores_main_buffer():
    s, p = term(lines=3)
    p.feed("main\x1b[?1049h\x1b[2J\x1b[Halt\r\n1\r\n2\r\n3\r\n4")
    assert s.alt and text(s, 0) != "main"
    assert len(s.history) == 0  # прокрутка альтернативного экрана не попадает в историю
    p.feed("\x1b[?1049l")
    assert not s.alt and text(s, 0) == "main"
    assert (s.cursor.x, s.cursor.y) == (4, 0)


def test_resize_keeps_cursor_line():
    s, p = term(cols=20, lines=10)
    p.feed("one\r\ntwo\r\nthree")
    s.resize(5, 20)
    assert text(s, 0) == "one" and len(s.history) == 0
    s2, p2 = term(cols=20, lines=10)
    p2.feed("\r\n".join(f"r{k}" for k in range(9)))  # курсор в строке 8
    s2.resize(5, 20)
    assert s2.cursor.y == 4 and text(s2, 4) == "r8"
    assert [x.rstrip() for x in (s2.row_text(k) for k in range(4))] == ["r0", "r1", "r2", "r3"]


def test_terminal_replies_to_queries():
    s, p = term(cols=30, lines=5)
    p.feed("ab\x1b[c\x1b[6n\x1b[?2004h\x1b[?2004$p\x1b[?9999$p\x1b]11;?\x07\x1b[18t\x1b[>c")
    r = s.take_responses()
    assert "\x1b[?62;22c" in r
    assert "\x1b[1;3R" in r
    assert "\x1b[?2004;1$y" in r and "\x1b[?9999;0$y" in r
    assert "\x1b]11;rgb:" in r
    assert "\x1b[8;5;30t" in r
    assert "\x1b[>" in r
    assert s.take_responses() == ""


def test_title_and_working_directory_from_osc():
    s, p = term()
    p.feed("\x1b]0;My title\x07")
    assert s.title == "My title" and s.title_changed
    p.feed("\x1b]7;file://host/D:/Work/dkp\x1b\\")
    assert s.cwd == "D:/Work/dkp"
    p.feed("\x1b]7;file://host/srv/dkp/My%20Project\x07")
    assert s.cwd == "/srv/dkp/My Project"


def test_repeat_and_scroll_region_commands():
    s, p = term(lines=4)
    p.feed("a\x1b[3b")
    assert text(s) == "aaaa"
    p.feed("\r\nb\r\nc\r\nd\x1b[1S")
    assert text(s, 0) == "b" and len(s.history) == 1
    p.feed("\x1b[1T")
    assert text(s, 1) == "b"


def test_decstr_soft_reset_and_dec_line_drawing():
    s, p = term()
    p.feed("\x1b(0qqq\x1b(B-\x1b[1;31m\x1b[!pX")
    assert text(s) == "───-X"
    assert not s.buffer[0][4].bold and s.buffer[0][4].fg == "default"


def test_key_encoding():
    N, C, A, S = Qt.NoModifier, Qt.ControlModifier, Qt.AltModifier, Qt.ShiftModifier
    assert encode_key(Qt.Key_Up, N) == "\x1b[A"
    assert encode_key(Qt.Key_Up, N, app_cursor=True) == "\x1bOA"
    assert encode_key(Qt.Key_Right, C) == "\x1b[1;5C"
    assert encode_key(Qt.Key_Delete, N) == "\x1b[3~"
    assert encode_key(Qt.Key_F5, N) == "\x1b[15~"
    assert encode_key(Qt.Key_F1, N) == "\x1bOP"
    assert encode_key(Qt.Key_Return, N, "\r") == "\r"
    assert encode_key(Qt.Key_Backspace, N) == "\x7f"
    assert encode_key(Qt.Key_Backtab, S) == "\x1b[Z"
    assert encode_key(Qt.Key_C, C, "\x03") == "\x03"
    assert encode_key(Qt.Key_X, A, "x") == "\x1bx"
    assert encode_key(Qt.Key_At, C | A, "@") == "@"      # AltGr
    assert encode_key(Qt.Key_A, N, "ф") == "ф"
    if WIN:  # Ctrl+С в русской раскладке — это Ctrl+C (по виртуальной клавише)
        assert encode_key(0x0421, C, "\x03", vk=0x43) == "\x03"


# ---------------------------------------------------------------------- виджет без процесса
class FakeProc:
    running = True
    finished = False
    exit_code = None

    def __init__(self):
        self.sent = []

    def write(self, t):
        self.sent.append(t)

    def drain(self):
        return ""

    def resize(self, c, r):
        self.size = (c, r)

    def terminate(self):
        self.running = False

    def close(self):
        self.running = False


@pytest.fixture
def view(app, qtbot):
    v = TerminalView(scrollback=200)
    qtbot.addWidget(v)
    v.resize(700, 300)
    v.show()
    qtbot.waitExposed(v)
    v._apply_size()
    v.proc = FakeProc()
    yield v
    v.timer.stop()


def test_view_keys_go_to_program(view, qtbot):
    qtbot.keyClick(view, Qt.Key_Up)
    view.feed("\x1b[?1h")
    qtbot.keyClick(view, Qt.Key_Up)
    qtbot.keyClick(view, Qt.Key_C, Qt.ControlModifier)
    qtbot.keyClick(view, Qt.Key_Tab)
    assert view.proc.sent == ["\x1b[A", "\x1bOA", "\x03", "\t"]


def test_view_ctrl_c_copies_selection(view, qtbot):
    view.feed("hello world")
    base = view.screen.history_dropped + len(view.screen.history)
    view.sel = ((base, 0), (base, 5))
    qtbot.keyClick(view, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "hello"
    assert view.proc.sent == [] and view.sel is None


def test_view_paste_uses_bracketed_mode(view):
    view.paste_text("a\nb")
    view.feed("\x1b[?2004h")
    view.paste_text("c\r\nd\x1b[201~")
    assert view.proc.sent == ["a\rb", "\x1b[200~c\rd\x1b[201~"]


def test_view_focus_events_when_requested(view):
    view.focusInEvent(QFocusEvent(QEvent.FocusIn))
    assert view.proc.sent == []
    view.feed("\x1b[?1004h")
    view.focusInEvent(QFocusEvent(QEvent.FocusIn))
    view.focusOutEvent(QFocusEvent(QEvent.FocusOut))
    assert view.proc.sent == ["\x1b[I", "\x1b[O"]


def test_view_scrollback_stays_in_place_and_snaps_on_input(view):
    view.feed("\r\n".join(f"n{k}" for k in range(80)))
    assert len(view.screen.history) > 50
    view.scroll_lines(10)
    assert view.offset == 10
    view.feed("\r\nmore\r\nlines")
    assert view.offset == 12
    view.send("x")
    assert view.offset == 0


def test_view_select_all_and_text(view):
    view.feed("first\r\nsecond")
    view.select_all()
    assert view.selected_text().startswith("first\nsecond")
    assert "second" in view.text_lines()


def test_view_paints_complex_content(view):
    view.feed("\x1b[1;4;31mbold\x1b[0m \x1b[7minv\x1b[0m 中文 \u2714\ufe0f \x1b[9mstrike\x1b[0m\r\n")
    view.feed("\x1b[2m" + "x" * 200 + "\x1b[0m")
    img = view.grab()
    assert not img.isNull()


def test_view_file_reference_resolves(view, tmp_path):
    (tmp_path / "pkg").mkdir()
    f = tmp_path / "pkg" / "mod.py"
    f.write_text("a = 1\nb = 2\n", encoding="utf-8")
    view.cwd = str(tmp_path)
    assert view.resolve_path("pkg/mod.py:2") == (str(f), 2)
    assert view.resolve_path("pkg/missing.py:2") is None
    view.screen.cwd = str(tmp_path / "pkg")
    assert view.resolve_path("mod.py") == (str(f), 0)


def test_view_restart_after_exit(view, qtbot):
    view._on_exit(3)
    assert view.exited and "Процесс завершён" in "\n".join(view.text_lines())
    with qtbot.waitSignal(view.restartRequested, timeout=1000):
        qtbot.keyClick(view, Qt.Key_Return)


# ---------------------------------------------------------------------- окружение и запуск
def test_child_env_drops_parent_agent_session(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "secret")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    env = child_env({"EXTRA": "x"})
    assert "CLAUDECODE" not in env and "CLAUDE_CODE_MESSAGING_TOKEN" not in env
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "1" and env["EXTRA"] == "x"
    assert env["TERM"] == "xterm-256color"


@pytest.mark.skipif(not WIN, reason="PLATFORM: пакетные файлы .cmd есть только в Windows")
def test_batch_wrappers_run_through_cmd(tmp_path, monkeypatch):
    bat = tmp_path / "tool.cmd"
    bat.write_text("@echo off\r\necho hi\r\n", encoding="ascii")
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    argv = program_argv(["tool", "--flag"])
    assert argv[1] == "/c" and argv[2].lower() == str(bat).lower() and argv[3] == "--flag"


def test_program_argv_missing_program():
    with pytest.raises(FileNotFoundError):
        program_argv(["dkp-no-such-program-xyz"])


# ---------------------------------------------------------------------- настоящий псевдотерминал
@pytest.fixture
def live(app, qtbot):
    views = []

    def make(argv, cwd=None):
        v = TerminalView(scrollback=500)
        qtbot.addWidget(v)
        v.resize(800, 400)
        v.show()
        qtbot.waitExposed(v)
        v.start(argv, cwd=cwd or os.getcwd())
        views.append(v)
        return v

    yield make
    for v in views:
        v.close_session()


def screen_text(v):
    return "\n".join(v.text_lines())


def test_real_shell_runs_commands(live, qtbot):
    shell = available_shells()[0]
    v = live(list(shell.argv))
    v.send("echo dkp-marker-$((6*7))\r" if not WIN else "echo dkp-marker-42\r")
    qtbot.waitUntil(lambda: "dkp-marker-42" in screen_text(v).replace("echo dkp-marker-42", ""), timeout=30000)
    v.send("exit\r")
    qtbot.waitUntil(lambda: v.exited, timeout=20000)
    assert v.exit_code in (0, None)


def test_real_program_sees_terminal_size(live, qtbot):
    script = ("import os, sys\nprint('READY', flush=True)\nsys.stdin.readline()\n"
              "print('SIZE', os.get_terminal_size().columns, os.get_terminal_size().lines, flush=True)\n")
    v = live([sys.executable, "-c", script])
    qtbot.waitUntil(lambda: "READY" in screen_text(v), timeout=20000)
    before = (v.screen.columns, v.screen.lines)
    v.resize(520, 260)                     # окно терминала меньше: размер должен дойти до программы
    qtbot.waitUntil(lambda: (v.screen.columns, v.screen.lines) != before, timeout=5000)
    v._apply_size()
    cols, rows = v.screen.columns, v.screen.lines
    assert (v.proc.cols, v.proc.rows) == (cols, rows)
    v.send("\r")
    qtbot.waitUntil(lambda: "SIZE" in screen_text(v), timeout=20000)
    assert f"SIZE {cols} {rows}" in screen_text(v)


def test_real_ctrl_c_interrupts_program(live, qtbot):
    script = ("import time\nprint('SLEEPING', flush=True)\ntry:\n    time.sleep(60)\n"
              "except KeyboardInterrupt:\n    print('INTERRUPTED', flush=True)\n")
    v = live([sys.executable, "-c", script])
    qtbot.waitUntil(lambda: "SLEEPING" in screen_text(v), timeout=20000)
    v.interrupt()
    qtbot.waitUntil(lambda: "INTERRUPTED" in screen_text(v), timeout=20000)
    qtbot.waitUntil(lambda: v.exited, timeout=20000)


def test_real_terminate_stops_process_tree(live, qtbot):
    script = ("import subprocess, sys, time\n"
              "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              "print('STARTED', flush=True)\ntime.sleep(60)\n")
    v = live([sys.executable, "-c", script])
    qtbot.waitUntil(lambda: "STARTED" in screen_text(v), timeout=20000)
    v.terminate()
    qtbot.waitUntil(lambda: v.exited, timeout=20000)
    assert not v.running


def test_real_unicode_round_trip(live, qtbot):
    script = "import sys\nsys.stdout.reconfigure(encoding='utf-8')\nprint('ECHO', input(), flush=True)\n"
    v = live([sys.executable, "-X", "utf8", "-c", script])
    v.send("привет 中文\r")
    qtbot.waitUntil(lambda: "ECHO привет 中文" in screen_text(v), timeout=20000)


# ---------------------------------------------------------------------- главное окно
def test_terminal_commands_in_main_window(main_window, qtbot, tmp_path):
    w = main_window
    w.code.open_folder(str(tmp_path))
    assert REGISTRY.execute("terminal.new") is True
    assert not w.terminal.panel.isHidden()
    v = w.terminal.current()
    assert v.cwd == str(tmp_path)
    assert REGISTRY.execute("terminal.run", {"command": "echo dkp-run-marker", "title": "Проверка"}) is True
    v2 = w.terminal.current()
    assert v2 is not v and v2.label == "Проверка"
    qtbot.waitUntil(lambda: screen_text(v2).count("dkp-run-marker") >= 2, timeout=30000)
    while w.terminal.panel.tabs.count():
        assert w.terminal.panel.close_index(0)
    assert w.terminal.panel.isHidden()
    w.code.close_folder()


def test_running_program_asks_before_close(main_window, qtbot, dialogs):
    w = main_window
    v = w.terminal.run_program([sys.executable, "-c", "import time; print('UP', flush=True); time.sleep(60)"],
                               title="Агент")
    qtbot.waitUntil(lambda: "UP" in screen_text(v), timeout=20000)
    dialogs.answer = QMessageBox.No
    assert w.terminal.confirm_quit() is False
    assert w.terminal.panel.close_index(w.terminal.panel.tabs.indexOf(v)) is False
    dialogs.answer = QMessageBox.Yes
    assert w.terminal.confirm_quit() is True
    assert w.terminal.panel.close_index(w.terminal.panel.tabs.indexOf(v)) is True
    assert len(dialogs.kinds("question")) == 4


def test_ctrl_click_reference_opens_code_tab(main_window, qtbot, tmp_path):
    w = main_window
    f = tmp_path / "lib.py"
    f.write_text("x = 1\ny = 2\nz = 3\n", encoding="utf-8")
    tab = w.terminal._open_file(str(f), 3)
    assert tab is not None and tab.tab_kind == "code"
    assert tab.editor.textCursor().blockNumber() == 2
