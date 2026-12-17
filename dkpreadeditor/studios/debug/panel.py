# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель «Отладка»: управление (продолжить, шаги, пауза, перезапуск, остановка), стек вызовов,
переменные (вложенные значения загружаются при раскрытии), консоль вывода программы и вычисление
выражений в выбранном кадре."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDockWidget, QLabel, QLineEdit, QListWidget, QPlainTextEdit, QSplitter, QToolBar,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ...i18n import _t

REF_ROLE = Qt.UserRole
LOADED_ROLE = Qt.UserRole + 1


class DebugPanel(QDockWidget):
    def __init__(self, studio):
        super().__init__(_t("Отладка"), studio.win)
        self.studio = studio
        self.setObjectName("dock.debug")
        self.generation = 0          # номер остановки: ответы по прежней остановке отбрасываются
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        self.toolbar = QToolBar()
        lay.addWidget(self.toolbar)
        self.status = QLabel(_t("Отладка не запущена. F5 — начать (текущий файл Python), F9 — точка останова."))
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        split = QSplitter(Qt.Horizontal)
        self.stack = QListWidget()
        self.stack.setToolTip(_t("Стек вызовов: щелчок — показать кадр"))
        self.stack.currentRowChanged.connect(lambda i: i >= 0 and studio.select_frame(i))
        self.vars = QTreeWidget()
        self.vars.setHeaderLabels([_t("Имя"), _t("Значение"), _t("Тип")])
        self.vars.itemExpanded.connect(self._expand)
        split.addWidget(self.stack)
        split.addWidget(self.vars)
        split.setStretchFactor(1, 2)
        outer = QSplitter(Qt.Vertical)
        outer.addWidget(split)
        con = QWidget()
        cl = QVBoxLayout(con)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(2)
        self.console = QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(5000)
        self.console.setPlaceholderText(_t("Вывод программы"))
        self.expr = QLineEdit()
        self.expr.setPlaceholderText(_t("Выражение — Enter вычисляет его в выбранном кадре (программа на паузе)"))
        self.expr.returnPressed.connect(self._evaluate)
        cl.addWidget(self.console)
        cl.addWidget(self.expr)
        outer.addWidget(con)
        lay.addWidget(outer, 1)
        self.setWidget(w)

    # ------------------------------------------------------------------ стек и переменные
    def clear_pause(self):
        self.generation += 1
        self.stack.blockSignals(True)
        self.stack.clear()
        self.stack.blockSignals(False)
        self.vars.clear()

    def show_stack(self, frames):
        self.stack.blockSignals(True)
        self.stack.clear()
        for f in frames:
            src = (f.get("source") or {}).get("path") or ""
            self.stack.addItem(f"{f.get('name', '?')}   {os.path.basename(src)}:{f.get('line', 0)}")
        if frames:
            self.stack.setCurrentRow(0)
        self.stack.blockSignals(False)

    def show_scopes(self, scopes, gen):
        """Показать области переменных кадра; вернуть новое поколение (None — ответ устарел)."""
        if gen != self.generation:
            return None
        self.generation += 1             # ответы для удаляемых строк дерева больше не принимаются
        self.vars.clear()
        for k, sc in enumerate(scopes):
            it = QTreeWidgetItem([sc.get("name", ""), "", ""])
            it.setData(0, REF_ROLE, sc.get("variablesReference", 0))
            if sc.get("variablesReference"):
                it.addChild(QTreeWidgetItem(["…"]))
            self.vars.addTopLevelItem(it)
            if k == 0 and not sc.get("expensive"):
                it.setExpanded(True)            # локальные переменные — сразу
        return self.generation

    def _expand(self, item):
        if item.data(0, LOADED_ROLE):
            return
        item.setData(0, LOADED_ROLE, True)
        ref = item.data(0, REF_ROLE) or 0
        gen = self.generation
        self.studio.load_variables(ref, lambda variables: self._fill(item, variables, gen))

    def _fill(self, item, variables, gen):
        if gen != self.generation:
            return
        try:
            item.takeChildren()
        except RuntimeError:
            return
        for v in variables:
            child = QTreeWidgetItem([v.get("name", ""), v.get("value", ""), v.get("type", "")])
            child.setToolTip(1, v.get("value", ""))
            ref = v.get("variablesReference", 0)
            child.setData(0, REF_ROLE, ref)
            if ref:
                child.addChild(QTreeWidgetItem(["…"]))
            item.addChild(child)

    # ------------------------------------------------------------------ консоль
    def write(self, text):
        cur = self.console.textCursor()
        cur.movePosition(cur.MoveOperation.End)
        cur.insertText(text)
        self.console.setTextCursor(cur)
        self.console.ensureCursorVisible()

    def _evaluate(self):
        text = self.expr.text().strip()
        if not text:
            return
        self.expr.clear()
        self.write(f"> {text}\n")
        self.studio.evaluate(text, lambda ok, result: self.write((result if ok else _t(f"Ошибка: {result}")) + "\n"))
