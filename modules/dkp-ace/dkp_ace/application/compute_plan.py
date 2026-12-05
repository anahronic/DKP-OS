# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Планы вычислений Dynamic Compute Engine (DKP-ACE-DEV-002 §1).

ComputePlan — решение ResourceService.decide(), которое ModelService
ПРИМЕНЯЕТ к реальному исполнению: потоки, GPU-слои, размер контекста,
приоритет процесса, движок и устройство. План отличается от профиля:
профиль — настройка пользователя (запрошенная), план — фактическое
решение под текущую телеметрию (применённое). Ничего не заявляется как
«миграция вычислений», пока реально не перезапущен бэкенд с новыми
флагами (§1: не заявлять миграцию, если меняется только отображение).

Устройство отдельно от модели: модель — запись каталога (GGUF-файл),
устройство — cpu / cuda / vulkan / auto с лимитами слоёв и памяти.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class ComputePlan:
    """Фактическое распределение вычислений для задачи генерации."""
    engine: str = "ngram"          # ngram | llamacpp | colibri
    device: str = "cpu"             # cpu | cuda | vulkan | auto
    threads: int = 1               # CPU-потоки движка (-t)
    gpu_layers: int = 0            # слои в VRAM (-ngl llama.cpp / --vram colibri)
    ctx_size: int = 2048           # окно контекста (-c)
    ram_budget_gb: float = 2.0     # лимит RAM (mmap/тиринг)
    priority: str = "normal"       # nice-приоритет процесса движка
    reason: str = ""
    applied: bool = False           # применён ли план к реальному бэкенду
    applied_at: str = ""           # когда реально применён (перезапуск/флаги)
    guards: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "engine": self.engine, "device": self.device,
            "threads": self.threads, "gpu_layers": self.gpu_layers,
            "ctx_size": self.ctx_size, "ram_budget_gb": self.ram_budget_gb,
            "priority": self.priority, "reason": self.reason,
            "applied": self.applied, "applied_at": self.applied_at,
            "guards": dict(self.guards),
        }


@dataclass
class RuntimeState:
    """Фактическое состояние исполнения (GUI показывает только его).

    Раздельно: запрошенный профиль (пользователь) и применённый план
    (реальные флаги бэкенда). «Профиль применён» = бэкенд реально
    запущен/перезапущен с этими параметрами (проверяемо по аргументам
    процесса), а не изменённая строка в UI.
    """
    requested_profile: str = "balanced"
    applied_plan: Optional[ComputePlan] = None
    backend_engine: str = "ngram"       # фактический движок последней генерации
    backend_device: str = ""            # фактическое устройство
    backend_threads: int = 0            # фактические потоки процесса
    backend_cmdline: tuple = ()         # фактические аргументы процесса
    last_plan_change: str = ""          # время фактического применения
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "requested_profile": self.requested_profile,
            "applied_plan": self.applied_plan.to_dict()
            if self.applied_plan else None,
            "backend_engine": self.backend_engine,
            "backend_device": self.backend_device,
            "backend_threads": self.backend_threads,
            "backend_cmdline": list(self.backend_cmdline),
            "last_plan_change": self.last_plan_change,
            "note": self.note,
        }


def plan_signature(plan: ComputePlan) -> tuple:
    """Сигнатура исполнения: что требует перезапуска бэкенда.

    Изменение сигнатуры => нужен перезапуск/переконфигурация процесса;
    без изменения сигнатуры новые параметры применяются к следующей
    генерации без остановки (потоки/контекст выбираются на границе
    задачи — §1: переключение на безопасной границе).
    """
    return (plan.engine, plan.device, plan.threads, plan.gpu_layers,
            plan.ctx_size, plan.priority, round(plan.ram_budget_gb, 2))
