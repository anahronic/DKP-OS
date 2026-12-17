# SPDX-FileCopyrightText: 2026 Z.ai (исходная реализация), DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Диалоги студии: новый документ, пакетная обработка."""
from PySide6 import QtWidgets

from ..core.automation import ACTIONS, BatchQueue
from ..core.document import Document


TEMPLATES = [
    ("A4 300dpi печать", 2480, 3508, 300.0),
    ("A4 web", 794, 1123, 96.0),
    ("Instagram квадрат", 1080, 1080, 96.0),
    ("Full HD", 1920, 1080, 96.0),
    ("Афиша 50×70", 5906, 8268, 300.0),
]


class NewDocumentDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Новый документ")
        form = QtWidgets.QFormLayout(self)
        self.name = QtWidgets.QLineEdit("Без имени")
        self.name.accessibleName = "Имя документа"
        self.template = QtWidgets.QComboBox()
        self.template.accessibleName = "Шаблон документа"
        for t in TEMPLATES:
            self.template.addItem(f"{t[0]} — {t[1]}×{t[2]}")
        self.w = QtWidgets.QSpinBox()
        self.w.setRange(1, 50000)
        self.h = QtWidgets.QSpinBox()
        self.h.setRange(1, 50000)
        self.dpi = QtWidgets.QDoubleSpinBox()
        self.dpi.setRange(1, 1200)
        self.template.currentIndexChanged.connect(self._pick)
        form.addRow("Имя", self.name)
        form.addRow("Шаблон", self.template)
        form.addRow("Ширина", self.w)
        form.addRow("Высота", self.h)
        form.addRow("DPI", self.dpi)
        ok = QtWidgets.QPushButton("Создать")
        ok.clicked.connect(self.accept)
        form.addRow(ok)
        self._pick(0)

    def _pick(self, i) -> None:
        _, w, h, dpi = TEMPLATES[i]
        self.w.setValue(w)
        self.h.setValue(h)
        self.dpi.setValue(dpi)

    def create(self) -> Document:
        return Document(self.w.value(), self.h.value(),
                        name=self.name.text() or "Без имени",
                        dpi=self.dpi.value())


class BatchDialog(QtWidgets.QDialog):
    """Пакетная обработка: папка -> действия -> экспорт; очередь видна в
    редакторе, dry run и отмена (AUT)."""

    def __init__(self, studio, parent=None):
        super().__init__(parent or studio)
        self.studio = studio
        self.setWindowTitle("Пакетная обработка")
        form = QtWidgets.QFormLayout(self)
        self.src = QtWidgets.QLineEdit()
        self.src.accessibleName = "Папка источника"
        browse = QtWidgets.QPushButton("Обзор…")
        browse.clicked.connect(self._browse)
        row1 = QtWidgets.QHBoxLayout()
        row1.addWidget(self.src)
        row1.addWidget(browse)
        form.addRow("Папка:", row1.row_()) if False else None
        # простая компоновка строки
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.src)
        lay.addWidget(browse)
        form.addRow("Папка:", w)
        self.action = QtWidgets.QComboBox()
        for a in sorted(ACTIONS):
            self.action.addItem(a)
        form.addRow("Действие:", self.action)
        self.fmt = QtWidgets.QComboBox()
        self.fmt.addItems(["png", "jpg"])
        form.addRow("Формат:", self.fmt)
        self.dry = QtWidgets.QCheckBox("Dry run (проверка)")
        form.addRow(self.dry)
        go = QtWidgets.QPushButton("Запустить")
        go.clicked.connect(self.run)
        form.addRow(go)
        self.out = QtWidgets.QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.accessibleName = "Журнал очереди"
        form.addRow(self.out)

    def _browse(self) -> None:
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "Папка")
        if d:
            self.src.setText(d)

    def run(self) -> None:
        import os
        src = self.src.text()
        if not os.path.isdir(src):
            self.out.setPlainText("Укажите папку")
            return
        files = sorted(
            os.path.join(src, f) for f in os.listdir(src)
            if f.lower().endswith((".png", ".jpg", ".jpeg", ".tif",
                                   ".tiff", ".webp", ".dkpg")))
        queue = BatchQueue("ui-batch")
        for i, f in enumerate(files):
            queue.open(f)
            queue.action(self.action.currentText())
            queue.export(os.path.join(src, f"out-{i:03d}." +
                                      self.fmt.currentText()))
            queue.close()
        if self.dry.isChecked():
            self.out.setPlainText("\n".join(queue.dry_run()))
            return
        rep = queue.run()
        self.out.setPlainText(
            f"Готово {rep['completed']}/{rep['total']} за {rep['elapsed_s']}с\n"
            + "\n".join(f"{'ok ' if r.get('ok') else '!! '}{r['task']}"
                        for r in rep["results"][:200]))
