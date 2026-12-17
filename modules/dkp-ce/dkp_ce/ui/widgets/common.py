# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общие виджеты UI DKP-CE: состояния (пусто/ошибка/загрузка), панель CP.

Обязательные состояния всех экранов (ТЗ §3): пустое, загрузки, ошибки —
с честной причиной; кнопка либо выполняет действие, либо объясняет
причину недоступности.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QStackedWidget, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t


class StateView(QStackedWidget):
    """Переключение содержимое/пусто/загрузка/ошибка. Индексы: 0 контент."""

    def __init__(self, content: QWidget, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.addWidget(content)
        self._empty = self._label(_t("common.empty"), muted=True)
        self.addWidget(self._empty)
        self._loading = self._label(_t("common.loading"))
        self.addWidget(self._loading)
        self._error = QVBoxLayout()
        error_frame = QFrame()
        error_frame.setObjectName("errorbox")
        self._error_msg = QLabel("")
        self._error_msg.setWordWrap(True)
        self._error_msg.setStyleSheet("color: #b3261e;")
        self._error_code = QLabel("")
        self._error_code.setStyleSheet("color: #5f6b76; font-size: 11px;")
        btn_row = QHBoxLayout()
        self._retry_btn = QPushButton(_t("common.refresh"))
        btn_row.addWidget(self._retry_btn)
        btn_row.addStretch(1)
        self._error.addWidget(self._error_msg)
        self._error.addWidget(self._error_code)
        self._error.addLayout(btn_row)
        self._error.addStretch(1)
        error_frame.setLayout(self._error)
        self.addWidget(error_frame)
        self.show_content()

    @staticmethod
    def _label(text: str, muted: bool = False) -> QLabel:
        label = QLabel(text)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if muted:
            label.setObjectName("muted")
        return label

    def show_content(self) -> None:
        self.setCurrentIndex(0)

    def show_empty(self, message: str = "") -> None:
        if message:
            self._empty.setText(message)
        else:
            self._empty.setText(_t("common.empty"))
        self.setCurrentIndex(1)

    def show_loading(self, message: str = "") -> None:
        self._loading.setText(message or _t("common.loading"))
        self.setCurrentIndex(2)

    def show_error(self, message: str, code: str = "",
                   on_retry=None) -> None:
        self._error_msg.setText(message)
        self._error_code.setText(code)
        if on_retry is not None:
            self._retry_btn.clicked.disconnect()
            self._retry_btn.clicked.connect(on_retry)
            self._retry_btn.show()
        else:
            self._retry_btn.hide()
        self.setCurrentIndex(3)


class CPPanel(QFrame):
    """Прозрачная панель прогресса задачи: CP N/M + полоса + разбор критериев.

    CP — прогресс выбранной задачи, не оценка человека (ТЗ §5): панель
    показывает только объективные критерии и их доказательства.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        self._title = QLabel(_t("ws.criteria.list"))
        self._title.setObjectName("h2")
        self._ratio = QLabel("CP: n/a")
        self._ratio.setObjectName("h2")
        top.addWidget(self._title, 1)
        top.addWidget(self._ratio)
        layout.addLayout(top)
        self._bar = QProgressBar()
        self._bar.setRange(0, 1)
        self._bar.setValue(0)
        layout.addWidget(self._bar)
        self._breakdown = QLabel("")
        self._breakdown.setWordWrap(True)
        self._breakdown.setObjectName("muted")
        layout.addWidget(self._breakdown)

    def update_cp(self, cp_result) -> None:
        """Обновить панель по CPResult (dkp_ce.domain.cp.CPResult)."""
        if not cp_result.defined:
            self._ratio.setText("CP: n/a")
            self._bar.setRange(0, 1)
            self._bar.setValue(0)
            self._breakdown.setText("Обязательных критериев нет — CP не определён")
            return
        self._ratio.setText(cp_result.as_ratio())
        self._bar.setRange(0, cp_result.total)
        self._bar.setValue(cp_result.passed)
        lines = []
        for c in cp_result.breakdown:
            mark = "✔" if c.passing else ("○" if not c.mandatory else "✖")
            tag = "" if c.mandatory else " (необязательный)"
            stale = f" — {_t('ws.evidence.stale')}" if c.stale_reason else ""
            lines.append(f"{mark} {c.criterion_id}: {c.description}{tag}{stale}")
        self._breakdown.setText("\n".join(lines))


def busy_button(button: QPushButton, busy: bool) -> None:
    """Кнопка в состоянии выполнения: блокируется с честной надписью."""
    if busy:
        button.setEnabled(False)
        button.setText(_t("common.loading"))
    else:
        button.setEnabled(True)
