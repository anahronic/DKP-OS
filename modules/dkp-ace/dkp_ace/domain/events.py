# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Шина событий DKP-ACE (внутренняя; наружу — через мост хоста, контракт 2).

Правила контракта 2: издатель публикует только в своём пространстве имён
(``ace.*``); события содержат только идентификаторы и метаданные, без
содержимого документов и секретов; ошибка подписчика не ломает издателя.
"""
from __future__ import annotations

import fnmatch
import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class DomainEvent:
    """Событие ``ace.<объект>.<глагол>`` c конвертом 1.1 (id/correlation/schema)."""
    name: str
    data: dict
    source: str = "ace"
    ts: float = 0.0
    id: str = ""
    correlation_id: str = ""
    schema: str = ""


class EventBus:
    """Синхронная шина с шаблонами подписки и изоляцией ошибок."""

    def __init__(self):
        self._subs: list[tuple[str, Callable[[DomainEvent], None]]] = []
        self._lock = threading.RLock()
        self._counter = 0

    def publish(self, name: str, data: dict | None = None, source: str = "ace",
                correlation_id: str = "", schema: str = "") -> DomainEvent:
        if not name.startswith("ace."):
            # контракт 2: только своё пространство имён
            raise ValueError(f"Событие вне пространства ace.*: {name!r}")
        import uuid
        self._counter += 1
        event = DomainEvent(
            name=name, data=dict(data or {}), source=source,
            ts=time.time(), id=uuid.uuid4().hex,
            correlation_id=correlation_id,
            schema=schema or f"{name}/1")
        with self._lock:
            subscribers = list(self._subs)
        for pattern, handler in subscribers:
            if fnmatch.fnmatchcase(event.name, pattern):
                try:
                    handler(event)
                except Exception:  # noqa: BLE001 — изоляция подписчика
                    continue
        return event

    def subscribe(self, pattern: str,
                  handler: Callable[[DomainEvent], None]) -> Callable[[], None]:
        with self._lock:
            self._subs.append((pattern, handler))

        def unsubscribe() -> None:
            with self._lock:
                self._subs = [(p, h) for p, h in self._subs
                              if not (p == pattern and h is handler)]

        return unsubscribe
