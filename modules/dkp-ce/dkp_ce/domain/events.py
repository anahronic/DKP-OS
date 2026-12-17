# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Типизированные доменные события (ТЗ §2: «UI через application services
и типизированные события»).

События доставляются через ``EventBus`` (синхронный, потокобезопасный).
Содержимое документов и секреты в события не пишутся — только идентификаторы
и минимальные метаданные (SECURITY_MODEL.md).
"""
from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class DomainEvent:
    """Иммутабельное типизированное событие."""
    name: str
    payload: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.name or not all(part.isidentifier() for part in self.name.split(".")):
            raise ValueError(f"Некорректное имя события: {self.name!r}")


# Каталог событий v1 (контракт): имя -> описание
EVENT_CATALOG: dict[str, str] = {
    "task.created": "создана задача",
    "task.updated": "задача изменена (новая версия)",
    "task.published": "задача опубликована в каталоге",
    "contribution.created": "создан вклад",
    "contribution.spec_approved": "спецификация утверждена человеком",
    "contribution.sandbox_started": "запущены тесты в песочнице",
    "contribution.evidence_recorded": "записано доказательство критерия",
    "contribution.submitted": "вклад отправлен (с согласием)",
    "contribution.review_recorded": "записано решение ревьюера",
    "contribution.needs_changes": "требуется доработка",
    "contribution.withdrawn": "вклад отозван автором",
    "contribution.state_changed": "изменение состояния по матрице переходов",
    "consent.granted": "выдано согласие",
    "consent.revoked": "согласие отозвано",
    "skill.imported": "импортирован навык",
    "skill.revoked": "навык отозван",
    "skill.dependents_invalidated": "зависимости отозванного навыка инвалидированы",
    "job.started": "запущена фоновая операция",
    "job.finished": "фоновая операция завершена",
    "job.cancelled": "фоновая операция отменена",
    "hub.sync_confirmed": "пользователь подтвердил отправку в Hub",
    "hub.outbox_updated": "изменилась очередь офлайн-отправки",
    "hub.conflict": "конфликт версий с Hub",
    "ace.requested": "пользователь запросил помощь ACE",
    "ace.completed": "задание ACE завершено",
    "data.exported": "данные экспортированы",
    "data.deleted": "локальные данные удалены",
    "settings.changed": "изменены настройки",
}


class EventBus:
    """Потокобезопасная шина событий. Ошибка подписчика не ломает издателя.

    Не глобальный singleton: экземпляр создаётся явно и передаётся через DI
    (ТЗ §2: «без глобальных singleton»).
    """

    def __init__(self, history: int = 500):
        self._lock = threading.RLock()
        self._subscribers: dict[str, list[Callable[[DomainEvent], None]]] = {}
        self._errors: deque = deque(maxlen=100)
        self._history: deque = deque(maxlen=history)

    def subscribe(self, pattern: str, handler: Callable[[DomainEvent], None]) -> Callable[[], None]:
        """Подписка по шаблону ``a.*`` или точному имени. Возвращает отписку."""
        with self._lock:
            self._subscribers.setdefault(pattern, []).append(handler)
        def _unsubscribe() -> None:
            with self._lock:
                handlers = self._subscribers.get(pattern, [])
                if handler in handlers:
                    handlers.remove(handler)
        return _unsubscribe

    def publish(self, event: DomainEvent) -> None:
        """Опубликовать событие; ошибки подписчиков собираются в ``errors``."""
        if event.name not in EVENT_CATALOG:
            raise ValueError(f"Событие не из каталога v1: {event.name!r}")
        with self._lock:
            self._history.append(event)
            handlers: list[tuple[str, Callable]] = []
            for pattern, subs in self._subscribers.items():
                if pattern == "*" or pattern == event.name:
                    handlers.extend((pattern, h) for h in subs)
                elif pattern.endswith(".*"):
                    prefix = pattern[:-2]
                    if event.name.startswith(prefix + "."):
                        handlers.extend((pattern, h) for h in subs)
        for pattern, handler in handlers:
            try:
                handler(event)
            except Exception as exc:  # ошибка подписчика не ломает издателя
                with self._lock:
                    self._errors.append((pattern, event.name, repr(exc)))

    def recent(self, limit: int = 50) -> list[DomainEvent]:
        with self._lock:
            return list(self._history)[-limit:]

    @property
    def subscriber_errors(self) -> list:
        with self._lock:
            return list(self._errors)
