# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Наблюдение за файлами открытых документов: изменения, внесённые ИИ-агентом или другой программой.

Каждые 1,5 с, при переключении вкладки и при возврате в окно программы открытые вкладки сверяются
с диском (``tab.sync_with_disk()``): документ без несохранённых правок перечитывается, при правках
вкладка показывает предупреждение и автосохранение этот файл не перезаписывает. Проверка — по
времени изменения и размеру файла; содержимое читается, только если они изменились.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication

from ..core.events import BUS
from ..i18n import _t

INTERVAL_MS = 1500


class DiskWatcher(QObject):
    def __init__(self, window, interval=INTERVAL_MS):
        super().__init__(window)
        self.win = window
        self._last = {}
        self.timer = QTimer(self)
        self.timer.setInterval(interval)
        self.timer.timeout.connect(self.check_all)
        app = QGuiApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._app_state)

    def start(self):
        self.timer.start()

    def stop(self):
        self.timer.stop()

    def _app_state(self, state):
        if state == Qt.ApplicationActive:
            self.check_all()

    def tabs(self):
        tabs = self.win.tabs
        return [tabs.widget(k) for k in range(tabs.count())]

    def check_all(self):
        return {id(t): self.check(t) for t in self.tabs()}

    def check(self, tab):
        sync = getattr(tab, "sync_with_disk", None)
        if sync is None or not getattr(tab, "path", None):
            return None
        try:
            state = sync()
        except OSError:
            return None
        if state == "reloaded":
            name = os.path.basename(tab.path)
            self.win.status.showMessage(_t(f"«{name}» обновлён: файл изменён другой программой"), 6000)
            BUS.publish("document.reloaded", {"path": tab.path}, source="shell")
            if hasattr(self.win, "refresh_tab_title"):
                self.win.refresh_tab_title(tab)
        elif state in ("changed", "missing") and self._last.get(id(tab)) != state:  # о конфликте — один раз
            BUS.publish("document.external_conflict", {"path": tab.path, "state": state}, source="shell")
        self._last[id(tab)] = state
        return state
