# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Подсистемы DKP OS в оболочке (S-25 §11, контракт 15, ADR-0019).

* ``ScopedUi`` — порт ``ui`` модуля (контракт 15, версия 1.0): модуль добавляет свою панель в главное окно
  (``add_dock``); имена панелей — в пространстве модуля; язык и тема — хоста (``locale``,
  ``on_theme_changed``); ``QApplication`` и таблицу стилей модуль не трогает. При отключении модуля его
  панели убираются.
* ``ModulesDialog`` — единое окно управления подсистемами: состояние и уровень доверия, запрошенные права
  (включение — только после одобрения пользователем, CT-PLG-004), открыть, отключить, диагностика, сброс
  ошибок, установка внешнего модуля из пакета, удаление внешнего модуля.
"""
from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QDockWidget, QFileDialog, QHBoxLayout, QLabel, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..core.api import ContractError
from ..i18n import _t, language
from ..utils import APP_NAME

CONTRACT_VERSION = "1.1"
STATE_TITLES = {"discovered": "не прошёл проверку", "verified": "проверен, выключен", "enabled": "включён",
                "active": "работает", "disabled": "выключен", "failed": "сбой"}
TRUST_TITLES = {"bundled": "встроенный", "external": "внешний (только отдельный процесс)"}


class ScopedUi:
    """Порт интерфейса модуля: только его собственные панели, вкладки, меню и обработчики форматов; всё
    снимается при отключении модуля.

    Версия 1.1 (DKP-DEV-011, ADR-0024): ``add_tab`` — вкладка документа модуля в общей области вкладок (протокол
    вкладки: ``path``, ``modified``, ``title``, ``save``/``save_as``/``undo``/``redo``/``zoom``, ``close_document``);
    ``register_handler`` — обработчик форматов в реестре (идентификатор — в пространстве модуля); ``add_menu`` —
    меню модуля; ``dialog_parent`` — родитель модальных диалогов; ``status`` — строка состояния. При отключении
    вкладки с несохранёнными изменениями сначала пишут копию восстановления (``emergency_snapshot``)."""

    def __init__(self, window, module_id: str):
        self.window, self.module_id = window, module_id
        self.docks: dict[str, QDockWidget] = {}
        self.tabs: list = []
        self.menus: list = []
        self.handlers: list[str] = []
        self.closed = False

    def _alive(self):
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")

    # ------------------------------------------------------------------ 1.1: вкладки, меню, форматы
    def add_tab(self, widget):
        """Вкладка документа модуля в общей области вкладок DKP OS."""
        self._alive()
        widget.module_tab = True
        widget.module_id = self.module_id
        self.tabs.append(widget)
        widget.destroyed.connect(lambda *_a, w=widget: self.tabs.remove(w) if w in self.tabs else None)
        return self.window.add_module_tab(widget)

    def register_handler(self, handler_id: str, title: str, formats, open_fn, priority: int = 0):
        """Обработчик форматов: ``open_fn(path)`` возвращает вкладку (добавленную ``add_tab``) или None."""
        self._alive()
        from ..core.handlers import REGISTRY as HANDLERS, Handler
        hid = f"{self.module_id}:{handler_id}"
        HANDLERS.unregister(hid)
        HANDLERS.register(Handler(hid, title, tuple(formats), lambda host, path, _det: open_fn(path),
                                  priority=int(priority)))
        self.handlers.append(hid)
        return hid

    def add_menu(self, object_name: str, title: str):
        """Меню модуля в строке меню (перед «Справкой»)."""
        self._alive()
        mb = self.window.menuBar()
        menu = QMenu(title, mb)
        menu.setObjectName(f"{self.module_id}.{object_name}")
        help_action = next((a for a in mb.actions() if a.menu() is not None and
                            a.menu().objectName() == "menu.help"), None)
        if help_action is not None:
            mb.insertMenu(help_action, menu)
        else:
            mb.addMenu(menu)
        self.menus.append(menu)
        return menu

    def dialog_parent(self):
        self._alive()
        return self.window

    def status(self, text: str, ms: int = 5000):
        if not self.closed:
            self.window.status.showMessage(text, ms)

    def current_tab(self):
        w = self.window.tabs.currentWidget()
        return w if w in self.tabs else None

    def current_host_tab_path(self):
        """Путь файла текущей вкладки DKP OS (например, изображения в просмотрщике) — только путь, без доступа к
        содержимому вкладки другой студии."""
        w = self.window.tabs.currentWidget()
        return getattr(w, "path", None) if w is not None else None

    def add_dock(self, object_name: str, title: str, widget, area: str = "right") -> QDockWidget:
        if self.closed:
            raise ContractError("unavailable", "модуль отключён")
        name = f"{self.module_id}.{object_name}"
        old = self.docks.pop(name, None)
        if old is not None:
            self.window.removeDockWidget(old)
            old.deleteLater()
        dock = QDockWidget(title, self.window)
        dock.setObjectName(name)
        dock.setWidget(widget)
        where = {"left": Qt.LeftDockWidgetArea, "bottom": Qt.BottomDockWidgetArea}.get(area, Qt.RightDockWidgetArea)
        self.window.addDockWidget(where, dock)
        dock.show()
        dock.raise_()
        self.docks[name] = dock
        return dock

    def locale(self) -> str:
        return language()

    def close(self):
        if self.closed:
            return
        self.closed = True
        from ..core.handlers import REGISTRY as HANDLERS
        for hid in self.handlers:
            HANDLERS.unregister(hid)
        self.handlers.clear()
        kept = 0
        for tab in list(self.tabs):
            try:
                if getattr(tab, "modified", False) and callable(getattr(tab, "emergency_snapshot", None)):
                    tab.emergency_snapshot()       # несохранённая работа — в копию восстановления до закрытия
                    kept += 1
                self.window.close_module_tab(tab)
            except RuntimeError:
                pass
        self.tabs.clear()
        if kept:
            self.window.status.showMessage(_t(f"Подсистема отключена: несохранённые документы ({kept}) сохранены "
                                              "как копии восстановления"), 15000)
        for menu in self.menus:
            try:
                self.window.menuBar().removeAction(menu.menuAction())
                menu.deleteLater()
            except RuntimeError:
                pass
        self.menus.clear()
        for dock in self.docks.values():
            try:
                self.window.removeDockWidget(dock)
                dock.deleteLater()
            except RuntimeError:
                pass
        self.docks.clear()


def ask_permissions(parent, info: dict):
    """Окно одобрения прав модуля (CT-PLG-004). Возвращает список одобренных или None (отказ)."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(_t("Включить подсистему"))
    lay = QVBoxLayout(dlg)
    text = QLabel(_t(f"Подсистема «{info['name']}» {info['version']} ({info['license']}) запрашивает права. "
                     "Отметьте те, что разрешаете; остальные функции подсистемы будут отключены."))
    text.setWordWrap(True)
    lay.addWidget(text)
    boxes = []
    for perm in info["permissions"]:
        b = QCheckBox(perm)
        b.setChecked(perm in info.get("granted", []))
        lay.addWidget(b)
        boxes.append(b)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addWidget(bb)
    if dlg.exec() != QDialog.Accepted:
        return None
    return [b.text() for b in boxes if b.isChecked()]


