# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель «Проблемы» (2D): ошибки и предупреждения языковых серверов по открытым файлам.

Двойной щелчок (или Enter) открывает файл на строке проблемы. Данные — ``LspManager.all_problems``;
список обновляется по сигналу ``problems_changed``.
"""
from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QTreeWidget, QTreeWidgetItem

from ...i18n import _t

ICONS = {"error": "⛔", "warning": "⚠", "info": "ℹ", "hint": "·"}
SEVERITY_TITLES = {"error": "Ошибка", "warning": "Предупреждение", "info": "Сведения", "hint": "Подсказка"}


class ProblemsPanel(QDockWidget):
    def __init__(self, studio):
        super().__init__(_t("Проблемы"), studio.win)
        self.studio = studio
        self.setObjectName("dock.problems")
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderLabels([_t("Файл"), _t("Строка"), _t("Сообщение"), _t("Источник")])
        self.tree.itemActivated.connect(self._open)
        self.setWidget(self.tree)
        studio.lsp.problems_changed.connect(self.refresh)

    def refresh(self):
        problems = self.studio.lsp.all_problems()
        self.tree.clear()
        root = getattr(self.studio, "project_root", None)
        for p in problems:
            name = os.path.relpath(p["path"], root) if root and _inside(p["path"], root) else os.path.basename(p["path"])
            it = QTreeWidgetItem([f"{ICONS.get(p['severity'], '')} {name}", str(p["line"]), p["message"], p["source"]])
            it.setData(0, Qt.UserRole, (p["path"], p["line"] - 1, p["column"] - 1))
            it.setToolTip(0, p["path"])
            it.setToolTip(2, _t(SEVERITY_TITLES.get(p["severity"], "Ошибка")) + ": " + p["message"])
            self.tree.addTopLevelItem(it)
        for k in range(3):
            self.tree.resizeColumnToContents(k)
        errors = sum(1 for p in problems if p["severity"] == "error")
        warnings = sum(1 for p in problems if p["severity"] == "warning")
        self.setWindowTitle(_t("Проблемы") + (f" ({errors} ⛔, {warnings} ⚠)" if problems else ""))
        return len(problems)

    def _open(self, item, _col=0):
        data = item.data(0, Qt.UserRole)
        if not data:
            return False
        path, line, col = data
        code = self.studio
        tab = code.open_file(path)
        if tab is None:
            return False
        return tab.editor.open_location(path, line, col)


def _inside(path, root):
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except ValueError:              # разные диски в Windows
        return False
