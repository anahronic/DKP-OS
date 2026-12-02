# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сравнение изменений: текущий текст с сохранённым файлом или с другим файлом (unified diff)."""
from __future__ import annotations

import difflib

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout

from ...i18n import _t
from .highlighter import CodeHighlighter
from .languages import BY_ID


def unified_diff(old: str, new: str, old_name: str, new_name: str, context: int = 3) -> tuple[str, int, int]:
    """(текст diff, добавлено строк, удалено строк). Пустой текст — различий нет."""
    lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), old_name, new_name, n=context, lineterm=""))
    added = sum(1 for l in lines if l.startswith("+") and not l.startswith("+++"))
    removed = sum(1 for l in lines if l.startswith("-") and not l.startswith("---"))
    return "\n".join(lines), added, removed


class DiffDialog(QDialog):
    def __init__(self, parent, title: str, diff_text: str, added: int, removed: int):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(900, 640)
        lay = QVBoxLayout(self)
        self.summary = QLabel(_t("Различий нет.") if not diff_text else
                              _t(f"Добавлено строк: {added}, удалено строк: {removed}."))
        lay.addWidget(self.summary)
        self.view = QPlainTextEdit()
        self.view.setReadOnly(True)
        self.view.setLineWrapMode(QPlainTextEdit.NoWrap)
        f = QFont("Consolas", 10)
        f.setStyleHint(QFont.Monospace)
        self.view.setFont(f)
        self.view.setPlainText(diff_text)
        self.highlighter = CodeHighlighter(self.view.document(), BY_ID["diff"])
        self.highlighter.rehighlight()
        lay.addWidget(self.view, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
