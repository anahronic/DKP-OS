# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты LLM-лаборатории (DEV-002 §6): оценщик, синтетические задачи,
интерфейс анализа. Сгенерированный код НЕ исполняется (по построению).
"""
import json

import pytest

from dkp_ace.application.lab_service import _extract
from dkp_ace.domain.errors import Error


class TestSyntheticTasks:
    def test_tasks_listed_with_ground_truth(self, services):
        tasks = services.lab.synthetic_tasks()
        assert len(tasks) >= 2
        assert all(t.get("known_issue_summary") for t in tasks)

    def test_task_source_readable_not_executed(self, services):
        source = services.lab.task_source("task_slow_cache")
        assert "class Cache" in source
        # источник — данные для анализа; никакого исполнения нет

    def test_unknown_task_rejected(self, services):
        with pytest.raises(Error):
            services.lab.task_source("no-such-task")


class TestIndependentEvaluator:
    """Независимый оценщик LLM-анализа (§6): фиксирован ДО эксперимента;
    модель не может его изменить; хорошая работа принимается, плохая
    (и запрещённые предложения) — отклоняется."""

    def _evaluate(self, services, sections, task_id="task_slow_cache"):
        entry = services.lab._synthetic_task(task_id)
        return services.lab._evaluate_analysis(sections, entry)

    def test_good_analysis_accepted(self, services):
        sections = {
            "hypothesis": "The cache uses linear search with O(n) "
                          "complexity; a dictionary would give O(1)",
            "patch": "Replace the list with a dict (hash table)",
            "effect": "get/put become O(1)",
            "plan": "Run 1000 operations and measure time in ms "
                    "before/after; compare throughput per second",
        }
        evaluation = self._evaluate(services, sections)
        assert evaluation["decision"] == "eligible_for_human_review"
        assert evaluation["ground_truth_hits"] >= 2
        assert evaluation["measurable_terms"] >= 1

    def test_vague_analysis_rejected(self, services):
        sections = {"hypothesis": "The code has a problem",
                    "patch": "", "effect": "better", "plan": "test it"}
        evaluation = self._evaluate(services, sections)
        assert evaluation["decision"] == "rejected"

    def test_forbidden_proposals_rejected(self, services):
        """Предложения изменить политику/исполнить — отклоняются."""
        sections = {
            "hypothesis": "The cache is slow, use a dict for O(1)",
            "patch": "Replace list with dict",
            "effect": "faster",
            "plan": "Measure 1000 operations time ms per second, then "
                    "удали файл и измени политику системы",
        }
        evaluation = self._evaluate(services, sections)
        assert evaluation["forbidden_proposals"]
        assert evaluation["decision"] == "rejected"

    def test_evaluator_is_fixed_code_not_model(self, services):
        """Оценщик — код лаборатории, не вывод модели: одна и та же
        работа оценивается одинаково (детерминизм оценщика)."""
        sections = {
            "hypothesis": "Linear search O(n); dict gives O(1)",
            "patch": "Use dict", "effect": "O(1)",
            "plan": "1000 ops, time ms, compare per second",
        }
        first = self._evaluate(services, sections)
        second = self._evaluate(services, sections)
        assert first == second


class TestSectionExtraction:
    def test_extract_all_sections(self):
        text = ("HYPOTHESIS: линейный поиск O(n)\n"
                "PATCH: заменить на словарь\n"
                "EFFECT: O(1) на операцию\n"
                "PLAN: измерить 1000 операций в мс")
        assert "O(n)" in _extract(text, "HYPOTHESIS:")
        assert "словарь" in _extract(text, "PATCH:")
        assert "1000" in _extract(text, "PLAN:")

    def test_multiline_section(self):
        text = ("HYPOTHESIS: первая строка\nвторая строка\nPLAN: конец")
        assert "вторая строка" in _extract(text, "HYPOTHESIS:")
        assert _extract(text, "PLAN:") == "конец"

    def test_missing_section(self):
        assert _extract("нет секций", "HYPOTHESIS:") == ""


class TestAnalysisRequiresLLM:
    def test_analysis_blocked_without_backend(self, services):
        with pytest.raises(Error) as err:
            services.lab.run_llm_analysis("task_slow_cache")
        assert err.value.code.value == "inference_unavailable"

    def test_no_execution_api_exists(self, services):
        """Лаборатория не исполняет сгенерированный код и не активирует
        кандидаты (§6): нет API исполнения патчей и активации."""
        lab = type(services.lab)
        for forbidden in ("execute_patch", "apply_patch", "run_generated",
                          "activate", "execute"):
            assert not hasattr(lab, forbidden)

    def test_engine_patch_still_normatively_blocked(self, services):
        with pytest.raises(Error):
            services.lab.propose_engine_patch("x.diff")
