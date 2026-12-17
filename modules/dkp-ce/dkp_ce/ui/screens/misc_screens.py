# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экраны «Портфолио», «Навыки», «Настройки» (ТЗ §3)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton,
                               QTextBrowser, QVBoxLayout, QWidget)

from dkp_ce.i18n import _t, set_language
from dkp_ce.ui.widgets.common import StateView


class PortfolioScreen(QWidget):
    """Портфолио и авторство: карточка с preview, экспорт PNG/текст, копирование
    ссылки только по инициативе пользователя, скрытие имени, без referral."""

    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        self._hide_name = False
        root = QVBoxLayout(self)
        title = QLabel(_t("portfolio.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        self._list = QListWidget()
        self._list.itemClicked.connect(self._load)
        root.addWidget(self._list, 1)

        self._view = QTextBrowser()
        self._state = StateView(self._view)
        root.addWidget(self._state, 2)

        row = QHBoxLayout()
        self._hide_cb = QCheckBox(_t("portfolio.hide_name"))
        self._hide_cb.toggled.connect(self._toggle_hide)
        self._png_btn = QPushButton(_t("portfolio.export_png"))
        self._png_btn.clicked.connect(self._export_png)
        self._text_btn = QPushButton(_t("portfolio.export_text"))
        self._text_btn.clicked.connect(self._export_text)
        self._link_btn = QPushButton(_t("portfolio.copy_link"))
        self._link_btn.clicked.connect(self._copy_link)
        row.addWidget(self._hide_cb)
        row.addWidget(self._png_btn)
        row.addWidget(self._text_btn)
        row.addWidget(self._link_btn)
        root.addLayout(row)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    def reload(self) -> None:
        self._list.clear()
        for contrib in self._svc.ctx.storage.contributions.list_contributions():
            if contrib.state in ("submitted", "reviewed", "merged", "released"):
                task = self._svc.ctx.storage.tasks.get_task(contrib.task_id)
                item = QListWidgetItem(f"{task.title if task else contrib.task_id} "
                                       f"[{contrib.state}]")
                item.setData(Qt.ItemDataRole.UserRole, contrib.contribution_id)
                self._list.addItem(item)
        if self._list.count() == 0:
            self._state.show_empty("Нет отправленных или принятых вкладов")
        else:
            self._list.setCurrentRow(0)
            self._load(self._list.currentItem())

    def _toggle_hide(self, checked: bool) -> None:
        self._hide_name = checked
        if self._list.currentItem():
            self._load(self._list.currentItem())

    def _load(self, item) -> None:
        if item is None:
            return
        self._contrib_id = item.data(Qt.ItemDataRole.UserRole)
        try:
            text = self._svc.portfolio.export_text(self._contrib_id,
                                                   include_alias=not self._hide_name)
            self._view.setPlainText(text + f"\n\n[{_t('portfolio.no_tracking')}]")
            self._state.show_content()
        except Exception as exc:  # noqa: BLE001
            self._state.show_error(str(exc))

    def _export_png(self) -> None:
        if not getattr(self, "_contrib_id", None):
            return
        path, _ = QFileDialog.getSaveFileName(self, _t("portfolio.export_png"),
                                               "dkp-ce-card.png", "PNG (*.png)")
        if not path:
            return
        try:
            self._svc.portfolio.export_png(self._contrib_id, path,
                                           include_alias=not self._hide_name)
            self._status.setText(f"Сохранено: {path}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _export_text(self) -> None:
        if not getattr(self, "_contrib_id", None):
            return
        path, _ = QFileDialog.getSaveFileName(self, _t("portfolio.export_text"),
                                               "dkp-ce-card.md", "Text (*.md *.txt)")
        if not path:
            return
        try:
            text = self._svc.portfolio.export_text(self._contrib_id,
                                                    include_alias=not self._hide_name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            self._status.setText(f"Сохранено: {path}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _copy_link(self) -> None:
        """Копирование ссылки — только по инициативе пользователя (кнопка)."""
        if not getattr(self, "_contrib_id", None):
            return
        try:
            link = self._svc.portfolio.share_link(self._contrib_id)
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText(link)
            self._status.setText(f"Скопировано (без трекинга): {link}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")


class SkillsScreen(QWidget):
    """Навыки: происхождение, условия, версия, лицензия, отзыв; импорт только
    проверенных разрешённых пакетов; личная память не экспортируется."""

    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        root = QVBoxLayout(self)
        title = QLabel(_t("skills.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        self._list = QListWidget()
        self._list.itemClicked.connect(self._show)
        root.addWidget(self._list, 1)

        row = QHBoxLayout()
        import_btn = QPushButton(_t("skills.import"))
        import_btn.setObjectName("primary")
        import_btn.clicked.connect(self._import)
        export_btn = QPushButton("Сформировать пакет-кандидат из вклада")
        export_btn.clicked.connect(self._export_candidate)
        revoke_btn = QPushButton(_t("skills.revoke"))
        revoke_btn.clicked.connect(self._revoke)
        row.addWidget(import_btn)
        row.addWidget(export_btn)
        row.addWidget(revoke_btn)
        root.addLayout(row)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    def reload(self) -> None:
        self._list.clear()
        for skill in self._svc.skills.list_skills():
            item = QListWidgetItem(f"{skill.name} v{skill.version} — {skill.state.value}"
                                   f" [{skill.signature_status}]")
            item.setData(Qt.ItemDataRole.UserRole, skill.skill_id)
            self._list.addItem(item)
        if self._list.count() == 0:
            self._list.addItem("— " + _t("common.empty") + " —")

    def _show(self, item) -> None:
        skill_id = item.data(Qt.ItemDataRole.UserRole)
        if not skill_id:
            return
        skill = self._svc.ctx.storage.skills.get_skill(skill_id)
        if skill:
            self._status.setText(
                f"{_t('skills.origin')}: {skill.source_contribution_id[:12]}… • "
                f"{_t('skills.applicability')}: {skill.applicability[:120]} • "
                f"{_t('skills.license')}: {skill.license} • "
                f"consent: {skill.consent_ref[:8]}… • tests: {skill.tests_ref[:40]}")

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, _t("skills.import"), "",
                                              "Skill package (*.zip)")
        if not path:
            return
        try:
            skill = self._svc.skills.import_package(path, reviewer_verified=False)
            self._status.setText(f"Импортирован кандидат: {skill.skill_id[:8]}…")
            self.reload()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(_t("skills.rejected", reason=str(exc)))

    def _export_candidate(self) -> None:
        # выбор принятого вклада с согласием skill_export
        contribs = [c for c in self._svc.ctx.storage.contributions.list_contributions()
                    if c.state in ("merged", "released")]
        if not contribs:
            self._status.setText("Нет принятых вкладов для пакета-кандидата")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("candidate_skill")
        layout = QVBoxLayout(dialog)
        combo = QComboBox()
        for c in contribs:
            task = self._svc.ctx.storage.tasks.get_task(c.task_id)
            combo.addItem(task.title if task else c.contribution_id[:8],
                          c.contribution_id)
        layout.addWidget(combo)
        from PySide6.QtWidgets import QDialogButtonBox
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dialog.accept)
        btns.rejected.connect(dialog.reject)
        layout.addWidget(btns)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            data = self._svc.skills.export_candidate_from_contribution(
                combo.currentData(), sign=self._svc.ctx.package_signer is not None)
            path, _ = QFileDialog.getSaveFileName(self, "skill-candidate", "skill.zip",
                                                 "ZIP (*.zip)")
            if path:
                with open(path, "wb") as fh:
                    fh.write(data)
                self._status.setText(f"Пакет-кандидат: {path}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _revoke(self) -> None:
        item = self._list.currentItem()
        if item is None:
            return
        skill_id = item.data(Qt.ItemDataRole.UserRole)
        if not skill_id:
            return
        from PySide6.QtWidgets import QInputDialog
        reason, ok = QInputDialog.getText(self, _t("skills.revoke"), _t("common.reason"))
        if not ok or not reason.strip():
            return
        try:
            skill = self._svc.skills.revoke(skill_id, reason)
            self._status.setText(f"Отозван: {skill.skill_id[:8]}… "
                                 f"({_t('skills.dependents')})")
            self.reload()
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")


class SettingsScreen(QWidget):
    """Настройки: язык, тема, сеть, community, разрешения, экспорт/удаление
    данных, стоп задач, журнал. Никакого принуждения к регистрации."""

    def __init__(self, services, navigate, parent=None):
        super().__init__(parent)
        self._svc = services
        self._navigate = navigate
        root = QVBoxLayout(self)
        title = QLabel(_t("settings.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        from PySide6.QtWidgets import QFormLayout, QSpinBox
        form = QFormLayout()
        self._lang = QComboBox()
        for code, label in [("ru", "Русский"), ("en", "English"), ("he", "עברית")]:
            self._lang.addItem(label, code)
        self._lang.currentIndexChanged.connect(self._change_language)
        form.addRow(_t("settings.language"), self._lang)

        self._theme = QComboBox()
        self._theme.addItem(_t("settings.theme.light"), "light")
        self._theme.addItem(_t("settings.theme.dark"), "dark")
        self._theme.currentIndexChanged.connect(self._change_theme)
        form.addRow(_t("settings.theme"), self._theme)

        self._network = QComboBox()
        self._network.addItem(_t("common.no"), False)
        self._network.addItem(_t("common.yes"), True)
        self._network.currentIndexChanged.connect(self._change_network)
        self._hub_url = QLineEdit()
        self._hub_url.setPlaceholderText(_t("settings.hub_url"))
        form.addRow(_t("settings.network"), self._network)
        form.addRow(_t("settings.hub_url"), self._hub_url)
        root.addLayout(form)

        self._community = QCheckBox(_t("settings.community"))
        self._community.toggled.connect(self._change_community)
        root.addWidget(self._community)

        data_row = QHBoxLayout()
        export_btn = QPushButton(_t("settings.data_export"))
        export_btn.clicked.connect(self._export_data)
        delete_btn = QPushButton(_t("settings.data_delete"))
        delete_btn.clicked.connect(self._delete_data)
        journal_btn = QPushButton(_t("settings.journal"))
        journal_btn.clicked.connect(self._show_journal)
        data_row.addWidget(export_btn)
        data_row.addWidget(delete_btn)
        data_row.addWidget(journal_btn)
        root.addLayout(data_row)

        self._journal = QTextBrowser()
        root.addWidget(self._journal, 1)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    def reload(self) -> None:
        ctx = self._svc.ctx
        self._lang.setCurrentIndex(["ru", "en", "he"].index(ctx.language))
        self._theme.setCurrentIndex(0 if ctx.theme == "light" else 1)
        self._network.setCurrentIndex(1 if ctx.network_enabled else 0)
        self._hub_url.setText(ctx.storage.settings.get("hub_url", "") or "")
        self._community.blockSignals(True)
        self._community.setChecked(ctx.community_enabled)
        self._community.blockSignals(False)

    def _change_language(self, index: int) -> None:
        language = self._lang.itemData(index)
        self._svc.settings.set_language(language)
        self._status.setText("Язык применён: перезапустите экраны для полного обновления")

    def _change_theme(self, index: int) -> None:
        self._svc.settings.set_theme(self._theme.itemData(index))

    def _change_network(self, index: int) -> None:
        enabled = self._network.itemData(index)
        if enabled and not self._hub_url.text().strip():
            self._status.setText("Для включения сети укажите URL Hub")
            self._network.setCurrentIndex(0)
            return
        try:
            self._svc.settings.set_network_enabled(
                enabled, hub_url=self._hub_url.text().strip())
            self._status.setText(_t("home.online") if enabled else _t("home.offline"))
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _change_community(self, checked: bool) -> None:
        self._svc.settings.set_community_enabled(checked)

    def _export_data(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, _t("settings.data_export"),
                                               "dkp-ce-export.json", "JSON (*.json)")
        if not path:
            return
        try:
            self._svc.settings.export_data(path)
            self._status.setText(f"Экспортировано: {path}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _delete_data(self) -> None:
        """Удаление с явным подтверждением необратимости публичных копий."""
        answer = QMessageBox.warning(
            self, _t("settings.data_delete"), _t("settings.data_delete_warning"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            counts = self._svc.settings.delete_all_data(acknowledged_public_copies=True)
            self._status.setText(f"Удалено: {counts}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")

    def _show_journal(self) -> None:
        try:
            events = self._svc.settings.audit_tail(50)
            lines = []
            for e in events:
                lines.append(f"{e['created_at']} {e['actor']} {e['operation']} "
                             f"{e['resource']} → {e['decision']} "
                             f"[policy {e['policy_version']}]")
            self._journal.setPlainText("\n".join(lines) or _t("common.empty"))
        except Exception as exc:  # noqa: BLE001
            self._journal.setPlainText(f"{_t('common.error')}: {exc}")
