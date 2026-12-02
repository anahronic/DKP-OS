# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Шина событий DKP Core (DKP-DEV-001.01; контракт 2 «Event Bus», версия 1.1 — A3).

Слабая связь модулей: издатель не знает подписчиков, подписчик не знает издателей.

* Имена событий — через точку, в нижнем регистре: ``document.opened``, ``command.executed``.
* Подписка по точному имени или шаблону (``document.*``, ``*``).
* Обработчики вызываются синхронно, в потоке издателя, в порядке подписки. **Исключение (1.1):**
  если у шины задан ``dispatcher`` (оболочка задаёт его при запуске), событие, опубликованное из
  другого потока, доставляется в поток владельца шины (поток интерфейса) — в порядке публикации,
  без потерь; подписчики интерфейса Qt не вызываются из фоновых потоков.
* Ошибка подписчика не прерывает доставку остальным и не возвращается издателю. Она журналируется
  и сохраняется в ``bus.errors`` для диагностики.
* Последние события хранятся в ``bus.recent`` (ограниченная очередь) — для панели журнала.

Конверт события 1.1: ``id`` (уникальный), ``correlation_id`` (связь с командой или заданием; если не
передан — берётся из текущего контекста ``correlation()``), ``schema`` (``имя/версия`` данных).
Подсистема публикует только в своих пространствах имён: ``bus.scoped(("ce",), source="ce")``.

Каталог событий платформы (стабильные имена):
    document.opened   {path, format, tab_kind}
    document.saved    {path, format}
    document.closed   {path}
    tab.activated     {path, tab_kind}
    command.executed  {id, caller, duration_ms}
    command.failed    {id, caller, code, message}
    task.started|finished|failed|cancelled|budget_exceeded  {task_id, kind, owner}
