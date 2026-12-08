# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Зависимости» (S-26): группы библиотек DKP OS и подсистем — что установлено, чего не хватает, что и
сколько будет загружено, лицензии; установка одной кнопкой (крупные необязательные группы — только с
согласия); откат при неудаче выполняет менеджер (``core/deps``). Пользователь не ставит библиотеки вручную.
Длительные операции (план, установка) — в фоне; окно не блокируется."""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from ..core.api import ContractError
from ..core.deps import human_size
from ..i18n import _t
from ..utils import APP_NAME


class _Bridge(QObject):
    done = Signal(str, object)


def confirm_install(parent, group: dict, plan: dict) -> bool:
    """Подтверждение установки: состав, размер, лицензии. Отдельная функция — тесты подменяют её."""
    lines = [f"{i['name']} {i['version']} — {human_size(i['size'])} — {i['license'] or _t('лицензия не указана')}"
             for i in plan["install"]]
    total = human_size(plan["total_size"]) + (_t(" (размер части файлов неизвестен)") if plan["unknown_sizes"] else "")
    text = (_t(f"Установить «{group['title']}»?") + "\n\n" + "\n".join(lines[:40]) +
            ("\n…" if len(lines) > 40 else "") + "\n\n" + _t("Будет загружено: ") + total)
    if plan.get("unknown_licenses"):
        text += "\n" + _t("Лицензия не определена: ") + ", ".join(plan["unknown_licenses"])
    return QMessageBox.question(parent, APP_NAME, text) == QMessageBox.Yes


class DependenciesDialog(QDialog):
    def __init__(self, win, manager):
        super().__init__(win)
        self.win, self.manager = win, manager
        self.setWindowTitle(_t("Зависимости DKP OS"))
        self.resize(860, 520)
        self.bridge = _Bridge(self)
        self.bridge.done.connect(self._finished, Qt.QueuedConnection)
        lay = QVBoxLayout(self)
        info = QLabel(_t("Библиотеки DKP OS и подсистем устанавливаются автоматически в окружение программы. "
                         "Крупные необязательные компоненты — только с вашего согласия. Версии, на которых работает "
                         "стабильная версия DKP OS, не меняются."))
        info.setWordWrap(True)
        lay.addWidget(info)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([_t("Группа"), _t("Обязательная"), _t("Состояние"), _t("Загрузка")])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self.show_details)
        lay.addWidget(self.table, 1)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(180)
        lay.addWidget(self.details)
        row = QHBoxLayout()
        self.btn_plan = QPushButton(_t("Оценить загрузку"))
        self.btn_plan.clicked.connect(self.estimate)
        self.btn_install = QPushButton(_t("Установить"))
        self.btn_install.clicked.connect(self.install)
        self.btn_refresh = QPushButton(_t("Проверить заново"))
        self.btn_refresh.clicked.connect(self.refresh)
        for b in (self.btn_plan, self.btn_install, self.btn_refresh):
            row.addWidget(b)
        row.addStretch(1)
        close = QPushButton(_t("Закрыть"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self._rows, self._plans, self._busy = [], {}, False
        self.refresh()

    def refresh(self):
        self._rows = [(g, self.manager.status(g.id)) for g in self.manager.groups()]
        self.table.setRowCount(len(self._rows))
        for r, (g, st) in enumerate(self._rows):
            plan = self._plans.get(g.id)
            cells = (_t(g.title), _t("да") if g.required else _t("нет"),
                     _t("установлено") if st["satisfied"] else _t(f"не хватает: {len(st['missing'])}"),
                     human_size(plan["total_size"]) if plan else "—")
            for c, v in enumerate(cells):
                self.table.setItem(r, c, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()
        self.show_details()

    def current(self):
        r = self.table.currentRow()
        return self._rows[r] if 0 <= r < len(self._rows) else (None, None)

    def show_details(self):
        g, st = self.current()
        self.btn_plan.setEnabled(g is not None and not self._busy)
        self.btn_install.setEnabled(g is not None and not self._busy and not st["satisfied"])
        if g is None:
            self.details.clear()
            return
        lines = [_t(g.purpose) if g.purpose else "", ""]
        for i in st["items"]:
            mark = {"ok": "✓", "missing": "✗", "mismatch": "≠"}[i["state"]]
            lines.append(f"{mark} {i['name']} {i['wanted']}" + (f" ({_t('установлена')} {i['installed']})"
                                                                 if i["state"] == "mismatch" else ""))
        plan = self._plans.get(g.id)
        if plan:
            lines += ["", _t("Будет загружено: ") + human_size(plan["total_size"])]
            lines += [f"  {i['name']} {i['version']}: {human_size(i['size'])}, {i['license'] or '?'}"
                      for i in plan["install"]]
            if plan["conflicts"]:
                lines.append(_t("Конфликт со стабильной версией: ") + "; ".join(plan["conflicts"]))
        self.details.setPlainText("\n".join(lines))

    # ------------------------------------------------------------------ фоновые операции
    def _start(self, kind, fn):
        self._busy = True
        self.show_details()

        def work():
            try:
                res = fn()
            except ContractError as e:
                res = e
            except Exception as e:  # noqa: BLE001 — показать пользователю, не ронять окно
                res = ContractError("failed", f"{type(e).__name__}: {e}")
            self.bridge.done.emit(kind, res)
        self._thread = threading.Thread(target=work, name=f"deps-{kind}", daemon=True)
        self._thread.start()

    def estimate(self):
        g, _st = self.current()
        if g is not None:
            self.details.setPlainText(_t("Оценка загрузки…"))
            self._start("plan:" + g.id, lambda: self.manager.plan(g.id))

    def install(self):
        g, _st = self.current()
        if g is None:
            return
        self.details.setPlainText(_t("Подготовка установки…"))
        self._start("prepare:" + g.id, lambda: self.manager.plan(g.id))

    def _finished(self, kind, res):
        self._busy = False
        op, _, gid = kind.partition(":")
        if isinstance(res, ContractError):
            QMessageBox.warning(self, APP_NAME, res.message or res.code)
            self.refresh()
            return
        if op in ("plan", "prepare"):
            self._plans[gid] = res
            if op == "prepare":
                g = self.manager.group(gid)
                if not res["ok"]:
                    QMessageBox.warning(self, APP_NAME, _t("Установка невозможна: ") +
                                        "; ".join(res["conflicts"] + res.get("incompatible", [])) or res["error"])
                elif not res["install"]:
                    QMessageBox.information(self, APP_NAME, _t("Всё уже установлено."))
                elif confirm_install(self, g.describe(), res):
                    self.details.setPlainText(_t("Установка… Это может занять несколько минут."))
                    self._start("install:" + gid, lambda: self.manager.install(gid, consent=True))
                    return
        elif op == "install":
            if res["ok"]:
                QMessageBox.information(self, APP_NAME, _t("Установлено."))
            else:
                QMessageBox.warning(self, APP_NAME, _t("Установка не удалась: ") + res["error"][:600] + "\n" +
                                    (_t("Окружение возвращено к прежнему состоянию.") if res["rolled_back"] else
                                     _t("Вернуть прежнее состояние полностью не удалось — см. журнал.")))
        self.refresh()
