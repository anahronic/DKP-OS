# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dynamic Compute Engine (DKP-ACE-DEV-002 §1; дорожная карта §03).

Решения ResourceService.decide() ПРИМЕНЯЮТСЯ к реальному исполнению
(ModelService.apply_decision): потоки движка, GPU-слои, контекст,
приоритет процесса, устройство. Ключевые правила:

* cpu_only — это LLM НА CPU (gpu_layers=0, устройство cpu), а НЕ подмена
  LLM статистической n-грамм моделью; n-грамм остаётся офлайн-фолбэком
  только когда LLM-бэкенд не запущен вовсе;
* устройство выбирается ОТДЕЛЬНО от модели: модель — запись каталога,
  устройство — cpu/cuda/vulkan/auto с квотами слоёв и RAM;
* периодическая переоценка доступных ресурсов (фоновый поток, применение
  только на границе задачи — не в середине генерации);
* гистерезис: частые смены профиля и осцилляции планов запрещены;
* предохранители OOM/thermal запрещают рискованный план, а не «понижают
  его молча»; никаких вымышленных процентов — только измерения psutil;
* миграция вычислений не заявляется, пока бэкенд реально не перезапущен
  с новыми флагами (RuntimeState.applied_plan; §1: не заявлять миграцию,
  если меняется только отображаемый профиль).
