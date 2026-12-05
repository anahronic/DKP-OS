# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционные тесты: реальное оборудование, реальная генерация,
лаборатория (изолированный стенд), API-сервер (loopback HTTP)."""
import json
import socket
import threading
import time

import pytest

from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.ports import GenerateRequest


class TestHardware:
    """AT-03: реальная инвентаризация; недоступное — unknown (ACE-R05)."""

    def test_inventory_real_fields(self, services):
        snapshot = services.resources.hardware_snapshot()
        assert snapshot["cpu"]["cores_logical"] >= 1
        assert snapshot["ram"]["total_gb"] > 0
        assert snapshot["platform"]
        # honest unknown: датчики температуры/батарея могут отсутствовать
        for entry in snapshot["thermal"]:
            assert entry.get("status") in ("detected", "unknown")

    def test_monitor_sample(self, services):
        sample = services.ctx.hw.sample()
        assert 0 <= sample["cpu_percent"] <= 100
        assert sample["ram_available_gb"] >= 0

    def test_gpu_unknown_is_honest(self, services):
        snapshot = services.resources.hardware_snapshot()
        for gpu in snapshot["gpus"]:
            assert gpu["status"] in ("detected", "unknown", "unavailable")
            if gpu["status"] == "unknown":
                assert gpu["reason"]


class TestRealGeneration:
    """AT-02 (n-грамм часть): реальная генерация офлайн, стриминг, отмена."""

    def test_offline_generation_with_provenance(self, trained_services):
        result = trained_services.chat.chat("навык хранит", max_tokens=12,
                                             seed=7, temperature=0.1)
        assert result["answer"]
        assert result["provenance"]["engine_kind"] == "statistical_ngram"
        assert result["provenance"]["provider"] == "ngram"

    def test_streaming_chunks_arrive(self, trained_services):
        chunks = []
        trained_services.chat.chat("сон", max_tokens=8, seed=3,
                                    on_chunk=chunks.append)
        assert len(chunks) >= 3
        assert any(c.text for c in chunks)

    def test_cancel(self, trained_services):
        result = trained_services.chat.chat("память", max_tokens=50, seed=1)
        assert not result["cancelled"]
        # отмена недоступного chat_id — честный False
        assert trained_services.chat.cancel("no-such-id") is False

    def test_context_overflow_rejected(self, trained_services):
        from dkp_ace.ports import GenerateRequest
        with pytest.raises(Error) as err:
            trained_services.models.generate(
                GenerateRequest(prompt="x" * (2048 * 8 + 1),
                                context_limit=2048))
        assert err.value.code == ErrorCode.CONTEXT_OVERFLOW

    def test_max_tokens_limit(self, trained_services):
        from dkp_ace.ports import GenerateRequest
        with pytest.raises(Error):
            trained_services.models.generate(
                GenerateRequest(prompt="ok", max_tokens=100000))

    def test_l1_memory_changes_prompt(self, trained_services):
        space = trained_services.ctx.user_space
        record = trained_services.memory.observe(space, "Маркер zzqq: "
                                                   "проверенный факт про сон",
                                                  subject="marker")
        trained_services.memory.verify(record.record_id, "src")
        with_l1 = trained_services.chat.chat("сон", use_memory=True,
                                             max_tokens=5, seed=7)
        assert with_l1["memory_used"] is True

    def test_no_hidden_cloud_fallback(self, trained_services):
        """Смена движка на llamacpp без запущенного бэкенда — отказ, не
        переключение на облако."""
        with pytest.raises(Error) as err:
            trained_services.models.select_engine("llamacpp")
        assert err.value.code == ErrorCode.INFERENCE_UNAVAILABLE


class TestResourceDecisions:
    """AT-03: детерминированные решения профиля (ACE-R06)."""

    def test_profiles_listed(self, services):
        profiles = services.resources.profiles()
        assert set(profiles) == {"interactive", "balanced", "idle",
                                "cpu_only"}

    def test_decision_is_deterministic_and_logged(self, services):
        first = services.resources.decide()
        second = services.resources.decide()
        assert first.engine == second.engine
        assert first.reason
        # решения логируются при смене профиля и применении плана
        services.resources.set_profile("idle")
        assert services.resources.decision_log(5)

    def test_profile_switch_with_cooldown(self, services):
        services.resources.set_profile("idle")
        # сразу после переключения — гистерезис
        assert not services.resources.can_switch()
        with pytest.raises(Error):
            services.resources.set_profile("bogus")

    def test_guards_block_risky_plan(self, services):
        decision = services.resources.decide(telemetry={
            "oom_guard": True, "thermal_alert": True,
            "ram_available_gb": 0.1})
        assert decision.guards.get("oom") and decision.guards.get("thermal")
        assert decision.threads == 1


class TestLabIntegration:
    """AT-08: реальные прогоны стенда; хороший кандидат допускается к
    рассмотрению, дефектный отвергается; автоактивации нет."""

    def test_comparison_runs_real_subprocess(self, services):
        result = services.lab.run_comparison()
        decisions = {r["candidate_id"]: r["decision"]
                     for r in result["reports"]}
        assert decisions.get("linked_cache") == "eligible_for_human_review"
        assert decisions.get("stale_scan_cache") == "rejected"
        # метрики — реальные измерения стенда
        linked = next(r for r in result["reports"]
                      if r["candidate_id"] == "linked_cache")
        assert linked["metrics"]["stand"]["correct_ratio"] == 1.0
        assert linked["metrics"]["stand"]["ops"] == 20000

    def test_reports_persisted(self, services):
        services.lab.run_comparison()
        assert services.lab.reports(10)

    def test_no_activation_api_exists(self, services):
        """Лаборатория не имеет метода активации кандидата (по построению
        ACE-R11): только отчёты и import_candidate (заблокирован)."""
        lab_class = type(services.lab)
        assert not hasattr(lab_class, "activate")
        assert not hasattr(lab_class, "apply")

    def test_untrusted_import_blocked(self, services):
        with pytest.raises(Error) as err:
            services.lab.import_candidate("/tmp/evil.py")
        assert err.value.code == ErrorCode.LAB_SANDBOX_REQUIRED

    def test_engine_patch_proposal_blocked_normatively(self, services):
        with pytest.raises(Error) as err:
            services.lab.propose_engine_patch("/tmp/patch.diff")
        assert err.value.code == ErrorCode.POLICY_DENIED

    def test_candidate_source_readable_for_diff(self, services):
        source = services.lab.candidate_source("linked_cache")
        assert "class Cache" in source


class TestLearningIntegration:
    """AT-06: реальное обучение адаптера с фактическими метриками."""

    def test_train_adapter_improves_holdout(self, services):
        from dkp_ace_tests.conftest import CORPUS_TEXTS
        dataset = services.learning.register_dataset("corpus",
                                                     CORPUS_TEXTS)
        adapter = services.learning.train_ngram_adapter(dataset.dataset_id)
        assert adapter.metrics["holdout_improvement"] > 0
        assert adapter.enabled is False   # никогда автоматически

    def test_enable_disable_adapter(self, services):
        from dkp_ace_tests.conftest import CORPUS_TEXTS
        dataset = services.learning.register_dataset("corpus2",
                                                      CORPUS_TEXTS)
        adapter = services.learning.train_ngram_adapter(dataset.dataset_id)
        result = services.learning.enable_adapter(adapter.adapter_id)
        assert result["status"] == "enabled"
        disabled = services.learning.disable_adapters()
        assert disabled >= 1

    def test_dataset_split_no_leakage(self, services):
        from dkp_ace_tests.conftest import CORPUS_TEXTS
        dataset = services.learning.register_dataset("split",
                                                      CORPUS_TEXTS,
                                                      holdout_ratio=0.25)
        splits = dataset.splits
        assert set(splits) == {"train", "holdout"}
        assert not (set(splits["train"]) & set(splits["holdout"]))
        assert len(splits["holdout"]) >= 1

    def test_lora_status_and_activation_gate(self, services):
        pytest.importorskip("torch")   # DKP OS: нейротренер — необязательная зависимость (torch)
        """v0.2.0: настоящий тренер доступен (torch CPU); включение
        адаптера — только человек; train_lora перенаправляет на
        train_neural_* (никакой автоактивации)."""
        status = services.learning.lora_status()
        assert status["available"] is True      # torch в среде тестов
        neural = services.learning.neural_status()
        assert neural["torch"] is True
        assert "запрещена" in neural["auto_activation"]
        from dkp_ace.domain.errors import Error as DomainError
        with pytest.raises(DomainError):
            services.learning.train_lora("any-dataset")


class TestJobsSweep:
    def test_stop_all(self, trained_services):
        result = trained_services.stop_all("test")
        assert "backend" in result and "sleep" in result
