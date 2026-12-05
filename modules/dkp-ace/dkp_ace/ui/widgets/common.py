# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Общие виджеты ACE: переключатель содержимого/загрузки/пустого состояния
и фоновый воркер генерации (UI не блокируется длительным I/O; ACE-R14)."""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt, QThread, Signal
from PySide6.QtWidgets import QLabel, QStackedLayout, QWidget

from dkp_ace.i18n import _t


class StateView(QWidget):
    """QStackedLayout: [0] контент-виджет, [1] пустое состояние,
    [2] загрузка. Контролируется show_content/show_empty/show_loading."""

    def __init__(self, content: QWidget):
        super().__init__()
        layout = QStackedLayout(self)
        layout.addWidget(content)
        self._empty = QLabel("")
        self._empty.setWordWrap(True)
        self._empty.setObjectName("empty")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty)
        self._loading = QLabel(_t("common.loading"))
        self._loading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._loading)
        self._layout = layout

    def show_content(self) -> None:
        self._layout.setCurrentIndex(0)

    def show_empty(self, message: str) -> None:
        self._empty.setText(message)
        self._layout.setCurrentIndex(1)

    def show_loading(self) -> None:
        self._layout.setCurrentIndex(2)


class GenerationWorker(QObject):
    """Потоковая генерация вне UI-потока: чанки приходят сигналами
    (ACE-R14: никакого блокирования GUI инференсом; Stop — отмена)."""

    chunk = Signal(str)
    finished = Signal(dict)   # {answer, provenance, cancelled, error}
    failed = Signal(str)

    def __init__(self, services, prompt: str, use_memory: bool,
                 max_tokens: int, seed=None):
        super().__init__()
        self._services = services
        self._prompt = prompt
        self._use_memory = use_memory
        self._max_tokens = max_tokens
        self._seed = seed
        self._chat_id = None

    def run(self) -> None:
        try:
            def on_chunk(chunk):
                self.chunk.emit(chunk.text)

            result = self._services.chat.chat(
                self._prompt, use_memory=self._use_memory,
                max_tokens=self._max_tokens, seed=self._seed,
                on_chunk=on_chunk)
            self._chat_id = result.get("chat_id")
            self.finished.emit(result)
        except Exception as exc:  # noqa: BLE001 — ошибка в сигнал
            self.failed.emit(f"{type(exc).__name__}: {exc}")