"""
import contextlib
import contextvars
import fnmatch
import logging
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("dkp.events")

CONTRACT_VERSION = "1.1"
EVENT_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_.")

_CORRELATION: contextvars.ContextVar = contextvars.ContextVar("dkp_correlation_id", default="")


def new_id() -> str:
    return uuid.uuid4().hex


def current_correlation() -> str:
    """Идентификатор корреляции текущего контекста (команды, задания) или пустая строка."""
    return _CORRELATION.get()


@contextlib.contextmanager
def correlation(correlation_id: str | None = None):
    """Контекст корреляции: события, команды и записи аудита внутри получают этот идентификатор.
    Без аргумента — идентификатор текущего контекста или новый."""
    cid = correlation_id or _CORRELATION.get() or new_id()
    tok = _CORRELATION.set(cid)
    try:
        yield cid
    finally:
        _CORRELATION.reset(tok)


@dataclass(frozen=True)
class Event:
    name: str
    data: dict = field(default_factory=dict)
    source: str = ""
    ts: float = field(default_factory=time.time)
    id: str = field(default_factory=new_id)          # 1.1
    correlation_id: str = ""                          # 1.1
    schema: str = ""                                  # 1.1, например "task.started/1"


class Subscription:
    """Результат ``subscribe``; ``cancel()`` или контекстный менеджер отписывают обработчик."""

    def __init__(self, bus: "EventBus", pattern: str, handler: Callable[[Event], Any]):
        self.bus, self.pattern, self.handler = bus, pattern, handler
        self.active = True

    def matches(self, name: str) -> bool:
        return self.pattern == name or fnmatch.fnmatchcase(name, self.pattern)

    def cancel(self):
        self.bus.unsubscribe(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cancel()


@dataclass(frozen=True)
class HandlerError:
    event: str
    pattern: str
    error: str


class EventBus:
    def __init__(self, keep_recent: int = 500, keep_errors: int = 100):
        self._subs: list[Subscription] = []
        self._lock = threading.RLock()
        self.recent: deque[Event] = deque(maxlen=keep_recent)
        self.errors: deque[HandlerError] = deque(maxlen=keep_errors)
        self.published = 0
        self._dispatcher: Callable[[Callable[[], None]], None] | None = None
        self._owner_thread = threading.get_ident()

    @staticmethod
    def _check_name(name: str):
        if not name or not set(name) <= EVENT_NAME_CHARS or name.startswith(".") or name.endswith("."):
            raise ValueError(f"Недопустимое имя события: {name!r}")

    def set_dispatcher(self, dispatcher: Callable[[Callable[[], None]], None] | None,
                       owner_thread: int | None = None):
        """Доставка событий из других потоков в поток владельца (оболочка: очередь Qt)."""
        with self._lock:
            self._dispatcher = dispatcher
            self._owner_thread = owner_thread if owner_thread is not None else threading.get_ident()

    def subscribe(self, pattern: str, handler: Callable[[Event], Any]) -> Subscription:
        if not callable(handler):
            raise TypeError("handler должен быть вызываемым")
        if not pattern:
            raise ValueError("Пустой шаблон подписки")
        sub = Subscription(self, pattern, handler)
        with self._lock:
            self._subs.append(sub)
        return sub

    def unsubscribe(self, sub: Subscription):
        with self._lock:
            sub.active = False
            if sub in self._subs:
                self._subs.remove(sub)

    def subscribers(self, name: str) -> list[Subscription]:
        with self._lock:
            return [s for s in self._subs if s.matches(name)]

    def publish(self, name: str, data: dict | None = None, source: str = "", *, correlation_id: str = "",
                schema: str = "") -> Event:
        self._check_name(name)
        event = Event(name, dict(data or {}), source, correlation_id=correlation_id or current_correlation(),
                      schema=schema)
        with self._lock:
            self.published += 1
            self.recent.append(event)
            dispatcher = self._dispatcher
            foreign = threading.get_ident() != self._owner_thread
        if dispatcher is not None and foreign:
            dispatcher(lambda: self._deliver(event))
        else:
            self._deliver(event)
        return event

    def _deliver(self, event: Event):
        for sub in self.subscribers(event.name):
            if not sub.active:  # отписался во время доставки этого же события
                continue
            try:
                sub.handler(event)
            except Exception as e:  # ошибка подписчика не ломает издателя
                log.exception("Ошибка обработчика события %s (%s)", event.name, sub.pattern)
                self.errors.append(HandlerError(event.name, sub.pattern, f"{type(e).__name__}: {e}"))

    def scoped(self, namespaces, source: str) -> "ScopedEventBus":
        """Шина подсистемы: публикация только в ``namespaces``; ``close()`` снимает её подписки."""
        return ScopedEventBus(self, tuple(namespaces), source)

    def clear(self):
        with self._lock:
            for s in self._subs:
                s.active = False
            self._subs.clear()
        self.recent.clear()
        self.errors.clear()


class ScopedEventBus:
    """Порт ``events`` для подсистемы (HostServices): свои пространства имён, учёт подписок, отключение."""

    def __init__(self, bus: EventBus, namespaces: tuple, source: str):
        if not namespaces or not all(ns and set(ns) <= EVENT_NAME_CHARS and "." not in ns for ns in namespaces):
            raise ValueError("нужны пространства имён вида 'ce'")
        self.bus, self.namespaces, self.source = bus, namespaces, source
        self._subs: list[Subscription] = []
        self.closed = False

    def _alive(self):
        if self.closed:
            from .api import ContractError
            raise ContractError("unavailable", "модуль отключён")

    def publish(self, name: str, data: dict | None = None, *, correlation_id: str = "",
                schema: str = "") -> Event:
        self._alive()
        if not any(name.startswith(ns + ".") for ns in self.namespaces):
            from .api import ContractError
            raise ContractError("permission_denied", f"событие {name!r} вне пространств имён {self.namespaces}")
        return self.bus.publish(name, data, self.source, correlation_id=correlation_id, schema=schema)

    def subscribe(self, pattern: str, handler: Callable[[Event], Any]) -> Subscription:
        self._alive()
        sub = self.bus.subscribe(pattern, handler)
        self._subs.append(sub)
        return sub

    def close(self):
        self.closed = True
        for sub in self._subs:
            sub.cancel()
        self._subs.clear()


BUS = EventBus()
"""Общая шина приложения. В тестах и встраиваемых сценариях можно создавать отдельные экземпляры."""
