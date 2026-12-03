# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сворачивание блоков и мультикурсор редактора кода (2B, S-23 §2).

**Сворачивание.** Области — ``folding.regions`` (скобки, отступы, заголовки Markdown), вложенные.
Свёрнутая область — скрытые блоки документа (``QTextBlock.setVisible``): текст документа не меняется,
поэтому сохранение, автосохранение, языковой сервер, подсветка, поиск и отмена работают с полным текстом.
Свёрнутые заголовки хранятся живыми курсорами (сдвигаются вместе с текстом). Правка внутри скрытой
области (в том числе отменой, заменой, языковым сервером) разворачивает её — изменения не бывают
невидимыми; курсор, попавший в скрытую строку (переход к строке, поиск), тоже её разворачивает, а
стрелки перескакивают свёрнутую область. Если строка перестала быть заголовком области, свёрнутость
снимается. Разворачивание внешней области сохраняет свёрнутость вложенных.

**Мультикурсор и множественное выделение.** Дополнительные курсоры — живые ``QTextCursor``, у каждого
может быть своё выделение. Ввод, Backspace, Delete, Enter, Tab, перемещение (с Shift — выделение),
вырезать, копировать и вставить применяются ко всем курсорам; правка всех курсоров — **один шаг
отмены** (Ctrl+Z отменяет её целиком). Добавить: Alt + щелчок, Ctrl+Alt+↑/↓ (курсор выше/ниже),
Ctrl+D (следующее вхождение выделенного), Ctrl+Shift+L (все вхождения). Esc или обычный щелчок —
снять дополнительные курсоры.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPolygonF, QTextCursor, QTextDocument, QTextFormat
from PySide6.QtWidgets import QTextEdit

from ... import theme
from . import folding

MULTI_PROP = QTextFormat.UserProperty + 44    # выделения дополнительных курсоров
FOLD_W = 12


