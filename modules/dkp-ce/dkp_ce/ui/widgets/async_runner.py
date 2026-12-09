# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Асинхронные отменяемые операции UI (ТЗ §2: длительные операции вне UI thread,
отменяемы; сценарий приёмки 3 — отмена без блокировки и без процессов-сирот).

``AsyncRunner`` выполняет callable в QThreadPool; результат/ошибка возвращаются
в UI-поток через сигналы. ``CancellationToken`` используется callable-ом для
кооперативной отмены (sandbox проверяет токен в цикле ожидания процесса и
убивает его при отмене — сирот не остаётся).
"""
from __future__ import annotations

import threading
import time
import traceback
from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal


class CancellationToken(QObject):
    """Кооперативная отмена: cancelled() + raise_if_cancelled."""

    _cancelled = Signal()

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._flag = False

    def cancel(self) -> None:
        self._flag = True
        self._cancelled.emit()

    @property
    def cancelled(self) -> bool:
        return self._flag

    def raise_if_cancelled(self) -> None:
        if self._flag:
            raise OperationCancelled()


class OperationCancelled(Exception):
    """Операция отменена пользователем (не ошибка)."""


class _JobSignals(QObject):
    finished = Signal(object)     # результат
    failed = Signal(str, str)      # (code, message)
    cancelled = Signal()


class _Job(QRunnable):
    def __init__(self, fn: Callable[..., Any], token: CancellationToken):
        super().__init__()
        self._fn = fn
        self._token = token
        self._signals = _JobSignals()

    @property
    def signals(self) -> _JobSignals:
        return self._signals

    def run(self) -> None:  # выполняется в потоке пула
        try:
            result = self._fn(self._token)
            if self._token.cancelled:
                self._signals.cancelled.emit()
            else:
                self._signals.finished.emit(result)
        except OperationCancelled:
            self._signals.cancelled.emit()
        except Exception as exc:  # noqa: BLE001 — пробрасываем в UI как ошибку
            from dkp_ce.domain.errors import Error as DomainError
            if isinstance(exc, DomainError):
                self._signals.failed.emit(exc.code.value, exc.message)
            else:
                self._signals.failed.emit("internal", f"{type(exc).__name__}: {exc}")
                traceback.print_exc()


class _LinkedToken:
    """Отмена с экрана CE или из DKP OS (задача общего планировщика: панель задач, остановка хостом)."""

    def __init__(self, own: CancellationToken, host):
        self._own, self._host = own, host

    @property
    def cancelled(self) -> bool:
        return self._own.cancelled or bool(getattr(self._host, "cancelled", False))

    def cancel(self) -> None:
        self._own.cancel()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise OperationCancelled()


class AsyncRunner(QObject):
    """Пул фоновых задач экрана. Задачи: запуск, отмена, статусы для UI.

    ``executor`` — внешний исполнитель (в DKP OS — общий планировщик задач, S-25 §9): ``submit(name, work,
    on_finished)`` → id задачи, ``cancel(id)``, ``wait(id, seconds)``; ``work`` получает токен отмены хоста.
    Без него — собственный пул потоков (автономный CE)."""

    job_started = Signal(str)
    job_finished = Signal(str)
    job_failed = Signal(str, str, str)   # job_id, code, message

    def __init__(self, parent: Optional[QObject] = None, executor=None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._executor = executor
        self._active: dict[str, tuple[_Job, CancellationToken]] = {}
        self._tasks: dict[str, str] = {}          # job_id -> задача внешнего исполнителя

    @property
    def running_count(self) -> int:
        return len(self._active)

    def run(self, job_id: str, fn: Callable[[CancellationToken], Any],
            on_done: Callable[[Any], None],
            on_fail: Optional[Callable[[str, str], None]] = None,
            on_cancel: Optional[Callable[[], None]] = None) -> str:
        """Запустить фоновую задачу; колбэки вызываются в UI-потоке."""
        if job_id in self._active:
            return job_id
        token = CancellationToken(self)
        job = _Job(fn, token)

        def _done(result, jid=job_id):
            self._active.pop(jid, None)
            self._tasks.pop(jid, None)
            self.job_finished.emit(jid)
            on_done(result)

        def _fail(code: str, message: str, jid=job_id):
            self._active.pop(jid, None)
            self._tasks.pop(jid, None)
            self.job_failed.emit(jid, code, message)
            if on_fail:
                on_fail(code, message)

        def _cancelled(jid=job_id):
            self._active.pop(jid, None)
            self._tasks.pop(jid, None)
            self.job_finished.emit(jid)
            if on_cancel:
                on_cancel()

        job.signals.finished.connect(_done, Qt.ConnectionType.QueuedConnection)
        job.signals.failed.connect(_fail, Qt.ConnectionType.QueuedConnection)
        job.signals.cancelled.connect(_cancelled, Qt.ConnectionType.QueuedConnection)
        self._active[job_id] = (job, token)
        self.job_started.emit(job_id)
        if self._executor is None:
            self._pool.start(job)
        else:
            self._submit(job_id, job, token)
        return job_id

    def _submit(self, job_id: str, job: _Job, token: CancellationToken) -> None:
        started = threading.Event()

        def work(host_token):
            started.set()
            job._token = _LinkedToken(token, host_token)
            job.run()

        def finished(_state):
            if not started.is_set():          # отменена до запуска: работа не выполнялась
                job.signals.cancelled.emit()
        try:
            self._tasks[job_id] = self._executor.submit(job_id, work, on_finished=finished)
        except Exception as exc:  # noqa: BLE001 — отказ хоста показывается как ошибка задачи
            job.signals.failed.emit(getattr(exc, "code", None) or "unavailable", str(exc))

    def cancel(self, job_id: str) -> bool:
        """Отменить задачу; фактическое завершение приходит сигналом."""
        entry = self._active.get(job_id)
        if entry is None:
            return False
        entry[1].cancel()
        task_id = self._tasks.get(job_id)
        if task_id is not None:
            self._executor.cancel(task_id)
        return True

    def cancel_all(self) -> None:
        """Остановка всех фоновых задач (используется при shutdown и «Стоп задач»)."""
        for job_id in list(self._active):
            self.cancel(job_id)

    def wait_all(self, msecs: int = 5000) -> bool:
        if self._executor is None:
            return self._pool.waitForDone(msecs)
        end = time.monotonic() + msecs / 1000
        return all(self._executor.wait(t, max(0.0, end - time.monotonic())) for t in list(self._tasks.values()))
