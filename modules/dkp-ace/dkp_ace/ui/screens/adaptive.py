# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экраны «Сон», «Навыки», «Обучение», «Лаборатория» (ACE-R14)."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog,
                               QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QSpinBox, QTextBrowser, QVBoxLayout,
                               QWidget)

from dkp_ace.domain.errors import Error
from dkp_ace.i18n import _t
from dkp_ace.ui.widgets.common import StateView


class SleepScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("sleep.title"))
        title.setObjectName("h1")
        root.addWidget(title)
        note = QLabel(_t("sleep.note"))
        note.setWordWrap(True)
        root.addWidget(note)

        row = QHBoxLayout()
        self._budget = QDoubleSpinBox()
        self._budget.setRange(5.0, 3600.0)
        self._budget.setValue(30.0)
        self._budget.setSuffix(" s")
        self._sleep_mode = QComboBox()
        self._sleep_mode.addItem(_t("sleep.db_mode"), "db")
        self._sleep_mode.addItem(_t("sleep.neural_mode"), "neural")
        start_btn = QPushButton(_t("sleep.start"))
        start_btn.setObjectName("primary")
        start_btn.clicked.connect(self._start)
        self._cancel_btn = QPushButton(_t("sleep.cancel"))
        self._cancel_btn.clicked.connect(self._cancel)
        row.addWidget(QLabel(_t("sleep.start")))
        row.addWidget(self._budget)
        row.addWidget(QLabel(_t("sleep.mode") + ":"))
        row.addWidget(self._sleep_mode)
        row.addWidget(start_btn)
        row.addWidget(self._cancel_btn)
        row.addStretch(1)
        root.addLayout(row)

        self._state = QLabel("")
        self._state.setWordWrap(True)
        root.addWidget(self._state)
        root.addWidget(QLabel(_t("sleep.staged") + ":"))
        self._staged_view = QTextBrowser()
        self._staged_view.setMaximumHeight(120)
        root.addWidget(self._staged_view)
        root.addWidget(QLabel(_t("sleep.journal") + ":"))
        self._journal = QTextBrowser()
        root.addWidget(self._journal, 1)

    def _start(self) -> None:
        self._state.setText(_t("sleep.running"))
        mode = self._sleep_mode.currentData() or "db"
        try:
            report = self._svc.sleep.start(
                budget_seconds=float(self._budget.value()), mode=mode)
            self._state.setText(
                _t("sleep.done") + f" [{mode}] " +
                (_t("sleep.committed") if report.get("committed")
                 else report.get("status", "")) + ": " + json.dumps(
                    {k: v for k, v in report.items()
                     if k not in ("phases",)}, ensure_ascii=False)[:400])
        except Error as exc:
            self._state.setText(f"{_t('common.error')}: {exc.message}")
        self.reload()

    def _cancel(self) -> None:
        self._svc.sleep.cancel("gui")
        self._state.setText(_t("common.cancel"))
        self.reload()

    def reload(self) -> None:
        try:
            entries = self._svc.sleep.journal(100)
            self._journal.setPlainText("\n".join(
                f"[{e['at']}] {e['phase']}: {e['note']}" for e in entries)
                or _t("common.empty"))
        except Exception as exc:  # noqa: BLE001
            self._journal.setPlainText(f"{_t('common.error')}: {exc}")
        try:
            staged = self._svc.sleep.staged()
            if staged:
                lines = [f"[{op['phase']}] {op['op']} "
                         f"{(op['record_id'] or '')[:10]}" for op in staged]
                self._staged_view.setPlainText("\n".join(lines))
            else:
                self._staged_view.setPlainText("—")
        except Exception:  # noqa: BLE001
            self._staged_view.setPlainText("—")


class SkillsScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("skills.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        row = QHBoxLayout()
        import_btn = QPushButton(_t("skills.import"))
        import_btn.clicked.connect(self._import)
        self._verified_cb = QCheckBox(_t("skills.verified"))
        revoke_btn = QPushButton(_t("skills.revoke"))
        revoke_btn.clicked.connect(self._revoke)
        row.addWidget(import_btn)
        row.addWidget(self._verified_cb)
        row.addWidget(revoke_btn)
        row.addStretch(1)
        root.addLayout(row)

        self._list = QListWidget()
        self._list.itemClicked.connect(self._show_skill)
        root.addWidget(self._list, 1)
        self._details = QTextBrowser()
        root.addWidget(self._details, 1)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

    def reload(self) -> None:
        self._list.clear()
        self._skills = {}
        for skill in self._svc.skills.list_skills():
            mark = {"candidate": "○", "active": "✓",
                    "quarantined": "⛔", "revoked": "✗"}.get(
                skill.state.value, "?")
            label = (f"{mark} {skill.global_id} "
                     f"[{skill.state.value}]")
            if skill.state.value == "quarantined":
                label += f" — {_t('skills.quarantined')}"
            item = QListWidgetItem(label)
            self._skills[skill.skill_id] = skill
            item.setData(Qt.ItemDataRole.UserRole, skill.skill_id)
            self._list.addItem(item)
        if not self._list.count():
            self._status.setText(_t("common.empty"))

    def _selected_skill(self):
        item = self._list.currentItem()
        if item is None:
            return None
        return self._skills.get(item.data(Qt.ItemDataRole.UserRole))

    def _show_skill(self, item) -> None:
        skill = self._skills.get(item.data(Qt.ItemDataRole.UserRole))
        if skill:
            self._details.setPlainText(
                json.dumps(skill.to_dict(), ensure_ascii=False, indent=1))

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, _t("skills.import"), "", "Skill package (*.zip)")
        if not path:
            return
        try:
            skill = self._svc.skills.import_package(
                path, reviewer_verified=self._verified_cb.isChecked())
            self._status.setText(
                f"{skill.global_id}: {skill.state.value}"
                + (f" ({_t('skills.quarantined')})"
                   if skill.state.value == "quarantined" else ""))
            self.reload()
            self._details.setPlainText(
                json.dumps(skill.to_dict(), ensure_ascii=False, indent=1))
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _revoke(self) -> None:
        skill = self._selected_skill()
        if skill is None:
            return
        reason, ok = QLineEdit.getText(
            self, _t("skills.revoke"), _t("common.reason"))
        if not ok or len(reason.strip()) < 5:
            return
        try:
            result = self._svc.skills.revoke(skill.skill_id, reason.strip())
            self._status.setText(
                json.dumps(result, ensure_ascii=False))
            self.reload()
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")


class LearningScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("learn.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        row = QHBoxLayout()
        dataset_btn = QPushButton(_t("learn.register"))
        dataset_btn.clicked.connect(self._register_dataset)
        train_btn = QPushButton(_t("learn.train"))
        train_btn.clicked.connect(self._train_adapter)
        enable_btn = QPushButton(_t("learn.enable"))
        enable_btn.clicked.connect(self._enable_adapter)
        disable_btn = QPushButton(_t("learn.disable"))
        disable_btn.clicked.connect(self._disable_adapters)
        experiment_btn = QPushButton(_t("learn.experiment"))
        experiment_btn.clicked.connect(self._experiment)
        for widget in (dataset_btn, train_btn, enable_btn, disable_btn,
                       experiment_btn):
            row.addWidget(widget)
        row.addStretch(1)
        root.addLayout(row)

        # настоящий нейросетевой тренер (DEV-002 §5): база + LoRA (CPU);
        # причины блокировок честны (никаких демонстрационных значений)
        neural_row = QHBoxLayout()
        neural_title = QLabel(_t("learn.neural") + ":")
        self._neural_base_btn = QPushButton(_t("learn.train_base"))
        self._neural_base_btn.clicked.connect(self._train_neural_base)
        self._neural_lora_btn = QPushButton(_t("learn.train_lora"))
        self._neural_lora_btn.clicked.connect(self._train_neural_lora)
        self._neural_note = QLabel("")
        self._neural_note.setWordWrap(True)
        neural_row.addWidget(neural_title)
        neural_row.addWidget(self._neural_base_btn)
        neural_row.addWidget(self._neural_lora_btn)
        neural_row.addStretch(1)
        root.addLayout(neural_row)
        root.addWidget(self._neural_note)

        root.addWidget(QLabel(_t("learn.dataset") + "/" +
                              _t("learn.metrics") + ":"))
        self._view = QTextBrowser()
        self._state = StateView(self._view)
        root.addWidget(self._state, 2)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

    def reload(self) -> None:
        data = {
            "datasets": [d.to_dict() for d in self._svc.learning.datasets()],
            "adapters": [a.to_dict() for a in self._svc.learning.adapters()],
            "lora": self._svc.learning.lora_status(),
        }
        self._view.setPlainText(
            json.dumps(data, ensure_ascii=False, indent=1))
        self._state.show_content()
        try:
            neural = self._svc.learning.neural_status()
            qlora = neural["qlora"]
            blockers = []
            if not neural["torch"]:
                blockers.append("torch недоступен")
            if qlora.get("status") == "BLOCKED":
                blockers.append(f"{_t('learn.qlora')}: "
                                 f"{qlora.get('reason')}")
            self._neural_note.setText(
                _t("chat.blocked_reason") + ": " + "; ".join(blockers)
                if blockers else
                f"{_t('learn.neural')}: torch OK; "
                f"{_t('learn.qlora')}: {qlora.get('backend')}")
        except Exception as exc:  # noqa: BLE001
            self._neural_note.setText(f"{_t('common.error')}: {exc}")

    def _register_dataset(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, _t("learn.register"), "", "Corpus (*.txt)")
        if not path:
            return
        with open(path, encoding="utf-8") as fh:
            texts = [line.strip() for line in fh if line.strip()]
        try:
            dataset = self._svc.learning.register_dataset(
                os.path.basename(path), texts)
            self._status.setText(f"OK: {dataset.dataset_id[:10]}… "
                                 f"({dataset.items} items)")
            self.reload()
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _train_adapter(self) -> None:
        datasets = self._svc.learning.datasets()
        if not datasets:
            self._status.setText(_t("common.empty") + " (datasets)")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("learn.train"))
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        selector = QComboBox()
        for dataset in datasets:
            selector.addItem(f"{dataset.name} ({dataset.items})",
                              dataset.dataset_id)
        form.addRow(_t("learn.dataset"), selector)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            adapter = self._svc.learning.train_ngram_adapter(
                selector.currentData())
            improvement = adapter.metrics.get("holdout_improvement")
            self._status.setText(
                f"{_t('learn.improvement')}: {improvement}")
            self.reload()
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _enable_adapter(self) -> None:
        adapters = [a for a in self._svc.learning.adapters()
                    if not a.enabled]
        if not adapters:
            self._status.setText(_t("common.empty") + " (adapters)")
            return
        dialog = QDialog(self)
        layout = QVBoxLayout(dialog)
        selector = QComboBox()
        for adapter in adapters:
            selector.addItem(adapter.name, adapter.adapter_id)
        layout.addWidget(selector)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.setWindowTitle(_t("learn.enable"))
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            result = self._svc.learning.enable_adapter(
                selector.currentData())
            self._status.setText(json.dumps(result, ensure_ascii=False))
            self.reload()
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _disable_adapters(self) -> None:
        count = self._svc.learning.disable_adapters()
        self._status.setText(f"{_t('learn.disable')}: {count}")
        self.reload()

    def _neural_dataset_dialog(self):
        datasets = self._svc.learning.datasets()
        if not datasets:
            self._neural_note.setText(_t("common.empty") + " (datasets)")
            return None
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("learn.dataset"))
        layout = QVBoxLayout(dialog)
        selector = QComboBox()
        for dataset in datasets:
            selector.addItem(f"{dataset.name} ({dataset.items})",
                              dataset.dataset_id)
        layout.addWidget(selector)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return selector.currentData()

    def _train_neural_base(self) -> None:
        dataset_id = self._neural_dataset_dialog()
        if not dataset_id:
            return
        try:
            self._neural_note.setText(_t("common.loading"))
            result = self._svc.learning.train_neural_base(
                dataset_id, config={"max_steps": 200,
                                     "time_budget_s": 180.0,
                                     "torch_threads": 2})
            holdout = result.get("holdout_eval", {}).get("perplexity")
            self._neural_note.setText(
                f"{_t('learn.train_base')}: OK "
                f"({result['report']['steps']} шагов, holdout ppl "
                f"{holdout})")
        except Error as exc:
            self._neural_note.setText(f"{_t('common.error')}: "
                                       f"{exc.message}")
        self.reload()

    def _train_neural_lora(self) -> None:
        dataset_id = self._neural_dataset_dialog()
        if not dataset_id:
            return
        forgetting = self._neural_dataset_dialog()
        try:
            self._neural_note.setText(_t("common.loading"))
            result = self._svc.learning.train_neural_lora(
                dataset_id, config={"max_steps": 200,
                                     "time_budget_s": 180.0,
                                     "torch_threads": 2},
                forgetting_dataset_id=forgetting or "")
            improvement = result.get("adapter", {}).get("metrics", {}) \
                .get("improvement_new_task")
            forgetting_delta = result.get("forgetting_delta")
            self._neural_note.setText(
                f"{_t('learn.improve')}: {improvement} | "
                f"{_t('learn.forgetting')}: {forgetting_delta} | "
                "включение адаптера — только человек")
        except Error as exc:
            self._neural_note.setText(f"{_t('common.error')}: "
                                       f"{exc.message}")
        self.reload()

    def _experiment(self) -> None:
        datasets = self._svc.learning.datasets()
        if not datasets:
            self._status.setText(_t("common.empty") + " (datasets)")
            return
        try:
            result = self._svc.learning.experiment_L(datasets[0].dataset_id)
            self._view.setPlainText(
                json.dumps(result, ensure_ascii=False, indent=1))
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")


