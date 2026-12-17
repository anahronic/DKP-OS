# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Окно «Доверенные издатели» (служба ``signing``, D-083).

Доверие ключу — решение пользователя: ключ добавляется из подписанного пакета только после того, как
пользователь сверил отпечаток с издателем по независимому каналу и подтвердил область. Подсистемы
список только читают; удаление ключа действует на следующую проверку и на активацию уже
импортированных пакетов этого издателя.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton,
                               QTableWidget, QTableWidgetItem, QVBoxLayout)

from ..core.api import ContractError
from ..core.signing import MAX_PACKAGE_BYTES, fingerprint, read_signature
from ..i18n import _t
from ..utils import APP_NAME


def ask_package(parent):
    """Путь к подписанному пакету. Отдельная функция — тесты подменяют её."""
    path, _ = QFileDialog.getOpenFileName(parent, _t("Подписанный пакет"), "", "ZIP (*.zip)")
    return path or None


def confirm_trust(parent, info: dict):
    """Подтверждение доверия: имя издателя (можно исправить) или ``None``. Тесты подменяют функцию."""
    text = _t("Доверять ключу издателя для области {0}?\n\nКлюч: {1}\nОтпечаток: {2}\n\n"
              "Сверьте отпечаток с издателем по независимому каналу. Имя издателя:").format(
        info["scope"], info["key_id"], info["fingerprint"])
    name, ok = QInputDialog.getText(parent, APP_NAME, text, text=info["publisher"])
    return name.strip() if ok and name.strip() else None


class TrustedPublishersDialog(QDialog):
    def __init__(self, win, trust):
        super().__init__(win)
        self.win, self.trust = win, trust
        self.setWindowTitle(_t("Доверенные издатели"))
        self.resize(760, 320)
        lay = QVBoxLayout(self)
        info = QLabel(_t("Подсистемы принимают подписанные пакеты (например, навыки DKP-ACE) только от этих "
                         "издателей. Подпись проверяет DKP OS, а не сам пакет."))
        info.setWordWrap(True)
        lay.addWidget(info)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([_t("Издатель"), _t("Ключ"), _t("Области"), _t("Отпечаток")])
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.buttons = {}
        for key, title, fn in (("add", _t("Добавить из пакета…"), self.add_from_package),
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
        self.refresh()

    def refresh(self):
        try:
            keys = self.trust.list()
        except ContractError as e:
            keys = []
            QMessageBox.warning(self, APP_NAME, e.message)
        self.table.setRowCount(len(keys))
        for r, k in enumerate(keys):
            for c, v in enumerate((k["publisher"], k["key_id"], ", ".join(k.get("scopes", [])), k["fingerprint"])):
                self.table.setItem(r, c, QTableWidgetItem(v))
        self.buttons["remove"].setEnabled(bool(keys))

    def add_from_package(self, path=None):
        path = path or ask_package(self)
        if not path:
            return None
        try:
            p = Path(path)
            if p.stat().st_size > MAX_PACKAGE_BYTES:
                raise ContractError("invalid_params", _t("Пакет слишком велик"))
            sig = read_signature(p.read_bytes())
            if sig is None:
                raise ContractError("invalid_params", _t("Пакет не подписан"))
            import base64
            from ..core.signing import key_id_of
            raw = base64.b64decode(sig["public_key"], validate=True)
            if len(raw) != 32 or key_id_of(raw) != sig["key_id"]:
                raise ContractError("invalid_params", _t("Ключ в пакете не соответствует идентификатору"))
            info = {"scope": sig["scope"], "key_id": sig["key_id"], "publisher": sig["publisher"],
                    "fingerprint": fingerprint(raw)}
            name = confirm_trust(self, info)
            if not name:
                return None
            entry = self.trust.add(sig["public_key"], name, scopes=[sig["scope"]], actor="user")
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, APP_NAME, str(e))
            return None
        except ContractError as e:
            QMessageBox.warning(self, APP_NAME, e.message)
            return None
        self.refresh()
        return entry

    def remove(self):
        row = self.table.currentRow()
        item = self.table.item(row, 1) if row >= 0 else None
        if item is None:
            return False
        ok = self.trust.remove(item.text(), actor="user")
        self.refresh()
        return ok
