# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Эмуляция терминала xterm: разбор потока VT/ANSI и модель экрана.

* ``TerminalScreen`` — модель экрана на основе ``pyte.Screen`` (LGPL-3.0): курсор, стирание, вставка и
  удаление строк, поля прокрутки, табуляция, атрибуты SGR. Добавлено: история прокрутки,
  альтернативный экран (1049/1047/47), приватные режимы (клавиши курсора, мышь, фокус, вставка из
  буфера, синхронный вывод), приглушённый текст (SGR 2), прокрутка SU/SD, повтор символа (REP),
  ответы на запросы (DA, DSR, DECRQM, размер окна, цвета), каталог из OSC 7.
* ``Parser`` — разбор потока по схеме DEC (ESC, CSI с префиксами ``? > < =``, подпараметры через
  двоеточие, OSC, DCS/APC/PM/SOS пропускаются). Разборщик pyte (``pyte.Stream``) не используется: он
  рисует как текст хвосты неизвестных последовательностей (``CSI <u``, ``38:2:…``, DCS).
"""
from __future__ import annotations

import re
import unicodedata
from collections import deque
from urllib.parse import unquote, urlparse

import pyte
from pyte import modes as mo
from pyte.screens import Margins, wcwidth

DEFAULT_SCROLLBACK = 5000
MAX_SAVEPOINTS = 32
MAX_STRING = 1 << 16          # предел длины OSC/DCS — защита от бесконечной строки
DIM_PREFIX = "~"              # цвет текста с атрибутом «приглушённый» (SGR 2)
DEFAULT_FG = "d4d4d4"
DEFAULT_BG = "1e1e1e"

# приватные режимы, которые ведёт эмулятор (остальные — pyte: 25 курсор, 7 перенос, 6 начало, 5 инверсия)
KNOWN_PRIVATE = {1, 5, 6, 7, 12, 25, 47, 1000, 1002, 1003, 1004, 1005, 1006, 1015, 1047, 1048, 1049, 2004, 2026}
ALT_SCREEN = (1049, 1047, 47)
MOUSE_MODES = (1000, 1002, 1003)


class TerminalScreen(pyte.Screen):
    def __init__(self, columns=80, lines=24, scrollback=DEFAULT_SCROLLBACK):
        self.history = deque(maxlen=max(0, scrollback))
        self.history_dropped = 0      # строк вытеснено из начала истории: номера строк стабильны
        self.pmodes = set()            # включённые приватные режимы (номера без сдвига)
        self.alt = False               # активен альтернативный экран
        self._main = None              # основной буфер на время альтернативного экрана
        self.cwd = None                # каталог из OSC 7
        self.bell_count = 0
        self.title_changed = False
        self.responses = []            # ответы терминала программе (отправляет владелец)
        self.keypad_app = False
        self._dim = False
        super().__init__(columns, lines)

    # ------------------------------------------------------------------ служебное
    def write_process_input(self, data):
        self.responses.append(data)

    def take_responses(self):
        out, self.responses = "".join(self.responses), []
        return out

    def line_count(self):
        """Строк всего: история + экран."""
        return len(self.history) + self.lines

    def row(self, n):
        """Строка ``n`` (0 — самая старая строка истории); ``None`` за пределами."""
        h = len(self.history)
        if 0 <= n < h:
            return self.history[n]
        if h <= n < h + self.lines:
            return self.buffer[n - h]
        return None

    def row_text(self, n, start=0, end=None):
        row = self.row(n)
        if row is None:
            return ""
        end = self.columns if end is None else min(end, self.columns)
        return "".join(row[x].data for x in range(start, end))

    def _push_history(self, row):
        if self.history.maxlen == 0:
            return
        if len(self.history) == self.history.maxlen:
            self.history_dropped += 1
        self.history.append(row)

    def clear_history(self):
        self.history_dropped += len(self.history)
        self.history.clear()

    # ------------------------------------------------------------------ сброс
    def reset(self):
        super().reset()
        self.cursor.attrs = self.default_char
        self.pmodes = set()
        self.keypad_app = False
        self._dim = False
        if getattr(self, "alt", False):
            self.alt = False
            self._main = None

    # ------------------------------------------------------------------ вывод
    def draw(self, data):
        # как pyte.Screen.draw, но символ нулевой ширины присоединяется к предыдущей ячейке, а
        # непечатаемый символ пропускается (в pyte 0.8.2 оба обрывают вывод остатка строки)
        data = data.translate(self.g1_charset if self.charset else self.g0_charset)
        for char in data:
            width = wcwidth(char)
            if width < 0:
                continue
            if width == 0:
                self._join_previous(char)
                continue
            if self.cursor.x >= self.columns or (width == 2 and self.cursor.x == self.columns - 1):
                if mo.DECAWM in self.mode:
                    self.dirty.add(self.cursor.y)
                    self.carriage_return()
                    self.linefeed()
                else:
                    self.cursor.x = self.columns - width
            if mo.IRM in self.mode:
                self.insert_characters(width)
            line = self.buffer[self.cursor.y]
            line[self.cursor.x] = self.cursor.attrs._replace(data=char)
            if width == 2 and self.cursor.x + 1 < self.columns:
                line[self.cursor.x + 1] = self.cursor.attrs._replace(data="")
            self.cursor.x = min(self.cursor.x + width, self.columns)
        self.dirty.add(self.cursor.y)

    def _join_previous(self, char):
        y, x = self.cursor.y, self.cursor.x - 1
        line = self.buffer[y]
        while x >= 0 and line[x].data == "":
            x -= 1  # заглушка широкого символа
        if x < 0:
            return
        last = line[x]
        if len(last.data) >= 8:
            return
        data = last.data + char
        if unicodedata.combining(char):
            data = unicodedata.normalize("NFC", data)
        line[x] = last._replace(data=data)

    def repeat_char(self, count=None):
        """REP (CSI n b): повторить последний напечатанный символ."""
        x = self.cursor.x - 1
        if x < 0:
            return
        ch = self.buffer[self.cursor.y][x].data
        if ch:
            self.draw(ch * min(max(count or 1, 1), 4096))

    def index(self):
        top, bottom = self.margins or Margins(0, self.lines - 1)
        if self.cursor.y == bottom and top == 0 and not self.alt:
            self._push_history(self.buffer[0])
        super().index()

    def scroll_up(self, count=None):
        """SU (CSI n S): прокрутить область вверх, не двигая курсор."""
        y = self.cursor.y
        top, bottom = self.margins or Margins(0, self.lines - 1)
        self.cursor.y = bottom
        for _ in range(min(max(count or 1, 1), self.lines)):
            self.index()
        self.cursor.y = y

    def scroll_down(self, count=None):
        """SD (CSI n T): прокрутить область вниз, не двигая курсор."""
        y = self.cursor.y
        top, bottom = self.margins or Margins(0, self.lines - 1)
        self.cursor.y = top
        for _ in range(min(max(count or 1, 1), self.lines)):
            self.reverse_index()
        self.cursor.y = y

    def erase_in_display(self, how=0, *args, **kwargs):
        super().erase_in_display(how if how in (0, 1, 2) else 2)
        if how == 3:
            self.clear_history()

    def save_cursor(self):
        super().save_cursor()
        del self.savepoints[:-MAX_SAVEPOINTS]

    # ------------------------------------------------------------------ атрибуты
    def select_graphic_rendition(self, *attrs, **kwargs):
        passed = []
        i, n = 0, len(attrs)
        while i < n:
            a = attrs[i]
            i += 1
            if a in (38, 48) and i < n:   # параметры цвета (5;n или 2;r;g;b) передаются как есть
                k = 2 if attrs[i] == 5 else 4 if attrs[i] == 2 else 1
                passed += [a, *attrs[i:i + k]]
                i += k
            elif a == 2:
                self._dim = True
            elif a == 22:
                self._dim = False
                passed.append(22)
            elif a == 0:
                self._dim = False
                passed.append(0)
            elif a == 21:
                passed.append(4)   # двойное подчёркивание — как одинарное
            else:
                passed.append(a)
        if passed or not attrs:
            super().select_graphic_rendition(*passed)
        fg = self.cursor.attrs.fg
        if self._dim and not fg.startswith(DIM_PREFIX):
            self.cursor.attrs = self.cursor.attrs._replace(fg=DIM_PREFIX + fg)
        elif not self._dim and fg.startswith(DIM_PREFIX):
            self.cursor.attrs = self.cursor.attrs._replace(fg=fg[len(DIM_PREFIX):])

    # ------------------------------------------------------------------ режимы
    def set_mode(self, *modes, **kwargs):
        if not kwargs.get("private"):
            return super().set_mode(*modes)
        for m in modes:
            if m in ALT_SCREEN:
                self._enter_alt(save_cursor=m == 1049)
            elif m == 1048:
                self.save_cursor()
            self.pmodes.add(m)
        pyte_modes = [m for m in modes if m in (5, 6, 7, 25)]  # 3 (132 колонки) не поддерживается намеренно
        if pyte_modes:
            super().set_mode(*pyte_modes, private=True)

    def reset_mode(self, *modes, **kwargs):
        if not kwargs.get("private"):
            return super().reset_mode(*modes)
        for m in modes:
            if m in ALT_SCREEN:
                self._leave_alt(restore_cursor=m == 1049)
            elif m == 1048:
                self.restore_cursor()
            self.pmodes.discard(m)
        pyte_modes = [m for m in modes if m in (5, 6, 7, 25)]
        if pyte_modes:
            super().reset_mode(*pyte_modes, private=True)

    def mode_state(self, mode, private=True):
        """Ответ на DECRQM: 1 — включён, 2 — выключен, 0 — неизвестен."""
        if private:
            if mode in (5, 6, 7, 25):
                return 1 if (mode << 5) in self.mode else 2
            if mode in KNOWN_PRIVATE:
                return 1 if mode in self.pmodes else 2
            return 0
        if mode in (4, 20):
            return 1 if mode in self.mode else 2
        return 0

    def _new_buffer(self):
        from collections import defaultdict
        from pyte.screens import StaticDefaultDict
        return defaultdict(lambda: StaticDefaultDict(self.default_char))

    def _enter_alt(self, save_cursor):
        if self.alt:
            return
        if save_cursor:
            self.save_cursor()
        self._main = self.buffer
        self.buffer = self._new_buffer()
        self.alt = True
        self.dirty.update(range(self.lines))

    def _leave_alt(self, restore_cursor):
        if not self.alt:
            return
        self.buffer = self._main if self._main is not None else self._new_buffer()
        for y in [y for y in self.buffer if y >= self.lines]:
            del self.buffer[y]
        self._main = None
        self.alt = False
        if restore_cursor:
            self.restore_cursor()
        self.dirty.update(range(self.lines))

    # ------------------------------------------------------------------ размер
    def resize(self, lines=None, columns=None):
        lines, columns = lines or self.lines, columns or self.columns
        if lines == self.lines and columns == self.columns:
            return
        if lines < self.lines:
            # курсор остаётся на экране: сверху уходит столько строк, сколько нужно (в историю)
            drop = max(0, self.cursor.y + 1 - lines)
            if drop:
                old = self.buffer
                if not self.alt:
                    for y in range(drop):
                        self._push_history(old[y])
                new = self._new_buffer()
                for y in range(drop, self.lines):
                    if y in old:
                        new[y - drop] = old[y]
                self.buffer = new
                self.cursor.y -= drop
            for y in [y for y in self.buffer if y >= lines]:
                del self.buffer[y]
        if columns < self.columns:
            for line in self.buffer.values():
                for x in [x for x in line if x >= columns]:
                    line.pop(x, None)
        self.lines, self.columns = lines, columns
        self.tabstops = set(range(8, columns, 8))
        self.margins = None
        self.ensure_hbounds()
        self.ensure_vbounds()
        self.dirty.update(range(lines))

    # ------------------------------------------------------------------ запросы
    def report_device_attributes(self, mode=0, **kwargs):
        if mode == 0 and not kwargs.get("private"):
            self.write_process_input("\x1b[?62;22c")  # VT220 с цветом


class Parser:
    """Разбор потока терминала и вызов методов ``TerminalScreen``."""

    _TEXT = re.compile(r"[^\x00-\x1f\x7f-\x9f]+")
    GROUND, ESCAPE, ESC_INTER, CSI, OSC, STRING = range(6)

    _CSI = {
        "@": "insert_characters", "A": "cursor_up", "B": "cursor_down", "C": "cursor_forward",
        "D": "cursor_back", "E": "cursor_down1", "F": "cursor_up1", "G": "cursor_to_column",
        "H": "cursor_position", "f": "cursor_position", "J": "erase_in_display", "K": "erase_in_line",
        "L": "insert_lines", "M": "delete_lines", "P": "delete_characters", "S": "scroll_up",
        "T": "scroll_down", "X": "erase_characters", "`": "cursor_to_column", "a": "cursor_forward",
        "b": "repeat_char", "d": "cursor_to_line", "e": "cursor_down", "g": "clear_tab_stop",
        "r": "set_margins",
    }

    def __init__(self, screen: TerminalScreen):
        self.s = screen
        self.state = self.GROUND
        self._buf = []
        self._inter = ""
        self._prefix = ""
        self._string_esc = False

    # ------------------------------------------------------------------ поток
    def feed(self, data: str):
        s = self.s
        i, n = 0, len(data)
        match = self._TEXT.match
        while i < n:
            if self.state == self.GROUND:
                m = match(data, i)
                if m:
                    s.draw(m.group())
                    i = m.end()
                    continue
                self._control(data[i])
                i += 1
                continue
            ch = data[i]
            i += 1
            st = self.state
            if st == self.OSC or st == self.STRING:
                self._string(ch)
            elif ch == "\x1b":
                self._enter_escape()
            elif ch in "\x18\x1a":   # CAN, SUB — отмена последовательности
                self.state = self.GROUND
            elif ch < " " or ch == "\x7f":
                self._control(ch)    # управляющие символы выполняются и внутри последовательностей
            elif st == self.ESCAPE:
                self._escape(ch)
            elif st == self.ESC_INTER:
                self._esc_inter(ch)
            elif st == self.CSI:
                self._csi(ch)

    def _enter_escape(self):
        self.state = self.ESCAPE
        self._inter = ""

    def _control(self, ch):
        s = self.s
        if ch == "\x1b":
            self._enter_escape()
        elif ch == "\r":
            s.carriage_return()
        elif ch in "\n\x0b\x0c":
            s.linefeed()
        elif ch == "\x08":
            s.backspace()
        elif ch == "\t":
            s.tab()
        elif ch == "\x07":
            s.bell_count += 1
        elif ch == "\x0e":
            s.shift_out()
        elif ch == "\x0f":
            s.shift_in()

    # ------------------------------------------------------------------ ESC
    def _escape(self, ch):
        s = self.s
        self.state = self.GROUND
        if ch == "[":
            self.state, self._buf, self._prefix, self._inter = self.CSI, [], "", ""
        elif ch == "]":
            self.state, self._buf, self._string_esc = self.OSC, [], False
        elif ch in "PX^_":
            self.state, self._buf, self._string_esc = self.STRING, [], False
        elif " " <= ch <= "/":
            self.state, self._inter = self.ESC_INTER, ch
        elif ch == "7":
            s.save_cursor()
        elif ch == "8":
            s.restore_cursor()
        elif ch == "D":
            s.index()
        elif ch == "E":
            s.carriage_return()
            s.linefeed()
        elif ch == "M":
            s.reverse_index()
        elif ch == "H":
            s.set_tab_stop()
        elif ch == "c":
            s.reset()
        elif ch == "=":
            s.keypad_app = True
        elif ch == ">":
            s.keypad_app = False

    def _esc_inter(self, ch):
        if " " <= ch <= "/":
            self._inter += ch
            return
        self.state = self.GROUND
        inter = self._inter
        if inter in ("(", ")"):
            self.s.define_charset(ch, inter)
        elif inter == "#" and ch == "8":
            self.s.alignment_display()

    # ------------------------------------------------------------------ CSI
    def _csi(self, ch):
        if "0" <= ch <= "9" or ch in ";:":
            self._buf.append(ch)
        elif ch in "<=>?":
            if not self._buf and not self._prefix:
                self._prefix = ch
        elif " " <= ch <= "/":
            self._inter += ch
        elif "@" <= ch <= "~":
            self.state = self.GROUND
            try:
                self._dispatch_csi(ch)
            except (IndexError, ValueError, KeyError, TypeError):
                pass  # повреждённая последовательность не останавливает вывод
        else:
            self.state = self.GROUND

    @staticmethod
    def _params(raw):
        """'1;38:2::255:0:0' -> [[1], [38, 2, 0, 255, 0, 0]] (пустое значение — 0)."""
        if not raw:
            return []
        out = []
        for group in raw.split(";"):
            out.append([min(int(p), 65535) if p else 0 for p in group.split(":")])
        return out

    def _dispatch_csi(self, final):
        s = self.s
        groups = self._params("".join(self._buf))
        params = [g[0] for g in groups]
        prefix, inter = self._prefix, self._inter
        if prefix == "?":
            if inter == "$" and final == "p":       # DECRQM
                mode = params[0] if params else 0
                s.write_process_input(f"\x1b[?{mode};{s.mode_state(mode)}$y")
            elif not inter and final == "h":
                s.set_mode(*params, private=True)
            elif not inter and final == "l":
                s.reset_mode(*params, private=True)
            elif not inter and final == "J":
                s.erase_in_display(*(params or [0]))
            elif not inter and final == "K":
                s.erase_in_line(*(params or [0]))
            elif not inter and final == "n" and params and params[0] == 6:
                s.write_process_input(f"\x1b[?{s.cursor.y + 1};{s.cursor.x + 1}R")
            return  # остальные (запрос протокола клавиатуры kitty и т. п.) не поддерживаются
        if prefix == ">":
            if final == "c" and not inter:
                s.write_process_input("\x1b[>1;10;0c")
            return
        if prefix:  # '<' и '=' — расширения (kitty и др.), не поддерживаются
            return
        if inter:
            if inter == "$" and final == "p":       # DECRQM для режимов ANSI
                mode = params[0] if params else 0
                s.write_process_input(f"\x1b[{mode};{s.mode_state(mode, private=False)}$y")
            elif inter == "!" and final == "p":     # DECSTR — мягкий сброс
                s.select_graphic_rendition(0)
                s.reset_mode(mo.IRM)
                s.set_mode(mo.DECTCEM >> 5, mo.DECAWM >> 5, private=True)
                s.margins = None
            return  # DECSCUSR (форма курсора) и др. — без действия
        if final == "m":
            s.select_graphic_rendition(*self._sgr(groups))
        elif final in self._CSI:
            getattr(s, self._CSI[final])(*params)
        elif final == "h":
            s.set_mode(*params)
        elif final == "l":
            s.reset_mode(*params)
        elif final == "c":
            if not params or params[0] == 0:
                s.report_device_attributes(0)
        elif final == "n":
            if params:
                s.report_device_status(params[0])
        elif final == "s" and not params:
            s.save_cursor()
        elif final == "u" and not params:
            s.restore_cursor()
        elif final == "t" and params and params[0] == 18:
            s.write_process_input(f"\x1b[8;{s.lines};{s.columns}t")
        elif final == "I":
            for _ in range(max(params[0] if params else 1, 1)):
                s.tab()
        elif final == "Z":
            n = max(params[0] if params else 1, 1)
            for _ in range(n):
                stops = [t for t in s.tabstops if t < s.cursor.x]
                s.cursor.x = max(stops) if stops else 0

    @staticmethod
    def _sgr(groups):
        """Атрибуты SGR, подпараметры через двоеточие приведены к форме с точкой с запятой."""
        out = []
        for g in groups:
            head = g[0]
            if head in (38, 48, 58) and len(g) > 1:
                if g[1] == 2:          # 38:2:[цветовое пространство:]r:g:b
                    rgb = g[-3:] if len(g) >= 5 else (g[2:] + [0, 0, 0])[:3]
                    if head != 58:
                        out += [head, 2, *rgb]
                elif g[1] == 5 and len(g) > 2 and head != 58:
                    out += [head, 5, g[2]]
            elif head == 4 and len(g) > 1:
                out.append(24 if g[1] == 0 else 4)   # 4:0 — без подчёркивания, 4:3 — волнистое
            else:
                out.append(head)
        if not groups:
            out.append(0)
        # «58;…» (цвет подчёркивания) в форме с точкой с запятой — убрать
        cleaned, i = [], 0
        while i < len(out):
            a = out[i]
            if a == 58:
                i += 2 + (3 if i + 1 < len(out) and out[i + 1] == 2 else 1)
                continue
            if a in (38, 48) and i + 1 < len(out):
                n = 5 if out[i + 1] == 2 else 3
                cleaned += out[i:i + n]
                i += n
                continue
            cleaned.append(a)
            i += 1
        return cleaned

    # ------------------------------------------------------------------ OSC, DCS
    def _string(self, ch):
        if self._string_esc:
            self._string_esc = False
            if ch == "\\":
                self._finish_string()
                return
            self._finish_string()
            self._enter_escape()
            self.feed(ch)
            return
        if ch == "\x1b":
            self._string_esc = True
        elif ch == "\x07" or ch == "\x9c":
            self._finish_string()
        elif len(self._buf) < MAX_STRING:
            self._buf.append(ch)

    def _finish_string(self):
        st = self.state
        self.state = self.GROUND
        if st != self.OSC:
            return
        text = "".join(self._buf)
        code, _, arg = text.partition(";")
        s = self.s
        if code in ("0", "2"):
            s.set_title(arg)
            s.title_changed = True
        elif code == "1":
            s.set_icon_name(arg)
        elif code == "7":
            try:
                u = urlparse(arg)
                path = unquote(u.path)
                if re.match(r"^/[A-Za-z]:/", path):
                    path = path[1:]
                s.cwd = path or None
            except ValueError:
                pass
        elif code in ("10", "11") and arg == "?":
            rgb = DEFAULT_FG if code == "10" else DEFAULT_BG
            r, g, b = rgb[0:2], rgb[2:4], rgb[4:6]
            s.write_process_input(f"\x1b]{code};rgb:{r}{r}/{g}{g}/{b}{b}\x1b\\")
        # 8 (гиперссылки), 52 (буфер обмена — запись программой запрещена), 133, 9;4 — без действия
