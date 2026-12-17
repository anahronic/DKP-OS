# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Регрессионные тесты транзакционности сна (DEV-002 §4).

Отмена на КАЖДОЙ фазе не должна терять исходные записи: все изменения
идут через staging и применяются только на commit (граница RESUME).
"""
from datetime import timedelta

import pytest

from dkp_ace.application import sleep_service as ss
from dkp_ace.domain import MemoryRecord, to_iso, utc_now


@pytest.fixture()
def corpus(services):
    """Данные: дубликаты (дедупликация) + просроченная запись (TTL)."""
    space = services.ctx.user_space
    services.memory.observe(space, "Дубликат контента", subject="d")
    services.memory.observe(space, "Дубликат контента", subject="d")
    expired = MemoryRecord(
        space=space, content="Просроченный маркер",
        expires_at=to_iso(utc_now() - timedelta(minutes=1)))
    services.memory.put(expired)
    return space


def _cancel_at(services, phase: str):
    """Прервать цикл сна отменой токена после checkpoint фазы."""
    import unittest.mock as mock
    original = ss.SleepService._checkpoint

    def cancel_at(self, stats, _orig=original, _phase=phase):
        _orig(self, stats)
        if self._phase.value == _phase:
            self._token.cancel()

    with mock.patch.object(ss.SleepService, "_checkpoint", cancel_at):
        return services.sleep.start(budget_seconds=10)


class TestSleepTransaction:
    @pytest.mark.parametrize("phase", ["quiesce", "sleep", "dream",
                                        "verify"])
    def test_cancel_at_phase_keeps_memory_intact(self, services, corpus,
                                                  phase):
        """РЕГРЕССИЯ §4: отмена в любой фазе — исходные записи нетронуты."""
        before = {r.record_id: r.content
                  for r in services.memory.list_records(corpus)}
        report = _cancel_at(services, phase)
        after = {r.record_id: r.content
                 for r in services.memory.list_records(corpus)}
        assert report["status"] == "cancelled"
        assert report["committed"] is False
        assert before == after, \
            f"отмена в {phase} изменила память!"

    def test_cancel_discards_staged_ops(self, services, corpus):
        _cancel_at(services, "sleep")
        staged = services.sleep.staged()
        assert staged == []     # staging отброшен при отмене

    def test_commit_applies_staged_ops(self, services, corpus):
        """Успешный цикл: staging применяется на границе RESUME."""
        before = len(services.memory.list_records(corpus))
        report = services.sleep.start(budget_seconds=10)
        assert report["committed"] is True
        assert report["dedup_removed"] >= 1
        assert report["staged_ops"] >= 1
        after = len(services.memory.list_records(corpus))
        assert after < before     # дубликат реально удалён после commit

    def test_neural_mode_requires_llm_backend(self, services, corpus):
        """Без LLM-бэкенда нейроконсолидация честно отказывает."""
        from dkp_ace.domain.errors import Error
        with pytest.raises(Error) as err:
            services.sleep.start(budget_seconds=10, mode="neural")
        assert err.value.code.value == "inference_unavailable"

    def test_invalid_mode_rejected(self, services):
        from dkp_ace.domain.errors import Error
        with pytest.raises(Error):
            services.sleep.start(budget_seconds=10, mode="hallucinate")


class TestNeuralDreamParsing:
    """Разбор структурированного ответа LLM (проверка происхождения)."""

    def test_extract_sections(self):
        text = ("SUMMARY: Система сохраняет сессии [1] [3] надёжно\n"
                "PATTERN: Повторяется хранение в SQLite [2]\n"
                "PROCEDURE: Проверять сессию перед публикацией [4]\n"
                "CONFLICT: none")
        assert "сохраняет" in ss._extract_section(text, "SUMMARY:")
        assert "SQLite" in ss._extract_section(text, "PATTERN:")
        assert ss._extract_section(text, "PLAN:") == ""

    def test_cited_records_maps_indices(self):
        from dkp_ace.domain import MemoryRecord
        episodes = [MemoryRecord(space="user:x", content=f"эпизод {i}")
                    for i in range(4)]
        cited = ss._cited_records("система видела [1] и [3]", episodes)
        assert len(cited) == 2
        assert cited[0].content == "эпизод 0"    # [1] → индекс 0
        assert cited[1].content == "эпизод 2"
        # цитата вне диапазона и без цитат — пусто
        assert ss._cited_records("нет цитат", episodes) == []
        assert ss._cited_records("[99]", episodes) == []
