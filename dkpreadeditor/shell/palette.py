# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Палитра команд (Ctrl+Shift+P) — DKP-DEV-001.09.

Показывает команды реестра, доступные в текущем контексте, ищет по названию и идентификатору и
выполняет выбранную команду через ``REGISTRY.execute(id, caller=Caller("palette"))``. Это тот же
путь, что и меню: отдельной реализации действий у палитры нет.
"""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from ..core.commands import REGISTRY, Caller, CommandError
from ..i18n import _t

PALETTE = Caller.trusted("palette", "command-palette")  # доверенный контекст оболочки
SELF_ID = "app.command_palette"


def score(query: str, title: str, cmd_id: str) -> int:
    """0 — не подходит; больше — лучше. Слова запроса ищутся в названии и идентификаторе."""
    q = query.lower().split()
    if not q:
        return 1
    hay_title, hay_id = title.lower(), cmd_id.lower()
    total = 0
    for word in q:
        if hay_title.startswith(word) or hay_id.startswith(word):
            total += 3
        elif any(w.startswith(word) for w in hay_title.split()) or any(
                part.startswith(word) for part in hay_id.replace("_", ".").split(".")):
            total += 2
        elif word in hay_title or word in hay_id:
            total += 1
        else:
            return 0
    return total


def matching_commands(query: str, caller: Caller = PALETTE):
    cmds = [c for c in REGISTRY.available(caller) if c.id != SELF_ID]
    scored = [(score(query, c.title, c.id), c) for c in cmds]
    scored = [(s, c) for s, c in scored if s > 0]
    scored.sort(key=lambda x: (-x[0], x[1].title.lower()))
    return [c for _, c in scored]


class CommandPalette(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_t("Палитра команд"))
        self.setModal(True)
        self.resize(620, 420)
        lay = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText(_t("Введите команду…"))
        self.list = QListWidget()
        lay.addWidget(self.search)
        lay.addWidget(self.list)
        self.search.textChanged.connect(self.refresh)
        self.search.returnPressed.connect(self.run_current)
        self.list.itemActivated.connect(lambda it: self.run_item(it))
        self.last_error = None
        self.refresh("")

    def refresh(self, text=None):
        self.list.clear()
        two_lines = self.list.fontMetrics().lineSpacing() * 2 + 8
        for c in matching_commands(self.search.text() if text is None else text):
            label = c.title + (f"    {c.shortcut}" if c.shortcut else "")
            it = QListWidgetItem(f"{label}\n{c.id}")
            it.setSizeHint(QSize(0, two_lines))  # название и идентификатор — без обрезки «…»
            it.setData(Qt.UserRole, c.id)
            it.setToolTip(c.description or c.id)
            self.list.addItem(it)
        if self.list.count():
            self.list.setCurrentRow(0)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Down, Qt.Key_Up) and self.list.count():
            row = self.list.currentRow() + (1 if e.key() == Qt.Key_Down else -1)
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, row)))
            return
        super().keyPressEvent(e)

    def run_current(self):
        it = self.list.currentItem()
        if it is not None:
            self.run_item(it)

    def run_item(self, item):
        cmd_id = item.data(Qt.UserRole)
        self.accept()

        def done(ok, e):
            if ok or not isinstance(e, CommandError):
                return
            self.last_error = e
            parent = self.parent()
            if parent is not None and hasattr(parent, "statusBar"):
                parent.statusBar().showMessage(_t(f"Ошибка: {e.message}"), 8000)
        REGISTRY.submit(cmd_id, caller=PALETTE, on_done=done)   # длительная часть — в фоне
