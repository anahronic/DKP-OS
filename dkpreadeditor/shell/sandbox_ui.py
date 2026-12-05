# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Панель «Песочницы» (2N, S-25 §5.6): что реально доступно на этом компьютере и что сейчас выполняется.

* **Возможности компьютера** — уровни и бэкенды: доступен ли, какие гарантии подтверждены пробным
  запуском, почему недоступен. Обнаружение идёт в фоне (пробный запуск занимает секунды).
* **Среды** — активные и завершённые сеансы: владелец, уровень и бэкенд, действующие гарантии, сеть,
  запрошенные и обеспеченные пределы, память, время, итог или причина отказа; кнопка «Остановить».
* **Журнал** выбранного сеанса.

Пользователь видит, какие гарантии действуют на самом деле: недоступное не изображается доступным.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from ..core import sandbox as S
from ..i18n import _t

GUARANTEE_TITLES = {
    "time": "время", "output": "объём вывода", "clean_env": "чистое окружение", "tree_kill": "остановка дерева",
    "memory": "память", "cpu": "процессор", "processes": "число процессов", "disk": "диск",
    "fs_write_protected": "файлы пользователя не изменить", "fs_write_confined": "запись только в свой каталог",
    "fs_isolation": "файлы пользователя недоступны", "no_network": "без сети",
    "no_secret_store": "без доступа к секретам", "gpu": "GPU",
}
STATUS_TITLES = {"preparing": "подготовка", "running": "выполняется", "finished": "завершено", "failed": "ошибка",
                 "timeout": "превышено время", "cancelled": "остановлено", "output_limit": "превышен вывод",
                 "refused": "отказ", "error": "сбой"}
LIMIT_TITLES = {"wall_seconds": "время, с", "memory_mb": "память, МБ", "cpu_share": "доля ЦП",
                "processes": "процессов", "output_bytes": "вывод, байт", "disk_mb": "диск, МБ", "network": "сеть",
                "gpu": "GPU", "network_blocked": "сеть выключена"}


def guarantees_text(items) -> str:
    return ", ".join(_t(GUARANTEE_TITLES.get(g, g)) for g in items)


def limits_text(requested: dict, enforced: dict) -> str:
    parts = []
    for k, v in requested.items():
        ok = enforced.get(k)
        mark = "✓" if ok else "✗"
        parts.append(f"{_t(LIMIT_TITLES.get(k, k))} {v} {mark}")
    if "network_blocked" in enforced:
        parts.append(_t("сеть выключена") + (" ✓" if enforced["network_blocked"] else " ✗"))
    return "; ".join(parts)


class _Bridge(QObject):
    """Обновления сеансов приходят из фоновых потоков — в интерфейс через очередь Qt."""
    changed = Signal(dict)
    discovered = Signal()


