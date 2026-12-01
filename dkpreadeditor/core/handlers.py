# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реестр обработчиков: какая студия открывает какой формат (DKP-DEV-001.04).

Студия регистрирует ``Handler``. ``HandlerRegistry.open(host, path)`` распознаёт формат через реестр
форматов, выбирает обработчик с наибольшим приоритетом, вызывает его фабрику и публикует
``document.opened``. Новый формат или студия подключается без правки главного окна (ТЗ §6).

Ядро не знает о Qt: ``host`` — объект оболочки (главное окно), который фабрики используют по своему
усмотрению; результат фабрики — вкладка или ``None``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from .events import BUS, EventBus
from .formats import REGISTRY as FORMATS, Detection, FormatRegistry

log = logging.getLogger("dkp.handlers")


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

    def candidates(self, detection: Detection | None) -> list[Handler]:
        """Обработчики по убыванию приоритета; резервный — последним (DKP-DEV-001.17)."""
        hs = self.for_format(detection.format.id) if detection is not None else []
        fb = self.fallback()
        if fb is not None and fb not in hs:
            hs.append(fb)
        return hs

    def open(self, host, path: str):
        """Открыть файл. Исключение обработчика изолируется: событие ``document.open_failed``,
        затем следующий обработчик. Если упали все — ``HandlerFailure`` (оболочка показывает ошибку).
        ``None`` от обработчика означает «обработано без вкладки» (например, пользователь отменил ввод
        пароля), и следующие обработчики не пробуются."""
        detection = self.formats.detect(path)
        failures = []
        for handler in self.candidates(detection):
            try:
                tab = handler.open(host, path, detection)
            except Exception as e:  # изоляция: сбой студии не роняет оболочку
                log.exception("Обработчик %s не открыл %s", handler.id, path)
                failures.append((handler.id, f"{type(e).__name__}: {e}"))
                self.bus.publish("document.open_failed", {"path": path, "handler": handler.id,
                                                          "error": type(e).__name__}, source="handlers")
                continue
            if tab is not None:
                self.bus.publish("document.opened", {
                    "path": path, "format": detection.format.id if detection else None,
                    "method": detection.method if detection else None, "handler": handler.id}, source="handlers")
            return tab
        if failures:
            raise HandlerFailure(path, failures)
        return None


class HandlerFailure(Exception):
    def __init__(self, path, failures):
        self.path, self.failures = path, failures
        super().__init__("; ".join(f"{h}: {err}" for h, err in failures))


REGISTRY = HandlerRegistry()
