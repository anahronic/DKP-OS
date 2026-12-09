# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Планировщик фоновых задач (контракт 8 «Task Scheduler», A6).

Одна общая инфраструктура для всех длительных операций: команды с фоновой частью (``Work``), вызовы
инструментов агентов (MCP), сетевые операции Git, в будущем — задания ACE и прогоны песочницы.
Отдельных очередей у подсистем нет.

* ``TaskSpec`` неизменяема (ADR-0012): вид, владелец, название, ``Budget``, ``Priority``,
  ``correlation_id``, признак ИИ (``ai``) для ``agent.stop_all``.
* Работа выполняется в фоновом потоке и получает ``TaskContext``: токен отмены, прогресс,
  ``run_process`` — дочерний процесс под управлением дерева (``core/processes``) с пределами бюджета.
* **Отмена** — ``cancel(task_id)``: ожидающая задача снимается сразу; выполняемая получает отмену
  токена, а её процессы завершаются вместе с потомками (без процессов-сирот, CT-TSK-001).
* **Бюджет**: ``wall_seconds`` — время работы (превышение → отмена и состояние ``budget_exceeded``,
  CT-TSK-002); ``memory_mb`` и ``cpu_share`` — пределы для дочерних процессов задачи (Windows: объект
  задания — память всего дерева и жёсткая доля процессора; POSIX: адресное пространство и приоритет).
  ``disk_mb`` пока не обеспечивается — задача с ним отклоняется (``unavailable``), а не выполняется
  без предела. Код Python в потоке задачи ограничивается только временем.
* **Приоритет**: ``INTERACTIVE`` и ``NORMAL`` берутся первыми; ``BACKGROUND`` и ``IDLE`` занимают не
  больше ``workers - reserve`` потоков — интерактивная работа всегда найдёт свободный (CT-TSK-004).
* **Результат и события** (``task.started|finished|failed|cancelled|budget_exceeded``) доставляются
  через ``dispatcher`` — оболочка передаёт их в поток интерфейса (CT-TSK-003). Без диспетчера
  результаты копятся и выдаются ``drain()`` (тесты, сценарии без интерфейса).

