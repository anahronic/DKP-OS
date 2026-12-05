# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Кандидат lab: хеш-таблица + двусвязный список, честный LRU, O(1).

Заявленный синтетический безопасный кандидат (lab_candidates/registry.json).
Корректность: put обновляет существующий ключ; get возвращает последнее
записанное значение. Никакой самооценки: оценивает внешний стенд.
"""
from __future__ import annotations


class _Node:
    __slots__ = ("key", "value", "prev", "next")

    def __init__(self, key, value):
        self.key = key
        self.value = value
        self.prev = None
        self.next = None


class Cache:
    """O(1) LRU: dict для адресации + двусвязный список порядка."""

    def __init__(self, capacity: int = 512):
        self.capacity = max(1, int(capacity))
        self._map: dict = {}
        # фиктивные голова/хвост
        self._head = _Node(None, None)
        self._tail = _Node(None, None)
        self._head.next = self._tail
        self._tail.prev = self._head

    def _unlink(self, node: _Node) -> None:
        node.prev.next = node.next
        node.next.prev = node.prev

    def _push_front(self, node: _Node) -> None:
        first = self._head.next
        node.prev = self._head
        node.next = first
        self._head.next = node
        first.prev = node

    def put(self, key, value) -> None:
        node = self._map.get(key)
        if node is not None:
            node.value = value
            self._unlink(node)
            self._push_front(node)
            return
        if len(self._map) >= self.capacity:
            victim = self._tail.prev
            self._unlink(victim)
            self._map.pop(victim.key, None)
        node = _Node(key, value)
        self._map[key] = node
        self._push_front(node)

    def get(self, key):
        node = self._map.get(key)
        if node is None:
            return None
        self._unlink(node)
        self._push_front(node)
        return node.value
