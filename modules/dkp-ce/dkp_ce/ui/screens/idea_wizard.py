# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экран «Мастер идеи» (ТЗ §3): проблема, ожидание, примеры, вложения,
проверка дубликатов, проект спецификации и ручное утверждение."""
from __future__ import annotations

import json

from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from dkp_ce.application.ideas import IdeaDraft
from dkp_ce.i18n import _t


class IdeaWizardScreen(QWidget):
    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        self._spec: dict | None = None
        root = QVBoxLayout(self)
        title = QLabel(_t("idea.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        self._title = QLineEdit()
        self._title.setPlaceholderText("Краткий заголовок (до 200 символов)")
        root.addWidget(self._title)

        self._problem = QPlainTextEdit()
        self._problem.setPlaceholderText(_t("idea.step.problem"))
        self._problem.setMaximumHeight(80)
        root.addWidget(self._problem)

        self._expected = QPlainTextEdit()
        self._expected.setPlaceholderText(_t("idea.step.expected"))
        self._expected.setMaximumHeight(80)
        root.addWidget(self._expected)

        self._examples = QPlainTextEdit()
        self._examples.setPlaceholderText(_t("idea.step.examples"))
        self._examples.setMaximumHeight(60)
        root.addWidget(self._examples)

        row = QHBoxLayout()
        self._alias = QLineEdit()
        self._alias.setPlaceholderText(_t("idea.alias"))
        self._type = QComboBox()
        for value, label in [("feature_idea", "Идея функции"), ("bug_report", "Ошибка"),
                             ("translation", "Перевод"), ("documentation", "Документация"),
                             ("media_preset", "Аудио/видео-пресет")]:
            self._type.addItem(label, value)
        row.addWidget(self._alias, 2)
        row.addWidget(self._type, 1)
        root.addLayout(row)

        self._dup_btn = QPushButton(_t("idea.duplicates"))
        self._dup_btn.clicked.connect(self._check_duplicates)
        root.addWidget(self._dup_btn)
        self._dups = QListWidget()
        self._dups.setMaximumHeight(90)
        root.addWidget(self._dups)

        self._spec_btn = QPushButton(_t("idea.spec.propose"))
        self._spec_btn.setObjectName("primary")
        self._spec_btn.clicked.connect(self._propose_spec)
        root.addWidget(self._spec_btn)

        self._spec_view = QPlainTextEdit()
        self._spec_view.setReadOnly(True)
        self._spec_view.setMaximumHeight(200)
        root.addWidget(self._spec_view)

        self._approve_cb = QCheckBox(_t("idea.spec.approve"))
        self._approve_cb.toggled.connect(self._spec_approved_changed)
        root.addWidget(self._approve_cb)

        self._create_btn = QPushButton(_t("idea.create_contribution"))
        self._create_btn.setEnabled(False)
        self._create_btn.clicked.connect(self._create)
        root.addWidget(self._create_btn)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

    def _draft(self) -> IdeaDraft:
        return IdeaDraft(
            title=self._title.text().strip(),
            problem=self._problem.toPlainText().strip(),
            expected_behavior=self._expected.toPlainText().strip(),
            examples=self._examples.toPlainText().strip(),
            contribution_type=self._type.currentData())

    def _check_duplicates(self) -> None:
        try:
            dups = self._svc.ideas.check_duplicates(self._draft())
            self._dups.clear()
            if not dups:
                self._dups.addItem("Дубликатов не найдено")
            for d in dups:
                self._dups.addItem(f"{d['title']} (сходство {d['similarity']})")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _propose_spec(self) -> None:
        try:
            self._spec = self._svc.ideas.propose_spec(self._draft())
            self._spec_view.setPlainText(json.dumps(self._spec, ensure_ascii=False,
                                                    indent=2))
            self._approve_cb.setChecked(False)
            self._create_btn.setEnabled(False)
            self._status.setText(_t("idea.spec.propose") + " — проверьте и утвердите")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _spec_approved_changed(self, checked: bool) -> None:
        if self._spec is None:
            self._status.setText("Сначала сформируйте проект спецификации")
            self._approve_cb.setChecked(False)
            return
        if checked:
            self._spec["approved_by_human"] = True
            self._spec_view.setPlainText(json.dumps(self._spec, ensure_ascii=False,
                                                    indent=2))
            self._create_btn.setEnabled(True)
            self._status.setText(_t("idea.spec.approved"))

    def _create(self) -> None:
        if self._spec is None or not self._spec.get("approved_by_human"):
            return
        try:
            self._spec["base_commit"] = self._spec.get(
                "base_commit") or self._default_base_commit()
            contrib = self._svc.ideas.create_contribution_from_idea(
                self._draft(), dict(self._spec),
                author_alias=self._alias.text().strip() or None)
            self._status.setText(f"Вклад создан: {contrib.contribution_id[:8]}…")
            self._navigate("workspace", contribution_id=contrib.contribution_id)
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _default_base_commit(self) -> str:
        # базовый коммит для новой идеи: HEAD выбранного репозитория (или
        # последнего известного); выбор репозитория — в рабочем пространстве
        repo = self._svc.ctx.host_repos.get("default")
        if repo and self._svc.ctx.git.available():
            try:
                from dkp_ce.adapters.git_adapter import LocalGitAdapter
                proc = self._svc.ctx.git._run(["rev-parse", "HEAD"], cwd=repo)
                return proc.stdout.strip()
            except Exception:  # noqa: BLE001
                pass
        return "0" * 40
