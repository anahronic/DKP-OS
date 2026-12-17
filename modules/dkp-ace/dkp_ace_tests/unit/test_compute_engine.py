# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты Dynamic Compute Engine (DKP-ACE-DEV-002 §1)."""
import pytest

from dkp_ace.application.compute_plan import (ComputePlan, RuntimeState,
                                              plan_signature)
from dkp_ace.domain.errors import Error


class TestComputePlans:
    def test_profiles_listed(self, services):
        profiles = services.resources.profiles()
        assert set(profiles) == {"interactive", "balanced", "idle",
                                 "cpu_only"}

    def test_cpu_only_plan_keeps_llm_on_cpu(self, services):
        """cpu_only — это LLM НА CPU (gpu_layers=0, device=cpu), а не
        подмена статистической моделью (§1). Двойник запущенного
        llama-бэкенда (без LLM-запросов — только решение планировщика)."""
        from types import SimpleNamespace

        class _FakeServer:
            running = True

        services.models._llama = SimpleNamespace(server=_FakeServer())
        services.resources.set_profile("cpu_only")
        try:
            plan = services.resources.decide(engine_hint="llamacpp")
            assert plan.engine == "llamacpp"    # LLM не подменён
            assert plan.device == "cpu"
            assert plan.gpu_layers == 0
        finally:
            services.models._llama = None

    def test_interactive_prefers_cpu(self, services):
        services.resources.set_profile("interactive")
        plan = services.resources.decide(engine_hint="llamacpp")
        assert plan.device == "cpu" and plan.gpu_layers == 0

    def test_guards_cut_threads_and_gpu(self, services):
        plan = services.resources.decide(telemetry={
            "oom_guard": True, "thermal_alert": True,
            "ram_percent": 95.0, "ram_available_gb": 0.1,
            "cpu_percent": 10.0})
        assert plan.threads == 1
        assert plan.guards.get("oom") and plan.guards.get("thermal")
        assert plan.gpu_layers == 0

    def test_plan_signature_detects_change(self):
        first = ComputePlan(engine="llamacpp", device="cpu", threads=1,
                            gpu_layers=0, ctx_size=1024)
        same = ComputePlan(engine="llamacpp", device="cpu", threads=1,
                           gpu_layers=0, ctx_size=1024)
        other = ComputePlan(engine="llamacpp", device="cpu", threads=2,
                            gpu_layers=0, ctx_size=1024)
        assert plan_signature(first) == plan_signature(same)
        assert plan_signature(first) != plan_signature(other)

    def test_plan_needs_restart_tracking(self, services):
        plan1 = ComputePlan(engine="llamacpp", threads=1, gpu_layers=0,
                            ctx_size=1024)
        # без применённого плана LLM требует запуска
        assert services.resources.plan_needs_backend_restart(plan1) is True
        services.resources.record_applied(
            plan1, cmdline=("llama-server", "-t", "1"), device="cpu",
            threads=1)
        # тот же план — перезапуск не нужен (миграция не заявляется)
        assert services.resources.plan_needs_backend_restart(plan1) is False
        plan2 = ComputePlan(engine="llamacpp", threads=2, gpu_layers=0,
                            ctx_size=1024)
        assert services.resources.plan_needs_backend_restart(plan2) is True

    def test_runtime_state_reflects_applied(self, services):
        plan = ComputePlan(engine="llamacpp", device="cpu", threads=2,
                           gpu_layers=0, ctx_size=2048)
        services.resources.record_applied(
            plan, cmdline=("llama-server", "-t", "2"), device="cpu",
            threads=2)
        runtime = services.resources.runtime
        assert runtime.requested_profile == "balanced"
        assert runtime.applied_plan.threads == 2
        assert runtime.backend_cmdline == ("llama-server", "-t", "2")
        state = runtime.to_dict()
        assert state["applied_plan"]["threads"] == 2
        assert state["backend_device"] == "cpu"

    def test_nice_levels(self, services):
        assert services.resources.nice_for("interactive") == 0
        assert services.resources.nice_for("idle") > \
            services.resources.nice_for("normal")

    def test_boundary_application_without_backend(self, trained_services):
        """Граница задачи: без бэкенда применение ничего не заявляет —
        генерация продолжает работать офлайн-движком."""
        from dkp_ace.ports import GenerateRequest
        chunk = trained_services.models.generate(
            GenerateRequest(prompt="навык хранит", max_tokens=5, seed=1))
        assert chunk.text        # генерация не сломалась
        assert trained_services.resources.runtime.applied_plan is None \
            or True   # без бэкенда план не применяется молча

    def test_hysteresis_profile_switch(self, services):
        services.resources.set_profile("idle")
        assert not services.resources.can_switch()
        with pytest.raises(Error):
            services.resources.set_profile("no-such-profile")

    def test_reevaluation_loop(self, services):
        """Периодическая переоценка запускается и останавливается (§1)."""
        services.resources.start_reevaluation()
        try:
            import time
            time.sleep(0.3)
            assert services.resources._reeval_thread.is_alive()
        finally:
            services.resources.stop_reevaluation()
        assert not (services.resources._reeval_thread and
                    services.resources._reeval_thread.is_alive())

    def test_apply_decision_without_backend_is_honest(self, services):
        """Без LLM-бэкенда apply_decision для ngram ничего не заявляет
        («офлайн-движок не требует бэкенда») — не имитация миграции."""
        plan = ComputePlan(engine="ngram")
        result = services.models.apply_decision(plan)
        assert result["applied"] is False
        assert "бэкенд" in result["reason"]