class FoldingMixin:
    gutter_fold_width = FOLD_W

    def _init_folding(self):
        self._folds: list[QTextCursor] = []      # курсоры в начале свёрнутых строк-заголовков
        self._regions_rev = -1
        self._regions: dict[int, int] = {}
        self._fold_pending = False
        self._nav = 0                            # направление стрелок (перескок через свёрнутое)
        self.document().contentsChange.connect(self._fold_contents_changed)
        self.cursorPositionChanged.connect(self._fold_cursor_moved)

    # ------------------------------------------------ области
    def fold_regions(self) -> dict[int, int]:
        doc = self.document()
        if doc.revision() != self._regions_rev:
            lines = doc.toPlainText().split("\n")
            tab = 4 if getattr(self, "indent_unit", "    ") == "\t" else len(getattr(self, "indent_unit", "    "))
            self._regions = folding.regions(lines, getattr(self, "language", None), max(2, tab))
            self._regions_rev = doc.revision()
        return self._regions

    def folded_lines(self) -> list[int]:
        return sorted({c.blockNumber() for c in self._folds})

    def is_folded(self, line: int) -> bool:
        return line in self.folded_lines()

    def _region_for(self, line: int):
        """Заголовок области: сама строка, если это заголовок, иначе ближайшая охватывающая область."""
        regs = self.fold_regions()
        if line in regs:
            return line
        best = None
        for h, end in regs.items():
            if h < line <= end and (best is None or h > best):
                best = h
        return best

    # ------------------------------------------------ свернуть и развернуть
    def fold(self, line: int | None = None) -> bool:
        line = self.textCursor().blockNumber() if line is None else line
        h = self._region_for(line)
        if h is None or self.is_folded(h):
            return False
        self._folds.append(QTextCursor(self.document().findBlockByNumber(h)))
        self._apply_folds()
        # курсор в свёрнутой области — на заголовок
        if not self.textCursor().block().isVisible():
            c = self.textCursor()
            c.setPosition(self.document().findBlockByNumber(h).position())
            self.setTextCursor(c)
        return True

    def unfold(self, line: int | None = None) -> bool:
        line = self.textCursor().blockNumber() if line is None else line
        targets = [c for c in self._folds if c.blockNumber() == line]
        if not targets:
            h = self._region_for(line)
            targets = [c for c in self._folds if c.blockNumber() == h] if h is not None else []
        if not targets:
            return False
        self._folds = [c for c in self._folds if c not in targets]
        self._apply_folds()
        return True

    def toggle_fold(self, line: int | None = None) -> bool:
        line = self.textCursor().blockNumber() if line is None else line
        return self.unfold(line) if self.is_folded(line) else self.fold(line)

    def fold_all(self) -> int:
        have = set(self.folded_lines())
        doc = self.document()
        for h in sorted(self.fold_regions()):
            if h not in have:
                self._folds.append(QTextCursor(doc.findBlockByNumber(h)))
        self._apply_folds()
        return len(self._folds)

    def unfold_all(self) -> int:
        n = len(self._folds)
        self._folds = []
        self._apply_folds()
        return n

    def _unfold_containing(self, line: int):
        regs = self.fold_regions()
        keep = []
        for c in self._folds:
            h = c.blockNumber()
            if h in regs and h < line <= regs[h]:
                continue
            keep.append(c)
        if len(keep) != len(self._folds):
            self._folds = keep
            self._apply_folds()

    # ------------------------------------------------ видимость блоков
    def _hidden_lines(self) -> set[int]:
        regs = self.fold_regions()
        valid, hidden = [], set()
        for c in self._folds:
            h = c.blockNumber()
            if h in regs and all(v.blockNumber() != h for v in valid):
                valid.append(c)
                hidden.update(range(h + 1, regs[h] + 1))
        # заголовок перестал быть заголовком области — свёрнутость снимается
        self._folds = valid
        return hidden

    def _apply_folds(self):
        self._fold_pending = False
        doc = self.document()
        hidden = self._hidden_lines() if self._folds else set()
        changed_from = changed_to = None
        b = doc.firstBlock()
        while b.isValid():
            vis = b.blockNumber() not in hidden
            if b.isVisible() != vis:
                b.setVisible(vis)
                if changed_from is None:
                    changed_from = b.position()
                changed_to = b.position() + b.length()
            b = b.next()
        if changed_from is not None:
            doc.markContentsDirty(changed_from, max(1, min(changed_to, doc.characterCount()) - changed_from))
            self.viewport().update()
            self.numbers.update()
            self.updateGeometry()
        return changed_from is not None

    def _schedule_folds(self):
        if not self._fold_pending:
            self._fold_pending = True
            QTimer.singleShot(0, self, self._apply_folds)

    def _fold_contents_changed(self, pos, _removed, added):
        if not self._folds:
            return
        doc = self.document()
        first = doc.findBlock(pos).blockNumber()
        last = doc.findBlock(pos + max(0, added)).blockNumber()
        # правка в скрытой части области (строки после заголовка) — развернуть её: изменения должны быть
        # видны; правка самой строки-заголовка свёрнутость не снимает
        regs = self.fold_regions()
        keep = []
        for c in self._folds:
            h = c.blockNumber()
            end = regs.get(h)
            if end is not None and first <= end and last > h:
                continue
            keep.append(c)
        self._folds = keep
        self._schedule_folds()

    def _fold_cursor_moved(self):
        block = self.textCursor().block()
        if block.isVisible():
            return
        if self._nav:
            # стрелки: перескочить свёрнутую область
            b = block
            while b.isValid() and not b.isVisible():
                b = b.next() if self._nav > 0 else b.previous()
            if b.isValid():
                c = self.textCursor()
                mode = QTextCursor.KeepAnchor if c.hasSelection() else QTextCursor.MoveAnchor
                c.setPosition(b.position() + min(c.positionInBlock(), b.length() - 1), mode)
                self.setTextCursor(c)
                return
        self._unfold_containing(block.blockNumber())

    # ------------------------------------------------ отрисовка
    def paint_fold_mark(self, p, line, top, h):
        regs = self.fold_regions()
        if line not in regs:
            return
        folded = self.is_folded(line)
        x = self.numbers.width() - FOLD_W + 1
        d = min(8, h - 4)
        y = top + (h - d) / 2
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qcolor("gutter_fg"))
        if folded:   # ▸
            p.drawPolygon(QPolygonF([QPointF(x, y), QPointF(x + d * 0.8, y + d / 2), QPointF(x, y + d)]))
        else:        # ▾
            p.drawPolygon(QPolygonF([QPointF(x, y + d * 0.15), QPointF(x + d, y + d * 0.15),
                                     QPointF(x + d / 2, y + d * 0.9)]))
        p.restore()

    def paint_folded_hints(self, painter):
        """«⋯» после текста свёрнутых заголовков."""
        if not self._folds:
            return
        fm = self.fontMetrics()
        offset = self.contentOffset()
        rect = self.viewport().rect()
        for line in self.folded_lines():
            b = self.document().findBlockByNumber(line)
            if not b.isValid() or not b.isVisible():
                continue
            geo = self.blockBoundingGeometry(b).translated(offset)
            if geo.bottom() < rect.top() or geo.top() > rect.bottom():
                continue
            text = b.text().expandtabs(4)
            x = int(geo.left() + self.document().documentMargin() + fm.horizontalAdvance(text) + 6)
            r = QRect(x, int(geo.top()) + 2, fm.horizontalAdvance(" ⋯ ") + 4, fm.height() - 2)
            painter.setPen(theme.qcolor("gutter_fg"))
            painter.drawRoundedRect(r, 3, 3)
            painter.drawText(r, Qt.AlignCenter, "⋯")


