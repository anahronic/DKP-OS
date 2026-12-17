# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Секреты DKP OS» (2I): ключи без значений, добавление, ротация, отзыв, удаление.

Значения хранятся только в системном хранилище учётных данных (``core/secrets``); окно их не
показывает и никуда не выводит. Учётные данные Claude Code и Codex остаются у самих CLI.
"""
from __future__ import annotations

from PySide6.QtWidgets import (QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..core.api import ContractError
from ..i18n import _t
from ..utils import APP_NAME


def ask_value(parent, title, label):
    """Значение секрета (ввод скрыт). Отдельная функция — тесты подменяют её."""
    value, ok = QInputDialog.getText(parent, title, label, QLineEdit.Password)
    return value if ok else None


def ask_key(parent):
    key, ok = QInputDialog.getText(parent, APP_NAME, _t("Ключ секрета (пространство.имя, например github.token):"))
    return key.strip() if ok else None


class SecretsDialog(QDialog):
    def __init__(self, win, store):
        super().__init__(win)
        self.win, self.store = win, store
        self.setWindowTitle(_t("Секреты DKP OS"))
        self.resize(720, 360)
        lay = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([_t("Ключ"), _t("Версия"), _t("Изменён"), _t("Состояние")])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.buttons = {}
        for key, title, fn in (("add", _t("Добавить…"), self.add), ("rotate", _t("Заменить значение…"), self.rotate),
                               ("revoke", _t("Отозвать"), self.revoke), ("delete", _t("Удалить"), self.delete),
                               ("cleanup", _t("Сверить с хранилищем"), self.cleanup)):
            b = QPushButton(title)
            b.clicked.connect(fn)
            row.addWidget(b)
            self.buttons[key] = b
        row.addStretch(1)
        close = QPushButton(_t("Закрыть"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self.refresh()

    def refresh(self):
        ok = self.store.available
        self.info.setText((_t("Хранилище: ") + self.store.backend.name + ". " +
                           _t("Защищает от других пользователей и копирования диска, не от программ, запущенных от "
                              "вашего имени.")) if ok else
                          _t("Системное хранилище учётных данных недоступно. DKP OS не сохраняет секреты "
                             "в файлах: функции, которым нужен секрет, отключены."))
        for b in self.buttons.values():
            b.setEnabled(ok)
        items = self.store.list()
        self.table.setRowCount(len(items))
        states = {"delete_failed": _t(" (значение осталось в хранилище — повторите)"),
                  "missing": _t(" (значения нет в хранилище)"),
                  "unknown": _t(" (состояние хранилища неизвестно — удаление не подтверждено, повторите сверку)")}
        for r, it in enumerate(items):
            base = (_t("отозван") if it["revoked"] else _t("удаляется, не выдаётся") if it.get("pending_delete")
                    else _t("действует"))
            state = base + states.get(it.get("os_value"), "")
            for c, v in enumerate((it["key"], str(it["version"]), it["updated"] or it["created"], state)):
                self.table.setItem(r, c, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()

    def current_key(self):
        r = self.table.currentRow()
        it = self.table.item(r, 0) if r >= 0 else None
        return it.text() if it else None

    def _run(self, fn, *a):
        try:
            fn(*a)
        except ContractError as e:
            QMessageBox.warning(self, APP_NAME, e.message or e.code)
        self.refresh()

    def add(self):
        key = ask_key(self)
        if not key:
            return
        value = ask_value(self, APP_NAME, _t(f"Значение секрета {key}:"))
        if value:
            self._run(self.store.set, key, value)

    def rotate(self):
        key = self.current_key()
        if not key:
            return
        value = ask_value(self, APP_NAME, _t(f"Новое значение секрета {key}:"))
        if value:
            self._run(self.store.rotate, key, value)

    def revoke(self):
        key = self.current_key()
        if not key or QMessageBox.question(self, APP_NAME, _t(f"Отозвать секрет {key}? DKP OS перестанет его "
                                                               "выдавать и удалит значение из хранилища.")) != QMessageBox.Yes:
            return
        try:
            res = self.store.revoke(key, "user")
        except ContractError as e:
            QMessageBox.warning(self, APP_NAME, e.message or e.code)
            self.refresh()
            return
        msg = _t("Секрет отозван в DKP OS.") + " "
        if res["os_value_deleted"]:
            msg += _t("Значение удалено из системного хранилища.")
        elif res.get("os_value") == "unknown":
            msg += _t("Состояние системного хранилища неизвестно — удаление значения НЕ подтверждено; "
                      "повторите сверку, когда хранилище станет доступно.")
        else:
            msg += _t("Системное хранилище НЕ удалило значение — повторите очистку.")
        msg += " " + _t("Ключ у поставщика (сервиса) DKP OS не отзывает — отзовите его в учётной записи поставщика.")
        QMessageBox.information(self, APP_NAME, msg)
        self.refresh()

    def cleanup(self):
        """Повторить удаление значений, которые хранилище не удалило, и сверить записи с хранилищем."""
        self._run(self.store.retry_cleanup)
        self._run(self.store.reconcile)

    def delete(self):
        key = self.current_key()
        if key and QMessageBox.question(self, APP_NAME, _t(f"Удалить секрет {key}?")) == QMessageBox.Yes:
            self._run(self.store.delete, key)