class SandboxPanel(QDialog):
    def __init__(self, win, manager: S.SandboxManager):
        super().__init__(win)
        self.win, self.manager = win, manager
        self.setWindowTitle(_t("Песочницы DKP OS"))
        self.resize(980, 620)
        self.bridge = _Bridge(self)
        self.bridge.changed.connect(self._on_change, Qt.QueuedConnection)
        self.bridge.discovered.connect(self.refresh_caps, Qt.QueuedConnection)
        self._listener = lambda d: self.bridge.changed.emit(d)
        manager.listeners.append(self._listener)
        lay = QVBoxLayout(self)
        self.info = QLabel(_t("Задачи подсистем выполняются в песочнице нужного уровня. Если уровня с нужными "
                              "гарантиями на этом компьютере нет, задача не запускается — уровень не понижается."))
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        split = QSplitter(Qt.Vertical)
        self.caps = QTableWidget(0, 4)
        self.caps.setHorizontalHeaderLabels([_t("Уровень"), _t("Бэкенд"), _t("Доступен"), _t("Гарантии или причина")])
        self._setup(self.caps)
        split.addWidget(self.caps)
        self.sessions = QTableWidget(0, 8)
        self.sessions.setHorizontalHeaderLabels([_t("Сеанс"), _t("Владелец"), _t("Уровень"), _t("Состояние"),
                                                 _t("Сеть"), _t("Пределы (✓ — обеспечен ОС)"), _t("Время, с"),
                                                 _t("Память, МБ")])
        self._setup(self.sessions)
        self.sessions.itemSelectionChanged.connect(self._show_log)
        split.addWidget(self.sessions)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        split.addWidget(self.log)
        lay.addWidget(split, 1)
        row = QHBoxLayout()
        self.btn_refresh = QPushButton(_t("Проверить заново"))
        self.btn_refresh.clicked.connect(lambda: self.discover(refresh=True))
        self.btn_stop = QPushButton(_t("Остановить"))
        self.btn_stop.clicked.connect(self.stop_selected)
        row.addWidget(self.btn_refresh)
        row.addWidget(self.btn_stop)
        row.addStretch(1)
        close = QPushButton(_t("Закрыть"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        lay.addLayout(row)
        self._rows: list[dict] = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_sessions)
        self.timer.start(1000)
        self.refresh_sessions()
        self.discover()

    @staticmethod
    def _setup(t: QTableWidget):
        t.setSelectionBehavior(QTableWidget.SelectRows)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.verticalHeader().setVisible(False)

    # ------------------------------------------------------------------ возможности
    def discover(self, refresh: bool = False):
        self.caps.setRowCount(1)
        self.caps.setItem(0, 0, QTableWidgetItem(_t("Проверка возможностей…")))
        self.btn_refresh.setEnabled(False)

        def work():
            try:
                self.manager.capabilities(refresh=refresh)
            finally:
                self.bridge.discovered.emit()
        self._thread = threading.Thread(target=work, name="sandbox-discovery", daemon=True)
        self._thread.start()

    def refresh_caps(self):
        caps = self.manager.capabilities()
        order = {lv: i for i, lv in enumerate(S.LEVELS)}
        caps = sorted(caps, key=lambda c: (order.get(c.level, 9), not c.available, c.backend))
        self.caps.setRowCount(len(caps))
        for r, c in enumerate(caps):
            detail = guarantees_text(c.guarantees) if c.available else c.reason
            cells = (_t(S.LEVEL_TITLES.get(c.level, c.level)), c.backend, _t("да") if c.available else _t("нет"),
                     detail)
            for col, v in enumerate(cells):
                item = QTableWidgetItem(v)
                if col == 2:
                    item.setForeground(QColor("#2e8b57" if c.available else "#b22222"))
                self.caps.setItem(r, col, item)
        self.caps.resizeColumnsToContents()
        self.btn_refresh.setEnabled(True)

    # ------------------------------------------------------------------ среды
    def _on_change(self, _d: dict):
        self.refresh_sessions()

    def refresh_sessions(self):
        rows = self.manager.active() + self.manager.history()
        seen, uniq = set(), []
        for d in rows:
            if d["id"] not in seen:
                seen.add(d["id"])
                uniq.append(d)
        selected = self._selected_id()
        self._rows = uniq
        self.sessions.setRowCount(len(uniq))
        for r, d in enumerate(uniq):
            level = _t(S.LEVEL_TITLES.get(d["level"], d["level"])) + (f" · {d['backend']}" if d["backend"] else "")
            status = _t(STATUS_TITLES.get(d["status"], d["status"]))
            cells = (d["id"], d["owner"] + (f" — {d['title']}" if d["title"] else ""), level, status,
                     _t(d["network"]) if d["network"] else "—", limits_text(d["requested"], d["enforced"]),
                     f"{d['seconds']:.1f}", "" if d["memory_peak_mb"] is None else f"{d['memory_peak_mb']}")
            for col, v in enumerate(cells):
                self.sessions.setItem(r, col, QTableWidgetItem(v))
            if d["id"] == selected:
                self.sessions.selectRow(r)
        self.btn_stop.setEnabled(any(d["status"] in ("running", "preparing") for d in uniq))

    def _selected_id(self):
        r = self.sessions.currentRow()
        return self._rows[r]["id"] if 0 <= r < len(self._rows) else None

    def _show_log(self):
        r = self.sessions.currentRow()
        if not 0 <= r < len(self._rows):
            self.log.clear()
            return
        d = self._rows[r]
        lines = [f"{_t('Гарантии')}: {guarantees_text(d['guarantees']) or '—'}"]
        if d["reason"]:
            lines.append(f"{_t('Причина')}: {d['reason']}")
        lines += d["log"]
        self.log.setPlainText("\n".join(lines))

    def stop_selected(self):
        sid = self._selected_id()
        if sid:
            self.manager.stop(sid)
            self.refresh_sessions()

    def done(self, r):
        self.timer.stop()
        try:
            self.manager.listeners.remove(self._listener)
        except ValueError:
            pass
        super().done(r)
