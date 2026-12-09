# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экран «Каталог» (ТЗ §3): фильтры по модулю/навыкам/времени/типу/языку/риску,
зависимости, критерии, статус. Скрытая персонализация и рейтинг людей
отсутствуют; порядок детерминированный."""
from __future__ import annotations

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QSpinBox, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t
from dkp_ce.ui.widgets.common import StateView

RISK_ITEMS = [("low", "Низкий"), ("medium", "Средний"), ("critical", "Критический")]
TYPE_ITEMS = [
    ("bug_report", "Сообщение об ошибке"), ("test", "Тест"),
    ("feature_idea", "Идея функции"), ("translation", "Перевод"),
    ("accessibility", "Доступность"), ("design", "Дизайн"),
    ("documentation", "Документация"), ("media_preset", "Аудио/видео-пресет"),
    ("code_patch", "Патч кода"), ("review", "Ревью"),
    ("architecture", "Архитектурное предложение"),
]


class CatalogScreen(QWidget):
    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        root = QVBoxLayout(self)
        title = QLabel(_t("catalog.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        filters = QHBoxLayout()
        self._module = QLineEdit()
        self._module.setPlaceholderText(_t("catalog.filter.module"))
        self._skills = QLineEdit()
        self._skills.setPlaceholderText(_t("catalog.filter.skills") + " (через запятую)")
        self._time = QSpinBox()
        self._time.setRange(0, 10000)
        self._time.setSpecialValueText(_t("catalog.filter.time"))
        self._type = QComboBox()
        self._type.addItem(_t("catalog.filter.type"), "")
        for value, label in TYPE_ITEMS:
            self._type.addItem(label, value)
        self._lang = QComboBox()
        self._lang.addItem(_t("catalog.filter.language"), "")
        for value in ("ru", "en", "he"):
            self._lang.addItem(value, value)
        self._risk = QComboBox()
        self._risk.addItem(_t("catalog.filter.risk"), "")
        for value, label in RISK_ITEMS:
            self._risk.addItem(label, value)
        for w in (self._module, self._skills, self._time, self._type, self._lang,
                  self._risk):
            filters.addWidget(w)
        root.addLayout(filters)

        apply_btn = QPushButton(_t("catalog.apply"))
        apply_btn.setObjectName("primary")
        apply_btn.clicked.connect(self.reload)
        reset_btn = QPushButton(_t("catalog.reset"))
        reset_btn.clicked.connect(self._reset)
        btn_row = QHBoxLayout()
        btn_row.addWidget(apply_btn)
        btn_row.addWidget(reset_btn)
        btn_row.addStretch(1)
        root.addLayout(btn_row)

        self._list = QListWidget()
        self._list.itemDoubleClicked.connect(self._open_details)
        self._state = StateView(self._list)
        root.addWidget(self._state, 2)

        self._details = QLabel("")
        self._details.setWordWrap(True)
        self._details.setObjectName("muted")
        root.addWidget(self._details, 1)
        self.reload()

    def _reset(self) -> None:
        self._module.clear()
        self._skills.clear()
        self._time.setValue(0)
        self._type.setCurrentIndex(0)
        self._lang.setCurrentIndex(0)
        self._risk.setCurrentIndex(0)
        self.reload()

    def reload(self, select_task_id: str | None = None) -> None:
        self._state.show_loading()
        filters: dict = {}
        if self._module.text().strip():
            filters["module"] = self._module.text().strip()
        if self._skills.text().strip():
            filters["skills"] = [s.strip() for s in self._skills.text().split(",")
                                 if s.strip()]
        if self._time.value() > 0:
            filters["max_minutes"] = self._time.value()
        if self._type.currentData():
            filters["contribution_type"] = self._type.currentData()
        if self._lang.currentData():
            filters["language"] = self._lang.currentData()
        if self._risk.currentData():
            filters["risk_class"] = self._risk.currentData()
        try:
            tasks = self._svc.catalog.list_tasks(filters)
            self._list.clear()
            for task in tasks:
                item = QListWidgetItem(
                    f"{task.title} — {task.module} • {task.estimated_minutes} мин • "
                    f"риск: {task.risk_class.value} • {task.state.value}")
                item.setData(Qt.ItemDataRole.UserRole, task.task_id)
                self._list.addItem(item)
            if tasks:
                self._state.show_content()
            else:
                self._state.show_empty(_t("catalog.no_tasks"))
            if select_task_id:
                for i in range(self._list.count()):
                    if self._list.item(i).data(Qt.ItemDataRole.UserRole) == select_task_id:
                        self._list.setCurrentRow(i)
                        self._show_details(self._list.item(i))
                        break
            elif tasks:
                self._list.setCurrentRow(0)
                self._show_details(self._list.item(0))
        except Exception as exc:  # noqa: BLE001
            self._state.show_error(str(exc), on_retry=self.reload)

    def _open_details(self, item: QListWidgetItem) -> None:
        self._show_details(item)

    def _show_details(self, item: QListWidgetItem) -> None:
        task_id = item.data(Qt.ItemDataRole.UserRole)
        if not task_id:
            return
        task = self._svc.catalog.get_task(task_id)
        esc = html.escape                       # текст задачи может прийти из Hub: только как текст
        lines = [f"<b>{esc(task.title)}</b> (v{task.version}, {task.state.value})",
                 f"Модуль: {esc(task.module)} • База: {esc(task.base_commit[:10])}…",
                 f"Лицензия: {esc(task.license)} • Язык: {esc(task.language)}",
                 f"Цель: {esc(task.objective)}",
                 _t("catalog.criteria") + ":"]
        for c in task.acceptance:
            mark = "•" if c.mandatory else "○"
            line = (f"{mark} {esc(c.criterion_id)}: {esc(c.description)} "
                    f"[{c.verification_method}]")
            if c.test_command:                 # CE-F05: утверждённая команда проверки критерия
                line += f" <code>{esc(c.test_command)}</code>"
            lines.append(line)
        if task.prerequisites:
            lines.append(_t("catalog.dependencies") + ": " +
                         ", ".join(esc(p[:8]) for p in task.prerequisites))
        self._details.setText("<br>".join(lines))