class ModulesDialog(QDialog):
    def __init__(self, win, manager):
        super().__init__(win)
        self.win, self.manager = win, manager
        self.setWindowTitle(_t("Подсистемы DKP OS"))
        self.resize(900, 520)
        lay = QVBoxLayout(self)
        info = QLabel(_t("Подсистемы включаются только вашим решением и получают только одобренные права. DKP OS "
                         "работает без любой из них; сбой подсистемы не останавливает DKP OS. Внешние модули в "
                         "процесс DKP OS не загружаются."))
        info.setWordWrap(True)
        lay.addWidget(info)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels([_t("Подсистема"), _t("Версия"), _t("Доверие"), _t("Состояние"),
                                              _t("Лицензия")])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self.show_details)
        lay.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(170)
        lay.addWidget(self.details)
        row = QHBoxLayout()
        self.buttons = {}
        for key, title, fn in (("enable", _t("Включить…"), self.enable), ("open", _t("Открыть"), self.open_module),
                               ("disable", _t("Отключить"), self.disable), ("reset", _t("Сбросить ошибки"), self.reset),
                               ("install", _t("Установить из файла…"), self.install),
                               ("remove", _t("Удалить"), self.remove)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
            self.buttons[key] = b
        row.addStretch(1)
        close = QPushButton(_t("Закрыть"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self._rows: list[dict] = []
        manager.listeners.append(self.refresh)
        self.refresh(rediscover=True)

    def refresh(self, rediscover: bool = False):
        cur = self.current()
        rows = self.manager.discover() if rediscover else self.manager.list()
        self._rows = rows
        self.table.setRowCount(len(rows))
        for r, d in enumerate(rows):
            cells = (d["name"], d["version"], _t(TRUST_TITLES.get(d["trust"], d["trust"])),
                     _t(STATE_TITLES.get(d["state"], d["state"])), d["license"])
            for c, v in enumerate(cells):
                self.table.setItem(r, c, QTableWidgetItem(v))
            if cur and d["id"] == cur["id"]:
                self.table.selectRow(r)
        self.table.resizeColumnsToContents()
        self.show_details()

    def current(self):
        r = self.table.currentRow()
        return self._rows[r] if 0 <= r < len(self._rows) else None

    def show_details(self):
        d = self.current()
        for b in self.buttons.values():
            b.setEnabled(d is not None)
        self.buttons["install"].setEnabled(True)
        if d is None:
            self.details.clear()
            return
        self.buttons["remove"].setEnabled(d["trust"] == "external")
        self.buttons["open"].setEnabled(d["enabled"] and d["widget"])
        lines = [d["description"] or d["name"], f"{_t('Изоляция')}: {d['isolation']}",
                 f"{_t('Запрошенные права')}: {', '.join(d['permissions']) or '—'}",
                 f"{_t('Одобренные права')}: {', '.join(d['granted']) or '—'}"]
        if d["problems"]:
            lines.append(_t("Ошибки манифеста: ") + "; ".join(d["problems"]))
        if d["reasons"]:
            lines.append(_t("Несовместимость: ") + "; ".join(d["reasons"]))
        if d["error"]:
            lines.append(_t("Последняя ошибка: ") + d["error"])
        self.details.setPlainText("\n".join(lines))

    def _run(self, fn, *a):
        try:
            return fn(*a)
        except ContractError as e:
            QMessageBox.warning(self, APP_NAME, e.message or e.code)
            return None
        finally:
            self.refresh()

    def _dependencies(self, d) -> bool:
        """Группы зависимостей модуля (манифест ``dependencies``): обязательных нет — модуль не включается, а
        установка предлагается; необязательных нет — пользователь узнаёт, какие функции будут отключены."""
        deps = getattr(self.win, "deps", None)
        man = self.manager.get(d["id"]).manifest.get("dependencies") or {}
        if deps is None or not man:
            return True
        missing = [g for g in man.get("required", []) if not deps.status(g)["satisfied"]]
        optional = [g for g in man.get("optional", []) if not deps.status(g)["satisfied"]]
        if missing:
            names = ", ".join(_t(deps.group(g).title) for g in missing)
            if QMessageBox.question(self, APP_NAME, _t("Для подсистемы нужны библиотеки: ") + names + ". " +
                                    _t("Открыть установку?")) == QMessageBox.Yes:
                self.win.show_deps()
            return False
        if optional:
            names = ", ".join(_t(deps.group(g).title) for g in optional)
            QMessageBox.information(self, APP_NAME, _t("Необязательные компоненты не установлены: ") + names + ". " +
                                    _t("Связанные функции будут отключены; установить их можно в окне «Зависимости»."))
        return True

    def enable(self):
        d = self.current()
        if d is None:
            return
        if not self._dependencies(d):
            return
        granted = ask_permissions(self, d)
        if granted is None:
            return
        # аудит DKP-DEV-011-R1, замечание 3: смена прав работающей подсистемы её перезапускает — пользователь
        # узнаёт об этом заранее (подсистема при штатной остановке дописывает запись и автосохранение)
        if d.get("state") == "active" and sorted(granted) != sorted(d.get("granted", [])):
            ans = QMessageBox.question(self, APP_NAME, _t("Подсистема работает. Чтобы изменить права, она будет "
                                                          "перезапущена: идущая запись завершится, несохранённые "
                                                          "изменения сохранятся в автосохранение. Продолжить?"))
            if ans != QMessageBox.Yes:
                return
        if self._run(self.manager.enable, d["id"], granted) is not None:
            self._run(self.manager.activate, d["id"])

    def open_module(self):
        d = self.current()
        if d is None:
            return None
        if d["state"] != "active" and self._run(self.manager.activate, d["id"]) is None:
            return None
        return self.win.open_module_ui(d["id"])

    def disable(self):
        d = self.current()
        if d is not None:
            self._run(self.manager.disable, d["id"])

    def reset(self):
        d = self.current()
        if d is not None:
            self._run(self.manager.reset, d["id"])

    def install(self):
        path, _ = QFileDialog.getOpenFileName(self, _t("Пакет модуля"), "", _t("Пакет модуля (*.zip)"))
        if path:
            self._run(self.manager.install, path)

    def remove(self):
        d = self.current()
        if d is None or QMessageBox.question(self, APP_NAME, _t(f"Удалить модуль «{d['name']}»? Его данные "
                                                                "останутся.")) != QMessageBox.Yes:
            return
        self._run(self.manager.remove, d["id"])

    def diagnostics_text(self) -> str:
        d = self.current()
        return json.dumps(self.manager.diagnostics(d["id"]), ensure_ascii=False, indent=1) if d else ""

    def done(self, r):
        try:
            self.manager.listeners.remove(self.refresh)
        except ValueError:
            pass
        super().done(r)
