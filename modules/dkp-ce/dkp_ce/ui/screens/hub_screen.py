# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экран «Community Hub» (ТЗ §3; DEV-002 §1, §4): полный доступ ко всем
функциям Hub через GUI — каталог задач с поиском и фильтрами, обсуждения с
ответами, свои вклады и их история, очередь ревью, модерация жалоб, каталог
навыков с версиями/зависимостями/совместимостью, уведомления о состоянии
вклада, очередь отправки с разрешением конфликтов.

Правила (сценарий приёмки 5, ТЗ §7):
* офлайн-режим не показывает выдуманные сетевые данные;
* мутации ставятся в очередь и отправляются ТОЛЬКО после предпросмотра
  payload и явного подтверждения пользователя;
* чтение (поиск, ленты, история) — напрямую, с повторами при обрыве
  соединения (клиент HubHTTPClient, восстановление соединения);
* индикатор соединения и уведомления опрашиваются вручную/по кнопке.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QFormLayout, QHBoxLayout, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QPushButton,
                               QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t
from dkp_ce.ui.widgets.common import StateView


def _fmt_task_row(t: dict) -> str:
    return (f"{t.get('title', '')} [{t.get('risk_class', '')}] "
            f"({t.get('module', '')}, {t.get('language', '')})")


def _fmt_contribution_row(c: dict) -> str:
    return (f"{c.get('contribution_id', '')[:12]}… — {c.get('state', '')} "
            f"v{c.get('version', 1)}")


def _fmt_notification_row(n: dict) -> str:
    mark = "" if n.get("read") else "● "
    payload = n.get("payload") or {}
    extra = payload.get("state") or payload.get("decision") or ""
    return (f"{mark}{n.get('kind', '')} {n.get('entity_type', '')}:"
            f"{str(n.get('entity_id', ''))[:10]}… {extra}")