class MultiCursorMixin:
    def _init_multi(self):
        self._cursors: list[QTextCursor] = []    # дополнительные курсоры; основной — textCursor()
        self._multi_sels = []

    # ------------------------------------------------ курсоры
    def all_cursors(self) -> list[QTextCursor]:
        return [self.textCursor()] + list(self._cursors)

    def cursor_count(self) -> int:
        return 1 + len(self._cursors)

    def clear_cursors(self):
        if self._cursors:
            self._cursors = []
            self._render_cursors()

    def _normalize(self):
        """Убрать совпадающие и перекрывающиеся курсоры (основной сохраняется)."""
        prim = self.textCursor()
        spans = [(min(prim.anchor(), prim.position()), max(prim.anchor(), prim.position()))]
        keep = []
        for c in sorted(self._cursors, key=lambda c: c.position()):
            s = (min(c.anchor(), c.position()), max(c.anchor(), c.position()))
            if any(a <= s[0] <= b or a <= s[1] <= b or (s[0] <= a and b <= s[1]) for a, b in spans):
                continue
            spans.append(s)
            keep.append(c)
        self._cursors = keep

    def add_cursor_at(self, pos: int, anchor: int | None = None) -> bool:
        c = QTextCursor(self.document())
        c.setPosition(pos if anchor is None else anchor)
        if anchor is not None:
            c.setPosition(pos, QTextCursor.KeepAnchor)
        before = len(self._cursors)
        self._cursors.append(c)
        self._normalize()
        self._render_cursors()
        return len(self._cursors) > before

    def toggle_cursor_at(self, pos: int) -> bool:
        for c in self._cursors:
            if c.position() == pos and not c.hasSelection():
                self._cursors.remove(c)
                self._render_cursors()
                return False
        return self.add_cursor_at(pos)

    def add_cursor_vertical(self, d: int) -> bool:
        """Курсор строкой выше (``d=-1``) или ниже (``d=1``) крайнего курсора, в той же колонке."""
        cs = self.all_cursors()
        edge = min(cs, key=lambda c: c.position()) if d < 0 else max(cs, key=lambda c: c.position())
        col = edge.positionInBlock()
        b = edge.block()
        b = b.previous() if d < 0 else b.next()
        while b.isValid() and not b.isVisible():
            b = b.previous() if d < 0 else b.next()
        if not b.isValid():
            return False
        return self.add_cursor_at(b.position() + min(col, b.length() - 1))

    def _word_selection(self, c: QTextCursor) -> QTextCursor:
        if not c.hasSelection():
            c.select(QTextCursor.WordUnderCursor)
        return c

    def add_next_occurrence(self) -> bool:
        """Ctrl+D: выделить слово под курсором или добавить курсор на следующее вхождение выделенного."""
        prim = self.textCursor()
        if not prim.hasSelection():
            prim = self._word_selection(prim)
            self.setTextCursor(prim)
            self._render_cursors()
            return prim.hasSelection()
        text = prim.selectedText()
        if not text or " " in text:
            return False
        flags = QTextDocument.FindCaseSensitively
        last = max(self.all_cursors(), key=lambda c: c.selectionEnd())
        found = self.document().find(text, last.selectionEnd(), flags)
        if found.isNull():
            found = self.document().find(text, 0, flags)     # с начала документа
        taken = {(min(c.anchor(), c.position()), max(c.anchor(), c.position())) for c in self.all_cursors()}
        if found.isNull() or (found.selectionStart(), found.selectionEnd()) in taken:
            return False
        # новое вхождение — основной курсор (видно на экране), прежний — дополнительный
        self._cursors.append(QTextCursor(prim))
        self.setTextCursor(found)
        self._normalize()
        self._render_cursors()
        return True

    def select_all_occurrences(self) -> int:
        """Ctrl+Shift+L: курсоры на всех вхождениях выделенного (или слова под курсором)."""
        prim = self._word_selection(self.textCursor())
        text = prim.selectedText()
        if not text or " " in text:
            return 0
        flags = QTextDocument.FindCaseSensitively
        found, c = [], self.document().find(text, 0, flags)
        while not c.isNull():
            found.append(c)
            c = self.document().find(text, c.selectionEnd(), flags)
        self.setTextCursor(prim)
        self._cursors = [f for f in found if (f.selectionStart(), f.selectionEnd()) !=
                         (prim.selectionStart(), prim.selectionEnd())]
        self._normalize()
        self._render_cursors()
        return self.cursor_count()

    # ------------------------------------------------ правка всеми курсорами (один шаг отмены)
    def multi_edit(self, fn):
        prim = self.textCursor()
        cursors = [prim] + self._cursors
        prim.beginEditBlock()
        for c in sorted(cursors, key=lambda c: c.position(), reverse=True):
            fn(c)
        prim.endEditBlock()
        self.setTextCursor(prim)
        self._normalize()
        self._render_cursors()

    def multi_insert(self, text: str):
        self.multi_edit(lambda c: c.insertText(text))

    def _multi_move(self, op, keep):
        mode = QTextCursor.KeepAnchor if keep else QTextCursor.MoveAnchor
        prim = self.textCursor()
        for c in [prim] + self._cursors:
            c.movePosition(op, mode)
        self.setTextCursor(prim)
        self._normalize()
        self._render_cursors()

    def _multi_copy(self, cut=False) -> bool:
        cs = sorted(self.all_cursors(), key=lambda c: c.selectionStart())
        parts = [c.selectedText().replace(" ", "\n") for c in cs]
        if not any(parts):
            return False
        QGuiApplication.clipboard().setText("\n".join(parts))
        if cut:
            self.multi_edit(lambda c: c.removeSelectedText())
        return True

    def _multi_paste(self):
        text = QGuiApplication.clipboard().text()
        if not text:
            return
        cs = sorted(self.all_cursors(), key=lambda c: c.selectionStart())
        lines = text.split("\n")
        if len(lines) == len(cs):      # по строке на курсор (как после копирования нескольких выделений)
            prim = self.textCursor()
            mapping = {}
            for c, line in zip(cs, lines):
                mapping[(c.anchor(), c.position())] = line
            prim.beginEditBlock()
            for c in sorted([prim] + self._cursors, key=lambda c: c.position(), reverse=True):
                c.insertText(mapping.get((c.anchor(), c.position()), lines[0]))
            prim.endEditBlock()
            self.setTextCursor(prim)
            self._normalize()
            self._render_cursors()
        else:
            self.multi_insert(text)

    def _line_indent(self, c):
        t = c.block().text()
        return t[:len(t) - len(t.lstrip(" \t"))][:c.positionInBlock()]

    def handle_multi_key(self, e) -> bool:
        """Клавиши мультикурсора. True — обработано."""
        k, mod, text = e.key(), e.modifiers(), e.text()
        ctrl, shift, alt = bool(mod & Qt.ControlModifier), bool(mod & Qt.ShiftModifier), bool(mod & Qt.AltModifier)
        if ctrl and alt and k in (Qt.Key_Up, Qt.Key_Down):
            self.add_cursor_vertical(-1 if k == Qt.Key_Up else 1)
            return True
        if ctrl and not alt and not shift and k == Qt.Key_D:
            self.add_next_occurrence()
            return True
        if ctrl and shift and not alt and k == Qt.Key_L:
            self.select_all_occurrences()
            return True
        if not self._cursors:
            return False
        if k == Qt.Key_Escape:
            self.clear_cursors()
            return True
        if ctrl and k in (Qt.Key_C, Qt.Key_X, Qt.Key_Insert) and not alt:
            self._multi_copy(cut=k == Qt.Key_X)
            return True
        if ctrl and k == Qt.Key_V and not alt:
            self._multi_paste()
            return True
        moves = {Qt.Key_Left: QTextCursor.Left, Qt.Key_Right: QTextCursor.Right, Qt.Key_Up: QTextCursor.Up,
                 Qt.Key_Down: QTextCursor.Down, Qt.Key_Home: QTextCursor.StartOfLine,
                 Qt.Key_End: QTextCursor.EndOfLine}
        if k in moves and not alt:
            op = moves[k]
            if ctrl and k == Qt.Key_Left:
                op = QTextCursor.PreviousWord
            elif ctrl and k == Qt.Key_Right:
                op = QTextCursor.NextWord
            self._multi_move(op, shift)
            return True
        if k == Qt.Key_Backspace and not ctrl:
            self.multi_edit(lambda c: c.removeSelectedText() if c.hasSelection() else c.deletePreviousChar())
            return True
        if k == Qt.Key_Delete and not ctrl:
            self.multi_edit(lambda c: c.removeSelectedText() if c.hasSelection() else c.deleteChar())
            return True
        if k in (Qt.Key_Return, Qt.Key_Enter) and not ctrl:
            self.multi_edit(lambda c: c.insertText("\n" + self._line_indent(c)))
            return True
        if k == Qt.Key_Tab and not ctrl:
            self.multi_insert(getattr(self, "indent_unit", "    "))
            return True
        if text and text.isprintable() and not ctrl and not (alt and not text.strip()):
            self.multi_insert(text)
            return True
        return False      # прочие сочетания (сохранение, отмена…) — обычная обработка

    # ------------------------------------------------ отрисовка
    def _render_cursors(self):
        sels = []
        color = self.palette().highlight().color()
        color.setAlpha(110)
        for c in self._cursors:
            if c.hasSelection():
                s = QTextEdit.ExtraSelection()
                s.cursor = QTextCursor(c)
                s.format.setBackground(color)
                s.format.setProperty(MULTI_PROP, True)
                sels.append(s)
        self._multi_sels = sels
        self.setExtraSelections(self.extraSelections())
        self.viewport().update()

    def paint_extra_carets(self, painter):
        if not self._cursors:
            return
        color = QColor(self.palette().text().color())
        for c in self._cursors:
            if not c.block().isVisible():
                continue
            r = self.cursorRect(c)
            painter.fillRect(r.x(), r.y(), 2, r.height(), color)

    @staticmethod
    def is_multi_shortcut(e) -> bool:
        """Сочетания, которые редактор кода забирает у меню, пока в фокусе (ShortcutOverride)."""
        k, mod = e.key(), e.modifiers()
        ctrl, shift, alt = bool(mod & Qt.ControlModifier), bool(mod & Qt.ShiftModifier), bool(mod & Qt.AltModifier)
        return ((ctrl and alt and k in (Qt.Key_Up, Qt.Key_Down)) or (ctrl and not shift and not alt and k == Qt.Key_D)
                or (ctrl and shift and not alt and k == Qt.Key_L))


__all__ = ["FoldingMixin", "MultiCursorMixin", "MULTI_PROP"]
