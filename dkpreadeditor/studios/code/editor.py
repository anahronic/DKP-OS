# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Редактор исходного кода: номера строк и текущая строка (``PlainEdit``), автоотступ, отступ и
снятие отступа блока, закрытие и подсветка парных скобок, переключение комментария, переход к
строке, автодополнение словами файла и ключевыми словами языка.

С языковым сервером (``lsp.LspManager`` ставит ``editor.lsp``): подчёркивание ошибок и
предупреждений, подсказка при наведении, переход к определению (F12, Ctrl + щелчок), дополнение
от сервера (Ctrl + Пробел и символы-триггеры, например точка в Python).

Сворачивание блоков и мультикурсор — ``editing.FoldingMixin`` и ``editing.MultiCursorMixin`` (2B)."""
from __future__ import annotations

import os
import re

from PySide6.QtCore import QEvent, QStringListModel, Qt
from PySide6.QtGui import QColor, QPainter, QTextCharFormat, QTextCursor, QTextFormat
from PySide6.QtWidgets import QCompleter, QPlainTextEdit, QTextEdit, QToolTip

from ... import theme
from ...i18n import _t
from ...texttab import PlainEdit
from .editing import MULTI_PROP, FoldingMixin, MultiCursorMixin
from .languages import Language

BRACKET_PROP = QTextFormat.UserProperty + 41  # пометка выделений парных скобок
DIAG_PROP = QTextFormat.UserProperty + 42     # пометка подчёркиваний диагностики LSP
EXEC_PROP = QTextFormat.UserProperty + 43     # пометка строки, на которой остановлена отладка
BREAKPOINT_COLOR = "#e51400"
EXEC_COLOR = QColor(255, 196, 0, 90)
DIAG_COLORS = {1: "#e51400", 2: "#d18616", 3: "#1a85ff", 4: "#7f7f7f"}
SEVERITY_NAMES = {1: "Ошибка", 2: "Предупреждение", 3: "Сведения", 4: "Подсказка"}
CLOSERS = {")": "(", "]": "[", "}": "{"}
WORD = re.compile(r"[A-Za-z_À-ɏЀ-ӿ֐-׿][\w]{2,}")
MAX_WORDS_SCAN = 400_000


class CodeEdit(FoldingMixin, MultiCursorMixin, PlainEdit):
    gutter_marks_width = 14     # точки останова и стрелка текущей строки отладки

    def __init__(self, tab, parent=None):
        self.breakpoints = set()     # строки с 0; сдвигаются вместе с текстом при правке
        self.exec_line = None        # строка (с 0), на которой остановлена отладка
        self._exec_sels = []
        self._diag_sels = []
        self._cursors, self._multi_sels, self._folds = [], [], []
        super().__init__(parent)
        self.tab = tab
        self.language: Language | None = None
        self.indent_unit = "    "
        self.auto_close = True
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.completer = QCompleter(self)
        self.completer.setWidget(self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchStartsWith)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.activated.connect(self._insert_completion)
        self._model = QStringListModel(self)
        self.completer.setModel(self._model)
        self._prefix_start = None
        self._completion_source = "words"
        self.lsp = None             # LspManager, пока вкладка подключена к языковому серверу
        self.diagnostics = []        # [(QTextCursor, серьёзность, сообщение, источник)]
        self._serial = 0             # номер последнего асинхронного запроса к серверу
        self._blocks = self.document().blockCount()
        self.cursorPositionChanged.connect(self._match_brackets)
        self.document().contentsChange.connect(self._shift_marks)
        self._init_multi()
        self._init_folding()

    def setPlainText(self, text):
        # новый текст документа: свёрнутые области и дополнительные курсоры прежнего текста недействительны
        self._folds, self._cursors, self._multi_sels = [], [], []
        super().setPlainText(text)

    def set_language(self, language: Language, indent_unit: str | None = None):
        self.language = language
        self.indent_unit = indent_unit or language.indent
        width = 4 if self.indent_unit == "\t" else len(self.indent_unit)
        self.setTabStopDistance(self.fontMetrics().horizontalAdvance(" ") * max(2, width))

    # ------------------------------------------------ строки и отступы
    def _line_range(self):
        c = self.textCursor()
        doc = self.document()
        first = doc.findBlock(c.selectionStart())
        end = c.selectionEnd()
        last = doc.findBlock(end)
        if c.hasSelection() and last.position() == end and last != first:
            last = last.previous()
        blocks, b = [], first
        while b.isValid():
            blocks.append(b)
            if b == last:
                break
            b = b.next()
        return blocks

    def indent_lines(self, d):
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for b in self._line_range():
            c.setPosition(b.position())
            if d > 0:
                c.insertText(self.indent_unit)
                continue
            t = b.text()
            if t.startswith("\t"):
                n = 1
            else:
                n = min(len(t) - len(t.lstrip(" ")), 4 if self.indent_unit == "\t" else len(self.indent_unit))
            if n:
                c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, n)
                c.removeSelectedText()
        c.endEditBlock()

    def toggle_comment(self):
        mark = (self.language.line_comment if self.language else "").rstrip()
        if not mark:
            pair = self.language.block_comments[0] if self.language and self.language.block_comments else None
            return self._toggle_block_comment(pair) if pair else False
        blocks = [b for b in self._line_range() if b.text().strip()]
        if not blocks:
            return False
        uncomment = all(b.text().lstrip().startswith(mark) for b in blocks)
        col = min(len(b.text()) - len(b.text().lstrip()) for b in blocks)
        c = QTextCursor(self.document())
        c.beginEditBlock()
        for b in blocks:
            t = b.text()
            if uncomment:
                i = t.index(mark)
                n = len(mark) + (1 if t[i + len(mark):i + len(mark) + 1] == " " else 0)
                c.setPosition(b.position() + i)
                c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, n)
                c.removeSelectedText()
            else:
                c.setPosition(b.position() + col)
                c.insertText(mark + " ")
        c.endEditBlock()
        return True

    def _toggle_block_comment(self, pair):
        opener, closer = pair
        blocks = self._line_range()
        c = QTextCursor(self.document())
        c.setPosition(blocks[0].position())
        c.setPosition(blocks[-1].position() + len(blocks[-1].text()), QTextCursor.KeepAnchor)
        text = c.selectedText().replace("\u2029", "\n")
        s = text.strip()
        if s.startswith(opener) and s.endswith(closer):
            inner = s[len(opener):len(s) - len(closer)].strip(" ")
            lead = text[:len(text) - len(text.lstrip())]
            c.insertText(lead + inner)
        else:
            c.insertText(f"{opener} {text} {closer}")
        return True

    def go_to_line(self, line, column=0):
        b = self.document().findBlockByNumber(max(0, line - 1))
        if not b.isValid():
            return False
        c = QTextCursor(b)
        c.movePosition(QTextCursor.Right, QTextCursor.MoveAnchor, min(column, len(b.text())))
        self.setTextCursor(c)
        self.centerCursor()
        self.setFocus()
        return True

    # ------------------------------------------------ позиции LSP (строка и колонка в UTF-16, с 0)
    def position_for(self, line, character):
        """Позиция в документе для строки и колонки LSP (вне документа — ближайшая)."""
        doc = self.document()
        if line >= doc.blockCount():
            return doc.characterCount() - 1
        b = doc.findBlockByNumber(max(0, line))
        return b.position() + max(0, min(character, b.length() - 1))

    @staticmethod
    def lsp_position(cursor):
        return cursor.blockNumber(), cursor.positionInBlock()

    # ------------------------------------------------ диагностика
    def setExtraSelections(self, selections):
        # подчёркивания диагностики и строка отладки сохраняются, когда другие механизмы (текущая
        # строка, скобки, поиск) заменяют свои выделения
        own = [s for s in selections if not (s.format.hasProperty(DIAG_PROP) or s.format.hasProperty(EXEC_PROP)
                                             or s.format.hasProperty(MULTI_PROP))]
        super().setExtraSelections(own + self._diag_sels + self._exec_sels + self._multi_sels)

    # ------------------------------------------------ отладка: точки останова и строка выполнения
    def paint_line_mark(self, p, line, top, h):
        if line not in self.breakpoints and line != self.exec_line:
            return
        p.save()
        p.setRenderHint(p.RenderHint.Antialiasing)
        d = max(6, min(10, h - 4))
        y = top + (h - d) // 2
        if line in self.breakpoints:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(BREAKPOINT_COLOR))
            p.drawEllipse(2, y, d, d)
        if line == self.exec_line:
            p.setPen(QColor("#b07800"))
            p.setBrush(QColor("#ffc400"))
            from PySide6.QtCore import QPointF
            from PySide6.QtGui import QPolygonF
            p.drawPolygon(QPolygonF([QPointF(2, y), QPointF(2 + d, y + d / 2), QPointF(2, y + d)]))
        p.restore()

    def gutter_pressed(self, line, x):
        """Справа от номера — значок сворачивания, слева — точка останова."""
        if x >= self.numbers.width() - self.gutter_fold_width - 2 and line in self.fold_regions():
            self.toggle_fold(line)
            return
        self.gutter_clicked(line)

    def gutter_clicked(self, line):
        debug = getattr(getattr(self.tab, "main", None), "debug", None)
        if debug is not None:
            debug.toggle_breakpoint(self.tab, line + 1)

    def set_breakpoint_lines(self, lines):
        """Точки останова — строки с 1."""
        self.breakpoints = {n - 1 for n in lines if n >= 1}
        self.numbers.update()

    def breakpoint_lines(self):
        return sorted(n + 1 for n in self.breakpoints)

    def _shift_marks(self, pos, _removed, _added):
        n = self.document().blockCount()
        delta, self._blocks = n - self._blocks, n
        if not delta or not self.breakpoints:
            return
        block = self.document().findBlock(pos)
        line = block.blockNumber()
        at_start = delta > 0 and block.position() == pos   # вставка в начало строки сдвигает и её
        moved = set()
        for b in self.breakpoints:
            if b < line or (b == line and not at_start):
                moved.add(b)
            elif delta < 0 and b <= line - delta:
                continue                    # строка удалена вместе с точкой останова
            else:
                moved.add(b + delta)
        self.breakpoints = {b for b in moved if 0 <= b < n}
        self.numbers.update()
        debug = getattr(getattr(self.tab, "main", None), "debug", None)
        if debug is not None:
            debug.breakpoints_edited(self.tab)

    def set_exec_line(self, line):
        """Подсветить строку (с 0), на которой остановлена отладка; ``None`` — снять."""
        self.exec_line = line
        self._exec_sels = []
        if line is not None:
            b = self.document().findBlockByNumber(line)
            if b.isValid():
                s = QTextEdit.ExtraSelection()
                s.format.setBackground(EXEC_COLOR)
                s.format.setProperty(QTextFormat.FullWidthSelection, True)
                s.format.setProperty(EXEC_PROP, True)
                s.cursor = QTextCursor(b)
                self._exec_sels = [s]
        self.setExtraSelections(self.extraSelections())
        self.numbers.update()

    def set_diagnostics(self, diags):
        doc = self.document()
        self.diagnostics, sels = [], []
        for d in diags or []:
            rng = d.get("range") or {}
            start, end = rng.get("start") or {}, rng.get("end") or {}
            a = self.position_for(int(start.get("line", 0)), int(start.get("character", 0)))
            b = self.position_for(int(end.get("line", 0)), int(end.get("character", 0)))
            c = QTextCursor(doc)
            c.setPosition(a)
            if b > a:
                c.setPosition(b, QTextCursor.KeepAnchor)
            else:                       # пустой диапазон: подчеркнуть слово или символ
                c.movePosition(QTextCursor.EndOfWord, QTextCursor.KeepAnchor)
                if not c.hasSelection():
                    c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
            sev = int(d.get("severity") or 1)
            self.diagnostics.append((c, sev, str(d.get("message", "")), str(d.get("source", ""))))
            s = QTextEdit.ExtraSelection()
            s.cursor = c
            s.format.setUnderlineStyle(QTextCharFormat.WaveUnderline if sev <= 2 else QTextCharFormat.DotLine)
            s.format.setUnderlineColor(QColor(DIAG_COLORS.get(sev, DIAG_COLORS[1])))
            s.format.setProperty(DIAG_PROP, True)
            sels.append(s)
        self._diag_sels = sels
        self.setExtraSelections(self.extraSelections())

    def diagnostics_at(self, pos):
        """Сообщения диагностики, диапазон которых содержит позицию ``pos``."""
        out = []
        for c, sev, msg, src in self.diagnostics:
            if c.selectionStart() <= pos <= max(c.selectionEnd(), c.selectionStart() + 1):
                name = _t(SEVERITY_NAMES.get(sev, "Ошибка"))
                out.append(f"{name}: {msg}" + (f" ({src})" if src else ""))
        return out

    # ------------------------------------------------ подсказка, определение
    def _next_serial(self):
        self._serial += 1
        return self._serial

    def event(self, e):
        # сочетания мультикурсора (Ctrl+D, Ctrl+Shift+L, Ctrl+Alt+↑/↓, Esc) — у редактора, пока он в фокусе
        if e.type() == QEvent.ShortcutOverride and (
                self.is_multi_shortcut(e) or (self._cursors and e.key() == Qt.Key_Escape)):
            e.accept()
            return True
        return super().event(e)

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._folds or self._cursors:
            p = QPainter(self.viewport())
            self.paint_folded_hints(p)
            self.paint_extra_carets(p)
            p.end()

    def viewportEvent(self, e):
        if e.type() == QEvent.ToolTip:      # подсказка приходит в область просмотра
            self._tooltip(e.pos(), e.globalPos())
            return True
        return super().viewportEvent(e)

    def _tooltip(self, pos, global_pos):
        c = self.cursorForPosition(pos)
        diags = self.diagnostics_at(c.position())
        if diags:
            QToolTip.showText(global_pos, "\n".join(diags), self)
        else:
            QToolTip.hideText()
        if self.lsp is None or not c.block().text().strip():
            return
        serial = self._next_serial()
        line, col = self.lsp_position(c)

        def show(text, serial=serial):
            try:
                if serial != self._serial or not (text or diags):
                    return
                QToolTip.showText(global_pos, "\n\n".join(x for x in ("\n".join(diags), text) if x), self)
            except RuntimeError:
                pass                    # редактор закрыт, пока сервер отвечал
        self.lsp.hover(self.tab, line, col, show)

    def go_to_definition(self, cursor=None):
        """Перейти к определению символа под курсором (через языковой сервер)."""
        if self.lsp is None:
            self._status(_t("Переход к определению: для этого языка нет языкового сервера."))
            return False
        c = cursor or self.textCursor()
        line, col = self.lsp_position(c)
        serial = self._next_serial()

        def jump(locs, serial=serial):
            if serial != self._serial:
                return
            try:
                if not locs:
                    self._status(_t("Определение не найдено."))
                    return
                self.open_location(*locs[0])
            except RuntimeError:
                pass                    # редактор закрыт, пока сервер отвечал
        return self.lsp.definition(self.tab, line, col, jump)

    def open_location(self, path, line, col):
        """Открыть ``path`` (в этой вкладке, если это тот же файл) и поставить курсор на строку и
        колонку LSP."""
        tab_path = getattr(self.tab, "path", None)
        editor = self
        if not tab_path or os.path.normcase(os.path.abspath(tab_path)) != os.path.normcase(os.path.abspath(path)):
            code = getattr(getattr(self.tab, "main", None), "code", None)
            tab = code.open_file(path) if code is not None else None
            if tab is None:
                return False
            editor = tab.editor
        c = editor.textCursor()
        c.setPosition(editor.position_for(line, col))
        editor.setTextCursor(c)
        editor.centerCursor()
        editor.setFocus()
        return True

    def _status(self, text):
        bar = getattr(getattr(self.tab, "main", None), "status", None)
        if bar is not None:
            bar.showMessage(text, 6000)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.modifiers() & Qt.AltModifier:
            self.toggle_cursor_at(self.cursorForPosition(e.position().toPoint()).position())   # Alt + щелчок
            return
        if e.button() == Qt.LeftButton and self._cursors:
            self.clear_cursors()
        if e.button() == Qt.LeftButton and e.modifiers() & Qt.ControlModifier and self.lsp is not None:
            c = self.cursorForPosition(e.position().toPoint())
            self.setTextCursor(c)
            self.go_to_definition(c)
            return
        super().mousePressEvent(e)

    # ------------------------------------------------ парные скобки
    def _match_brackets(self):
        keep = [s for s in self.extraSelections() if not s.format.hasProperty(BRACKET_PROP)]
        doc = self.document()
        pos = self.textCursor().position()
        found = None
        for p in (pos - 1, pos):
            ch = doc.characterAt(p) if p >= 0 else ""
            if not ch:
                continue
            if ch in "([{":
                found = (p, self._scan(p, ch, {"(": ")", "[": "]", "{": "}"}[ch], 1))
            elif ch in ")]}":
                found = (p, self._scan(p, ch, CLOSERS[ch], -1))
            if found:
                break
        sels = []
        if found:
            ok = found[1] is not None
            for p in (found[0], found[1]):
                if p is None:
                    continue
                s = QTextEdit.ExtraSelection()
                s.format.setBackground(theme.qcolor("current_line").darker(125) if ok else QColor("#f4a6a6"))
                s.format.setProperty(BRACKET_PROP, True)
                s.cursor = QTextCursor(doc)
                s.cursor.setPosition(p)
                s.cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor)
                sels.append(s)
        self.setExtraSelections(keep + sels)

    def _scan(self, start, ch, other, step, limit=200_000):
        doc = self.document()
        depth, p, n = 0, start, 0
        end = doc.characterCount()
        while 0 <= p < end and n < limit:
            c = doc.characterAt(p)
            if c == ch:
                depth += 1
            elif c == other:
                depth -= 1
                if depth == 0:
                    return p
            p += step
            n += 1
        return None

    # ------------------------------------------------ автодополнение
    def _word_prefix(self):
        c = self.textCursor()
        line = c.block().text()[:c.positionInBlock()]
        m = re.search(r"[\w]+$", line)
        return (m.group(0), c.position() - len(m.group(0))) if m else ("", c.position())

    def completion_words(self, prefix: str) -> list[str]:
        text = self.toPlainText()
        words = set(WORD.findall(text[:MAX_WORDS_SCAN]))
        if self.language:
            words.update(self.language.keywords)
        p = prefix.lower()
        return sorted((w for w in words if w.lower().startswith(p) and w != prefix), key=lambda w: (w.lower(), w))

    def _update_completion(self, force=False):
        prefix, start = self._word_prefix()
        popup = self.completer.popup()
        if not force and len(prefix) < 3:
            popup.hide()
            return
        self._show_completion(self.completion_words(prefix), prefix, start)

    def lsp_complete(self, force=False):
        """Запросить дополнение у языкового сервера; без ответа при ``force`` — слова файла."""
        if self.lsp is None:
            return False
        prefix, start = self._word_prefix()
        line, col = self.lsp_position(self.textCursor())
        serial = self._next_serial()

        def show(labels, serial=serial, start=start):
            if serial != self._serial:
                return
            try:
                now_prefix, now_start = self._word_prefix()
                if now_start != start:
                    return              # курсор ушёл в другое слово, пока сервер отвечал
                source = "lsp"
                if not labels and force:
                    labels, source = self.completion_words(now_prefix), "words"
                self._show_completion(labels, now_prefix, now_start, source)
            except RuntimeError:
                pass
        return self.lsp.complete(self.tab, line, col, show)

    def _trigger_chars(self):
        client = self.lsp.client_of(self.tab) if self.lsp is not None else None
        return client.trigger_characters() if client is not None else ()

    def _show_completion(self, words, prefix, start, source="words"):
        popup = self.completer.popup()
        if not words:
            popup.hide()
            return
        self._prefix_start = start
        self._completion_source = source
        self._model.setStringList(words[:500])
        self._popup_at(prefix)

    def _popup_at(self, prefix):
        popup = self.completer.popup()
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() == 0:
            popup.hide()
            return
        popup.setCurrentIndex(self.completer.completionModel().index(0, 0))
        rect = self.cursorRect()
        rect.setWidth(max(220, popup.sizeHintForColumn(0) + 30))
        self.completer.complete(rect)

    def _refilter(self):
        """Список от сервера уже показан: сузить его по набранному, не запрашивая заново."""
        prefix, start = self._word_prefix()
        if start != self._prefix_start:
            self.completer.popup().hide()
            return
        self._popup_at(prefix)

    def _insert_completion(self, word):
        c = self.textCursor()
        if self._prefix_start is not None and self._prefix_start <= c.position():
            c.setPosition(self._prefix_start, QTextCursor.KeepAnchor)
        c.insertText(word)
        self.setTextCursor(c)
        self.completer.popup().hide()

    # ------------------------------------------------ клавиатура
    def keyPressEvent(self, e):
        if not self.completer.popup().isVisible() and self.handle_multi_key(e):
            return
        # стрелки перескакивают свёрнутые области (FoldingMixin._fold_cursor_moved)
        self._nav = {Qt.Key_Up: -1, Qt.Key_PageUp: -1, Qt.Key_Down: 1, Qt.Key_PageDown: 1}.get(e.key(), 0)
        try:
            self._key_press(e)
        finally:
            self._nav = 0

    def _key_press(self, e):
        popup = self.completer.popup()
        if popup.isVisible() and e.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Escape, Qt.Key_Backtab):
            if e.key() == Qt.Key_Escape:
                popup.hide()
            else:
                idx = popup.currentIndex()
                if idx.isValid():
                    self.completer.activated.emit(idx.data())
                popup.hide()
            return
        k, mod, text = e.key(), e.modifiers(), e.text()
        c = self.textCursor()
        if k == Qt.Key_Space and mod & Qt.ControlModifier:
            if not self.lsp_complete(force=True):
                self._update_completion(True)
            return
        if k == Qt.Key_Slash and mod & Qt.ControlModifier:
            self.toggle_comment()
            return
        if k == Qt.Key_Tab and not mod:
            if c.hasSelection() and "\u2029" in c.selectedText():
                self.indent_lines(1)
            elif self.indent_unit == "\t":
                c.insertText("\t")
            else:
                col = c.positionInBlock()
                n = len(self.indent_unit)
                c.insertText(" " * (n - col % n))
            return
        if k == Qt.Key_Backtab:
            self.indent_lines(-1)
            return
        if k in (Qt.Key_Return, Qt.Key_Enter) and not mod & (Qt.ControlModifier | Qt.ShiftModifier):
            self._newline(c)
            return
        if k == Qt.Key_Backspace and not c.hasSelection() and not mod:
            if self._smart_backspace(c):
                return
        if self.auto_close and text and len(text) == 1:
            if self._auto_pair(c, text):
                return
        super().keyPressEvent(e)
        from_server = popup.isVisible() and self._completion_source == "lsp"
        if text and self.lsp is not None and text in self._trigger_chars():
            self.lsp_complete()
        elif text and (text.isalnum() or text == "_"):
            self._refilter() if from_server else self._update_completion()
        elif k == Qt.Key_Backspace and popup.isVisible():
            self._refilter() if from_server else self._update_completion()
        else:
            popup.hide()

    def _newline(self, c):
        line = c.block().text()
        col = c.positionInBlock()
        before, after = line[:col], line[col:]
        indent = re.match(r"[ \t]*", line).group(0)
        if len(indent) > col:
            indent = indent[:col]
        extra = ""
        stripped = before.rstrip()
        if self.language and stripped:
            for token in self.language.indent_after:
                if stripped.endswith(token) and not (token == ":" and self.language.id == "python"
                                                     and stripped.lstrip().startswith("#")):
                    extra = self.indent_unit
                    break
        c.beginEditBlock()
        if c.hasSelection():
            c.removeSelectedText()
        nxt = after[:1]
        if extra and nxt and nxt in CLOSERS and stripped[-1:] == CLOSERS[nxt]:
            # курсор между парой скобок: закрывающая — на отдельной строке
            c.insertText("\n" + indent + extra + "\n" + indent)
            c.movePosition(QTextCursor.Up)
            c.movePosition(QTextCursor.EndOfLine)
        else:
            c.insertText("\n" + indent + extra)
        c.endEditBlock()
        self.setTextCursor(c)
        self.ensureCursorVisible()

    def _smart_backspace(self, c):
        """Backspace в начальных пробелах удаляет одну единицу отступа; между пустой парой скобок —
        обе скобки."""
        col = c.positionInBlock()
        line = c.block().text()
        doc = self.document()
        prev, nxt = doc.characterAt(c.position() - 1), doc.characterAt(c.position())
        pairs = {"(": ")", "[": "]", "{": "}", '"': '"', "'": "'"}
        if self.auto_close and prev and prev in pairs and nxt == pairs[prev]:
            c.movePosition(QTextCursor.Left)
            c.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, 2)
            c.removeSelectedText()
            return True
        if col and self.indent_unit != "\t" and not line[:col].strip(" "):
            n = len(self.indent_unit)
            k = col % n or n
            c.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, k)
            c.removeSelectedText()
            return True
        return False

    def _auto_pair(self, c, text):
        doc = self.document()
        nxt = doc.characterAt(c.position())
        pairs = {"(": ")", "[": "]", "{": "}"}
        if text in pairs:
            if c.hasSelection():
                c.insertText(text + c.selectedText() + pairs[text])
                return True
            if not nxt or nxt.isspace() or nxt in ")]}:;,\u2029":
                c.insertText(text + pairs[text])
                c.movePosition(QTextCursor.Left)
                self.setTextCursor(c)
                return True
            return False
        if text in CLOSERS and nxt == text and not c.hasSelection():
            c.movePosition(QTextCursor.Right)
            self.setTextCursor(c)
            return True
        if text in "\"'" and not c.hasSelection():
            if nxt == text:
                c.movePosition(QTextCursor.Right)
                self.setTextCursor(c)
                return True
            prev = doc.characterAt(c.position() - 1)
            if (not nxt or nxt.isspace() or nxt in ")]}:;,\u2029") and not (prev.isalnum() or prev in "\"'\\"):
                c.insertText(text * 2)
                c.movePosition(QTextCursor.Left)
                self.setTextCursor(c)
                return True
        return False
