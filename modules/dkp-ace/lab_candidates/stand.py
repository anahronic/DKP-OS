# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Стенд лаборатории (ACE-R11): фиксированная детерминированная нагрузка.

Запускается В ОТДЕЛЬНОМ ПРОЦЕССЕ из lab_service._run_stand:
``python stand.py <candidate_id|baseline_naive>``.

* нагрузка фиксирована (детерминированный RNG, seed=42): put/get/mixed;
* корректность проверяется внешними правилами стенда (самокандидат не
  оценивает себя): get обязан вернуть последнее записанное значение;
* вывод — одна строка JSON с метриками (родительский оценщик не доверяет
  ничему другому и пересчитывает решение по порогам);
* baseline_naive — эталонная корректная медленная реализация.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))

WORKLOAD_OPS = 20000
RNG_SEED = 42


class NaiveBaselineCache:
    """Эталон: корректный, но медленный (линейный поиск по списку)."""

    def __init__(self, capacity: int = 512):
        self.capacity = capacity
        self._entries: list[list] = []   # [key, value]

    def put(self, key, value) -> None:
        for entry in self._entries:
            if entry[0] == key:
                entry[1] = value
                return
        self._entries.append([key, value])
        if len(self._entries) > self.capacity:
            self._entries.pop(0)

    def get(self, key):
        for entry in self._entries:
            if entry[0] == key:
                return entry[1]
        return None


def load_candidate(candidate_id: str):
    """candidate_id='baseline_naive' -> эталон; иначе модуль кандидата."""
    if candidate_id == "baseline_naive":
        return NaiveBaselineCache
    with open(os.path.join(HERE, "registry.json"), encoding="utf-8") as fh:
        registry = json.load(fh)
    for entry in registry.get("candidates", []):
        if entry.get("candidate_id") == candidate_id:
            path = os.path.join(HERE, entry["module"])
            spec = importlib.util.spec_from_file_location(
                f"lab_candidate_{candidate_id}", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.Cache
    raise SystemExit(f"unknown target: {candidate_id}")


def run_workload(cache_class) -> dict:
    """Детерминированная нагрузка + независимая проверка корректности.

    Ключи 0..255 при ёмкости кеша 512: вытеснение НЕ наступает, поэтому
    корректная семантика однозначна: get обязан вернуть последнее
    записанное значение (или None, если ключ не писался).
    """
    rng = random.Random(RNG_SEED)
    cache = cache_class(capacity=512)
    truth = {}
    correct = 0
    checks = 0
    started = time.monotonic()
    for i in range(WORKLOAD_OPS):
        key = rng.randrange(0, 256)
        if rng.random() < 0.55:
            value = f"v{i}"
            cache.put(key, value)
            truth[key] = value
        else:
            got = cache.get(key)
            expected = truth.get(key)
            checks += 1
            if got == expected:
                correct += 1
    elapsed_ms = (time.monotonic() - started) * 1000.0
    return {
        "ops": WORKLOAD_OPS,
        "checks": checks,
        "correct_ratio": round(correct / checks, 6) if checks else 0.0,
        "ops_per_ms": round(WORKLOAD_OPS / max(elapsed_ms, 1e-9), 3),
        "elapsed_ms": round(elapsed_ms, 3),
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: stand.py <candidate_id|baseline_naive>")
    candidate_id = sys.argv[1]
    cache_class = load_candidate(candidate_id)
    metrics = run_workload(cache_class)
    metrics["target"] = candidate_id
    print(json.dumps(metrics, ensure_ascii=False))


if __name__ == "__main__":
    main()
