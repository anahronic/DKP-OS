# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экран «Главная» (ТЗ §3): режим offline/online, доступность ACE и песочницы,
локальные черновики, поиск задач, настройки приватности; community выключено
по умолчанию. Все переключатели выполняют реальное действие."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t
from dkp_ce.ui.widgets.common import StateView


class HomeScreen(QWidget):
    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        root = QVBoxLayout(self)
        title = QLabel(_t("nav.home"))
        title.setObjectName("h1")
        root.addWidget(title)

        # Статусы
        status = QFrame()
        status.setFrameShape(QFrame.Shape.StyledPanel)
        sl = QHBoxLayout(status)
        self._net_label = QLabel()
        self._ace_label = QLabel()
        self._sandbox_label = QLabel()
        self._policy_label = QLabel()
        for w in (self._net_label, self._ace_label, self._sandbox_label,
                  self._policy_label):
            w.setWordWrap(True)
            sl.addWidget(w, 1)
        root.addWidget(status)

        # Community и сеть — явные действия пользователя
        self._community_cb = QCheckBox(_t("home.enable_community"))
        self._community_cb.toggled.connect(self._toggle_community)
        root.addWidget(self._community_cb)

        # Поиск задач
        search_row = QHBoxLayout()
        self._search = QLineEdit()
        self._search.setPlaceholderText(_t("home.task_search"))
        self._search_btn = QPushButton(_t("common.search"))
        self._search_btn.setObjectName("primary")
        self._search_btn.clicked.connect(self._search_tasks)
        search_row.addWidget(self._search, 1)
        search_row.addWidget(self._search_btn)
        root.addLayout(search_row)

        # Результаты поиска
        self._results = QListWidget()
        self._results.itemDoubleClicked.connect(self._open_task)
        self._state = StateView(self._results)
        root.addWidget(self._state, 1)

        # Локальные черновики
        drafts_title = QLabel(_t("home.drafts"))
        drafts_title.setObjectName("h2")
        root.addWidget(drafts_title)
        self._drafts = QListWidget()
        self._drafts.itemDoubleClicked.connect(self._open_draft)
        root.addWidget(self._drafts, 1)

        refresh = QPushButton(_t("common.refresh"))
        refresh.clicked.connect(self.reload)
        root.addWidget(refresh)

    # -- действия ------------------------------------------------------------

    def reload(self) -> None:
        ctx = self._svc.ctx
        self._net_label.setText(_t("home.online") if ctx.network_enabled
                                else _t("home.offline"))
        caps = ctx.ace.capabilities()
        if caps.get("available"):
            self._ace_label.setText(_t("home.ace.available"))
        else:
            self._ace_label.setText(_t("home.ace.unavailable",
                                       reason=caps.get("message", "не настроен")))
        if ctx.sandbox.available():
            backend = ctx.sandbox.backend
            self._sandbox_label.setText(f"Песочница: {backend.backend_name()}")
        else:
            self._sandbox_label.setText(_t("home.sandbox.unavailable",
                                           reason=ctx.sandbox.unavailable_reason()))
        self._policy_label.setText(_t("home.policy.version",
                                      version=ctx.policy.version))
        self._community_cb.blockSignals(True)
        self._community_cb.setChecked(ctx.community_enabled)
        self._community_cb.blockSignals(False)
        # черновики (вклады в ранних состояниях)
        self._drafts.clear()
        for contrib in self._svc.ctx.storage.contributions.list_contributions():
            if contrib.state in ("draft", "spec_approved", "sandbox", "needs_changes"):
                task = ctx.storage.tasks.get_task(contrib.task_id)
                label = (task.title if task else contrib.task_id) + f" [{contrib.state}]"
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, contrib.contribution_id)
                self._drafts.addItem(item)
        if self._drafts.count() == 0:
            self._drafts.addItem(_t("common.empty"))

    def _toggle_community(self, checked: bool) -> None:
        self._svc.settings.set_community_enabled(checked)
        self.reload()

    def _search_tasks(self) -> None:
        query = self._search.text().strip()
        if not query:
            self._state.show_empty(_t("catalog.no_tasks"))
            return
        self._state.show_loading()
        try:
            tasks = self._svc.catalog.list_tasks({"query": query, "state": "any"})
            self._results.clear()
            for task in tasks:
                item = QListWidgetItem(f"{task.title} [{task.module}] "
                                       f"({task.estimated_minutes} мин)")
                item.setData(Qt.ItemDataRole.UserRole, task.task_id)
                self._results.addItem(item)
            self._state.show_content() if tasks else self._state.show_empty(
                _t("catalog.no_tasks"))
        except Exception as exc:  # noqa: BLE001
            self._state.show_error(str(exc))

    def _open_task(self, item: QListWidgetItem) -> None:
        task_id = item.data(Qt.ItemDataRole.UserRole)
        if task_id:
            self._navigate("catalog", task_id=task_id)

    def _open_draft(self, item: QListWidgetItem) -> None:
        contribution_id = item.data(Qt.ItemDataRole.UserRole)
        if contribution_id:
            self._navigate("workspace", contribution_id=contribution_id)
