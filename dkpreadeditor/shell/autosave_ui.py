# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Автосохранение в оболочке: счётчик в строке состояния, сохранение по сроку, черновики (S-15).

Логика сроков — в ``core/autosave.py``, черновики — в ``core/recovery.py``. Здесь только связь с
вкладками: раз в секунду читается флаг «изменён» каждой вкладки (содержимое не читается) и
обновляется одна надпись строки состояния. Как сохранить вкладку, решает ``MainWindow.autosave_result``
(у каждой студии свои ограничения).
"""
from __future__ import annotations

import uuid
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QTimer
from PySide6.QtWidgets import QLabel, QMessageBox

from .. import utils
from ..core.autosave import (ALERT, DRAFTED, FAILED, HIDDEN, SAVED, AutoSaveManager, AutoSavePolicy,
                             AutoSaveResult, SKIPPED)
from ..core.recovery import RecoveryStore
from ..i18n import _t
from ..utils import settings

LOCK_NAME = "session.lock"
STYLES = {
    "warn": "QLabel { background: #ffd54f; color: #1a1a1a; border-radius: 3px; padding: 0 6px; }",
    "alert": "QLabel { background: #e53935; color: #ffffff; border-radius: 3px; padding: 0 6px; }",
}


def policy_from_settings() -> AutoSavePolicy:
    s = settings()
    return AutoSavePolicy.from_minutes(
        enabled=s.value("autosave/enabled", True, type=bool),
        interval_min=s.value("autosave/interval_min", 5, type=int),
        show_after_min=s.value("autosave/show_after_min", 2, type=int),
        show_counter=s.value("autosave/show_counter", True, type=bool))


def recovery_enabled() -> bool:
    return settings().value("recovery/enabled", True, type=bool)


def _revision(tab):
    fn = getattr(tab, "content_revision", None)
    if callable(fn):
        return fn()
    files = getattr(tab, "files", None)  # проект LaTeX: правки всех файлов
    if isinstance(files, dict):
        return tuple(info["doc"].revision() for info in files.values() if "doc" in info)
    return None


def _session_alive(session_dir: Path) -> bool:
    if not (session_dir / LOCK_NAME).exists():
        return False
    lock = QLockFile(str(session_dir / LOCK_NAME))
    lock.setStaleLockTime(0)  # по времени не устаревает: живой сеанс может работать часами
    if lock.tryLock(0):  # блокировка свободна или устарела (владелец не работает) — сеанс аварийный
        lock.unlock()
        return False
    return lock.error() == QLockFile.LockFailedError


class AutoSaveController(QObject):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.manager = AutoSaveManager(policy_from_settings())
        self.label = QLabel()
        self.label.hide()
        self._shown = (HIDDEN, "", "")
        self._ids = {}  # вкладка -> id черновика
        self.store = RecoveryStore(utils.data_dir() / "recovery", f"s-{uuid.uuid4().hex[:16]}")
        self._lock = None
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.tick)

    # ------------------------------------------------------------ жизненный цикл
    def start(self):
        if self._lock is None:
            self.store.open()
            self._lock = QLockFile(str(self.store.dir / LOCK_NAME))
            self._lock.setStaleLockTime(0)  # устаревшей считается только блокировка неработающего процесса
            self._lock.tryLock(0)
        self.timer.start()

    def shutdown(self):
        """Нормальный выход: черновики этого сеанса удаляются."""
        self.timer.stop()
        if self._lock is not None:
            self._lock.unlock()  # сначала снять блокировку: открытый файл в Windows не удаляется
            self._lock = None
        self.store.close()

    def apply_settings(self):
        self.manager.set_policy(policy_from_settings())
        self.refresh()

    # ------------------------------------------------------------ вкладки
    def _tabs(self):
        return [self.win.tabs.widget(k) for k in range(self.win.tabs.count())]

    def sync(self):
        alive = set()
        for tab in self._tabs():
            if not hasattr(tab, "modified"):
                continue
            alive.add(tab)
            self.manager.observe(tab, bool(tab.modified), _revision(tab))
            if not tab.modified and tab in self._ids:
                self.store.remove(self._ids[tab])  # документ сохранён или правки отменены
        for key in self.manager.keys():
            if key not in alive:
                self.manager.forget(key)
                doc_id = self._ids.pop(key, None)
                if doc_id:
                    self.store.remove(doc_id)

    def tick(self):
        self.sync()
        results = self.manager.tick(lambda tab: (lambda t=tab: self.win.autosave_result(t))
                                    if self.win.tabs.indexOf(tab) >= 0 else None)
        for tab, res in results.items():
            if res is None:
                continue
            name = getattr(tab, "title", "").lstrip("*")
            if res.outcome == SAVED:
                self.win.status.showMessage(_t(f"Автосохранено: {name}"), 4000)
            elif res.outcome == FAILED:
                self.win.status.showMessage(_t(f"Автосохранение не удалось: {res.reason}"), 10000)
        self.refresh()

    def refresh(self, changed=None):
        """Учесть изменённую вкладку и обновить только надпись счётчика для текущей."""
        if changed is not None and hasattr(changed, "modified") and self.win.tabs.indexOf(changed) >= 0:
            self.manager.observe(changed, bool(changed.modified), _revision(changed))
        tab = self.win.tabs.currentWidget() if self.win.stack.currentIndex() == 1 else None
        if tab is not None and hasattr(tab, "modified"):
            self.manager.observe(tab, bool(tab.modified), _revision(tab))
        ind = self.manager.indicator(tab)
        shown = (ind.level, ind.text if ind.level != HIDDEN else "", ind.note)
        if shown == self._shown:
            return
        self._shown = shown
        if ind.level == HIDDEN:
            self.label.hide()
            return
        self.label.setText(_t("Без сохранения: ") + ind.text)
        self.label.setStyleSheet(STYLES["alert" if ind.level == ALERT else "warn"])
        tip = _t("Несохранённые изменения. Автосохранение — через ") + \
            f"{int(self.manager.policy.save_after // 60)} " + _t("мин после первого изменения.")
        if ind.note:
            tip += "\n" + _t("Автосохранение не выполнено: ") + ind.note
        self.label.setToolTip(tip)
        self.label.show()

    # ------------------------------------------------------------ черновики
    def write_draft(self, tab) -> bool:
        """Черновик восстановления вместо сохранения (если студия его поддерживает)."""
        snap = getattr(tab, "recovery_snapshot", None)
        if not recovery_enabled() or not callable(snap):
            return False
        meta, content = snap()
        doc_id = self._ids.setdefault(tab, uuid.uuid4().hex)
        try:
            self.store.write(doc_id, meta, content)
        except OSError as e:
            self.win.status.showMessage(_t(f"Не удалось записать черновик восстановления: {e}"), 8000)
            return False
        return True

    def draft_or_skip(self, tab, reason) -> AutoSaveResult:
        return AutoSaveResult(DRAFTED if self.write_draft(tab) else SKIPPED, reason)

    def restore_orphans(self, ask=True):
        """После аварийного завершения: предложить открыть черновики прежних сеансов."""
        if not recovery_enabled():
            return []
        drafts = self.store.orphaned(_session_alive)
        if not drafts:
            return []
        names = "\n".join("• " + (d.meta.get("path") or d.meta.get("title") or d.doc_id) for d in drafts[:15])
        if ask:
            r = QMessageBox.question(self.win, utils.APP_NAME,
                                     _t("Программа была завершена аварийно. Найдены несохранённые документы:") +
                                     f"\n{names}\n\n" + _t("Открыть их? «Нет» — удалить черновики."),
                                     QMessageBox.Yes | QMessageBox.No)
            if r != QMessageBox.Yes:
                for s in {d.session for d in drafts}:
                    self.store.discard_session(s)
                return []
        from ..studios.code import CodeTab
        from ..texttab import TextDocTab
        studios = {"text": TextDocTab, "code": CodeTab}
        opened = []
        for d in drafts:
            cls = studios.get(d.meta.get("studio"))
            if cls is not None:
                opened.append(self.win.add_text_tab(cls.from_recovery(self.win, d.meta, d.content)))
        for s in {d.session for d in drafts}:
            self.store.discard_session(s)  # открытые вкладки получат черновики уже этого сеанса
        return opened