Модуль не импортирует Qt.
"""
from __future__ import annotations

import heapq
import itertools
import subprocess
import threading
import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Callable

from .api import ContractError
from .commands import Cancelled, CancelToken
from .events import BUS, EventBus, correlation, current_correlation, new_id
from .processes import REGISTRY as PROCESSES
from .processes import ManagedProcess, ProcessRegistry

CONTRACT_VERSION = "1.1"         # 1.1: служебные процессы модуля через порт tasks (ACE-P01)
STATES = ("queued", "running", "done", "failed", "cancelled", "budget_exceeded")
FINAL = frozenset(STATES[2:])
KEEP_FINISHED = 500


@dataclass(frozen=True)
class Budget:
    wall_seconds: float | None = None
    memory_mb: int | None = None
    cpu_share: float | None = None
    disk_mb: int | None = None

    def __post_init__(self):
        for name in ("wall_seconds", "memory_mb", "disk_mb"):
            v = getattr(self, name)
            if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0):
                raise ValueError(f"Budget.{name} должен быть положительным числом")
        if self.cpu_share is not None and not (0 < self.cpu_share <= 1):
            raise ValueError("Budget.cpu_share — доля от 0 до 1")


class Priority(IntEnum):
    INTERACTIVE = 0
    NORMAL = 1
    BACKGROUND = 2
    IDLE = 3


@dataclass(frozen=True)
class TaskSpec:
    kind: str
    owner: str
    title: str
    budget: Budget = field(default_factory=Budget)
    priority: Priority = Priority.NORMAL
    correlation_id: str = ""
    ai: bool = False

    def __post_init__(self):
        if not self.kind or not self.owner:
            raise ValueError("TaskSpec: нужны kind и owner")
        if not isinstance(self.budget, Budget):
            raise TypeError("TaskSpec.budget — Budget")
        object.__setattr__(self, "priority", Priority(self.priority))


@dataclass(frozen=True)
class TaskStatus:
    task_id: str
    kind: str
    owner: str
    title: str
    state: str
    priority: int
    ai: bool
    correlation_id: str
    created: float
    started: float | None = None
    finished: float | None = None
    progress: float | None = None
    message: str = ""
    error_code: str = ""
    error: str = ""


@dataclass
class ProcessResult:
    returncode: int
    stdout: bytes
    stderr: bytes


class _Task:
    def __init__(self, task_id, spec, work, on_done, token):
        self.id, self.spec, self.work, self.on_done = task_id, spec, work, on_done
        self.token = token or CancelToken()
        self.state = "queued"
        self.created = time.time()
        self.started = self.finished = None
        self.progress = None
        self.message = ""
        self.error_code = ""
        self.error = ""
        self.result = None
        self.budget_hit = False
        self.procs: list[ManagedProcess] = []
        self.lock = threading.Lock()
        self.done_event = threading.Event()
        self.timer: threading.Timer | None = None

    def status(self) -> TaskStatus:
        s = self.spec
        return TaskStatus(self.id, s.kind, s.owner, s.title, self.state, int(s.priority), s.ai, s.correlation_id,
                          self.created, self.started, self.finished, self.progress, self.message,
                          self.error_code, self.error)

    def kill_processes(self):
        with self.lock:
            procs = list(self.procs)
        for p in procs:
            try:
                p.kill_tree()
            except Exception:
                pass


class TaskContext:
    """То, что получает работа задачи: отмена, прогресс, дочерние процессы под управлением."""

    def __init__(self, scheduler: "TaskScheduler | None", task: _Task | None, spec: TaskSpec, token: CancelToken,
                 processes: ProcessRegistry | None = None):
        self._scheduler, self._task, self.spec, self.token = scheduler, task, spec, token
        self._processes = processes

    @property
    def task_id(self) -> str:
        return self._task.id if self._task else ""

    @property
    def cancelled(self) -> bool:
        return self.token.cancelled

    def check(self):
        self.token.raise_if_cancelled()

    def progress(self, fraction: float | None = None, message: str = ""):
        if self._task is not None:
            self._task.progress = fraction
            self._task.message = message[:500]

    def run_process(self, argv, *, cwd=None, env=None, input: bytes | None = None,
                    timeout: float | None = None) -> ProcessResult:
        """Запустить процесс, дождаться, вернуть вывод. Отмена и бюджет завершают всё его дерево
        (``Cancelled``); ``timeout`` — ``subprocess.TimeoutExpired``."""
        self.check()
        proc = ManagedProcess.start(argv, cwd=cwd, env=env, stdin=subprocess.PIPE if input is not None else
                                    subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    budget=self.spec.budget, owner=self.spec.owner, ai=self.spec.ai,
                                    low_priority=self.spec.priority >= Priority.BACKGROUND,
                                    registry=self._processes)
        if self._task is not None:
            with self._task.lock:
                self._task.procs.append(proc)
        out: dict = {}

        def communicate():
            try:
                out["r"] = proc.popen.communicate(input)
            except Exception as e:   # noqa: BLE001 — передаётся вызывающему
                out["e"] = e
        reader = threading.Thread(target=communicate, daemon=True, name="dkp-task-io")
        reader.start()
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            while reader.is_alive():
                reader.join(0.05)
                if self.token.cancelled:
                    proc.kill_tree()
                    reader.join(5)
                    raise Cancelled()
                if deadline is not None and time.monotonic() > deadline:
                    proc.kill_tree()
                    reader.join(5)
                    raise subprocess.TimeoutExpired(argv, timeout)
            if "e" in out:
                raise out["e"]
            stdout, stderr = out.get("r", (b"", b""))
            return ProcessResult(proc.popen.returncode, stdout or b"", stderr or b"")
        finally:
            proc.close()
            if self._task is not None:
                with self._task.lock:
                    if proc in self._task.procs:
                        self._task.procs.remove(proc)

    @classmethod
    def inline(cls, spec: TaskSpec | None = None, token: CancelToken | None = None) -> "TaskContext":
        """Контекст для синхронного выполнения в текущем потоке (без планировщика)."""
        return cls(None, None, spec or TaskSpec("inline", "system", ""), token or CancelToken())


class TaskScheduler:
    def __init__(self, workers: int = 4, reserve: int = 1, bus: EventBus | None = None,
                 dispatcher: Callable[[Callable[[], None]], None] | None = None,
                 processes: ProcessRegistry | None = None):
        if workers < 1 or not (0 <= reserve < workers):
            raise ValueError("workers >= 1, 0 <= reserve < workers")
        self.workers, self.reserve = workers, reserve
        self.bus = bus if bus is not None else BUS
        self.dispatcher = dispatcher
        self.processes = processes if processes is not None else PROCESSES
        self._cond = threading.Condition()
        self._queue: list = []
        self._seq = itertools.count()
        self._tasks: dict[str, _Task] = {}
        self._finished: list[str] = []
        self._threads: list[threading.Thread] = []
        self._running_low = 0      # выполняемые BACKGROUND и IDLE
        self._idle_workers = 0
        self._closed = False
        self._pending: list[Callable[[], None]] = []   # без диспетчера: результаты до drain()
        self._pending_lock = threading.Lock()

    # ------------------------------------------------------------------ доставка в поток интерфейса
    def _post(self, fn: Callable[[], None]):
        if self.dispatcher is not None:
            self.dispatcher(fn)
        else:
            with self._pending_lock:
                self._pending.append(fn)

    def drain(self) -> int:
        """Выполнить накопленные доставки в текущем потоке (если диспетчер не задан)."""
        with self._pending_lock:
            items, self._pending = self._pending, []
        for fn in items:
            fn()
        return len(items)

    # ------------------------------------------------------------------ API контракта
    def submit(self, spec: TaskSpec, work: Callable[[TaskContext], Any], *,
               on_done: Callable[[TaskStatus, Any], None] | None = None,
               token: CancelToken | None = None) -> str:
        if not isinstance(spec, TaskSpec):
            raise TypeError("spec — TaskSpec")
        if spec.budget.disk_mb is not None:
            raise ContractError("unavailable", "предел диска (disk_mb) пока не обеспечивается")
        if not spec.correlation_id:
            spec = TaskSpec(spec.kind, spec.owner, spec.title, spec.budget, spec.priority,
                            current_correlation() or new_id(), spec.ai)
        task = _Task(new_id(), spec, work, on_done, token)
        with self._cond:
            if self._closed:
                raise ContractError("unavailable", "планировщик остановлен")
            self._tasks[task.id] = task
            heapq.heappush(self._queue, (int(spec.priority), next(self._seq), task.id))
            if self._idle_workers == 0 and len(self._threads) < self.workers:
                t = threading.Thread(target=self._worker, daemon=True, name=f"dkp-task-{len(self._threads)}")
                self._threads.append(t)
                t.start()
            self._cond.notify_all()
        return task.id

    def cancel(self, task_id: str) -> bool:
        task = self._tasks.get(task_id)
        if task is None or task.state in FINAL:
            return False
        task.token.cancel()
        with self._cond:
            if task.state == "queued":
                self._queue = [q for q in self._queue if q[2] != task_id]
                heapq.heapify(self._queue)
                self._finish(task, "cancelled", None, "cancelled", "отменено до запуска")
                return True
        task.kill_processes()
        return True

    def cancel_where(self, predicate: Callable[[TaskStatus], bool]) -> list[str]:
        ids = [t.id for t in list(self._tasks.values()) if t.state not in FINAL and predicate(t.status())]
        return [i for i in ids if self.cancel(i)]

    def status(self, task_id: str) -> TaskStatus:
        task = self._tasks.get(task_id)
        if task is None:
            raise ContractError("not_found", f"задача {task_id} неизвестна")
        return task.status()

    def list(self, owner: str | None = None) -> list[TaskStatus]:
        return [t.status() for t in list(self._tasks.values()) if owner is None or t.spec.owner == owner]

    def active(self) -> list[TaskStatus]:
        return [t.status() for t in list(self._tasks.values()) if t.state not in FINAL]

    def wait(self, task_id: str, timeout: float | None = None) -> TaskStatus:
        task = self._tasks.get(task_id)
        if task is None:
            raise ContractError("not_found", f"задача {task_id} неизвестна")
        task.done_event.wait(timeout)
        return task.status()

    def shutdown(self, timeout: float = 5.0):
        """Отменить всё и дождаться потоков (не дольше ``timeout``)."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        for t in list(self._tasks.values()):
            if t.state not in FINAL:
                self.cancel(t.id)
        deadline = time.monotonic() + timeout
        for th in self._threads:
            th.join(max(0.0, deadline - time.monotonic()))

    # ------------------------------------------------------------------ рабочие потоки
    def _take(self) -> _Task | None:
        """Под замком: следующая задача с учётом резерва для интерактивных."""
        low_cap = self.workers - self.reserve
        for i, (prio, _seq, tid) in enumerate(sorted(self._queue)):
            if prio >= Priority.BACKGROUND and self._running_low >= low_cap:
                continue
            self._queue.remove((prio, _seq, tid))
            heapq.heapify(self._queue)
            return self._tasks.get(tid)
        return None

    def _worker(self):
        while True:
            with self._cond:
                task = None
                while task is None:
                    if self._closed:
                        return
                    task = self._take()
                    if task is None:
                        self._idle_workers += 1
                        self._cond.wait(0.5)
                        self._idle_workers -= 1
                if task.state != "queued":
                    continue
                task.state = "running"
                task.started = time.time()
                if task.spec.priority >= Priority.BACKGROUND:
                    self._running_low += 1
            self._run(task)
            with self._cond:
                if task.spec.priority >= Priority.BACKGROUND:
                    self._running_low -= 1
                self._cond.notify_all()

    def _run(self, task: _Task):
        spec = task.spec
        self._event(task, "task.started")
        if spec.budget.wall_seconds:
            task.timer = threading.Timer(spec.budget.wall_seconds, self._budget_exceeded, args=(task,))
            task.timer.daemon = True
            task.timer.start()
        ctx = TaskContext(self, task, spec, task.token, self.processes)
        outcome: tuple = ("done", None, "", "", None)
        try:
            with correlation(spec.correlation_id):
                result = task.work(ctx)
            if task.budget_hit:
                outcome = ("budget_exceeded", None, "budget_exceeded", "превышен бюджет времени", None)
            elif task.token.cancelled:
                outcome = ("cancelled", None, "cancelled", "отменено", None)
            else:
                outcome = ("done", result, "", "", None)
        except Cancelled:
            outcome = (("budget_exceeded", None, "budget_exceeded", "превышен бюджет времени", None) if task.budget_hit
                       else ("cancelled", None, "cancelled", "отменено", None))
        except ContractError as e:
            outcome = ("failed", None, e.code, e.message, e)
        except Exception as e:   # noqa: BLE001 — ошибка работы не роняет планировщик
            code = getattr(e, "code", "failed")
            outcome = ("failed", None, code if isinstance(code, str) else "failed", f"{type(e).__name__}: {e}", e)
        finally:
            if task.timer is not None:
                task.timer.cancel()
            task.kill_processes()   # всё, что задача оставила работать, завершается до итогового состояния
        state, result, code, error, exc = outcome
        if state == "failed" and task.budget_hit:
            state, code, error = "budget_exceeded", "budget_exceeded", "превышен бюджет времени"
        self._finish(task, state, result, code, error, exc=exc)

    def _budget_exceeded(self, task: _Task):
        if task.state == "running":
            task.budget_hit = True
            task.token.cancel()
            task.kill_processes()

    def _finish(self, task: _Task, state: str, result, code: str = "", error: str = "", exc=None):
        with task.lock:
            if task.state in FINAL:
                return
            task.state = state
            task.finished = time.time()
            task.result = result
            task.error_code, task.error = code, error
            task.exc = exc
        name = {"done": "task.finished", "failed": "task.failed", "cancelled": "task.cancelled",
                "budget_exceeded": "task.budget_exceeded"}[state]
        status = task.status()
        on_done = task.on_done

        def deliver():
            self.bus.publish(name, {"task_id": task.id, "kind": task.spec.kind, "owner": task.spec.owner,
                                    "state": state, "code": code},
                             source="tasks", correlation_id=task.spec.correlation_id, schema=f"{name}/1")
            if on_done is not None:
                on_done(status, result if state == "done" else (exc or ContractError(
                    code if code in ("cancelled", "budget_exceeded", "unavailable", "permission_denied",
                                     "invalid_params", "not_found", "conflict") else "failed", error)))
        self._post(deliver)
        task.done_event.set()
        with self._cond:
            self._finished.append(task.id)
            while len(self._finished) > KEEP_FINISHED:
                self._tasks.pop(self._finished.pop(0), None)

    def _event(self, task: _Task, name: str):
        data = {"task_id": task.id, "kind": task.spec.kind, "owner": task.spec.owner}
        cid = task.spec.correlation_id
        self._post(lambda: self.bus.publish(name, data, source="tasks", correlation_id=cid, schema=f"{name}/1"))


TASKS = TaskScheduler()
"""Общий планировщик приложения (потоки создаются при первой задаче; оболочка задаёт диспетчер)."""
