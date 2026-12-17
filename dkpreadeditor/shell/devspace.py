# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Рабочая среда разработки (S-28 §2, D-089).

Успешное «Открыть папку проекта» показывает одним действием четыре области: терминал с каталогом
проекта, панель Git с состоянием его репозитория, панель агента с контекстом проекта и новую
несохранённую вкладку кода. Повторное открытие того же проекта не множит вкладки и терминалы;
другой проект получает свой терминал и свою вкладку, процессы прежнего проекта не останавливаются.

При открытии ничего не исполняется: агент не запускается и ничего не получает, сетевых операций Git,
``git init``, переключения веток и хуков нет, в терминале не выполняется ни одной команды — только
оболочка пользователя в папке проекта. Файл кода появляется на диске только при сохранении.

Раскладка по умолчанию — редактор в центре, Git слева (рядом с «Файлами»), агент справа, терминал
снизу. Перемещённые и изменённые панели запоминаются для каждого проекта; команда
``view.dev_workspace`` показывает и скрывает три панели, не трогая вкладки.
"""
from __future__ import annotations

import hashlib
import os

from PySide6.QtCore import Qt

from ..utils import settings

LAYOUT_KEY = "devspace/layout/"
_AREAS = {"git": Qt.LeftDockWidgetArea, "agents": Qt.RightDockWidgetArea, "terminal": Qt.BottomDockWidgetArea}
_SIZES = {"git": (300, Qt.Horizontal), "agents": (380, Qt.Horizontal), "terminal": (230, Qt.Vertical)}


def same_path(a, b):
    return bool(a) and bool(b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class DevWorkspace:
    def __init__(self, window):
        self.w = window
        self.action = None

    def make_action(self):
        """Команда ``view.dev_workspace`` (меню «Вид» и «Код»): показать или скрыть три панели."""
        from ..i18n import _t
        a = self.w._act(_t("Рабочая среда разработки"), None, checkable=True, cmd="view.dev_workspace",
                        perms={"ui"}, run=lambda mw, p: mw.devspace.toggle(p["on"]),
                        tip=_t("Показать или скрыть панели Git, агента и терминала"))
        for _name, dock in self.docks():
            dock.visibilityChanged.connect(lambda *_: a.setChecked(self.visible()))
        a.setChecked(self.visible())
        self.action = a
        return a

    # ------------------------------------------------------------------ панели
    def docks(self):
        """Панели рабочей среды: (имя, панель) — в порядке слева направо и снизу."""
        out = []
        for name in ("git", "agents", "terminal"):
            studio = getattr(self.w, name, None)
            panel = getattr(studio, "panel", None)
            if panel is not None:
                out.append((name, panel))
        return out

    def visible(self):
        docks = self.docks()
        return bool(docks) and all(not p.isHidden() for _n, p in docks)   # панель за соседней вкладкой тоже открыта

    def toggle(self, on=None):
        """Показать или скрыть три панели (вкладки документов не меняются)."""
        on = not self.visible() if on is None else on
        root = getattr(self.w.code, "project_root", None)
        if on:
            self._show_docks(root, new_terminal=False)
        else:
            for _n, panel in self.docks():
                panel.hide()
        return on

    def _place(self, name, panel):
        """Скрытая панель возвращается на место раскладки по умолчанию; видимую пользователь уже разместил."""
        if not panel.isHidden() or panel.isFloating():
            return False
        if self.w.dockWidgetArea(panel) != _AREAS[name]:
            self.w.addDockWidget(_AREAS[name], panel)
            if name == "git":
                files = getattr(getattr(self.w, "workspace", None), "files", None)
                if files is not None and self.w.dockWidgetArea(files) == _AREAS["git"]:
                    self.w.tabifyDockWidget(files, panel)
        return True

    def _show_docks(self, root, new_terminal=True):
        placed = []
        for name, panel in self.docks():
            if self._place(name, panel):
                placed.append((name, panel))
            if name == "terminal" and root and new_terminal:
                self.terminal_for(root)        # до показа: панель без сеансов открыла бы свой
            panel.show()
            panel.raise_()
        for name, panel in placed:
            size, orient = _SIZES[name]
            self.w.resizeDocks([panel], [size], orient)
        git = getattr(self.w, "git", None)
        if git is not None:
            git.panel.set_root_from_project()
        agents = getattr(self.w, "agents", None)
        if agents is not None:
            if root:
                agents.panel.project_changed(root)
            agents.panel.refresh_state()

    # ------------------------------------------------------------------ открытие проекта
    def open_project(self, root, previous=None):
        """Показать четыре области для ``root`` (папка уже проверена и привязана к рабочей области;
        раскладку прежнего проекта ``previous`` вызывающий сохранил до смены папки)."""
        self.restore_layout(root)
        self._show_docks(root)
        tab = self.code_tab(root)
        if tab is not None:
            self.w.tabs.setCurrentWidget(tab)
            tab.editor.setFocus()
        return tab

    def terminal_for(self, root):
        """Работающий терминал, запущенный в папке проекта, или новый (команд в нём не выполняется)."""
        term = getattr(self.w, "terminal", None)
        if term is None:
            return None
        for view in term.sessions():
            if getattr(view, "shell_id", None) and view.running and same_path(getattr(view, "cwd", None), root):
                term.panel.tabs.setCurrentWidget(view)
                return view
        return term.new_terminal(cwd=root)

    def code_tab(self, root):
        """Несохранённая вкладка кода проекта: существующая (с правками пользователя) или новая."""
        tabs = self.w.tabs
        for k in range(tabs.count()):
            t = tabs.widget(k)
            if getattr(t, "tab_kind", "") == "code" and not getattr(t, "path", None) and \
                    same_path(getattr(t, "project_root", None), root):
                return t
        return self.w.code.new_file(project_root=root)

    # ------------------------------------------------------------------ раскладка проекта
    @staticmethod
    def _layout_key(root):
        return LAYOUT_KEY + hashlib.sha256(os.path.normcase(os.path.abspath(root)).encode("utf-8")).hexdigest()[:20]

    def save_layout(self, root):
        if root:
            settings().setValue(self._layout_key(root), self.w.saveState())

    def restore_layout(self, root):
        state = settings().value(self._layout_key(root)) if root else None
        if state is None:
            return False
        return bool(self.w.restoreState(state))