"""
from __future__ import annotations

import threading
import time
from typing import Optional

from dkp_ace.adapters.hardware import snapshot as hw_snapshot
from dkp_ace.domain import to_iso, utc_now
from dkp_ace.domain.errors import Error, ErrorCode

from .compute_plan import ComputePlan, RuntimeState, plan_signature

# профили: запрошенные пользователем ограничения (НЕ фактический план)
PROFILES: dict[str, dict] = {
    "interactive": {
        "max_threads": 1, "max_ram_gb": 1.0, "priority": "interactive",
        "device_policy": "prefer_cpu",   # не отбирать GPU у пользователя
        "gpu_layers": 0,
        "notes": "Пользователь работает: минимум ресурсов, интерактивный "
                 "приоритет, GPU не занимается",
    },
    "balanced": {
        "max_threads": 2, "max_ram_gb": 2.0, "priority": "normal",
        "device_policy": "auto",          # доступное устройство по телеметрии
        "gpu_layers": -1,                  # -1 = авто-выгрузка по квоте VRAM
        "notes": "Обычная работа: умеренные квоты, авто-устройство",
    },
    "idle": {
        "max_threads": 1, "max_ram_gb": 1.5, "priority": "idle",
        "device_policy": "auto",
        "gpu_layers": -1,
        "notes": "Простой: фоновая консолидация (сон) с малым бюджетом",
    },
    "cpu_only": {
        "max_threads": 2, "max_ram_gb": 2.0, "priority": "normal",
        "device_policy": "cpu_only",      # LLM НА CPU: без GPU-слоёв
        "gpu_layers": 0,
        "notes": "Только CPU: LLM исполняется на CPU (gpu_layers=0); "
                 "замены LLM на статистическую модель НЕ происходит",
    },
}

COOLDOWN_SECONDS = 30.0          # гистерезис смены профиля
PLAN_REEVALUATE_SECONDS = 15.0  # период переоценки ресурсов
OOM_THRESHOLD = 0.92
THERMAL_C = 85.0
NICE_LEVELS = {"interactive": 0, "normal": 5, "idle": 15}


class ResourceService:
    def __init__(self, ctx):
        self._ctx = ctx
        self._current = "balanced"
        self._last_switch = 0.0
        self._applied_plan: Optional[ComputePlan] = None
        self._runtime = RuntimeState(requested_profile="balanced")
        self._plan_lock = threading.RLock()
        self._reeval_thread: Optional[threading.Thread] = None
        self._reeval_stop = threading.Event()

    # -- профили (запрошенные) --------------------------------------------------

    def profiles(self) -> dict[str, dict]:
        return {name: dict(spec) for name, spec in PROFILES.items()}

    @property
    def current_profile(self) -> str:
        return self._current

    def set_profile(self, name: str, actor: str = "user") -> dict:
        """Смена ЗАПРОШЕННОГО профиля. Фактическим применением плана
        занимается ModelService.apply_decision (на границе задачи или при
        фоновой переоценке): отображение меняется сразу, исполнение — при
        реальном перезапуске/переконфигурации бэкенда (§1: не заявлять
        миграцию раньше времени)."""
        if name not in PROFILES:
            raise Error(ErrorCode.INVALID_SCHEMA,
                        f"Профиль: {sorted(PROFILES)}")
        self._ctx.authorize("settings.write", "resources:*")
        previous, self._current = self._current, name
        self._last_switch = time.monotonic()
        with self._plan_lock:
            self._runtime.requested_profile = name
        self._log(previous, name, "user requested", name)
        self._ctx.bus.publish("ace.resource.profile",
                              {"from": previous, "to": name,
                               "applied": False})
        return PROFILES[name]

    def can_switch(self) -> bool:
        """Гистерезис смены профиля."""
        return time.monotonic() - self._last_switch >= COOLDOWN_SECONDS

    # -- решение (план) ------------------------------------------------------------

    def decide(self, telemetry: Optional[dict] = None,
               engine_hint: Optional[str] = None) -> ComputePlan:
        """Детерминированный план исполнения под профиль и телеметрию.

        Никаких выдуманных датчиков: только измерения psutil/движков.
        Отсутствие датчика не разрешает риск (§1: предохранители).
        """
        telemetry = telemetry or self._ctx.hw.sample()
        profile = PROFILES[self._current]
        guards: dict = {}
        reasons: list[str] = []

        threads = int(profile["max_threads"])
        # предохранители: OOM/thermal режут потоки и запрещают GPU-слои
        if telemetry.get("oom_guard"):
            guards["oom"] = True
            threads = 1
            reasons.append("OOM-guard: RAM >= 92%: потоки=1, GPU-слои=0")
        if telemetry.get("thermal_alert"):
            guards["thermal"] = True
            threads = 1
            reasons.append("thermal: >= 85°C: потоки=1, GPU-слои=0")

        # устройство: выбирается ОТДЕЛЬНО от модели (§1)
        device = "cpu"
        gpu_layers = 0
        device_policy = profile["device_policy"]
        gpu_free_mb = self._gpu_free_mb()
        if device_policy == "cpu_only" or guards:
            device, gpu_layers = "cpu", 0
            if device_policy == "cpu_only" and not guards:
                reasons.append("профиль cpu_only: LLM исполняется на CPU "
                               "(gpu_layers=0)")
        elif device_policy == "prefer_cpu":
            device, gpu_layers = "cpu", 0
            reasons.append("профиль interactive: GPU не занимается")
        elif gpu_free_mb and gpu_free_mb >= 1024:
            device = "auto"
            gpu_layers = profile["gpu_layers"]  # -1 = авто по квоте VRAM
            reasons.append(f"GPU свободен (~{gpu_free_mb:.0f} МБ): слои "
                           "выгружаются в VRAM по квоте")
        else:
            if gpu_free_mb is None:
                reasons.append("GPU-датчик недоступен (unknown): "
                               "безопасный выбор — CPU")
            else:
                reasons.append(f"GPU занят/мало VRAM (~{gpu_free_mb:.0f} МБ):"
                               " CPU")
            device, gpu_layers = "cpu", 0

        # движок: реальный выбор не подменяет LLM статистикой (§1);
        # предпочтение — Colibri (MoE-иерархия RAM/VRAM/SSD), затем llama.cpp
        engine = engine_hint or "ngram"
        if engine_hint is None:
            colibri = self._ctx.models.colibri
            llama = self._ctx.models.llama
            if colibri is not None and colibri.server.running:
                engine = "colibri"
            elif llama is not None and llama.server.running:
                engine = "llamacpp"
            else:
                engine = "ngram"
                reasons.append("LLM-бэкенд не запущен: офлайн-движок ngram "
                               "(запустите бэкенд, чтобы исполнять LLM)")
        elif engine_hint == "llamacpp" and not (
                self._ctx.models.llama and
                self._ctx.models.llama.server.running):
            engine = "ngram"
            reasons.append("LLM-бэкенд не запущен: офлайн-движок ngram "
                           "(запустите бэкенд, чтобы исполнять LLM)")

        ram_budget = float(profile["max_ram_gb"])
        ctx_size = 2048
        if engine == "ngram":
            ctx_size = 32768
            ram_budget = min(ram_budget, 0.5)
        reason = "; ".join(reasons) or "ok"
        return ComputePlan(engine=engine, device=device, threads=threads,
                           gpu_layers=gpu_layers, ctx_size=ctx_size,
                           ram_budget_gb=ram_budget,
                           priority=profile["priority"], reason=reason,
                           guards=guards)

    @staticmethod
    def _gpu_free_mb() -> Optional[float]:
        """Свободная VRAM по датчику (nvidia-smi); None — датчика нет:
        unknown НЕ разрешает рискованный выбор (§1)."""
        try:
            from dkp_ace.adapters.hardware import _gpus
            gpus = _gpus()
        except Exception:  # noqa: BLE001 — телеметрия не обязана быть
            return None
        for gpu in gpus:
            if gpu.get("status") == "detected" and \
                    gpu.get("vendor") == "nvidia":
                total = float(gpu.get("vram_total_mb", 0))
                used = float(gpu.get("vram_used_mb", 0))
                return total - used
        return None

    # -- применение плана (реальное) -----------------------------------------------

    def record_applied(self, plan: ComputePlan, cmdline: tuple,
                       device: str, threads: int) -> None:
        """Зафиксировать ФАКТИЧЕСКИ применённый план (аргументы процесса
        бэкенда) — вызывается ModelService после реального запуска."""
        with self._plan_lock:
            self._applied_plan = plan
            self._runtime.applied_plan = plan
            self._runtime.backend_engine = plan.engine
            self._runtime.backend_device = device
            self._runtime.backend_threads = threads
            self._runtime.backend_cmdline = tuple(cmdline)
            self._runtime.last_plan_change = to_iso(utc_now())
            self._runtime.note = ("план применён реально: бэкенд запущен "
                                 "с указанными флагами")
        self._log(plan.engine, plan.device,
                  f"threads={plan.threads} gpu_layers={plan.gpu_layers} "
                  f"ctx={plan.ctx_size}", "applied")
        self._ctx.bus.publish("ace.resource.plan_applied",
                              {"plan": plan.to_dict(),
                               "cmdline": list(cmdline)})

    @property
    def runtime(self) -> RuntimeState:
        return self._runtime

    def plan_needs_backend_restart(self, plan: ComputePlan) -> bool:
        """Требует ли план перезапуска бэкенда (изменилась сигнатура)."""
        with self._plan_lock:
            if self._applied_plan is None:
                return plan.engine in ("llamacpp", "colibri")
            return plan_signature(plan) != plan_signature(self._applied_plan)

    @staticmethod
    def nice_for(priority: str) -> int:
        return NICE_LEVELS.get(priority, 5)

    # -- периодическая переоценка ------------------------------------------------------

    def start_reevaluation(self) -> None:
        """Фоновая переоценка доступных ресурсов (§1). Применение — только
        на границе задачи (между генерациями), не в середине."""
        if self._reeval_thread and self._reeval_thread.is_alive():
            return
        self._reeval_stop.clear()
        self._reeval_thread = threading.Thread(
            target=self._reeval_loop, daemon=True,
            name="ace-resource-reeval")
        self._reeval_thread.start()

    def stop_reevaluation(self) -> None:
        self._reeval_stop.set()
        if self._reeval_thread:
            self._reeval_thread.join(timeout=3.0)

    def _reeval_loop(self) -> None:
        while not self._reeval_stop.is_set():
            try:
                plan = self.decide()
                if self.plan_needs_backend_restart(plan):
                    self._log("reevaluate", plan.engine, plan.reason,
                              "restart_suggested")
                    self._ctx.bus.publish("ace.resource.reevaluate", {
                        "plan": plan.to_dict(),
                        "needs_restart": True})
            except Exception:  # noqa: BLE001 — переоценка не роняет сервис
                pass
            self._reeval_stop.wait(PLAN_REEVALUATE_SECONDS)

    # -- инвентаризация и журнал ---------------------------------------------------------

    def hardware_snapshot(self) -> dict:
        return hw_snapshot().to_dict()

    def decision_log(self, limit: int = 50) -> list[dict]:
        return self._ctx.storage.resource_log(limit)

    def _log(self, profile: str, engine_or_target: str, reason: str,
             decision: str) -> None:
        self._ctx.storage.resource_log_append(profile, reason, decision)
        self._ctx.bus.publish("ace.resource.decision",
                              {"profile": profile,
                               "engine": engine_or_target})