class HubScreen(QWidget):
    """Community Hub: все функции через графический интерфейс."""

    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        self._selected_task: dict = {}
        self._selected_contribution: dict = {}

        root = QVBoxLayout(self)
        title = QLabel(_t("hub.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        # -- строка состояния соединения + вход ----------------------------------
        conn_row = QHBoxLayout()
        self._conn_label = QLabel("")
        self._conn_label.setWordWrap(True)
        self._conn_btn = QPushButton(_t("hub.check_connection"))
        self._conn_btn.clicked.connect(self._check_connection)
        self._login_btn = QPushButton(_t("hub.login"))
        self._login_btn.clicked.connect(self._login)
        self._register_btn = QPushButton(_t("hub.register"))
        self._register_btn.clicked.connect(self._register)
        conn_row.addWidget(self._conn_label, 1)
        conn_row.addWidget(self._conn_btn)
        conn_row.addWidget(self._login_btn)
        conn_row.addWidget(self._register_btn)
        root.addLayout(conn_row)

        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_catalog_tab(), _t("hub.tasks"))
        self._tabs.addTab(self._build_discussions_tab(), _t("hub.discussions"))
        self._tabs.addTab(self._build_contributions_tab(), _t("hub.accepted"))
        self._tabs.addTab(self._build_review_tab(), _t("hub.review_queue"))
        self._tabs.addTab(self._build_moderation_tab(), _t("hub.reports"))
        self._tabs.addTab(self._build_skills_tab(), _t("hub.skills_catalog"))
        self._tabs.addTab(self._build_notifications_tab(), _t("hub.notifications"))
        self._tabs.addTab(self._build_outbox_tab(), _t("hub.outbox"))
        root.addWidget(self._tabs, 1)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    # -- построение вкладок -------------------------------------------------------

    def _build_catalog_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        search_row = QHBoxLayout()
        self._task_search = QLineEdit()
        self._task_search.setPlaceholderText(_t("hub.search_hint"))
        self._task_module = QComboBox()
        self._task_module.setEditable(True)
        self._task_module.addItem("")
        for module in ("core", "hub", "ace", "ui", "docs"):
            self._task_module.addItem(module)
        self._task_lang = QComboBox()
        self._task_lang.addItem("")
        for code in ("ru", "en", "he"):
            self._task_lang.addItem(code)
        self._task_risk = QComboBox()
        for risk in ("", "low", "medium", "critical"):
            self._task_risk.addItem(risk or "—")
        search_btn = QPushButton(_t("common.search"))
        search_btn.setObjectName("primary")
        search_btn.clicked.connect(self._search_tasks)
        history_btn = QPushButton(_t("hub.history"))
        history_btn.clicked.connect(self._show_task_history)
        discuss_btn = QPushButton(_t("hub.discussions"))
        discuss_btn.clicked.connect(self._open_task_discussions)
        search_row.addWidget(self._task_search, 2)
        search_row.addWidget(self._task_module, 1)
        search_row.addWidget(self._task_lang, 1)
        search_row.addWidget(self._task_risk, 1)
        search_row.addWidget(search_btn)
        search_row.addWidget(history_btn)
        search_row.addWidget(discuss_btn)
        layout.addLayout(search_row)
        self._task_list = QListWidget()
        self._task_list.itemClicked.connect(self._load_task_details)
        layout.addWidget(self._task_list, 2)
        self._task_details = QTextBrowser()
        self._task_state = StateView(self._task_details)
        layout.addWidget(self._task_state, 2)
        return wrap

    def _build_discussions_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self._disc_task_filter = QLineEdit()
        self._disc_task_filter.setPlaceholderText(_t("hub.filter_by_task"))
        load_btn = QPushButton(_t("common.refresh"))
        load_btn.clicked.connect(self._load_discussions)
        new_post_btn = QPushButton(_t("hub.new_post"))
        new_post_btn.clicked.connect(self._new_post)
        reply_btn = QPushButton(_t("hub.post_reply"))
        reply_btn.clicked.connect(self._reply_to_post)
        report_btn = QPushButton(_t("hub.report_post"))
        report_btn.clicked.connect(
            lambda: self._report_selected_post())
        row.addWidget(self._disc_task_filter, 1)
        row.addWidget(load_btn)
        row.addWidget(new_post_btn)
        row.addWidget(reply_btn)
        row.addWidget(report_btn)
        layout.addLayout(row)
        self._disc_list = QListWidget()
        self._disc_list.itemClicked.connect(self._show_post)
        layout.addWidget(self._disc_list, 1)
        self._disc_details = QTextBrowser()
        layout.addWidget(self._disc_details, 2)
        return wrap

    def _build_contributions_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        mine_btn = QPushButton(_t("hub.my_contributions"))
        mine_btn.clicked.connect(self._load_my_contributions)
        hist_btn = QPushButton(_t("hub.history"))
        hist_btn.clicked.connect(self._show_contribution_history)
        report_btn = QPushButton(_t("hub.report"))
        report_btn.clicked.connect(
            lambda: self._report_contribution_selected())
        row.addWidget(mine_btn)
        row.addWidget(hist_btn)
        row.addWidget(report_btn)
        row.addStretch(1)
        layout.addLayout(row)
        self._contrib_list = QListWidget()
        self._contrib_list.itemClicked.connect(self._load_contribution_details)
        layout.addWidget(self._contrib_list, 1)
        self._contrib_details = QTextBrowser()
        layout.addWidget(self._contrib_details, 2)
        return wrap

    def _build_review_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        queue_btn = QPushButton(_t("hub.review_queue"))
        queue_btn.clicked.connect(self._load_review_queue)
        reviews_btn = QPushButton(_t("hub.reviews_of_selected"))
        reviews_btn.clicked.connect(self._show_contribution_reviews)
        row.addWidget(queue_btn)
        row.addWidget(reviews_btn)
        row.addStretch(1)
        layout.addLayout(row)
        self._review_list = QListWidget()
        self._review_list.itemClicked.connect(self._load_contribution_details)
        layout.addWidget(self._review_list, 1)
        self._review_details = QTextBrowser()
        layout.addWidget(self._review_details, 2)
        decision_row = QHBoxLayout()
        self._review_decision = QComboBox()
        for decision in ("approved", "changes_requested", "rejected"):
            self._review_decision.addItem(decision)
        self._review_reasons = QLineEdit()
        self._review_reasons.setPlaceholderText(_t("hub.review_reasons"))
        submit_btn = QPushButton(_t("hub.submit_review"))
        submit_btn.setObjectName("primary")
        submit_btn.clicked.connect(self._submit_review)
        decision_row.addWidget(self._review_decision)
        decision_row.addWidget(self._review_reasons, 2)
        decision_row.addWidget(submit_btn)
        layout.addLayout(decision_row)
        return wrap

    def _build_moderation_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        open_btn = QPushButton(_t("hub.reports"))
        open_btn.clicked.connect(lambda: self._load_reports("open"))
        resolved_btn = QPushButton(_t("hub.resolved_reports"))
        resolved_btn.clicked.connect(lambda: self._load_reports("resolved"))
        row.addWidget(open_btn)
        row.addWidget(resolved_btn)
        row.addStretch(1)
        layout.addLayout(row)
        self._report_list = QListWidget()
        self._report_list.itemClicked.connect(self._show_report)
        layout.addWidget(self._report_list, 1)
        self._report_details = QTextBrowser()
        layout.addWidget(self._report_details, 2)
        resolve_row = QHBoxLayout()
        self._report_action = QComboBox()
        self._report_action.addItem(_t("hub.action.no_action"), "")
        self._report_action.addItem(_t("hub.action.hide_discussion"), "hide_discussion")
        resolve_btn = QPushButton(_t("hub.resolve"))
        resolve_btn.clicked.connect(self._resolve_report)
        resolve_row.addWidget(self._report_action)
        resolve_row.addWidget(resolve_btn)
        resolve_row.addStretch(1)
        layout.addLayout(resolve_row)
        return wrap

    def _build_skills_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self._skill_search = QLineEdit()
        self._skill_search.setPlaceholderText(_t("hub.search_hint"))
        self._skill_tag = QLineEdit()
        self._skill_tag.setPlaceholderText(_t("hub.filter_by_tag"))
        search_btn = QPushButton(_t("common.search"))
        search_btn.clicked.connect(self._search_hub_skills)
        versions_btn = QPushButton(_t("hub.skill_versions"))
        versions_btn.clicked.connect(self._show_skill_versions)
        import_btn = QPushButton(_t("hub.import_from_hub"))
        import_btn.clicked.connect(self._import_skill_from_hub)
        updates_btn = QPushButton(_t("hub.check_updates"))
        updates_btn.clicked.connect(self._check_skill_updates)
        report_btn = QPushButton(_t("hub.report"))
        report_btn.clicked.connect(self._report_skill_selected)
        row.addWidget(self._skill_search, 2)
        row.addWidget(self._skill_tag, 1)
        row.addWidget(search_btn)
        row.addWidget(versions_btn)
        row.addWidget(import_btn)
        row.addWidget(updates_btn)
        row.addWidget(report_btn)
        layout.addLayout(row)
        self._skill_list = QListWidget()
        self._skill_list.itemClicked.connect(self._show_hub_skill)
        layout.addWidget(self._skill_list, 1)
        self._skill_details = QTextBrowser()
        layout.addWidget(self._skill_details, 2)
        return wrap

    def _build_notifications_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        refresh_btn = QPushButton(_t("common.refresh"))
        refresh_btn.clicked.connect(self._load_notifications)
        mark_btn = QPushButton(_t("hub.mark_read"))
        mark_btn.clicked.connect(self._mark_notification_read)
        mark_all_btn = QPushButton(_t("hub.mark_all_read"))
        mark_all_btn.clicked.connect(self._mark_all_read)
        self._unread_label = QLabel("")
        row.addWidget(refresh_btn)
        row.addWidget(mark_btn)
        row.addWidget(mark_all_btn)
        row.addWidget(self._unread_label, 1)
        layout.addLayout(row)
        self._notif_list = QListWidget()
        layout.addWidget(self._notif_list, 1)
        self._notif_details = QTextBrowser()
        layout.addWidget(self._notif_details, 2)
        return wrap

    def _build_outbox_tab(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        self._outbox = QListWidget()
        self._outbox.itemClicked.connect(self._preview_item)
        layout.addWidget(self._outbox, 1)
        btn_row = QHBoxLayout()
        self._confirm_btn = QPushButton(_t("hub.confirm_send"))
        self._confirm_btn.clicked.connect(self._confirm)
        self._send_btn = QPushButton(_t("hub.send"))
        self._send_btn.setObjectName("primary")
        self._send_btn.clicked.connect(self._send)
        self._keep_local_btn = QPushButton(_t("hub.conflict_keep_local"))
        self._keep_local_btn.clicked.connect(
            lambda: self._resolve_conflict("keep_local"))
        self._use_remote_btn = QPushButton(_t("hub.conflict_use_remote"))
        self._use_remote_btn.clicked.connect(
            lambda: self._resolve_conflict("use_remote"))
        self._skip_btn = QPushButton(_t("hub.conflict_skip"))
        self._skip_btn.clicked.connect(lambda: self._resolve_conflict("skip"))
        btn_row.addWidget(self._confirm_btn)
        btn_row.addWidget(self._send_btn)
        btn_row.addWidget(self._keep_local_btn)
        btn_row.addWidget(self._use_remote_btn)
        btn_row.addWidget(self._skip_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        self._preview = QTextBrowser()
        layout.addWidget(self._preview, 1)
        return wrap

    # -- общий цикл ----------------------------------------------------------------

    def reload(self) -> None:
        self._check_connection(silent=True)
        self._reload_outbox()
        self._refresh_visible_lists()

    def _refresh_visible_lists(self) -> None:
        """Обновить списки активной вкладки (без лишних запросов офлайн)."""
        if not self._svc.ctx.network_enabled:
            return
        index = self._tabs.currentIndex()
        try:
            if index == 0:
                self._search_tasks()
            elif index == 1:
                self._load_discussions()
            elif index == 2:
                self._load_my_contributions()
            elif index == 3:
                self._load_review_queue()
            elif index == 4:
                self._load_reports("open")
            elif index == 5:
                self._search_hub_skills()
            elif index == 6:
                self._load_notifications()
        except Exception:  # noqa: BLE001 — ошибка показана в статусе
            pass

    # -- соединение и вход ------------------------------------------------------------

    def _check_connection(self, silent: bool = False) -> None:
        state = self._svc.sync.connection_state()
        if state.get("available"):
            self._conn_label.setText(
                f"{_t('hub.connected')}: {state.get('hub_version', '')} "
                f"({state.get('status', '')})")
        else:
            self._conn_label.setText(
                f"{_t('hub.disconnected')}: {state.get('reason', '')}")
        if not silent:
            self._status.setText("")

    def _require_connection(self) -> bool:
        if not self._svc.ctx.network_enabled:
            self._status.setText(_t("hub.offline_note"))
            return False
        return True

    def _login(self) -> None:
        if not self._require_connection():
            return
        dialog, form = self._auth_dialog(_t("hub.login"))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        username, password = form
        try:
            hub_url = self._svc.ctx.storage.settings.get("hub_url", "")
            if not hub_url:
                from dkp_ce.adapters.hub_http import HubHTTPClient
                result = HubHTTPClient(hub_url).login(username, password)
            else:
                result = self._svc.ctx.hub.login(username, password)
            token = result.get("access_token", "")
            if not token:
                raise ValueError("Hub не вернул токен")
            self._svc.settings.set_network_enabled(True, hub_url=hub_url,
                                                   hub_token=token)
            self._status.setText(_t("hub.login_ok"))
            self._check_connection(silent=True)
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _register(self) -> None:
        if not self._require_connection():
            return
        dialog, form = self._auth_dialog(_t("hub.register"))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        username, password = form
        try:
            hub_url = self._svc.ctx.storage.settings.get("hub_url", "")
            from dkp_ce.adapters.hub_http import HubHTTPClient
            client = HubHTTPClient(hub_url) if hub_url else self._svc.ctx.hub
            result = client.register(username, password)
            token = result.get("access_token", "")
            if token:
                self._svc.settings.set_network_enabled(True, hub_url=hub_url,
                                                       hub_token=token)
            self._status.setText(_t("hub.register_ok"))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _auth_dialog(self, title: str):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        username = QLineEdit()
        username.setPlaceholderText("3–64: A-Za-z0-9_.-")
        password = QLineEdit()
        password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(_t("hub.username"), username)
        form.addRow(_t("hub.password"), password)
        layout.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        layout.addWidget(btns)
        return dialog, (username.text().strip(), password.text())

    # -- каталог задач ------------------------------------------------------------------

    def _search_tasks(self) -> None:
        if not self._require_connection():
            return
        try:
            result = self._svc.sync.search_tasks(
                q=self._task_search.text().strip(),
                module=self._task_module.currentText().strip(),
                language=self._task_lang.currentText().strip(),
                risk_class="" if self._task_risk.currentIndex() <= 0
                else self._task_risk.currentText())
            self._task_list.clear()
            for task in result.get("tasks", []):
                item = QListWidgetItem(_fmt_task_row(task))
                item.setData(Qt.ItemDataRole.UserRole, task)
                self._task_list.addItem(item)
            total = result.get("total", len(result.get("tasks", [])))
            self._status.setText(f"{_t('hub.tasks')}: {total}")
            if not result.get("tasks"):
                self._task_state.show_empty(_t("common.empty"))
        except Exception as exc:  # noqa: BLE001
            self._task_state.show_error(str(exc))

    def _load_task_details(self, item: QListWidgetItem) -> None:
        task = item.data(Qt.ItemDataRole.UserRole)
        if not task:
            return
        self._selected_task = task
        try:
            self._task_details.setPlainText(
                json.dumps(task, ensure_ascii=False, indent=2))
            self._task_state.show_content()
        except Exception as exc:  # noqa: BLE001
            self._task_state.show_error(str(exc))

    def _show_task_history(self) -> None:
        if not self._selected_task:
            self._status.setText(_t("hub.select_task_first"))
            return
        if not self._require_connection():
            return
        task_id = self._selected_task.get("task_id", "")
        try:
            history = self._svc.ctx.hub.task_history(task_id)
            self._task_details.setPlainText(
                json.dumps(history, ensure_ascii=False, indent=2))
            self._task_state.show_content()
        except Exception as exc:  # noqa: BLE001
            self._task_state.show_error(str(exc))

    def _open_task_discussions(self) -> None:
        if not self._selected_task:
            self._status.setText(_t("hub.select_task_first"))
            return
        self._disc_task_filter.setText(self._selected_task.get("task_id", ""))
        self._tabs.setCurrentIndex(1)
        self._load_discussions()

    # -- обсуждения -----------------------------------------------------------------------

    def _load_discussions(self) -> None:
        if not self._require_connection():
            return
        try:
            task_id = self._disc_task_filter.text().strip() or None
            result = self._svc.ctx.hub.list_discussions(task_id=task_id)
            self._disc_list.clear()
            for post in result.get("posts", []):
                indent = "    " if post.get("parent_id") else ""
                item = QListWidgetItem(
                    f"{indent}{str(post.get('post_id', ''))[:10]}… "
                    f"{(post.get('body') or '')[:60]}")
                item.setData(Qt.ItemDataRole.UserRole, post)
                self._disc_list.addItem(item)
            self._status.setText(f"{_t('hub.discussions')}: "
                                 f"{result.get('total', 0)}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _show_post(self, item: QListWidgetItem) -> None:
        post = item.data(Qt.ItemDataRole.UserRole)
        if not post:
            return
        self._selected_post = post
        self._disc_details.setPlainText(
            json.dumps(post, ensure_ascii=False, indent=2))

    def _new_post(self) -> None:
        if not self._require_connection():
            return
        task_id = self._disc_task_filter.text().strip()
        if not task_id:
            self._status.setText(_t("hub.filter_by_task"))
            return
        body, ok = QInputDialog.getMultiLineText(self, _t("hub.new_post"),
                                                 _t("hub.post_body"), "")
        if not ok or not body.strip():
            return
        payload = {"task_id": task_id, "body": body.strip()[:8000]}
        self._enqueue_mutation("post_discussion", payload)

    def _reply_to_post(self) -> None:
        post = getattr(self, "_selected_post", None)
        if not post:
            self._status.setText(_t("hub.select_post_first"))
            return
        body, ok = QInputDialog.getMultiLineText(self, _t("hub.post_reply"),
                                                 _t("hub.post_body"), "")
        if not ok or not body.strip():
            return
        payload = {"task_id": post.get("task_id") or "",
                   "contribution_id": post.get("contribution_id") or "",
                   "parent_id": post.get("post_id"),
                   "body": body.strip()[:8000]}
        self._enqueue_mutation("post_discussion", payload)

    # -- вклады -----------------------------------------------------------------------------

    def _load_my_contributions(self) -> None:
        if not self._require_connection():
            return
        try:
            result = self._svc.ctx.hub.list_contributions(mine=True,
                                                          page_size=50)
            self._contrib_list.clear()
            for contrib in result.get("contributions", []):
                item = QListWidgetItem(_fmt_contribution_row(contrib))
                item.setData(Qt.ItemDataRole.UserRole, contrib)
                self._contrib_list.addItem(item)
            self._status.setText(f"{_t('hub.my_contributions')}: "
                                 f"{result.get('total', 0)}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _load_contribution_details(self, item: QListWidgetItem) -> None:
        contrib = item.data(Qt.ItemDataRole.UserRole)
        if not contrib:
            return
        self._selected_contribution = contrib
        details = json.dumps(contrib, ensure_ascii=False, indent=2)
        self._contrib_details.setPlainText(details)
        self._review_details.setPlainText(details)

    def _show_contribution_history(self) -> None:
        if not self._selected_contribution:
            self._status.setText(_t("hub.select_contribution_first"))
            return
        if not self._require_connection():
            return
        try:
            history = self._svc.ctx.hub.contribution_history(
                self._selected_contribution.get("contribution_id", ""))
            self._contrib_details.setPlainText(
                json.dumps(history, ensure_ascii=False, indent=2))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _show_contribution_reviews(self) -> None:
        if not self._selected_contribution:
            self._status.setText(_t("hub.select_contribution_first"))
            return
        if not self._require_connection():
            return
        try:
            reviews = self._svc.ctx.hub.list_reviews(
                self._selected_contribution.get("contribution_id", ""))
            self._review_details.setPlainText(
                json.dumps(reviews, ensure_ascii=False, indent=2))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    # -- коллективное ревью -------------------------------------------------------------------

    def _load_review_queue(self) -> None:
        if not self._require_connection():
            return
        try:
            result = self._svc.ctx.hub.list_contributions(state="submitted",
                                                          page_size=50)
            self._review_list.clear()
            for contrib in result.get("contributions", []):
                item = QListWidgetItem(_fmt_contribution_row(contrib))
                item.setData(Qt.ItemDataRole.UserRole, contrib)
                self._review_list.addItem(item)
            self._status.setText(f"{_t('hub.review_queue')}: "
                                 f"{result.get('total', 0)}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _submit_review(self) -> None:
        if not self._require_connection():
            return
        contrib = self._selected_contribution
        if not contrib:
            self._status.setText(_t("hub.select_contribution_first"))
            return
        reasons = self._review_reasons.text().strip()
        if len(reasons) < 5:
            self._status.setText(_t("hub.review_reasons"))
            return
        payload = {"contribution_id": contrib.get("contribution_id", ""),
                   "decision": self._review_decision.currentText(),
                   "reasons": reasons[:5000],
                   "artifact_digest": contrib.get("artifact_hash", "")}
        self._enqueue_mutation("submit_review", payload)

    # -- жалобы и модерация -------------------------------------------------------------------

    def _report_selected(self, target_type: str, target_id: str) -> None:
        if not self._require_connection():
            return
        reason, ok = QInputDialog.getMultiLineText(self, _t("hub.report"),
                                                    _t("common.reason"), "")
        if not ok or len(reason.strip()) < 5:
            return
        payload = {"target_type": target_type, "target_id": target_id,
                   "reason": reason.strip()[:4000]}
        self._enqueue_mutation("submit_report", payload)

    def _report_selected_post(self) -> None:
        post = getattr(self, "_selected_post", None)
        if not post:
            self._status.setText(_t("hub.select_post_first"))
            return
        self._report_selected("discussion", post.get("post_id", ""))

    def _report_contribution_selected(self) -> None:
        contrib = self._selected_contribution
        if not contrib:
            self._status.setText(_t("hub.select_contribution_first"))
            return
        self._report_selected("contribution", contrib.get("contribution_id", ""))

    def _report_skill_selected(self) -> None:
        skill = getattr(self, "_selected_hub_skill", None)
        if not skill:
            self._status.setText(_t("hub.select_skill_first"))
            return
        self._report_selected("skill", skill.get("skill_id", ""))

    def _load_reports(self, status: str) -> None:
        if not self._require_connection():
            return
        try:
            result = self._svc.ctx.hub.list_reports(status=status)
            self._report_list.clear()
            for report in result.get("reports", []):
                item = QListWidgetItem(
                    f"{report.get('report_id', '')[:10]}… "
                    f"[{report.get('target_type', '')}] "
                    f"{report.get('reason', '')[:40]} ({report.get('status', '')})")
                item.setData(Qt.ItemDataRole.UserRole, report)
                self._report_list.addItem(item)
            self._status.setText(f"{_t('hub.reports')}: {result.get('total', 0)}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _show_report(self, item: QListWidgetItem) -> None:
        report = item.data(Qt.ItemDataRole.UserRole)
        if not report:
            return
        self._selected_report = report
        self._report_details.setPlainText(
            json.dumps(report, ensure_ascii=False, indent=2))

    def _resolve_report(self) -> None:
        report = getattr(self, "_selected_report", None)
        if not report:
            self._status.setText(_t("hub.select_report_first"))
            return
        if not self._require_connection():
            return
        resolution, ok = QInputDialog.getMultiLineText(
            self, _t("hub.resolve"), _t("hub.resolution"), "")
        if not ok or not resolution.strip():
            return
        try:
            self._svc.ctx.hub.resolve_report(
                report.get("report_id", ""), resolution.strip()[:4000],
                action=self._report_action.currentData() or "")
            self._load_reports("open")
            self._status.setText(_t("hub.resolved_ok"))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    # -- каталог навыков Hub ---------------------------------------------------------------------

    def _search_hub_skills(self) -> None:
        if not self._require_connection():
            return
        try:
            result = self._svc.ctx.hub.search_skills(
                q=self._skill_search.text().strip(),
                tag=self._skill_tag.text().strip())
            self._skill_list.clear()
            for skill in result.get("skills", []):
                tags = ", ".join(skill.get("tags", []))
                item = QListWidgetItem(
                    f"{skill.get('name', '')} v{skill.get('version', 1)} "
                    f"[{skill.get('state', '')}] {tags}")
                item.setData(Qt.ItemDataRole.UserRole, skill)
                self._skill_list.addItem(item)
            self._status.setText(f"{_t('hub.skills_catalog')}: "
                                 f"{result.get('total', 0)}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _show_hub_skill(self, item: QListWidgetItem) -> None:
        skill = item.data(Qt.ItemDataRole.UserRole)
        if not skill:
            return
        self._selected_hub_skill = skill
        self._skill_details.setPlainText(
            json.dumps(skill, ensure_ascii=False, indent=2))

    def _show_skill_versions(self) -> None:
        skill = getattr(self, "_selected_hub_skill", None)
        if not skill:
            self._status.setText(_t("hub.select_skill_first"))
            return
        if not self._require_connection():
            return
        try:
            versions = self._svc.ctx.hub.skill_versions(
                skill.get("skill_id", ""))
            self._skill_details.setPlainText(
                json.dumps(versions, ensure_ascii=False, indent=2))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _import_skill_from_hub(self) -> None:
        skill = getattr(self, "_selected_hub_skill", None)
        if not skill:
            self._status.setText(_t("hub.select_skill_first"))
            return
        # DKP OS (CE-F21): the source confirmation is a separate explicit checkbox — the plain "Yes" only agrees
        # to import; reviewer_verified=True only when the user ticked that the source was checked
        from PySide6.QtWidgets import QCheckBox
        box = QMessageBox(QMessageBox.Icon.Question, _t("hub.import_from_hub"),
                          _t("hub.import_confirm", name=skill.get("name", ""), version=skill.get("version", 1)),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        source_ok = QCheckBox(_t("hub.import_source_verified"))
        box.setCheckBox(source_ok)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        if not source_ok.isChecked():
            self._status.setText(_t("hub.import_source_not_confirmed"))
            return
        try:
            imported = self._svc.skills.import_from_hub(
                skill.get("skill_id", ""), reviewer_verified=True)
            self._status.setText(
                f"{_t('skills.import')}: {imported.name} v{imported.version}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _check_skill_updates(self) -> None:
        if not self._require_connection():
            return
        try:
            updates = self._svc.skills.check_hub_updates()
            if not updates:
                self._status.setText(_t("hub.no_updates"))
                return
            names = ", ".join(f"{u['name']} v{u['local_version']}→"
                              f"v{u['hub_version']}" for u in updates)
            self._status.setText(f"{_t('hub.updates_found')}: {names}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    # -- уведомления о состоянии вклада ------------------------------------------------------------

    def _load_notifications(self) -> None:
        if not self._require_connection():
            return
        try:
            result = self._svc.sync.pull_notifications()
            self._notif_list.clear()
            for notification in result.get("notifications", []):
                item = QListWidgetItem(_fmt_notification_row(notification))
                item.setData(Qt.ItemDataRole.UserRole, notification)
                self._notif_list.addItem(item)
            unread = result.get("unread", 0)
            self._unread_label.setText(
                f"{_t('hub.unread')}: {unread}")
            self._status.setText(f"{_t('hub.notifications')}: "
                                 f"{result.get('total', 0)}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _show_notification(self, notification: dict) -> None:
        self._notif_details.setPlainText(
            json.dumps(notification, ensure_ascii=False, indent=2))

    def _mark_notification_read(self) -> None:
        item = self._notif_list.currentItem()
        if item is None:
            return
        notification = item.data(Qt.ItemDataRole.UserRole)
        if not notification:
            return
        self._show_notification(notification)
        if notification.get("read"):
            return
        try:
            self._svc.sync.mark_notifications_read(
                [notification.get("notification_id", "")])
            self._load_notifications()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _mark_all_read(self) -> None:
        try:
            self._svc.sync.mark_notifications_read(read_all=True)
            self._load_notifications()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    # -- очередь отправки (outbox): мутации → предпросмотр → подтверждение → отправка ----------

    def _enqueue_mutation(self, operation: str, payload: dict) -> None:
        try:
            item = self._svc.sync.enqueue(operation, payload)
            self._status.setText(f"{_t('hub.outbox')}: "
                                 f"{item['item_id'][:8]}… ({item['state']})")
            self._reload_outbox()
            self._tabs.setCurrentIndex(7)
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _reload_outbox(self) -> None:
        # сохранить выделение через перезагрузку списка (подтверждение и
        # отправка — отдельные действия пользователя)
        selected_id = None
        current = self._outbox.currentItem()
        if current is not None:
            selected_id = current.data(Qt.ItemDataRole.UserRole)
        self._outbox.clear()
        items = self._svc.sync.pending()
        restored_row = -1
        for item in items:
            label = (f"{item['operation']} — {item['state']}"
                     f" (attempts: {item['attempts']})")
            list_item = QListWidgetItem(label)
            list_item.setData(Qt.ItemDataRole.UserRole, item["item_id"])
            self._outbox.addItem(list_item)
            if selected_id and item["item_id"] == selected_id:
                restored_row = self._outbox.count() - 1
        if not items:
            self._outbox.addItem("— " + _t("common.empty") + " —")
        if restored_row >= 0:
            self._outbox.setCurrentRow(restored_row)
            self._preview_item(self._outbox.currentItem())
            return
        self._confirm_btn.setEnabled(False)
        self._send_btn.setEnabled(False)

    def _preview_item(self, item: QListWidgetItem) -> None:
        item_id = item.data(Qt.ItemDataRole.UserRole)
        if not item_id:
            return
        try:
            preview = self._svc.sync.preview(item_id)
            self._preview.setPlainText(json.dumps(preview, ensure_ascii=False,
                                                  indent=2))
            # подтверждение доступно для pending, отправка — для confirmed
            item_state = self._svc.ctx.storage.outbox.get(item_id)["state"]
            self._confirm_btn.setEnabled(item_state == "pending")
            self._send_btn.setEnabled(item_state in ("confirmed", "failed"))
            self._status.setText("")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _confirm(self) -> None:
        item = self._outbox.currentItem()
        if item is None:
            return
        item_id = item.data(Qt.ItemDataRole.UserRole)
        if not item_id:
            return
        try:
            self._svc.sync.confirm_item(item_id)
            self._reload_outbox()
            self._status.setText(_t("hub.confirm_send") + " — OK")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _send(self) -> None:
        item = self._outbox.currentItem()
        if item is None:
            return
        item_id = item.data(Qt.ItemDataRole.UserRole)
        if not item_id:
            return
        try:
            result = self._svc.sync.send_confirmed(item_id)
            if result["state"] == "done":
                self._status.setText("Отправлено (идемпотентно)")
            elif result["state"] == "conflict":
                self._status.setText(_t("hub.conflict"))
            else:
                self._status.setText(f"Ошибка отправки: {result['last_error']}")
            self._reload_outbox()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _resolve_conflict(self, resolution: str) -> None:
        item = self._outbox.currentItem()
        if item is None:
            return
        item_id = item.data(Qt.ItemDataRole.UserRole)
        if not item_id:
            return
        try:
            self._svc.sync.resolve_conflict(item_id, resolution)
            self._reload_outbox()
            self._status.setText(_t("hub.conflict_resolved"))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
