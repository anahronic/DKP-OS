# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Поиск по папке проекта: текст или регулярное выражение во всех текстовых файлах.

Служебные каталоги (кэши, .git, окружения) и двоичные или очень большие файлы пропускаются.
Поиск только читает файлы. Окно результатов открывает файл в Code Studio на найденной строке.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from ...core.formats import looks_like_text
from ...i18n import _t
from ...shell.workspace import HIDDEN_DIRS

MAX_FILE_BYTES = 2_000_000


@dataclass(frozen=True)
class Hit:
    path: str
    line: int      # с 1
    column: int    # с 0
    text: str


def compile_query(query: str, regex=False, case=False, whole_word=False):
    if not query:
        raise ValueError(_t("пустой запрос"))
    pattern = query if regex else re.escape(query)
    if whole_word:
        pattern = rf"\b(?:{pattern})\b"
    return re.compile(pattern, 0 if case else re.IGNORECASE)


def search_files(root: str, query: str, regex=False, case=False, whole_word=False, max_hits=2000):
    """Найденные строки (``Hit``) в текстовых файлах папки ``root``."""
    rx = compile_query(query, regex, case, whole_word)
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in HIDDEN_DIRS)
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    continue
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            if not looks_like_text(data[:65536]):
                continue
            text = data.decode("utf-8", errors="replace")
            for n, line in enumerate(text.splitlines(), 1):
                m = rx.search(line)
                if m:
                    hits.append(Hit(path, n, m.start(), line.strip()[:300]))
                    if len(hits) >= max_hits:
                        return hits
    return hits


class ProjectSearchDialog(QDialog):
    def __init__(self, studio, root: str):
        super().__init__(studio.win)
        self.studio = studio
        self.root = root
        self.setWindowTitle(_t("Найти в проекте: ") + os.path.basename(os.path.normpath(root)))
        self.resize(900, 600)
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText(_t("Текст или регулярное выражение"))
        self.query.returnPressed.connect(self.run)
        row.addWidget(self.query, 1)
        self.case = QCheckBox(_t("Регистр"))
        self.word = QCheckBox(_t("Слово целиком"))
        self.regex = QCheckBox(_t("Регулярное выражение"))
        for w in (self.case, self.word, self.regex):
            row.addWidget(w)
        b = QPushButton(_t("Найти"))
        b.clicked.connect(self.run)
        row.addWidget(b)
        lay.addLayout(row)
        self.summary = QLabel("")
        lay.addWidget(self.summary)
        self.results = QTreeWidget()
        self.results.setHeaderLabels([_t("Файл и строка"), _t("Текст")])
        self.results.setColumnWidth(0, 320)
        self.results.itemActivated.connect(self._open)
        lay.addWidget(self.results, 1)
        self.hits = []

    def run(self):
        self.results.clear()
        try:
            self.hits = search_files(self.root, self.query.text(), self.regex.isChecked(), self.case.isChecked(),
                                     self.word.isChecked())
        except (ValueError, re.error) as e:
            self.summary.setText(_t("Ошибка запроса: ") + str(e))
            return []
        files = {}
        for h in self.hits:
            parent = files.get(h.path)
            if parent is None:
                parent = files[h.path] = QTreeWidgetItem([os.path.relpath(h.path, self.root), ""])
                self.results.addTopLevelItem(parent)
            item = QTreeWidgetItem([f"  {h.line}", h.text])
            item.setData(0, Qt.UserRole, h)
            parent.addChild(item)
        self.results.expandAll()
        self.summary.setText(_t(f"Найдено: {len(self.hits)} в файлах: {len(files)}"))
        return self.hits

    def _open(self, item, _col=0):
        h = item.data(0, Qt.UserRole)
        if h is None:
            return None
        tab = self.studio.open_file(h.path)
        if tab is not None:
            tab.editor.go_to_line(h.line, h.column)
        return tab
