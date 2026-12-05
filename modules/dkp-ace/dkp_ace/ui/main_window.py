# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Главное окно DKP-ACE и embedding-фабрика (ACE-R02; контракты 14/15).

ACEWindow — QWidget (НЕ QMainWindow): пригоден для встраивания в DKP-OS.
Standalone (``python -m dkp_ace``) создаёт QApplication сам и использует
ТОТ ЖЕ Services. Подсистема не создаёт QApplication в embedded-режиме, не
меняет таблицу стилей приложения и язык хоста, пишет только в свой профиль.
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QStackedLayout, QWidget)

from dkp_ace.application import Services
from dkp_ace.i18n import _t, is_rtl, on_language_change, set_language
from dkp_ace.ui.screens.adaptive import (LabScreen, LearningScreen,
                                         SkillsScreen, SleepScreen)
from dkp_ace.ui.screens.home import ChatScreen, HomeScreen
from dkp_ace.ui.screens.infrastructure import (HardwareScreen, MemoryScreen,
                                                ResourcesScreen)
from dkp_ace.ui.screens.system_screens import (HelpScreen, JobsScreen,
                                               SettingsScreen)
from dkp_ace.ui.theme import apply_theme

NAV_ITEMS = [
    ("home", "nav.home"),
    ("chat", "nav.chat"),
    ("hardware", "nav.hardware"),
    ("resources", "nav.resources"),
    ("memory", "nav.memory"),
    ("sleep", "nav.sleep"),
    ("skills", "nav.skills"),
    ("learning", "nav.learning"),
    ("lab", "nav.lab"),
    ("jobs", "nav.jobs"),
    ("settings", "nav.settings"),
    ("help", "nav.help"),
]

SCREEN_FACTORIES = {
    "home": HomeScreen, "chat": ChatScreen, "hardware": HardwareScreen,
    "resources": ResourcesScreen, "memory": MemoryScreen,
    "sleep": SleepScreen, "skills": SkillsScreen,
    "learning": LearningScreen, "lab": LabScreen, "jobs": JobsScreen,
    "help": HelpScreen,
}


class ACEWindow(QWidget):
    """Встраиваемое окно ACE: те же сервисы, что в CLI и API."""

    def __init__(self, services: Services, parent: Optional[QWidget] = None, *, language: Optional[str] = None,
                 host_theme: bool = False):
        super().__init__(parent)
        self._svc = services
        self.setObjectName("dkp_ace_root")

        # DKP OS (ACE-U01): во встроенном режиме — язык хоста и тема хоста (своя таблица стилей не ставится)
        language = language or services.ctx.storage.setting_get("language", "ru")
        set_language(language)
        self._host_theme = host_theme
        if not host_theme:
            theme = services.ctx.storage.setting_get("theme", "light")
            apply_theme(self, theme)

        root = QHBoxLayout(self)
        self._nav = QListWidget()
        self._nav.setMaximumWidth(220)
        for screen_id, key in NAV_ITEMS:
            self._nav.addItem(QListWidgetItem(_t(key)))
            self._nav.item(self._nav.count() - 1).setData(
                Qt.ItemDataRole.UserRole, screen_id)
        self._nav.currentRowChanged.connect(self._switch)
        root.addWidget(self._nav)

        self._stack = QStackedLayout()
        self._screens: dict[str, QWidget] = {}
        for screen_id, key in NAV_ITEMS:
            if screen_id == "settings":
                screen = SettingsScreen(services,
                                        on_theme_change=lambda t: None if self._host_theme
                                        else apply_theme(self, t))   # DKP OS: тема хоста
            else:
                factory = SCREEN_FACTORIES[screen_id]
                screen = factory(services)
            self._screens[screen_id] = screen
            self._stack.addWidget(screen)
        root.addLayout(self._stack)

        self.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if is_rtl()
            else Qt.LayoutDirection.LeftToRight)
        on_language_change(self._retranslate)

    def _switch(self, row: int) -> None:
        if row < 0:
            return
        screen_id = self._nav.item(row).data(Qt.ItemDataRole.UserRole)
        screen = self._screens.get(screen_id)
        if screen is not None:
            screen.reload()
            self._stack.setCurrentWidget(screen)

    def _retranslate(self) -> None:
        for index, (screen_id, key) in enumerate(NAV_ITEMS):
            self._nav.item(index).setText(_t(key))
        self.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if is_rtl()
            else Qt.LayoutDirection.LeftToRight)

    def reload(self) -> None:
        self._switch(self._nav.currentRow())

    def shutdown(self) -> None:
        self._svc.shutdown()


def create_embedded_widget(host, parent: Optional[QWidget] = None):
    """Фабрика для хоста (dkp-plugin.json → adapters.host_embedded)."""
    from dkp_ace.adapters.host_embedded import create_embedded_widget as factory
    return factory(host, parent)
