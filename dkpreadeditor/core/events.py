# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Шина событий DKP Core (DKP-DEV-001.01).

Слабая связь модулей: издатель не знает подписчиков, подписчик не знает издателей.

* Имена событий — через точку, в нижнем регистре: ``document.opened``, ``command.executed``.
* Подписка по точному имени или шаблону (``document.*``, ``*``).
* Обработчики вызываются синхронно, в потоке издателя, в порядке подписки.
  Подписчики интерфейса Qt сами переносят работу в поток интерфейса.
* Ошибка подписчика не прерывает доставку остальным и не возвращается издателю. Она журналируется
  и сохраняется в ``bus.errors`` для диагностики.
* Последние события хранятся в ``bus.recent`` (ограниченная очередь) — для панели журнала.

Каталог событий платформы (стабильные имена):
    document.opened   {path, format, tab_kind}
    document.saved    {path, format}
    document.closed   {path}
    tab.activated     {path, tab_kind}
    command.executed  {id, caller, duration_ms}
    command.failed    {id, caller, code, message}
"""
import fnmatch
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

log = logging.getLogger("dkp.events")

EVENT_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789_.")


@dataclass(frozen=True)
class Event:
    name: str
    data: dict = field(default_factory=dict)
    source: str = ""
    ts: float = field(default_factory=time.time)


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

    @staticmethod
    def _check_name(name: str):
        if not name or not set(name) <= EVENT_NAME_CHARS or name.startswith(".") or name.endswith("."):
            raise ValueError(f"Недопустимое имя события: {name!r}")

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

    def publish(self, name: str, data: dict | None = None, source: str = "") -> Event:
        self._check_name(name)
        event = Event(name, dict(data or {}), source)
        self.recent.append(event)
        for sub in self.subscribers(name):
            if not sub.active:  # отписался во время доставки этого же события
                continue
            try:
                sub.handler(event)
            except Exception as e:  # ошибка подписчика не ломает издателя
                log.exception("Ошибка обработчика события %s (%s)", name, sub.pattern)
                self.errors.append(HandlerError(name, sub.pattern, f"{type(e).__name__}: {e}"))
        return event

    def clear(self):
        with self._lock:
            for s in self._subs:
                s.active = False
            self._subs.clear()
        self.recent.clear()
        self.errors.clear()


BUS = EventBus()
"""Общая шина приложения. В тестах и встраиваемых сценариях можно создавать отдельные экземпляры."""
