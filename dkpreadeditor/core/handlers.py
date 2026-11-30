"""Реестр обработчиков: какая студия открывает какой формат (DKP-DEV-001.04).

Студия регистрирует ``Handler``. ``HandlerRegistry.open(host, path)`` распознаёт формат через реестр
форматов, выбирает обработчик с наибольшим приоритетом, вызывает его фабрику и публикует
``document.opened``. Новый формат или студия подключается без правки главного окна (ТЗ §6).

Ядро не знает о Qt: ``host`` — объект оболочки (главное окно), который фабрики используют по своему
усмотрению; результат фабрики — вкладка или ``None``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .events import BUS, EventBus
from .formats import REGISTRY as FORMATS, Detection, FormatRegistry


@dataclass(frozen=True)
class Handler:
    id: str
    title: str
    formats: tuple
    open: Callable[[Any, str, Detection | None], Any]
    priority: int = 0
    fallback: bool = False  # открывает файлы, формат которых не распознан

    def __post_init__(self):
        object.__setattr__(self, "formats", tuple(self.formats))


class HandlerRegistry:
    def __init__(self, formats: FormatRegistry | None = None, bus: EventBus | None = None):
        self.formats = formats if formats is not None else FORMATS
        self.bus = bus if bus is not None else BUS
        self._handlers: dict[str, Handler] = {}

    def register(self, h: Handler) -> Handler:
        if h.id in self._handlers:
            raise ValueError(f"Обработчик {h.id} уже зарегистрирован")
        unknown = [f for f in h.formats if self.formats.get(f) is None]
        if unknown:
            raise ValueError(f"{h.id}: неизвестные форматы {unknown}")
        self._handlers[h.id] = h
        return h

    def unregister(self, id: str):
        self._handlers.pop(id, None)

    def get(self, id: str) -> Handler | None:
        return self._handlers.get(id)

    def all(self) -> list[Handler]:
        return list(self._handlers.values())

    def for_format(self, format_id: str) -> list[Handler]:
        hs = [h for h in self._handlers.values() if format_id in h.formats]
        return sorted(hs, key=lambda h: -h.priority)

    def fallback(self) -> Handler | None:
        hs = sorted((h for h in self._handlers.values() if h.fallback), key=lambda h: -h.priority)
        return hs[0] if hs else None

    def choose(self, detection: Detection | None) -> Handler | None:
        if detection is not None:
            hs = self.for_format(detection.format.id)
            if hs:
                return hs[0]
        return self.fallback()

    def open(self, host, path: str):
        detection = self.formats.detect(path)
        handler = self.choose(detection)
        if handler is None:
            return None
        tab = handler.open(host, path, detection)
        if tab is not None:
            self.bus.publish("document.opened", {
                "path": path, "format": detection.format.id if detection else None,
                "method": detection.method if detection else None, "handler": handler.id}, source="handlers")
        return tab


REGISTRY = HandlerRegistry()
