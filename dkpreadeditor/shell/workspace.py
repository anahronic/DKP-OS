# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Прототип универсальной рабочей среды (DKP-DEV-001.12).

* Док-панели: «Файлы» (дерево каталога активного документа) и «Журнал» (события шины: открытие и
  сохранение документов, выполнение команд). Панели перемещаются, закрепляются и плавают; раскладка
  сохраняется между запусками.
* Сеанс: список открытых вкладок и активная вкладка сохраняются при закрытии окна. Восстановление при
  запуске включается командой ``workspace.restore_on_start`` (по умолчанию выключено — как в 1.4).
  Команда ``workspace.restore_session`` открывает вкладки прошлого сеанса вручную.
* Команда ``file.open_path`` открывает файл по пути — для скриптов, панели файлов и агентов.

Все действия — команды реестра (ADR-0003).
"""
import os

from PySide6.QtCore import QDir, Qt, Signal
from PySide6.QtWidgets import QDockWidget, QFileSystemModel, QListWidget, QTreeView

from ..core.commands import REGISTRY, CommandError
from ..core.events import BUS
from ..core.schema import object_schema
from ..i18n import _t
from ..utils import settings
from .commands_ui import ensure_command

LOG_EVENTS = ("document.", "command.", "tab.")


class FilesDock(QDockWidget):
    def __init__(self, window):
        super().__init__(_t("Файлы"), window)
        self.setObjectName("dock.files")
        self.model = QFileSystemModel(self)
        self.model.setFilter(QDir.AllDirs | QDir.Files | QDir.NoDotAndDotDot)
        self.tree = QTreeView()
        self.tree.setModel(self.model)
        for col in (1, 2, 3):
            self.tree.hideColumn(col)
        self.tree.setHeaderHidden(True)
        self.tree.doubleClicked.connect(self.open_index)
        self.setWidget(self.tree)
        self.root = None

    def set_root(self, folder):
        if folder and os.path.isdir(folder) and folder != self.root:
            self.root = folder
            self.model.setRootPath(folder)
            self.tree.setRootIndex(self.model.index(folder))

    def open_index(self, index):
        path = self.model.filePath(index)
        if path and os.path.isfile(path):
            try:
                REGISTRY.execute("file.open_path", {"path": path})
            except CommandError:
                pass


class LogDock(QDockWidget):
    eventArrived = Signal(object)

    def __init__(self, window, limit=500):
        super().__init__(_t("Журнал"), window)
        self.setObjectName("dock.log")
        self.list = QListWidget()
        self.setWidget(self.list)
        self.limit = limit
        self.eventArrived.connect(self._append)  # из другого потока — через очередь событий Qt
        self._sub = BUS.subscribe("*", self._on_event)
        self.destroyed.connect(lambda *_: self._sub.cancel())

    def _on_event(self, ev):
        if ev.name.startswith(LOG_EVENTS):
            self.eventArrived.emit(ev)

    def _append(self, ev):
        d = ev.data
        detail = d.get("id") or d.get("path") or d.get("title") or ""
        extra = f" [{d['code']}]" if d.get("code") else ""
        self.list.addItem(f"{ev.name}  {detail}{extra}")
        while self.list.count() > self.limit:
            self.list.takeItem(0)
        self.list.scrollToBottom()


class Workspace:
    def __init__(self, window):
        self.w = window
        self.files = FilesDock(window)
        self.log = LogDock(window)
        for dock in (self.files, self.log):
            window.addDockWidget(Qt.LeftDockWidgetArea if dock is self.files else Qt.BottomDockWidgetArea, dock)
            dock.hide()
        self._register_commands()
        self._follow_sub = BUS.subscribe("tab.activated", lambda ev: self.follow(ev.data.get("path")))
        window.destroyed.connect(lambda *_: self._follow_sub.cancel())

    # ---------------------------------------------------------- команды
    def _register_commands(self):
        ensure_command("file.open_path", _t("Открыть файл по пути"),
                       lambda mw, p: mw.open_path(p["path"]) is not None, permissions={"read"},
                       description=_t("Открывает файл в подходящей студии"), result={"type": "boolean"},
                       params=object_schema({"path": {"type": "string", "minLength": 1}}, required=["path"]))

    def menu_actions(self):
        """Действия для меню «Вид → Панели» (создаются окном через _act, чтобы стать командами)."""
        A = self.w._act
        acts = [
            A(_t("Панель «Файлы»"), None, checkable=True, cmd="view.panel_files",
              run=lambda mw, p: mw.workspace.files.setVisible(p["on"])),
            A(_t("Панель «Журнал»"), None, checkable=True, cmd="view.panel_log",
              run=lambda mw, p: mw.workspace.log.setVisible(p["on"])),
            A(_t("Восстанавливать вкладки при запуске"), None, checkable=True, cmd="workspace.restore_on_start",
              run=lambda mw, p: settings().setValue("session/restore", p["on"])),
            A(_t("Открыть вкладки прошлого сеанса"), None, cmd="workspace.restore_session", perms={"read"},
              run=lambda mw, p: mw.workspace.restore_session()),
        ]
        acts[0].setChecked(self.files.isVisible())
        acts[1].setChecked(self.log.isVisible())
        acts[2].setChecked(settings().value("session/restore", False, type=bool))
        self.files.visibilityChanged.connect(acts[0].setChecked)
        self.log.visibilityChanged.connect(acts[1].setChecked)
        return acts

    # ---------------------------------------------------------- состояние
    def follow(self, path):
        if path:
            self.files.set_root(os.path.dirname(path))

    def session_paths(self):
        tabs = self.w.tabs
        paths = []
        for k in range(tabs.count()):
            t = tabs.widget(k)
            p = getattr(t, "main_file", None) or getattr(t, "path", None)
            if p and os.path.exists(p):
                paths.append(p)
        cur = tabs.currentWidget()
        active = getattr(cur, "main_file", None) or getattr(cur, "path", None)
        return paths, active

    def save(self):
        paths, active = self.session_paths()
        s = settings()
        s.setValue("session/tabs", paths)
        s.setValue("session/active", active or "")
        s.setValue("workspace/state", self.w.saveState())

    def restore_session(self):
        s = settings()
        paths = [p for p in (s.value("session/tabs", [], type=list) or []) if os.path.exists(p)]
        active = s.value("session/active", "")
        tab_for_active = None
        for p in paths:
            tab = self.w.open_path(p)
            if p == active:
                tab_for_active = tab
        if tab_for_active is not None:
            self.w.tabs.setCurrentWidget(tab_for_active)
        return len(paths)

    def startup(self):
        state = settings().value("workspace/state")
        if state is not None:
            self.w.restoreState(state)
        if settings().value("session/restore", False, type=bool):
            self.restore_session()
