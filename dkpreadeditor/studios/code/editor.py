# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Редактор исходного кода: номера строк и текущая строка (``PlainEdit``), автоотступ, отступ и
снятие отступа блока, закрытие и подсветка парных скобок, переключение комментария, переход к
строке, автодополнение словами файла и ключевыми словами языка."""
from __future__ import annotations

import re

from PySide6.QtCore import QStringListModel, Qt
from PySide6.QtGui import QColor, QTextCursor, QTextFormat
from PySide6.QtWidgets import QCompleter, QPlainTextEdit, QTextEdit

from ... import theme
from ...texttab import PlainEdit
from .languages import Language

BRACKET_PROP = QTextFormat.UserProperty + 41  # пометка выделений парных скобок
CLOSERS = {")": "(", "]": "[", "}": "{"}
WORD = re.compile(r"[A-Za-z_À-ɏЀ-ӿ֐-׿][\w]{2,}")
MAX_WORDS_SCAN = 400_000


class CodeEdit(PlainEdit):
    def __init__(self, tab, parent=None):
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
        self.cursorPositionChanged.connect(self._match_brackets)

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
        words = self.completion_words(prefix)
        if not words:
            popup.hide()
            return
        self._prefix_start = start
        self._model.setStringList(words[:200])
        self.completer.setCompletionPrefix(prefix)
        popup.setCurrentIndex(self.completer.completionModel().index(0, 0))
        rect = self.cursorRect()
        rect.setWidth(max(220, popup.sizeHintForColumn(0) + 30))
        self.completer.complete(rect)

    def _insert_completion(self, word):
        c = self.textCursor()
        if self._prefix_start is not None and self._prefix_start <= c.position():
            c.setPosition(self._prefix_start, QTextCursor.KeepAnchor)
        c.insertText(word)
        self.setTextCursor(c)
        self.completer.popup().hide()

    # ------------------------------------------------ клавиатура
    def keyPressEvent(self, e):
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
        if text and (text.isalnum() or text == "_"):
            self._update_completion()
        elif k == Qt.Key_Backspace and popup.isVisible():
            self._update_completion()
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
