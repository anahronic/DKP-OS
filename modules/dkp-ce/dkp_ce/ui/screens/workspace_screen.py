# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экран «Рабочее пространство» (ТЗ §3): критерии и CP, выбор помощи, чат-запрос
ACE только по действию человека, редактор спеки и diff, запуск тестов в
разрешённой песочнице, прогресс, отмена, ошибки, история, ручное доказательство,
импорт патча. Без ACE всё ручное остаётся рабочим."""
from __future__ import annotations

import json

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QPushButton, QPlainTextEdit,
                               QTextBrowser, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t
from dkp_ce.ui.widgets.async_runner import AsyncRunner, OperationCancelled
from dkp_ce.ui.widgets.common import CPPanel, StateView


class WorkspaceScreen(QWidget):
    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        self._contrib_id: str | None = None
        # в DKP OS — общий планировщик задач хоста (S-25 §9), в автономном CE — пул потоков экрана
        self._runner = AsyncRunner(self, executor=getattr(getattr(services, "ctx", None), "background", None))

        root = QVBoxLayout(self)
        title = QLabel(_t("ws.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        top = QHBoxLayout()
        self._selector = QListWidget()
        self._selector.setMaximumWidth(320)
        self._selector.itemClicked.connect(self._select)
        top.addWidget(self._selector, 1)
        self._cp_panel = CPPanel()
        top.addWidget(self._cp_panel, 2)
        root.addLayout(top)

        actions = QHBoxLayout()
        self._repo_btn = QPushButton(_t("ws.repo.select"))
        self._repo_btn.clicked.connect(self._select_repo)
        self._sandbox_btn = QPushButton(_t("ws.enter_sandbox"))
        self._sandbox_btn.setObjectName("primary")
        self._sandbox_btn.clicked.connect(self._enter_sandbox)
        self._tests_btn = QPushButton(_t("ws.run_tests"))
        self._tests_btn.clicked.connect(self._run_tests)
        self._cancel_btn = QPushButton(_t("ws.cancel"))
        self._cancel_btn.setEnabled(False)
        self._cancel_btn.clicked.connect(self._cancel)
        self._diff_btn = QPushButton(_t("ws.diff"))
        self._diff_btn.clicked.connect(self._show_diff)
        self._patch_btn = QPushButton(_t("ws.patch.import"))
        self._patch_btn.clicked.connect(self._import_patch)
        self._help_btn = QPushButton(_t("ws.ace.request"))
        self._help_btn.clicked.connect(self._request_help)
        self._manual_btn = QPushButton(_t("ws.manual_evidence"))
        self._manual_btn.clicked.connect(self._manual_evidence)
        self._submit_btn = QPushButton(_t("review.submit"))
        self._submit_btn.clicked.connect(self._submit_for_review)
        for b in (self._repo_btn, self._sandbox_btn, self._tests_btn,
                  self._cancel_btn, self._diff_btn, self._patch_btn,
                  self._help_btn, self._manual_btn, self._submit_btn):
            actions.addWidget(b)
        root.addLayout(actions)

        self._view = QTextBrowser()
        self._view.setOpenExternalLinks(False)
        self._state = StateView(self._view)
        root.addWidget(self._state, 2)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    # -- выбор вклада ---------------------------------------------------------

    def reload(self, contribution_id: str | None = None) -> None:
        self._selector.clear()
        contribs = self._svc.ctx.storage.contributions.list_contributions()
        for contrib in contribs:
            task = self._svc.ctx.storage.tasks.get_task(contrib.task_id)
            label = (task.title if task else contrib.task_id) + f" [{contrib.state}]"
            from PySide6.QtWidgets import QListWidgetItem
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, contrib.contribution_id)
            self._selector.addItem(item)
        if not contribs:
            self._state.show_empty("Нет вкладов — начните с «Мастера идеи»")
            return
        target = contribution_id or self._contrib_id
        if target:
            for i in range(self._selector.count()):
                if self._selector.item(i).data(Qt.ItemDataRole.UserRole) == target:
                    self._selector.setCurrentRow(i)
                    break
        if self._selector.currentItem() is None:
            self._selector.setCurrentRow(0)
        self._select(self._selector.currentItem())

    def _select(self, item) -> None:
        if item is None:
            self._state.show_empty()
            return
        self._contrib_id = item.data(Qt.ItemDataRole.UserRole)
        self._refresh()

    def _refresh(self) -> None:
        if not self._contrib_id:
            return
        contrib = self._svc.ctx.storage.contributions.get_contribution(self._contrib_id)
        if contrib is None:
            self._state.show_error("Вклад не найден")
            return
        cp = self._svc.workspace.cp(self._contrib_id)
        self._cp_panel.update_cp(cp)
        lines = [f"<b>{_t('common.state')}:</b> {contrib.state} "
                 f"(v{contrib.version})",
                 f"<b>artifact:</b> {contrib.artifact_hash[:16]}…",
                 ""]
        if contrib.state == "draft":
            lines.append("1) Утвердите спецификацию кнопкой ниже")
            approve = QPushButton(_t("idea.spec.approve"))
            self._approve_btn = approve
            approve.clicked.connect(self._approve_spec)
        lines.append(f"<b>{_t('ws.spec.edit')}:</b>")
        spec = contrib.artifact.get("spec", {})
        lines.append("<pre>" + json.dumps(spec, ensure_ascii=False, indent=2)[:4000]
                     + "</pre>")
        history = contrib.artifact.get("worktree")
        if history:
            lines.append(f"<b>{_t('ws.history')}:</b> worktree {history['branch']} "
                         f"от {history['base_commit'][:10]}…")
        self._view.setPlainText("\n".join(l.replace("<b>", "").replace("</b>", "")
                                           .replace("<pre>", "").replace("</pre>", "")
                                           for l in lines))
        self._state.show_content()
        # доступность кнопок по состоянию
        self._sandbox_btn.setEnabled(contrib.state in ("spec_approved", "needs_changes"))
        self._tests_btn.setEnabled(contrib.state == "sandbox" and
                                   self._svc.ctx.sandbox.available())
        if contrib.state == "sandbox" and not self._svc.ctx.sandbox.available():
            self._status.setText(_t("ws.tests.unavailable",
                                    reason=self._svc.ctx.sandbox.unavailable_reason()))
        self._diff_btn.setEnabled(contrib.state in ("sandbox", "tested", "submitted",
                                                    "needs_changes", "reviewed"))
        self._submit_btn.setEnabled(contrib.state == "tested")

    # -- действия ---------------------------------------------------------------

    def _approve_spec(self) -> None:
        try:
            self._svc.workspace.approve_spec(self._contrib_id)
            self._refresh()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _select_repo(self) -> None:
        path = QFileDialog.getExistingDirectory(self, _t("ws.repo.select"))
        if path:
            self._svc.ctx.host_repos["default"] = path
            self._status.setText(f"{_t('ws.repo.select')}: {path}")

    def _enter_sandbox(self) -> None:
        repo = self._svc.ctx.host_repos.get("default")
        if not repo:
            self._status.setText("Сначала выберите локальный репозиторий")
            return
        try:
            info = self._svc.workspace.enter_sandbox(self._contrib_id, repo_path=repo)
            self._status.setText(f"Worktree: {info['worktree']['path']}")
            self._refresh()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _run_tests(self) -> None:
        """Тесты в песочнице: в фоне, с отменой (сценарий приёмки 3)."""
        if not self._svc.ctx.sandbox.available():
            self._status.setText(_t("ws.tests.unavailable",
                                    reason=self._svc.ctx.sandbox.unavailable_reason()))
            return
        self._tests_btn.setEnabled(False)
        self._cancel_btn.setEnabled(True)
        contrib_id = self._contrib_id

        def _work(token):
            def _cancelled() -> bool:
                return token.cancelled
            return self._svc.workspace.run_tests(contrib_id, cancel_check=_cancelled)

        def _done(result):
            self._cancel_btn.setEnabled(False)
            report = result["report"]
            notes = []
            if report.get("verified_criteria"):
                notes.append(_t("ws.tests.verified", ids=", ".join(report["verified_criteria"])))
            elif report.get("diagnostic"):
                notes.append(_t("ws.tests.diagnostic"))
            if report.get("criteria_without_command"):
                notes.append(_t("ws.tests.no_command",
                                ids=", ".join(report["criteria_without_command"])))
            self._status.setText(" • ".join(
                [f"Тесты: {report['status']} ({report.get('backend', '')})"] + notes))
            self._refresh()

        def _fail(code, message):
            self._cancel_btn.setEnabled(False)
            self._tests_btn.setEnabled(True)
            self._status.setText(f"{_t('common.error')} [{code}]: {message}")

        self._runner.run("tests", _work, _done, on_fail=_fail)

    def _cancel(self) -> None:
        if self._runner.cancel("tests"):
            self._status.setText(_t("common.cancel") + "…")

    def _show_diff(self) -> None:
        try:
            diff = self._svc.workspace.diff(self._contrib_id)
            self._view.setPlainText(diff["patch_text"] or "(пусто)")
            self._state.show_content()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _import_patch(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("ws.patch.import"),
                                               "", "Patch (*.patch *.diff);;All (*)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                patch_text = fh.read()
            result = self._svc.workspace.apply_patch_text(self._contrib_id, patch_text)
            stale = result.get("stale_criteria") or []
            msg = f"Патч применён ({result['artifact_hash'][:12]}…)"
            if stale:
                msg += f"; {_t('ws.evidence.stale')}: {', '.join(stale)}"
            self._status.setText(msg)
            self._refresh()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _request_help(self) -> None:
        """Запрос помощи ACE — только по действию человека; выбор режима."""
        modes = self._svc.help.available_modes()
        names = [m["description"] for m in modes]
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("idea.help_mode"))
        layout = QVBoxLayout(dialog)
        label = QLabel(_t("idea.help_mode") + ":")
        combo = QComboBox()
        combo.addItems(names)
        layout.addWidget(label)
        layout.addWidget(combo)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        mode = modes[combo.currentIndex()]["mode"]
        try:
            result = self._svc.help.request_help(self._contrib_id, None, mode)
            if result.get("ace_available"):
                self._status.setText(_t("ws.ace.waiting"))
                self._poll_help(result["job_id"])
            else:
                plan = "\n".join("• " + step for step in result.get("manual_plan", []))
                self._view.setPlainText(f"{result.get('message', '')}\n\n{plan}")
                self._state.show_content()
                self._status.setText("ACE недоступен — показан ручной план")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _poll_help(self, job_id: str, tries: int = 0) -> None:
        """Ответ ИИ (DKP OS): опрос до завершения задания, показ с пометкой «предложение»."""
        try:
            res = self._svc.help.help_result(self._contrib_id, job_id)
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
            return
        if not res["done"]:
            if tries < 1200:
                QTimer.singleShot(500, lambda: self._poll_help(job_id, tries + 1))
            return
        if res["status"] == "completed":
            self._view.setPlainText(_t("ws.ace.answer_note") + "\n\n" + res["answer"])
            self._state.show_content()
            self._status.setText(_t("ws.ace.answer_from").format(
                model=res["provenance"].get("model", "")))
        else:
            self._status.setText(f"ACE: {res['status']} {res.get('message', '')}")

    def _manual_evidence(self) -> None:
        """Ручное доказательство для критериев с manual_check."""
        try:
            cp = self._svc.workspace.cp(self._contrib_id)
            manual = [c for c in cp.breakdown
                      if not c.passing and not c.stale_reason]
            # критерии, допускающие ручную проверку, определяются задачей;
            # диалог получает список всех непройдённых
            dialog = QDialog(self)
            dialog.setWindowTitle(_t("ws.manual_evidence"))
            layout = QVBoxLayout(dialog)
            combo = QComboBox()
            for c in cp.breakdown:
                if not c.passing:
                    combo.addItem(f"{c.criterion_id}: {c.description}",
                                  c.criterion_id)
            if combo.count() == 0:
                self._status.setText("Все критерии уже пройдены")
                return
            text = QPlainTextEdit()
            text.setPlaceholderText("Что именно и как вы проверили")
            layout.addWidget(combo)
            layout.addWidget(text)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                       QDialogButtonBox.StandardButton.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._svc.workspace.record_manual_evidence(
                    self._contrib_id, combo.currentData(), text.toPlainText().strip())
                self._refresh()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _submit_for_review(self) -> None:
        try:
            # согласие на публикацию — явное действие; выдать при необходимости
            contrib = self._svc.ctx.storage.contributions.get_contribution(self._contrib_id)
            if not contrib.consent_ref:
                consent = self._svc.settings.grant_consent("publish_contribution")
                contrib.consent_ref = consent.consent_id
                self._svc.ctx.storage.contributions.save_contribution(contrib,
                                                                      contrib.version)
            self._svc.review.submit_for_review(self._contrib_id)
            self._status.setText("Вклад отправлен на ревью")
            self._refresh()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
