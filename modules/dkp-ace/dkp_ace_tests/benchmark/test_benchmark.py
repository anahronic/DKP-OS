# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Benchmark-тесты протоколов E1–E5 v2 (DKP-ACE-DEV-002 §7).

Проверяется, что протокол эксперимента выполняется и метрики реально
измерены; выводы об эффективности — по evidence/benchmarks/*_v2.json
(BENCHMARK_REPORT). Отрицательные результаты — часть протокола.
"""
import pytest

from dkp_ace.benchmark.runner import run_experiment


@pytest.mark.benchmark
class TestBenchmarkRunnerV2:
    def test_e1_blocked_without_llm(self, services):
        """Без запущенного LLM-бэкенда E1 честно BLOCKED — n-грамм НЕ
        подменяет LLM в замере применения профиля (DEV-002 §1)."""
        result = run_experiment("e1", services)
        assert result["status"] == "BLOCKED"
        assert "LLM" in result["reason"]

    def test_e1_runs_with_real_backend(self, profile):
        """С реальным llama-бэкендом: флаги плана доказаны аргументами
        процесса ОС (/proc/<pid>/cmdline) — не отображением (§7)."""
        import os
        if not (os.path.isfile("/tmp/llamabuild/build/bin/llama-server")
                and os.path.isfile("/tmp/ace_model.gguf")):
            pytest.skip("PLATFORM: llama-server и модель недоступны в этой среде (аппаратная и модельная возможность; "
                        "испытание — на целевой машине владельца)")
        from dkp_ace.application import Services, build_context
        ctx = build_context()
        svc = Services(ctx)
        try:
            info = svc.models.register_gguf("/tmp/ace_model.gguf",
                                            license_label="Apache-2.0")
            ctx.storage.setting_set("llamacpp_binary",
                                    "/tmp/llamabuild/build/bin/llama-server")
            svc.models.start_backend(info.model_id, threads=1,
                                     gpu_layers=0, ctx=1024)
            result = run_experiment("e1", svc)
            assert result["status"] == "OK"
            assert result["flags_proven"] is True
            for plan in result["plans"]:
                assert plan["flags_verified"] is True
                assert "-t" in plan["cmdline_proof"]
            # запрошенный профиль отделён от применённого плана
            assert "runtime_requested_profile" in result
        finally:
            svc.shutdown()

    def test_e2_blocked_without_llm(self, services):
        result = run_experiment("e2", services)
        assert result["status"] == "BLOCKED"

    def test_e3_neural_measured(self, services):
        pytest.importorskip("torch")   # DKP OS: нейротренер — необязательная зависимость (torch)
        """Реальный нейротренер: улучшение новой задачи и измеренное
        забывание старой; тексты выборок не идентичны (разные числа)."""
        result = run_experiment("e3", services)
        assert result["status"] == "OK"
        assert result["improvement_new_task"] > 0
        # забывание измерено и записано (может быть любым — честно)
        assert "forgetting_old_task" in result
        assert result["before"]["new_task"]["loss"] > \
            result["after"]["new_task"]["loss"]
        # сплиты по независимым источникам; утечки нет
        assert result["protocol"]["splits_a"]["cross_split_duplicates"] == 0

    def test_e4_db_vs_neural(self, services):
        """DB-обслуживание и нейроконсолидация: стоимость, удержание,
        ложные воспоминания (0 — гарантировано gate происхождения)."""
        result = run_experiment("e4", services)
        assert result["status"] == "OK"
        assert result["db_mode"]["report"]["committed"] is True
        assert result["db_mode"]["report"]["dedup_removed"] >= 1
        assert result["db_mode"]["false_memories"] == 0
        # без LLM-бэкенда neural-режим честно BLOCKED (не имитируется)
        if result["neural_mode"]["report"].get("status") == "BLOCKED":
            assert "LLM" in result["neural_mode"]["report"]["reason"]
        assert result["neural_mode"]["false_memories"] == 0

    def test_e5_llm_proposals_protocol(self, services):
        """E5 без LLM: BLOCKED; синтетические задачи доступны; с LLM —
        серия испытаний с сохранением ВСЕХ результатов (см. integration)."""
        result = run_experiment("e5", services)
        assert result["status"] == "BLOCKED"
        tasks = services.lab.synthetic_tasks()
        assert len(tasks) >= 2
        assert all("known_issue_summary" in t for t in tasks)

    def test_unknown_experiment_rejected(self, services):
        with pytest.raises(ValueError):
            run_experiment("e6", services)
