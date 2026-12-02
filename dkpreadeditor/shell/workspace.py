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

from PySide6.QtCore import QDir, QSortFilterProxyModel, Qt, Signal
from PySide6.QtWidgets import QDockWidget, QFileSystemModel, QListWidget, QTreeView

from ..core.commands import REGISTRY, CommandError
from ..core.events import BUS
from ..core.schema import object_schema
from ..i18n import _t
from ..utils import settings
from .commands_ui import ensure_command

LOG_EVENTS = ("document.", "command.", "tab.")
HIDDEN_DIRS = {"__pycache__", ".git", ".hg", ".svn", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache",
               ".tox", ".venv", "venv", ".idea", ".vs"}


class _HideServiceDirs(QSortFilterProxyModel):
    """Служебные каталоги (кэши, системы контроля версий, окружения) в дереве не показываются."""

    def filterAcceptsRow(self, row, parent):
        src = self.sourceModel()
        idx = src.index(row, 0, parent)
        return not (src.isDir(idx) and src.fileName(idx) in HIDDEN_DIRS)


class FilesDock(QDockWidget):
    def __init__(self, window):
        super().__init__(_t("Файлы"), window)
        self.setObjectName("dock.files")
        self.model = QFileSystemModel(self)
        self.model.setFilter(QDir.AllDirs | QDir.Files | QDir.NoDotAndDotDot)
        self.proxy = _HideServiceDirs(self)
        self.proxy.setSourceModel(self.model)
        self.tree = QTreeView()
        self.tree.setModel(self.proxy)
        for col in (1, 2, 3):
            self.tree.hideColumn(col)
        self.tree.setHeaderHidden(True)
        self.tree.doubleClicked.connect(self.open_index)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.setWidget(self.tree)
        self.window_ = window
        self.root = None
        self.pinned = None  # папка проекта Code Studio: панель не следует за активной вкладкой

    def set_root(self, folder):
        if self.pinned and folder != self.pinned:
            return
        if folder and os.path.isdir(folder) and folder != self.root:
            self.root = folder
            self.model.setRootPath(folder)
            self.tree.setRootIndex(self.proxy.mapFromSource(self.model.index(folder)))

    def source_index(self, index):
        """Индекс модели файлов для индекса дерева (дерево показывает фильтрующую модель)."""
        return self.proxy.mapToSource(index) if index.isValid() and index.model() is self.proxy else index

    def pin_root(self, folder):
        """Закрепить панель на папке проекта (None — снова следовать за активной вкладкой)."""
        self.pinned = None
        if folder:
            self.set_root(folder)
            self.pinned = folder
            self.setWindowTitle(_t("Проект: ") + os.path.basename(os.path.normpath(folder)))
        else:
            self.setWindowTitle(_t("Файлы"))

    def _context_menu(self, pos):
        code = getattr(self.window_, "code", None)
        if code is not None:
            code.files_menu(self, pos)

    def open_index(self, index):
        path = self.model.filePath(self.source_index(index))
        code = getattr(self.window_, "code", None)
        if path and os.path.isfile(path) and self.pinned and code is not None:
            from ..core.formats import REGISTRY as FORMATS
            det = FORMATS.detect(path)
            if det is not None and det.format.id in ("source", "text", "markdown", "html"):
                code.open_file(path)  # в папке проекта текстовые файлы открываются как код
                return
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
        root = settings().value("code/project_root", "")
        if root and os.path.isdir(root) and getattr(self.w, "code", None) is not None:
            self.w.code.project_root = root
            self.files.pin_root(root)  # папка проекта Code Studio — как в прошлый раз
        if settings().value("session/restore", False, type=bool):
            self.restore_session()
