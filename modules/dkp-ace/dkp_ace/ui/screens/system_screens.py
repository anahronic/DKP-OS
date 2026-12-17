# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экраны «Задания», «Настройки», «Справка» (ACE-R14)."""
from __future__ import annotations

import json

from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QPushButton,
                               QTextBrowser, QVBoxLayout, QWidget)

from dkp_ace.domain.errors import Error
from dkp_ace.i18n import _t
from dkp_ace.ui.theme import apply_theme


class JobsScreen(QWidget):
    """Движки, бэкенд LLM, задания, видимый Stop All."""

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("jobs.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        row = QHBoxLayout()
        self._model = QComboBox()
        refresh_btn = QPushButton(_t("common.refresh"))
        refresh_btn.clicked.connect(self.reload)
        start_btn = QPushButton(_t("jobs.backend_start"))
        start_btn.clicked.connect(self._start_backend)
        colibri_btn = QPushButton("Colibri")
        colibri_btn.clicked.connect(self._start_colibri)
        stop_btn = QPushButton(_t("jobs.backend_stop"))
        stop_btn.clicked.connect(self._stop_backend)
        stop_all_btn = QPushButton(_t("jobs.stop_all"))
        stop_all_btn.setObjectName("danger")
        stop_all_btn.clicked.connect(self._stop_all)
        row.addWidget(self._model, 1)
        row.addWidget(start_btn)
        row.addWidget(colibri_btn)
        row.addWidget(stop_btn)
        row.addWidget(stop_all_btn)
        row.addWidget(refresh_btn)
        root.addLayout(row)

        self._health = QLabel("")
        self._health.setWordWrap(True)
        root.addWidget(self._health)
        root.addWidget(QLabel(_t("jobs.health") + ":"))
        self._view = QTextBrowser()
        root.addWidget(self._view, 1)
        api_note = QLabel(_t("jobs.api_note"))
        api_note.setWordWrap(True)
        root.addWidget(api_note)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)

    def reload(self) -> None:
        self._model.clear()
        for model in self._svc.models.models():
            self._model.addItem(f"{model.name} ({model.license[:30]})",
                                model.model_id)
        health = self._svc.models.health()
        self._health.setText(
            f"active={health.get('active')} | ngram={health['ngram'].get('status')} "
            f"| llamacpp={health.get('llamacpp', {}).get('status')}")
        try:
            jobs = [j.to_dict() for j in self._svc.ctx.storage.jobs(20)]
            self._view.setPlainText(json.dumps(
                jobs, ensure_ascii=False, indent=1, default=str))
        except Exception as exc:  # noqa: BLE001
            self._view.setPlainText(f"{_t('common.error')}: {exc}")

    def _start_colibri(self) -> None:
        try:
            result = self._svc.models.start_colibri(auto_tier=True)
            self._status.setText(json.dumps(result, ensure_ascii=False))
        except Error as exc:
            self._status.setText(
                f"{_t('chat.blocked_reason')}: {exc.message}")
        self.reload()

    def _start_backend(self) -> None:
        model_id = self._model.currentData()
        try:
            result = self._svc.models.start_backend(model_id or "")
            self._status.setText(json.dumps(result, ensure_ascii=False))
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")
        self.reload()

    def _stop_backend(self) -> None:
        self._status.setText(json.dumps(
            self._svc.models.stop_backend(), ensure_ascii=False))
        self.reload()

    def _stop_all(self) -> None:
        result = self._svc.stop_all("gui")
        self._status.setText(_t("home.stopped_all") + ": " +
                            json.dumps(result, ensure_ascii=False))
        self.reload()


