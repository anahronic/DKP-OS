# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Экраны «Обзор» и «Чат» (ACE-R14)."""
from __future__ import annotations

import json

from PySide6.QtCore import QThread
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton,
                               QTextBrowser, QVBoxLayout, QWidget)

from dkp_ace.i18n import _t
from dkp_ace.ui.widgets.common import GenerationWorker, StateView


class HomeScreen(QWidget):
    """Обзор: движки, хранилище, аудит, политика, STOP ALL (видимый)."""

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        root = QVBoxLayout(self)
        title = QLabel(_t("home.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        self._engine_label = QLabel("")
        self._engine_label.setWordWrap(True)
        root.addWidget(self._engine_label)
        self._storage_label = QLabel("")
        self._storage_label.setWordWrap(True)
        root.addWidget(self._storage_label)
        self._audit_label = QLabel("")
        self._audit_label.setWordWrap(True)
        root.addWidget(self._audit_label)

        row = QHBoxLayout()
        self._monitor_btn = QPushButton(_t("home.start"))
        self._monitor_btn.setObjectName("primary")
        self._monitor_btn.clicked.connect(self._toggle_monitor)
        self._stop_all_btn = QPushButton(_t("home.stop"))
        self._stop_all_btn.setObjectName("danger")
        self._stop_all_btn.clicked.connect(self._stop_all)
        row.addWidget(self._monitor_btn)
        row.addWidget(self._stop_all_btn)
        row.addStretch(1)
        root.addLayout(row)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        root.addWidget(self._status)
        root.addStretch(1)

    def reload(self) -> None:
        try:
            health = self._svc.models.health()
            self._engine_label.setText(
                f"{_t('home.engine')}: {health.get('active')} | "
                f"ngram: {health['ngram'].get('status')} | "
                f"llamacpp: {health.get('llamacpp', {}).get('status')}")
            integrity = self._svc.ctx.storage.verify_integrity()
            chain = self._svc.ctx.storage.audit_verify_chain()
            self._storage_label.setText(
                f"{_t('home.storage')}: integrity={'ok' if integrity else 'FAIL'}, "
                f"schema={self._svc.ctx.storage.schema_version()}")
            self._audit_label.setText(
                f"{_t('home.audit')}: chain={'ok' if chain else 'FAIL'} | "
                f"{_t('home.policy')}: {self._svc.ctx.gate.version}")
        except Exception as exc:  # noqa: BLE001
            self._status.setText(f"{_t('common.error')}: {exc}")
        monitor_running = self._svc.ctx.hw._thread is not None and \
            self._svc.ctx.hw._thread.is_alive()
        self._monitor_btn.setText(
            _t("home.stop") if monitor_running else _t("home.start"))

    def _toggle_monitor(self) -> None:
        monitor = self._svc.ctx.hw
        if monitor._thread is not None and monitor._thread.is_alive():
            monitor.stop()
        else:
            monitor.start()
        self.reload()

    def _stop_all(self) -> None:
        result = self._svc.stop_all("gui")
        self._status.setText(_t("home.stopped_all") +
                            f" ({json.dumps(result, ensure_ascii=False)})")


class ChatScreen(QWidget):
    """Чат: потоковый вывод, Stop, выбор движка, L1-память, provenance."""

    def __init__(self, services, parent=None):
        super().__init__(parent)
        self._svc = services
        self._thread: QThread | None = None
        self._worker: GenerationWorker | None = None

        root = QVBoxLayout(self)
        title = QLabel(_t("chat.title"))
        title.setObjectName("h1")
        root.addWidget(title)

        top = QHBoxLayout()
        self._engine = QComboBox()
        self._engine.currentTextChanged.connect(self._select_engine)
        self._memory_cb = QCheckBox(_t("chat.use_memory"))
        self._remember_cb = QCheckBox(_t("chat.remember"))
        top.addWidget(QLabel(_t("chat.engine") + ":"))
        top.addWidget(self._engine)
        top.addWidget(self._memory_cb)
        top.addWidget(self._remember_cb)
        top.addStretch(1)
        root.addLayout(top)

        self._view = QTextBrowser()
        self._view.setOpenExternalLinks(False)
        self._state = StateView(self._view)
        root.addWidget(self._state, 1)

        self._prompt = QLineEdit()
        self._prompt.setPlaceholderText(_t("chat.prompt"))
        self._prompt.returnPressed.connect(self._send)
        self._send_btn = QPushButton(_t("chat.send"))
        self._send_btn.setObjectName("primary")
        self._send_btn.clicked.connect(self._send)
        self._stop_btn = QPushButton(_t("chat.stop"))
        self._stop_btn.setObjectName("danger")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._stop)
        row = QHBoxLayout()
        row.addWidget(self._prompt, 3)
        row.addWidget(self._send_btn)
        row.addWidget(self._stop_btn)
        root.addLayout(row)

        self._provenance = QLabel("")
        self._provenance.setWordWrap(True)
        root.addWidget(self._provenance)
        self.reload()

    def reload(self) -> None:
        self._engine.blockSignals(True)
        self._engine.clear()
        for cap in self._svc.models.capabilities():
            label = f"{cap.provider}" + ("" if cap.available
                                          else f" ({_t('common.unknown')})")
            self._engine.addItem(label, cap.provider)
            if cap.available and self._svc.models.active_engine == cap.provider:
                self._engine.setCurrentIndex(self._engine.count() - 1)
        self._engine.blockSignals(False)
        if not self._view.toPlainText():
            self._state.show_empty(_t("chat.untrusted"))

    def _select_engine(self, label: str) -> None:
        provider = self._engine.currentData()
        if provider is None:
            return
        try:
            self._svc.models.select_engine(provider)
        except Exception as exc:  # noqa: BLE001
            self._provenance.setText(f"{_t('common.error')}: {exc}")

    def _send(self) -> None:
        prompt = self._prompt.text().strip()
        if not prompt or self._thread is not None:
            return
        self._last_prompt = prompt
        self._view.append(f"<b>&gt; {prompt}</b>")
        self._prompt.clear()
        self._send_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)
        self._provenance.setText(_t("common.loading"))
        self._thread = QThread(self)
        self._worker = GenerationWorker(
            self._svc, prompt, use_memory=self._memory_cb.isChecked(),
            max_tokens=128)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._worker.chunk.connect(
            lambda text: self._view.insertPlainText(text))
        self._worker.finished.connect(self._finished)
        self._worker.failed.connect(self._failed)
        self._thread.start()

    def _stop(self) -> None:
        if self._worker is not None and self._worker._chat_id:
            self._svc.chat.cancel(self._worker._chat_id)
        self._stop_btn.setEnabled(False)

    def _cleanup_thread(self) -> None:
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait(3000)
            self._thread = None
            self._worker = None

    def _finished(self, result: dict) -> None:
        self._cleanup_thread()
        self._send_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)
        self._state.show_content()
        self._view.append("<br>")
        if result.get("cancelled"):
            self._provenance.setText(_t("chat.cancelled"))
        else:
            provenance = result.get("provenance", {})
            self._provenance.setText(
                f"{_t('chat.provenance')}: {provenance.get('provider')} / "
                f"{provenance.get('engine_kind')} / "
                f"model={provenance.get('model')} — "
                + _t("chat.untrusted"))
        if self._remember_cb.isChecked():
            space = self._svc.ctx.user_space
            try:
                self._svc.chat.remember_turn(
                    space, getattr(self, "_last_prompt", ""),
                    result.get("answer", ""))
            except Exception:  # noqa: BLE001
                pass

    def _failed(self, message: str) -> None:
        self._cleanup_thread()
        self._send_btn.setEnabled(True)
        self._stop_btn.setEnabled(False)
        self._provenance.setText(f"{_t('common.error')}: {message}")
        self._view.append(f"<i>{message}</i><br>")
        if "не обучена" in message or "not trained" in message:
            self._provenance.setText(_t("chat.no_engine"))
