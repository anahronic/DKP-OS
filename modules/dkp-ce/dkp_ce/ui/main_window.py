# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Главное окно DKP-CE и embedding-фабрика для встраивания в DKP-OS (ТЗ §10).

CEWindow — QWidget (не QMainWindow), пригодный для встраивания: хост даёт
parent, CE не создаёт QApplication и не владеет event loop. Standalone-режим
(``dkp_ce/__main__.py``) создаёт QApplication сам и использует ТОТ ЖЕ Engine.

Embedding: ``create_embedded_widget(host: HostContext) -> CEWindow``:
* без monkeypatch хоста и без правок его исходников;
* изолированный профиль (DKP_CE_PROFILE_DIR или хостовый user_data_path);
* команды ``community.*`` регистрируются через ``host.register_command`` если
  хост предоставляет реестр (после аудита исходников хоста маппинг уточняет
  интегратор — см. docs/CLAUDE_INTEGRATION.md);
* shutdown: ``host.shutdown_hook`` и ``CEWindow.shutdown()`` (чистое
  закрытие БД, отмена фоновых задач; ошибки хоста не мешают запуску OS).
"""
from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget,
                                QListWidgetItem, QPushButton, QStackedLayout,
                                QVBoxLayout, QWidget)

from dkp_ce.application import Services, build_context, shutdown_context
from dkp_ce.i18n import _t, set_language, is_rtl, on_language_change
from dkp_ce.ports import HostContext
from dkp_ce.ui.screens.home import HomeScreen
from dkp_ce.ui.screens.catalog import CatalogScreen
from dkp_ce.ui.screens.idea_wizard import IdeaWizardScreen
from dkp_ce.ui.screens.workspace_screen import WorkspaceScreen
from dkp_ce.ui.screens.review_screen import ReviewScreen
from dkp_ce.ui.screens.hub_screen import HubScreen
from dkp_ce.ui.screens.misc_screens import (PortfolioScreen, SettingsScreen,
                                            SkillsScreen)
from dkp_ce.ui.theme import apply_theme

NAV_ITEMS = [
    ("home", "nav.home"),
    ("catalog", "nav.catalog"),
    ("idea", "nav.idea"),
    ("workspace", "nav.workspace"),
    ("review", "nav.review"),
    ("hub", "nav.hub"),
    ("portfolio", "nav.portfolio"),
    ("skills", "nav.skills"),
    ("settings", "nav.settings"),
]


class CEWindow(QWidget):
    """Встраиваемое окно CE: та же логика, что и в standalone (ТЗ §10)."""

    def __init__(self, services: Services, host: Optional[HostContext] = None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._svc = services
        self._host = host
        self.setObjectName("dkp_ce_root")

        # локализация из хоста/профиля
        language = (host.locale if host and host.locale
                    else services.ctx.language)
        set_language(language)

        root = QHBoxLayout(self)
        self._nav = QListWidget()
        self._nav.setMaximumWidth(230)
        for screen_id, key in NAV_ITEMS:
            self._nav.addItem(QListWidgetItem(_t(key)))
            self._nav.item(self._nav.count() - 1).setData(
                Qt.ItemDataRole.UserRole, screen_id)
        self._nav.currentRowChanged.connect(self._switch)
        root.addWidget(self._nav)

        self._stack = QStackedLayout()
        self._screens: dict[str, QWidget] = {}
        for screen_id in ("home", "catalog", "idea", "workspace", "review",
                          "hub", "portfolio", "skills", "settings"):
            self._screens[screen_id] = self._make_screen(screen_id)
            self._stack.addWidget(self._screens[screen_id])
        root.addLayout(self._stack, 1)

        self._apply_rtl()
        self._nav.setCurrentRow(0)
        self._register_host_commands()
        self._unobserve = on_language_change(lambda _lang: self.retranslate())

    def retranslate(self) -> None:
        """Перевести навигацию на текущий язык (после смены языка)."""
        for row, (screen_id, key) in enumerate(NAV_ITEMS):
            self._nav.item(row).setText(_t(key))
        self._apply_rtl()

    # -- фабрика экранов --------------------------------------------------------

    def _make_screen(self, screen_id: str) -> QWidget:
        navigate = self.navigate
        if screen_id == "home":
            return HomeScreen(self._svc, navigate)
        if screen_id == "catalog":
            return CatalogScreen(self._svc, navigate)
        if screen_id == "idea":
            return IdeaWizardScreen(self._svc, navigate)
        if screen_id == "workspace":
            return WorkspaceScreen(self._svc, navigate)
        if screen_id == "review":
            return ReviewScreen(self._svc, navigate)
        if screen_id == "hub":
            return HubScreen(self._svc, navigate)
        if screen_id == "portfolio":
            return PortfolioScreen(self._svc, navigate)
        if screen_id == "skills":
            return SkillsScreen(self._svc, navigate)
        return SettingsScreen(self._svc, navigate)

    # -- навигация ---------------------------------------------------------------

    def _switch(self, row: int) -> None:
        if row < 0:
            return
        screen_id = self._nav.item(row).data(Qt.ItemDataRole.UserRole)
        self._stack.setCurrentWidget(self._screens[screen_id])
        widget = self._screens[screen_id]
        if hasattr(widget, "reload"):
            try:
                widget.reload()
            except Exception:  # noqa: BLE001 — экран сам показывает ошибки
                pass

    def navigate(self, screen_id: str, **params: Any) -> None:
        """Навигация между экранами (используется и хостовыми командами)."""
        for row in range(self._nav.count()):
            if self._nav.item(row).data(Qt.ItemDataRole.UserRole) == screen_id:
                self._nav.setCurrentRow(row)
                break
        widget = self._screens.get(screen_id)
        if widget is None:
            return
        if screen_id == "catalog" and params.get("task_id"):
            widget.reload(select_task_id=params["task_id"])
        elif screen_id == "workspace" and params.get("contribution_id"):
            widget.reload(contribution_id=params["contribution_id"])

    # -- RTL / тема ---------------------------------------------------------------

    def _apply_rtl(self) -> None:
        if is_rtl():
            self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        else:
            self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)

    # -- команды хоста (ТЗ §10) ------------------------------------------------------

    def _register_host_commands(self) -> None:
        """Регистрация community.* в реестре команд хоста, если он передан.

        Хост передаёт ``register_command(command_id, title, callable)``.
        Если реестра нет (standalone) — команды доступны только внутри CE.
        Фактический маппинг на реестр DKP-OS (core/commands.py COMMANDS)
        выполняет интегратор; см. docs/CLAUDE_INTEGRATION.md.
        """
        if self._host is None or not getattr(self._host, "register_command", None):
            return
        def _open():
            self.navigate("home")
        def _new_idea():
            self.navigate("idea")
        def _tasks():
            self.navigate("catalog")
        def _contributions():
            self.navigate("workspace")
        def _settings():
            self.navigate("settings")
        try:
            self._host.register_command("community.open", "DKP CE", _open)
            self._host.register_command("community.new_idea",
                                        _t("nav.idea"), _new_idea)
            self._host.register_command("community.tasks",
                                        _t("nav.catalog"), _tasks)
            self._host.register_command("community.contributions",
                                        _t("nav.workspace"), _contributions)
            self._host.register_command("community.settings",
                                        _t("nav.settings"), _settings)
        except Exception:  # noqa: BLE001 — ошибки хоста не мешают OS
            pass

    # -- жизненный цикл --------------------------------------------------------------

    def shutdown(self) -> None:
        """Чистое завершение: отмена фоновых задач, закрытие БД."""
        unsubscribe = getattr(self, "_unobserve", None)
        if unsubscribe is not None:
            try:
                unsubscribe()
            except Exception:  # noqa: BLE001
                pass
        for screen in self._screens.values():
            runner = getattr(screen, "_runner", None)
            if runner is not None:
                runner.cancel_all()
                runner.wait_all(2000)
        try:
            shutdown_context(self._svc.ctx)
        except Exception:  # noqa: BLE001
            pass

    def closeEvent(self, event) -> None:  # standalone закрывает профиль
        self.shutdown()
        super().closeEvent(event)


def create_embedded_widget(host: HostContext) -> CEWindow:
    """Фабрика встраиваемого виджета CE (ТЗ §10).

    Требует уже созданный QApplication (создаёт его хост); изолированный
    профиль CE; единый Engine со standalone. Никаких monkeypatch хоста.
    """
    app = QApplication.instance()
    if app is None:
        from dkp_ce.domain.errors import DomainErrorCode, Error
        raise Error(DomainErrorCode.INVALID_STATE,
                    "QApplication должен быть создан хостом до встраивания CE "
                    "(standalone: python -m dkp_ce)")
    profile = host.user_data_path or None
    ctx = build_context(profile_dir=profile)
    services = Services(ctx)
    window = CEWindow(services, host=host)
    if host.theme in ("light", "dark"):
        apply_theme(window, host.theme)
    if host.shutdown_hook:
        try:
            host.shutdown_hook(window.shutdown)
        except Exception:  # noqa: BLE001
            pass
    return window