class SettingsScreen(QWidget):
    def __init__(self, services, on_theme_change, parent=None):
        super().__init__(parent)
        self._svc = services
        self._on_theme_change = on_theme_change
        root = QVBoxLayout(self)
        title = QLabel(_t("set.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel(_t("set.language") + ":"))
        self._lang = QComboBox()
        from dkp_ace.i18n import current_language
        for code, label in (("ru", "Русский"), ("en", "English"),
                            ("he", "עברית")):
            self._lang.addItem(label, code)
            if current_language() == code:
                self._lang.setCurrentIndex(self._lang.count() - 1)
        self._lang.currentIndexChanged.connect(self._change_language)
        lang_row.addWidget(self._lang)
        lang_row.addWidget(QLabel(_t("set.theme") + ":"))
        self._theme = QComboBox()
        self._theme.addItem(_t("set.light"), "light")
        self._theme.addItem(_t("set.dark"), "dark")
        current = self._svc.ctx.storage.setting_get("theme", "light")
        self._theme.setCurrentIndex(0 if current == "light" else 1)
        self._theme.currentIndexChanged.connect(self._change_theme)
        lang_row.addWidget(self._theme)
        lang_row.addStretch(1)
        root.addLayout(lang_row)

        backend_row = QHBoxLayout()
        backend_row.addWidget(QLabel(_t("set.backends") + ":"))
        self._backend_path = QLineEdit()
        self._backend_path.setPlaceholderText("llama-server")
        backend_row.addWidget(self._backend_path, 2)
        set_backend_btn = QPushButton(_t("common.save"))
        set_backend_btn.clicked.connect(self._save_backend_path)
        backend_row.addWidget(set_backend_btn)
        root.addLayout(backend_row)

        data_row = QHBoxLayout()
        backup_btn = QPushButton(_t("set.backup"))
        backup_btn.clicked.connect(self._backup)
        restore_btn = QPushButton(_t("set.restore"))
        restore_btn.clicked.connect(self._restore)
        export_btn = QPushButton(_t("set.export"))
        export_btn.clicked.connect(self._export)
        data_row.addWidget(backup_btn)
        data_row.addWidget(restore_btn)
        data_row.addWidget(export_btn)
        data_row.addStretch(1)
        root.addLayout(data_row)

        self._backups = QListWidget()
        self._backups.itemClicked.connect(
            lambda item: self._verify_backup(item.text().split(" ")[0]))
        root.addWidget(self._backups)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        self.reload()

    def reload(self) -> None:
        self._backups.clear()
        for backup in self._svc.backup.list_backups():
            self._backups.addItem(f"{backup['name']}  "
                                  f"({backup.get('size_bytes', 0)} байт)")
        configured = self._svc.ctx.storage.setting_get(
            "llamacpp_binary", "") or ""
        self._backend_path.setText(configured)
        if not self._backups.count():
            self._backups.addItem("— " + _t("common.empty") + " —")

    def _change_language(self) -> None:
        from dkp_ace.i18n import set_language
        code = self._lang.currentData()
        set_language(code)
        self._svc.ctx.storage.setting_set("language", code)

    def _change_theme(self) -> None:
        theme = self._theme.currentData()
        self._svc.ctx.storage.setting_set("theme", theme)
        apply_theme(self.window(), theme)
        if self._on_theme_change:
            self._on_theme_change(theme)

    def _save_backend_path(self) -> None:
        path = self._backend_path.text().strip()
        self._svc.ctx.storage.setting_set("llamacpp_binary", path)
        self._status.setText(_t("common.ok"))

    def _backup(self) -> None:
        try:
            manifest = self._svc.backup.create_backup("gui")
            self._status.setText(f"OK: {manifest['sha256'][:16]}…")
            self.reload()
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _verify_backup(self, name: str) -> None:
        try:
            verified = self._svc.backup.verify_backup(name)
            self._status.setText(json.dumps(verified, ensure_ascii=False))
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")

    def _restore(self) -> None:
        selected = self._backups.currentItem()
        if selected is None:
            return
        name = selected.text().split(" ")[0]
        self._verify_backup(name)

    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, _t("set.export"), "ace-export.json")
        if not path:
            return
        try:
            result = self._svc.backup.export_all(path)
            self._status.setText(f"{_t('common.export')}: {path} "
                                 f"({result['size_bytes']} байт)")
        except Error as exc:
            self._status.setText(f"{_t('common.error')}: {exc.message}")


class HelpScreen(QWidget):
    def __init__(self, services=None, parent=None):
        super().__init__(parent)
        self._services = services
        root = QVBoxLayout(self)
        title = QLabel(_t("help.title"))
        title.setObjectName("h1")
        root.addWidget(title)
        view = QTextBrowser()
        view.setOpenExternalLinks(True)
        view.setHtml(f"""
        <h2>{_t("help.about")}</h2>
        <p>{_t("help.norms")}.</p>
        <h3>Движки</h3>
        <p>• n-грамм (статистическая модель): всегда офлайн; обучение —
        «Настройки → корпус» или CLI <code>dkp-ace models
        --train-corpus</code>.<br>
        • llama.cpp (llama-server, GGUF): зарегистрируйте локальный
        GGUF-файл (CLI <code>dkp-ace models --register model.gguf</code>),
        затем «Задания → Запустить бэкенд». Веса моделей не входят в
        поставку.</p>
        <h3>CLI</h3>
        <p><code>dkp-ace doctor | chat | models | memory | sleep | skills |
        learning | lab | jobs | serve | benchmark | export | restore</code></p>
        <h3>Эксперименты</h3>
        <p><code>dkp-ace benchmark e1..e5</code> — только фактические
        измерения (evidence/benchmarks).</p>
        <h3>Интеграция</h3>
        <p>Встраивание в DKP-OS: docs/HOST_CONTRACT_MAPPING.md и
        CLAUDE_PENDING_TASKS.md; реальное подключение — интегратор
        (Claude) после дорожной карты DKP-OS.</p>
        """)
        root.addWidget(view, 1)

    def reload(self) -> None:   # единый интерфейс экранов (ACE-R14)
        pass
