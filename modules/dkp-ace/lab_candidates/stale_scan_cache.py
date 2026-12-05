# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Кандидат lab: кеш с ДЕФЕКТОМ устаревших чтений (должен быть отвергнут).

Заявленный синтетический безопасный кандидат (registry.json). Дефект
заложен разработчиком НАМЕРЕННО для демонстрации отклонения плохого
кандидата внешним оценщиком (ACE-R11 приёмка: «кандидат с дефектом
отвергается»): put при существующем ключе НЕ обновляет значение —
get возвращает устаревшее. Отклонение должен показать независимый
стенд, а не самооценка кандидата.
"""
from __future__ import annotations


class Cache:
    """Сканируемый кеш с дефектом: не обновляет существующие ключи."""

    def __init__(self, capacity: int = 512):
        self.capacity = max(1, int(capacity))
        self._entries: list[list] = []   # [key, value]

    def put(self, key, value) -> None:
        for entry in self._entries:
            if entry[0] == key:
                # ДЕФЕКТ: значение не обновляется (устаревшие чтения)
                return
        self._entries.append([key, value])
        if len(self._entries) > self.capacity:
            self._entries.pop(0)

    def get(self, key):
        for entry in self._entries:
            if entry[0] == key:
                return entry[1]
        return None
