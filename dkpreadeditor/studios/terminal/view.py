# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Виджет терминала: отрисовка экрана, клавиатура, мышь, выделение, буфер обмена, история прокрутки.

Один виджет — один сеанс: процесс в псевдотерминале (``pty.PtyProcess``), модель экрана и разборщик
(``vt``). Вывод забирается таймером в потоке интерфейса; частота опроса растёт при активности.
"""
from __future__ import annotations

import os
import re
import sys
import time

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QPainter
from PySide6.QtWidgets import QAbstractScrollArea, QMenu

from ...i18n import _t
from ...utils import settings
from .pty import PtyProcess, child_env
from .vt import DEFAULT_BG, DEFAULT_FG, DIM_PREFIX, MOUSE_MODES, Parser, TerminalScreen

# палитра (тёмная, как в большинстве терминалов): 16 цветов ANSI
ANSI = {
    "black": "1e1e1e", "red": "cd3131", "green": "0dbc79", "brown": "e5e510", "blue": "2472c8",
    "magenta": "bc3fbc", "cyan": "11a8cd", "white": "e5e5e5",
    "brightblack": "666666", "brightred": "f14c4c", "brightgreen": "23d18b", "brightbrown": "f5f543",
    "brightblue": "3b8eea", "brightmagenta": "d670d6", "bfightmagenta": "d670d6", "brightcyan": "29b8db",
    "brightwhite": "ffffff",
}
SELECTION = QColor(38, 79, 120)
CURSOR = QColor(220, 220, 220)

LINK_RE = re.compile(r"https?://[^\s'\"<>]+|(?:[A-Za-z]:)?[\w.\\/~-]*[\w-]\.[A-Za-z0-9]{1,8}(?::\d+)?(?::\d+)?")
WORD_CHARS = re.compile(r"[\w.\-/\\:~@]")

_FAST, _IDLE = 15, 80   # интервал опроса, мс


def _modifier_code(mods):
    m = 1
    if mods & Qt.ShiftModifier:
        m += 1
    if mods & Qt.AltModifier:
        m += 2
    if mods & Qt.ControlModifier:
        m += 4
    return m


_CURSOR_KEYS = {Qt.Key_Up: "A", Qt.Key_Down: "B", Qt.Key_Right: "C", Qt.Key_Left: "D", Qt.Key_Home: "H",
                Qt.Key_End: "F"}
_TILDE_KEYS = {Qt.Key_Insert: 2, Qt.Key_Delete: 3, Qt.Key_PageUp: 5, Qt.Key_PageDown: 6, Qt.Key_F5: 15,
               Qt.Key_F6: 17, Qt.Key_F7: 18, Qt.Key_F8: 19, Qt.Key_F9: 20, Qt.Key_F10: 21, Qt.Key_F11: 23,
               Qt.Key_F12: 24}
_SS3_KEYS = {Qt.Key_F1: "P", Qt.Key_F2: "Q", Qt.Key_F3: "R", Qt.Key_F4: "S"}
_CTRL_PUNCT = {"@": "\x00", " ": "\x00", "2": "\x00", "[": "\x1b", "3": "\x1b", "\\": "\x1c", "4": "\x1c",
               "]": "\x1d", "5": "\x1d", "^": "\x1e", "6": "\x1e", "_": "\x1f", "-": "\x1f", "/": "\x1f",
               "7": "\x1f", "?": "\x7f", "8": "\x7f"}


def encode_key(key, mods, text="", app_cursor=False, vk=0):
    """Последовательность, которую терминал xterm отправляет программе для клавиши (или None)."""
    ctrl = bool(mods & Qt.ControlModifier)
    alt = bool(mods & Qt.AltModifier)
    m = _modifier_code(mods)
    if key in _CURSOR_KEYS:
        f = _CURSOR_KEYS[key]
        if m > 1:
            return f"\x1b[1;{m}{f}"
        return ("\x1bO" if app_cursor else "\x1b[") + f
    if key in _TILDE_KEYS:
        n = _TILDE_KEYS[key]
        return f"\x1b[{n};{m}~" if m > 1 else f"\x1b[{n}~"
    if key in _SS3_KEYS:
        f = _SS3_KEYS[key]
        return f"\x1b[1;{m}{f}" if m > 1 else "\x1bO" + f
    if key in (Qt.Key_Return, Qt.Key_Enter):
        return "\x1b\r" if alt else "\r"
    if key == Qt.Key_Backspace:
        if ctrl:
            return "\x08"
        return "\x1b\x7f" if alt else "\x7f"
    if key == Qt.Key_Backtab:
        return "\x1b[Z"
    if key == Qt.Key_Tab:
        return "\x1b[Z" if mods & Qt.ShiftModifier else "\t"
    if key == Qt.Key_Escape:
        return "\x1b"
    if ctrl and alt and text and text.isprintable():
        return text  # AltGr (Ctrl+Alt) в европейских раскладках печатает символ
    if ctrl:
        letter = None
        if Qt.Key_A <= key <= Qt.Key_Z:
            letter = chr(key)
        elif sys.platform == "win32" and 0x41 <= vk <= 0x5A:
            letter = chr(vk)  # кириллическая раскладка: буква по виртуальной клавише (Ctrl+C = Ctrl+С)
        if letter:
            seq = chr(ord(letter) - 64)
            return "\x1b" + seq if alt else seq
        ch = chr(key) if 0x20 <= key < 0x7f else ""
        if ch in _CTRL_PUNCT:
            return _CTRL_PUNCT[ch]
        return None
    if text:
        return ("\x1b" + text) if alt else text
    return None


def terminal_font():
    size = settings().value("terminal/font_size", 10, type=int)
    families = ("Cascadia Mono", "Consolas") if sys.platform == "win32" else ("DejaVu Sans Mono", "Liberation Mono")
    for fam in families:
        if QFontDatabase.hasFamily(fam):
            f = QFont(fam, size)
            break
    else:
        f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        f.setPointSize(size)
    f.setStyleHint(QFont.TypeWriter)
    f.setFixedPitch(True)
    f.setKerning(False)
    return f


class TerminalView(QAbstractScrollArea):
    titleChanged = Signal(str)
    finished = Signal(object)          # код завершения (или None)
    restartRequested = Signal()
    openFileRequested = Signal(str, int)

    def __init__(self, parent=None, scrollback=None):
        super().__init__(parent)
        lines = scrollback if scrollback is not None else settings().value("terminal/scrollback", 5000, type=int)
        self.screen = TerminalScreen(80, 24, lines)
        self.parser = Parser(self.screen)
        self.proc: PtyProcess | None = None
        self.argv = None
        self.cwd = None
        self.env = None
        self.title = ""
        self.exit_code = None
        self.exited = False
        self.offset = 0                 # строк прокручено вверх от конца
        self.sel = None                 # ((строка, колонка), (строка, колонка)) в стабильных номерах строк
        self._selecting = False
        self._mouse_button = None
        self._last_data = 0.0
        self._sync_since = None
        self._colors = {}
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_InputMethodEnabled, True)
        self.viewport().setCursor(Qt.IBeamCursor)
        self.viewport().setAutoFillBackground(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.setFrameShape(QAbstractScrollArea.NoFrame)
        self.set_font(terminal_font())
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.resize_timer = QTimer(self)
        self.resize_timer.setSingleShot(True)
        self.resize_timer.setInterval(40)
        self.resize_timer.timeout.connect(self._apply_size)
        self.paint_timer = QTimer(self)
        self.paint_timer.setSingleShot(True)
        self.paint_timer.setInterval(8)
        self.paint_timer.timeout.connect(self._repaint)

    # ------------------------------------------------------------------ процесс
    def start(self, argv, cwd=None, env=None):
        """Запустить программу в терминале; исключение OSError — программу не удалось запустить."""
        self.argv, self.cwd = list(argv), cwd
        self.env = env if env is not None else child_env()
        cols, rows = self._grid_size()
        self.screen.resize(rows, cols)
        self.exited, self.exit_code = False, None
        proc = PtyProcess(self.argv, cwd=cwd, env=self.env, cols=cols, rows=rows)
        proc.start()
        self.proc = proc
        self._last_data = time.monotonic()
        self.timer.start(_FAST)
        return proc

    def restart(self):
        if self.argv is None or self.running:
            return None
        self.feed("\r\n")
        return self.start(self.argv, self.cwd, self.env)

    @property
    def running(self):
        return self.proc is not None and self.proc.running

    def terminate(self):
        if self.proc is not None:
            self.proc.terminate()

    def close_session(self):
        self.timer.stop()
        if self.proc is not None:
            self.proc.close()

    def send(self, text):
        """Ввод программе (как с клавиатуры)."""
        if not text or self.proc is None or not self.proc.running:
            return False
        if self.offset:
            self.scroll_to_bottom()
        self.proc.write(text)
        self._last_data = time.monotonic()
        if self.timer.interval() != _FAST:
            self.timer.setInterval(_FAST)
        return True

    def interrupt(self):
        return self.send("\x03")

    def paste_text(self, text):
        if not text:
            return False
        text = text.replace("\r\n", "\r").replace("\n", "\r")
        if 2004 in self.screen.pmodes:
            text = "\x1b[200~" + text.replace("\x1b[201~", "") + "\x1b[201~"
        return self.send(text)

    def feed(self, data):
        """Вывод в терминал (данные программы или сообщение самой DKP OS)."""
        at_bottom = self.offset == 0
        before = self.screen.history_dropped + len(self.screen.history)
        self.parser.feed(data)
        resp = self.screen.take_responses()
        if resp and self.proc is not None:
            self.proc.write(resp)
        if not at_bottom:
            added = self.screen.history_dropped + len(self.screen.history) - before
            self.offset = min(self.offset + added, len(self.screen.history))
        if self.screen.title_changed:
            self.screen.title_changed = False
            self.title = self.screen.title
            self.titleChanged.emit(self.title)
        self._schedule_paint()

    def _poll(self):
        proc = self.proc
        if proc is None:
            self.timer.stop()
            return
        data = proc.drain()
        now = time.monotonic()
        if data:
            self._last_data = now
            self.feed(data)
            if self.timer.interval() != _FAST:
                self.timer.setInterval(_FAST)
            return
        if proc.finished:
            self.timer.stop()
            self._on_exit(proc.exit_code)
        elif now - self._last_data > 1.0 and self.timer.interval() != _IDLE:
            self.timer.setInterval(_IDLE)

    def _on_exit(self, code):
        if self.exited:
            return
        self.exited, self.exit_code = True, code
        self.screen.reset_mode(*[m for m in (1049, 1047, 47) if m in self.screen.pmodes], private=True)
        msg = _t("Процесс завершён") + (f" ({_t('код')} {code})" if code is not None else "")
        self.feed(f"\x1b[0m\r\n\x1b[2m[{msg}. {_t('Enter — запустить снова')}]\x1b[0m\r\n")
        self.finished.emit(code)

    # ------------------------------------------------------------------ размеры и шрифт
    def set_font(self, font):
        self.setFont(font)
        self._font = QFont(font)
        self._bold = QFont(font)
        self._bold.setBold(True)
        self._italic = QFont(font)
        self._italic.setItalic(True)
        fm = QFontMetricsF(font)
        self.cw = max(fm.horizontalAdvance("M"), 1.0)
        self.ch = max(float(round(fm.height())), 1.0)
        self.ascent = fm.ascent()
        if hasattr(self, "resize_timer"):
            self.resize_timer.start()

    def _grid_size(self):
        vp = self.viewport()
        cols = max(int(vp.width() / self.cw), 2)
        rows = max(int(vp.height() / self.ch), 1)
        return cols, rows

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.resize_timer.start()

    def _apply_size(self):
        cols, rows = self._grid_size()
        if (cols, rows) != (self.screen.columns, self.screen.lines):
            self.screen.resize(rows, cols)
            if self.proc is not None:
                self.proc.resize(cols, rows)
            self.offset = min(self.offset, len(self.screen.history))
            self._update_scrollbar()
            self.viewport().update()

    # ------------------------------------------------------------------ прокрутка
    def _update_scrollbar(self):
        sb = self.verticalScrollBar()
        h = len(self.screen.history)
        sb.blockSignals(True)
        sb.setRange(0, h)
        sb.setPageStep(self.screen.lines)
        sb.setValue(h - self.offset)
        sb.blockSignals(False)

    def _scrolled(self, value):
        self.offset = max(0, len(self.screen.history) - value)
        self.viewport().update()

    def scroll_lines(self, n):
        self.offset = max(0, min(len(self.screen.history), self.offset + n))
        self._update_scrollbar()
        self.viewport().update()

    def scroll_to_bottom(self):
        if self.offset:
            self.offset = 0
            self._update_scrollbar()
            self.viewport().update()

    def _schedule_paint(self):
        if 2026 in self.screen.pmodes:  # синхронный вывод: кадр рисуется целиком (не дольше 150 мс)
            if self._sync_since is None:
                self._sync_since = time.monotonic()
            if time.monotonic() - self._sync_since < 0.15:
                if not self.paint_timer.isActive():
                    self.paint_timer.start(160)  # если кадр не закончится, он всё равно будет показан
                return
        self._sync_since = None
        if not self.paint_timer.isActive():
            self.paint_timer.start(8)

    def _repaint(self):
        self._update_scrollbar()
        self.viewport().update()

    # ------------------------------------------------------------------ цвета
    def _qcolor(self, name, default):
        key = (name, default)  # «default» для текста и для фона — разные цвета
        c = self._colors.get(key)
        if c is not None:
            return c
        base = name[len(DIM_PREFIX):] if name.startswith(DIM_PREFIX) else name
        if base == "default":
            hexv = default
        else:
            hexv = ANSI.get(base, base if len(base) == 6 else default)
        c = QColor("#" + hexv)
        if not c.isValid():
            c = QColor("#" + default)
        if name.startswith(DIM_PREFIX):
            bg = QColor("#" + DEFAULT_BG)
            c = QColor((c.red() + bg.red()) // 2, (c.green() + bg.green()) // 2, (c.blue() + bg.blue()) // 2)
        self._colors[key] = c
        return c

    # ------------------------------------------------------------------ отрисовка
    def _first_line(self):
        return len(self.screen.history) - self.offset

    def _selection_range(self):
        if not self.sel:
            return None
        (l1, c1), (l2, c2) = self.sel
        if (l2, c2) < (l1, c1):
            (l1, c1), (l2, c2) = (l2, c2), (l1, c1)
        if (l1, c1) == (l2, c2):
            return None
        base = self.screen.history_dropped
        return (l1 - base, c1), (l2 - base, c2)

    def paintEvent(self, _e):
        s = self.screen
        p = QPainter(self.viewport())
        bg_default = self._qcolor("default", DEFAULT_BG)
        p.fillRect(self.viewport().rect(), bg_default)
        cw, chh, asc = self.cw, self.ch, self.ascent
        first = self._first_line()
        sel = self._selection_range()
        cols = s.columns
        cur_font = None
        for vy in range(s.lines):
            n = first + vy
            row = s.row(n)
            if row is None:
                continue
            y = vy * chh
            if sel and sel[0][0] <= n <= sel[1][0]:
                sc = sel[0][1] if n == sel[0][0] else 0
                ec = sel[1][1] if n == sel[1][0] else cols
            else:
                sc = ec = -1
            x = 0
            while x < cols:
                c = row[x]
                if c.data == "":
                    x += 1
                    continue
                fg_name, bg_name = c.fg, c.bg
                fg = self._qcolor(fg_name, DEFAULT_FG)
                bg = self._qcolor(bg_name, DEFAULT_BG) if bg_name != "default" else None
                if c.reverse:
                    fg, bg = (bg or bg_default), fg
                selected = sc <= x < ec
                if selected:
                    bg = SELECTION
                # серия одинаково оформленных однобайтовых символов рисуется одним вызовом
                text = c.data
                width = 2 if x + 1 < cols and row[x + 1].data == "" else 1
                run = 1
                if width == 1 and len(text) == 1 and text < "\x7f":
                    while x + run < cols:
                        d = row[x + run]
                        if (len(d.data) != 1 or d.data >= "\x7f" or d.fg != fg_name or d.bg != bg_name
                                or d.bold != c.bold or d.italics != c.italics or d.underscore != c.underscore
                                or d.reverse != c.reverse or d.strikethrough != c.strikethrough
                                or (sc <= x + run < ec) != selected):
                            break
                        if x + run + 1 < cols and row[x + run + 1].data == "":
                            break
                        text += d.data
                        run += 1
                    cells = run
                else:
                    cells = width
                rect = QRectF(x * cw, y, cells * cw, chh)
                if bg is not None:
                    p.fillRect(rect, bg)
                if text.strip():
                    font = self._bold if c.bold else self._italic if c.italics else self._font
                    if font is not cur_font:
                        p.setFont(font)
                        cur_font = font
                    p.setPen(fg)
                    p.drawText(QPointF(x * cw, y + asc), text)
                if c.underscore:
                    p.fillRect(QRectF(x * cw, y + chh - 1.5, cells * cw, 1), fg)
                if c.strikethrough:
                    p.fillRect(QRectF(x * cw, y + chh / 2, cells * cw, 1), fg)
                x += cells
        self._paint_cursor(p, first)
        p.end()

    def _paint_cursor(self, p, first):
        s = self.screen
        if s.cursor.hidden or self.exited:
            return
        vy = len(s.history) + s.cursor.y - first
        if not 0 <= vy < s.lines:
            return
        x = min(s.cursor.x, s.columns - 1)
        rect = QRectF(x * self.cw, vy * self.ch, self.cw, self.ch)
        if self.hasFocus():
            p.fillRect(rect, CURSOR)
            ch = s.buffer[s.cursor.y][x].data
            if ch.strip():
                p.setFont(self._font)
                p.setPen(self._qcolor("default", DEFAULT_BG))
                p.drawText(QPointF(x * self.cw, vy * self.ch + self.ascent), ch)
        else:
            p.setPen(CURSOR)
            p.drawRect(rect.adjusted(0.5, 0.5, -1, -1))

    # ------------------------------------------------------------------ клавиатура
    def focusNextPrevChild(self, _next):
        return False  # Tab и Shift+Tab — программе в терминале

    def _app_shortcut(self, e):
        """Сочетания, которые остаются командами DKP OS, а не уходят программе."""
        mods = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier)
        key = e.key()
        if key in (Qt.Key_F11,):
            return True
        if mods & Qt.ControlModifier and key in (Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_PageUp, Qt.Key_PageDown,
                                                 Qt.Key_QuoteLeft, Qt.Key_AsciiTilde):
            return True
        if mods == (Qt.ControlModifier | Qt.ShiftModifier) and key not in (Qt.Key_C, Qt.Key_V):
            return True
        return False

    def event(self, e):
        if e.type() == QEvent.ShortcutOverride:
            if not self._app_shortcut(e):
                e.accept()
                return True
        return super().event(e)

    def keyPressEvent(self, e):
        key, mods = e.key(), e.modifiers()
        ctrl_shift = (mods & Qt.ControlModifier) and (mods & Qt.ShiftModifier)
        if (ctrl_shift and key == Qt.Key_C) or (key == Qt.Key_C and mods & Qt.ControlModifier and self.sel
                                               and self._selection_range()):
            self.copy()
            if not ctrl_shift:
                self.sel = None
                self.viewport().update()
            return
        if (ctrl_shift and key == Qt.Key_V) or (mods & Qt.ShiftModifier and key == Qt.Key_Insert) or (
                key == Qt.Key_V and mods == Qt.ControlModifier and sys.platform == "win32"):
            self.paste()
            return
        if mods & Qt.ShiftModifier and key in (Qt.Key_PageUp, Qt.Key_PageDown):
            self.scroll_lines(self.screen.lines * (1 if key == Qt.Key_PageUp else -1))
            return
        if self.exited and key in (Qt.Key_Return, Qt.Key_Enter):
            self.restartRequested.emit()
            return
        seq = encode_key(key, mods, e.text(), app_cursor=1 in self.screen.pmodes, vk=e.nativeVirtualKey())
        if seq is None:
            return super().keyPressEvent(e)
        if self.sel:
            self.sel = None
        self.send(seq)

    def inputMethodEvent(self, e):
        if e.commitString():
            self.send(e.commitString())
        e.accept()

    def focusInEvent(self, e):
        super().focusInEvent(e)
        if 1004 in self.screen.pmodes:
            self.send("\x1b[I")
        self.viewport().update()

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        if 1004 in self.screen.pmodes and self.proc is not None and self.proc.running:
            self.proc.write("\x1b[O")
        self.viewport().update()

    # ------------------------------------------------------------------ буфер обмена
    def selected_text(self):
        r = self._selection_range()
        if not r:
            return ""
        (l1, c1), (l2, c2) = r
        out = []
        for n in range(l1, l2 + 1):
            start = c1 if n == l1 else 0
            end = c2 if n == l2 else self.screen.columns
            out.append(self.screen.row_text(n, start, end).rstrip())
        return "\n".join(out)

    def copy(self):
        text = self.selected_text()
        if text:
            QGuiApplication.clipboard().setText(text)
        return text

    def paste(self):
        return self.paste_text(QGuiApplication.clipboard().text())

    def select_all(self):
        base = self.screen.history_dropped
        self.sel = ((base, 0), (base + self.screen.line_count() - 1, self.screen.columns))
        self.viewport().update()

    def clear(self):
        """Очистить историю и экран; оболочке — перерисовать приглашение (Ctrl+L)."""
        self.screen.clear_history()
        self.offset = 0
        self.sel = None
        if self.running and not self.screen.alt:
            self.send("\x0c")
        self._repaint()

    def text_lines(self):
        """Текст истории и экрана (для проверок и сохранения вывода)."""
        return [self.screen.row_text(n).rstrip() for n in range(self.screen.line_count())]

    # ------------------------------------------------------------------ мышь
    def _cell_at(self, pos, nearest=False):
        col = (pos.x() / self.cw + (0.5 if nearest else 0))
        col = max(0, min(int(col), self.screen.columns))
        vy = max(0, min(int(pos.y() / self.ch), self.screen.lines - 1))
        return self.screen.history_dropped + self._first_line() + vy, col

    def _mouse_reporting(self, e):
        return (any(m in self.screen.pmodes for m in MOUSE_MODES) and not (e.modifiers() & Qt.ShiftModifier)
                and self.running)

    def _send_mouse(self, button, pos, press=True, motion=False, mods=Qt.NoModifier):
        col = max(1, min(int(pos.x() / self.cw) + 1, self.screen.columns))
        row = max(1, min(int(pos.y() / self.ch) + 1, self.screen.lines))
        b = button + (32 if motion else 0)
        if mods & Qt.ShiftModifier:
            b += 4
        if mods & Qt.AltModifier:
            b += 8
        if mods & Qt.ControlModifier:
            b += 16
        if 1006 in self.screen.pmodes:
            self.proc.write(f"\x1b[<{b};{col};{row}{'M' if press else 'm'}")
        elif col <= 223 and row <= 223:
            code = b if press else 3
            self.proc.write("\x1b[M" + chr(32 + code) + chr(32 + col) + chr(32 + row))

    @staticmethod
    def _button_code(btn):
        return {Qt.LeftButton: 0, Qt.MiddleButton: 1, Qt.RightButton: 2}.get(btn)

    def mousePressEvent(self, e):
        self.setFocus()
        if self._mouse_reporting(e):
            code = self._button_code(e.button())
            if code is not None:
                self._mouse_button = code
                self._send_mouse(code, e.position(), True, mods=e.modifiers())
            return
        if e.button() == Qt.LeftButton:
            if e.modifiers() & Qt.ControlModifier and self.open_link_at(e.position()):
                return
            cell = self._cell_at(e.position(), nearest=True)
            self.sel = (cell, cell)
            self._selecting = True
            self.viewport().update()
        elif e.button() == Qt.MiddleButton:
            self.paste()

    def mouseMoveEvent(self, e):
        if self._mouse_reporting(e):
            if (1002 in self.screen.pmodes and self._mouse_button is not None) or 1003 in self.screen.pmodes:
                self._send_mouse(self._mouse_button if self._mouse_button is not None else 3, e.position(),
                                 True, motion=True, mods=e.modifiers())
            return
        if self._selecting and self.sel:
            self.sel = (self.sel[0], self._cell_at(e.position(), nearest=True))
            if e.position().y() < 0:
                self.scroll_lines(1)
            elif e.position().y() > self.viewport().height():
                self.scroll_lines(-1)
            self.viewport().update()

    def mouseReleaseEvent(self, e):
        if self._mouse_reporting(e):
            code = self._button_code(e.button())
            if code is not None:
                self._send_mouse(code, e.position(), False, mods=e.modifiers())
            self._mouse_button = None
            return
        self._selecting = False

    def mouseDoubleClickEvent(self, e):
        if self._mouse_reporting(e) or e.button() != Qt.LeftButton:
            return
        line, col = self._cell_at(e.position())
        text = self.screen.row_text(line - self.screen.history_dropped)
        if not text or col >= len(text) or not WORD_CHARS.match(text[col]):
            return
        a = col
        while a > 0 and WORD_CHARS.match(text[a - 1]):
            a -= 1
        b = col
        while b < len(text) and WORD_CHARS.match(text[b]):
            b += 1
        self.sel = ((line, a), (line, b))
        self.viewport().update()

    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120
        if not steps:
            return
        if self._mouse_reporting(e):
            for _ in range(min(int(abs(steps)) or 1, 10)):
                self._send_mouse(64 if steps > 0 else 65, e.position(), True, mods=e.modifiers())
            return
        if self.screen.alt and self.running:
            key = "\x1bOA" if 1 in self.screen.pmodes else "\x1b[A"
            if steps < 0:
                key = key[:-1] + "B"
            self.send(key * min(int(abs(steps) * 3), 30))
            return
        self.scroll_lines(int(steps * 3))

    def contextMenuEvent(self, e):
        if self._mouse_reporting(e):
            return
        m = QMenu(self)
        a = m.addAction(_t("Копировать"), self.copy)
        a.setEnabled(bool(self._selection_range()))
        m.addAction(_t("Вставить"), self.paste)
        m.addAction(_t("Выделить всё"), self.select_all)
        m.addSeparator()
        m.addAction(_t("Очистить"), self.clear)
        link = self._link_at(e.pos())
        if link:
            m.addSeparator()
            m.addAction(_t("Открыть: ") + link[0][:60], lambda: self.open_link_at(e.pos()))
        m.exec(e.globalPos())

    # ------------------------------------------------------------------ ссылки
    def _link_at(self, pos):
        line, col = self._cell_at(QPointF(pos))
        text = self.screen.row_text(line - self.screen.history_dropped)
        for m in LINK_RE.finditer(text):
            if m.start() <= col < m.end():
                return m.group().rstrip(".,;)]'\""), m
        return None

    def resolve_path(self, ref):
        """'file.py:12:5' -> (абсолютный путь, строка) для существующего файла, иначе None."""
        mm = re.match(r"^(.*?)(?::(\d+))?(?::(\d+))?$", ref)
        path, line = mm.group(1), int(mm.group(2) or 0)
        for base in (self.screen.cwd, self.cwd):
            if not base and not os.path.isabs(path):
                continue
            full = path if os.path.isabs(path) else os.path.join(base, path)
            if os.path.isfile(full):
                return os.path.abspath(full), line
        return None

    def open_link_at(self, pos):
        found = self._link_at(pos)
        if not found:
            return False
        ref = found[0]
        if ref.startswith(("http://", "https://")):
            return QDesktopServices.openUrl(QUrl(ref))
        target = self.resolve_path(ref)
        if target is None:
            return False
        self.openFileRequested.emit(*target)
        return True
