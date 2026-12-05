# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экран «Ревью» (ТЗ §3): точный diff, provenance, результаты тестов, лицензии,
замечания, решение ревьюера; доработка и повторная проверка; самопроверка
запрещена; критические изменения — два независимых ревью."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                               QLabel, QListWidget, QListWidgetItem, QPlainTextEdit,
                               QPushButton, QTextBrowser, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t
from dkp_ce.ui.widgets.common import StateView


class ReviewScreen(QWidget):
    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        root = QVBoxLayout(self)
        title = QLabel(_t("review.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        self._list = QListWidget()
        self._list.itemClicked.connect(self._load)
        root.addWidget(self._list, 1)

        self._view = QTextBrowser()
        self._view.setOpenExternalLinks(False)
        self._state = StateView(self._view)
        root.addWidget(self._state, 2)

        actions = QHBoxLayout()
        self._decide_btn = QPushButton(_t("review.decision"))
        self._decide_btn.setObjectName("primary")
        self._decide_btn.clicked.connect(self._decide)
        self._rework_btn = QPushButton(_t("review.changes"))
        self._rework_btn.clicked.connect(self._rework)
        actions.addWidget(self._decide_btn)
        actions.addWidget(self._rework_btn)
        actions.addStretch(1)
        root.addLayout(actions)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    def reload(self, contribution_id: str | None = None) -> None:
        self._list.clear()
        for contrib in self._svc.ctx.storage.contributions.list_contributions():
            if contrib.state in ("submitted", "needs_changes", "reviewed"):
                task = self._svc.ctx.storage.tasks.get_task(contrib.task_id)
                item = QListWidgetItem(
                    f"{task.title if task else contrib.task_id} [{contrib.state}]")
                item.setData(Qt.ItemDataRole.UserRole, contrib.contribution_id)
                self._list.addItem(item)
        if self._list.count() == 0:
            self._state.show_empty("Нет вкладов на ревью")
            self._decide_btn.setEnabled(False)
            self._rework_btn.setEnabled(False)
            return
        self._list.setCurrentRow(0)
        self._load(self._list.currentItem())

    def _load(self, item) -> None:
        if item is None:
            return
        self._contrib_id = item.data(Qt.ItemDataRole.UserRole)
        contrib = self._svc.ctx.storage.contributions.get_contribution(self._contrib_id)
        task = self._svc.ctx.storage.tasks.get_task(contrib.task_id)
        reviews = self._svc.review.list_reviews(self._contrib_id)
        lines = [f"<b>{task.title if task else ''}</b> — {contrib.state}",
                 f"{_t('review.license')}: {task.license if task else 'AGPL-3.0-or-later'}",
                 f"artifact: {contrib.artifact_hash[:16]}…",
                 f"{_t('review.provenance')}: "
                 + (", ".join(f"{p.provider}/{p.model}"
                              for p in contrib.model_provenance) or "без ИИ"),
                 f"AI-assisted: {'да' if any('ai' in r.value for r in contrib.roles) else 'нет'}",
                 ""]
        evidence_ok = [e for e in contrib.test_evidence if e.passing]
        lines.append(f"{_t('review.test_results')}: "
                      f"{len(evidence_ok)}/{len(task.mandatory_criteria) if task else '?'} "
                      f"проверено")
        for e in contrib.test_evidence:
            lines.append(f"  {e.criterion_id}: {e.status.value} ({e.verified_by})")
        lines.append("")
        lines.append(f"{_t('review.notes')} ({len(reviews)}):")
        for r in reviews:
            lines.append(f"  {r.reviewer_id[:12]}… → {r.decision.value}: {r.reasons[:200]}")
        if task and task.risk_class.value == "critical":
            approved = [r for r in reviews if r.decision.value == "approved"]
            lines.append("")
            lines.append(_t("review.second_needed") +
                         f" ({len(approved)}/2)")
        self._view.setPlainText("\n".join(l.replace("<b>", "").replace("</b>", "")
                                           for l in lines))
        self._state.show_content()
        # diff — через сервис (тот же, что видит вклад)
        try:
            diff = self._svc.workspace.diff(self._contrib_id)
            if diff["patch_text"]:
                self._view.append("\n--- " + _t("review.diff") + " ---")
                self._view.append(diff["patch_text"][:8000])
        except Exception:  # noqa: BLE001 — без worktree diff недоступен
            pass
        self._decide_btn.setEnabled(contrib.state in ("submitted", "needs_changes"))
        self._rework_btn.setEnabled(contrib.state == "needs_changes")

    def _decide(self) -> None:
        """Решение независимого ревьюера через диалог (самопроверка запрещена)."""
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("review.decision"))
        layout = QVBoxLayout(dialog)
        reviewer = QComboBox()
        reviewer.addItems(["reviewer-1 (локальный)", "reviewer-2 (локательный)"])
        decision = QComboBox()
        decision.addItem(_t("review.approve"), "approved")
        decision.addItem(_t("review.changes"), "changes_requested")
        decision.addItem(_t("review.reject"), "rejected")
        reasons = QPlainTextEdit()
        reasons.setPlaceholderText(_t("common.reason") + " (обязательно, проверяемое)")
        layout.addWidget(reviewer)
        layout.addWidget(decision)
        layout.addWidget(reasons)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self._svc.review.record_review(
                self._contrib_id, reviewer.currentText().split()[0],
                decision.currentData(), reasons.toPlainText().strip())
            self._status.setText("Решение записано")
            self._load(self._list.currentItem())
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if "self_review" in msg or "самопроверка" in msg.lower():
                self._status.setText(_t("review.selfreview"))
            elif "SECOND_REVIEW" in msg:
                self._status.setText(_t("review.second_needed"))
            else:
                self._status.setText(f"{_t('common.error')}: {exc}")

    def _rework(self) -> None:
        try:
            self._svc.review.rework(self._contrib_id)
            self._status.setText("Вклад возвращён в песочницу для доработки")
            self._load(self._list.currentItem())
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