class LabScreen(QWidget):
    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("lab.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        row = QHBoxLayout()
        run_btn = QPushButton(_t("lab.run"))
        run_btn.setObjectName("primary")
        run_btn.clicked.connect(self._run)
        source_btn = QPushButton(_t("lab.source"))
        source_btn.clicked.connect(self._show_source)
        import_btn = QPushButton("+" + _t("skills.import"))
        import_btn.clicked.connect(self._import_candidate)
        row.addWidget(run_btn)
        row.addWidget(source_btn)
        row.addWidget(import_btn)
        row.addStretch(1)
        root.addLayout(row)

        # LLM-анализ синтетических задач (DEV-002 §6): по явному
        # заданию человека; патч — только текст, НЕ исполняется
        analysis_row = QHBoxLayout()
        self._task_selector = QComboBox()
        for task in []:
            pass   # заполняется в reload()
        analyze_btn = QPushButton(_t("lab.llm_analysis"))
        analyze_btn.setObjectName("primary")
        analyze_btn.clicked.connect(self._run_llm_analysis)
        self._analysis_note = QLabel(_t("lab.no_execution"))
        self._analysis_note.setWordWrap(True)
        analysis_row.addWidget(QLabel(_t("lab.llm_analysis") + ":"))
        analysis_row.addWidget(self._task_selector, 1)
        analysis_row.addWidget(analyze_btn)
        analysis_row.addStretch(1)
        root.addLayout(analysis_row)
        root.addWidget(self._analysis_note)
        frozen = getattr(getattr(services, "lab", None), "llm_frozen", "")
        if frozen:                       # DKP OS, S-28 §3.3: «Заморожен» — кнопка недоступна
            analyze_btn.setEnabled(False)
            self._task_selector.setEnabled(False)
            self._analysis_note.setText(frozen)
        self.analyze_btn = analyze_btn

        self._view = QTextBrowser()
        self._state = StateView(self._view)
        root.addWidget(self._state, 1)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self._view.setPlainText(_t("common.empty"))

    def reload(self) -> None:
        try:
            reports = self._svc.lab.reports(20)
            if reports:
                self._view.setPlainText(json.dumps(
                    reports, ensure_ascii=False, indent=1))
                self._state.show_content()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
        try:
            self._task_selector.blockSignals(True)
            self._task_selector.clear()
            for task in self._svc.lab.synthetic_tasks():
                self._task_selector.addItem(task["task_id"],
                                             task["task_id"])
            self._task_selector.blockSignals(False)
        except Exception:  # noqa: BLE001
            pass

    def _run(self) -> None:
        try:
            result = self._svc.lab.run_comparison()
            self._view.setPlainText(
                json.dumps(result, ensure_ascii=False, indent=1))
            self._state.show_content()
            decisions = {r["candidate_id"]: r["decision"]
                         for r in result["reports"]}
            self._status.setText(
                " | ".join(f"{k}: {v}" for k, v in decisions.items())
                + f" — {_t('lab.eligible')}")
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _run_llm_analysis(self) -> None:
        """LLM-анализ выбранной синтетической задачи (серия испытаний;
        все результаты записываются; §6)."""
        task_id = self._task_selector.currentData()
        if not task_id:
            return
        try:
            self._analysis_note.setText(_t("common.loading"))
            report = self._svc.lab.run_llm_analysis(task_id, trials=3)
            summary = report["metrics"]["summary"]
            self._analysis_note.setText(
                f"{report['decision']}: {_t('lab.eligible_trials')} "
                f"{summary.get('eligible_trials', 0)}/"
                f"{summary.get('trials', 0)}; "
                f"{_t('lab.ground_truth')}: "
                f"{report['metrics']['best']['ground_truth_hits']} — "
                + _t("lab.no_execution"))
            self._view.setPlainText(json.dumps(
                report, ensure_ascii=False, indent=1, default=str))
            self._state.show_content()
        except Error as exc:
            self._analysis_note.setText(
                f"{_t('common.error')}: {exc.message} "
                f"({_t('chat.blocked_reason')}: запустите LLM-бэкенд)")

    def _show_source(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(_t("lab.source"))
        dialog.resize(600, 400)
        layout = QVBoxLayout(dialog)
        selector = QComboBox()
        for candidate in self._svc.lab.candidates():
            selector.addItem(candidate["candidate_id"])
        view = QTextBrowser()
        layout.addWidget(selector)
        layout.addWidget(view, 1)

        def show():
            view.setPlainText(self._svc.lab.candidate_source(
                selector.currentText()))
        selector.currentTextChanged.connect(show)
        show()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _import_candidate(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("skills.import"), "", "Python (*.py)")
        if not path:
            return
        try:
            result = self._svc.lab.import_candidate(path)
            self._status.setText(f"{result['candidate_id']}: {result['decision']} ({result['isolation']})")
        except Error as exc:
            self._status.setText(
                _t("lab.import_blocked") if exc.code.value in (
                    "lab_sandbox_required", "lab_unavailable")
                else f"{_t('common.error')}: {exc.message}")
