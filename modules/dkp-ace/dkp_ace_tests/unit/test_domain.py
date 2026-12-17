# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit-тесты домена: n-грамм модель, события, ошибки."""
import math

import pytest

from dkp_ace.adapters.ngram import (NGramEngine, NGramModel, detokenize,
                                    tokenize)
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.domain.events import EventBus
from dkp_ace.domain.model import (MemoryKind, MemoryRecord, SkillRecord,
                                   Verification)


CORPUS = [
    "Система хранит память в sqlite. Память переживает перезапуск.",
    "Навык проверяется тестом. Навык хранит процедуру.",
] * 3


class TestNGramModel:
    def test_tokenize_detokenize(self):
        tokens = tokenize("Навык хранит процедуру. Проверка: 42!")
        assert "навык" in tokens and "процедуру" in tokens
        assert detokenize(["навык", "хранит", "."]) == "навык хранит."

    def test_train_counts_are_real(self):
        model = NGramModel()
        stats = model.train(CORPUS)
        assert stats["tokens"] == model.total_tokens > 0
        assert stats["vocab"] == len(model.vocab) > 0
        # честные частоты: «навык» встречается ровно 6 раз (3 текста × 2)
        assert model.unigrams["навык"] == 6

    def test_distribution_is_probabilities(self):
        model = NGramModel()
        model.train(CORPUS)
        dist = model.distribution(["навык"])
        assert dist
        assert all(0.0 <= p <= 1.0 for p in dist.values())
        # после «навык» наиболее вероятны реальные продолжения
        best = max(dist, key=dist.get)
        assert best in ("проверяется", "хранит")

    def test_deterministic_generation_with_seed(self):
        model = NGramModel()
        model.train(CORPUS)
        first = model.generate("навык хранит", max_tokens=10, seed=42)
        second = model.generate("навык хранит", max_tokens=10, seed=42)
        assert first == second

    def test_perplexity_improves_after_training(self):
        """Честная метрика: необученная модель имеет ОГРОМНУЮ перплексию;
        обучение реально снижает её на in-domain тексте."""
        text = "Навык проверяется тестом. Навык хранит процедуру."
        empty = NGramModel()
        untrained = empty.perplexity(text)
        assert untrained > 1000   # честно: без знаний — очень плохо
        model = NGramModel()
        model.train(CORPUS)
        trained = model.perplexity(text)
        assert trained < 10
        # на незнакомом тексте перплексия остаётся высокой (честность)
        unseen = model.perplexity("Квантовый осциллятор вращается в облаке")
        assert unseen > trained

    def test_extend_and_serialization_roundtrip(self):
        model = NGramModel()
        model.train(CORPUS[:2])
        tokens_before = model.total_tokens
        model.extend(CORPUS[2:])
        assert model.total_tokens > tokens_before
        restored = NGramModel.from_json(model.to_json())
        assert restored.total_tokens == model.total_tokens
        assert restored.unigrams == model.unigrams
        assert restored.perplexity("Навык проверяется тестом.") == \
            model.perplexity("Навык проверяется тестом.")


class TestNGramEngine:
    def test_honest_capabilities_untrained(self):
        engine = NGramEngine()
        caps = engine.capabilities()
        assert caps.available is False
        assert caps.engine_kind == "statistical_ngram"
        assert "не нейросетевой" in caps.note or "не обучен" in caps.note \
               or "корпус" in caps.note

    def test_generate_streaming_and_cancel(self):
        from dkp_ace.ports import GenerateRequest
        from dkp_ace.ports.host_services import CancelToken
        engine = NGramEngine()
        engine.model.train(CORPUS)
        chunks = []
        result = engine.generate(
            GenerateRequest(prompt="навык", max_tokens=10, seed=1),
            on_chunk=chunks.append)
        assert result.text and result.tokens > 0
        assert any(c.finished for c in chunks)
        # отмена между токенами
        token = CancelToken()
        token.cancel()
        cancelled = engine.generate(
            GenerateRequest(prompt="навык", max_tokens=10),
            token=token)
        assert cancelled.finish_reason == "cancelled"

    def test_untrained_generate_refuses(self):
        from dkp_ace.ports import GenerateRequest
        engine = NGramEngine()
        with pytest.raises(Error) as err:
            engine.generate(GenerateRequest(prompt="тест"))
        assert err.value.code == ErrorCode.INFERENCE_UNAVAILABLE


class TestEvents:
    def test_namespace_enforced(self):
        bus = EventBus()
        with pytest.raises(ValueError):
            bus.publish("other.thing", {})

    def test_subscriber_isolation_and_unsubscribe(self):
        bus = EventBus()
        got = []

        def handler(event):
            got.append(event.name)
            raise RuntimeError("subscriber crash")

        unsub = bus.subscribe("ace.*", handler)
        bus.publish("ace.memory.put", {})
        assert got == ["ace.memory.put"]   # ошибка подписчика изолирована
        unsub()
        bus.publish("ace.memory.put", {})
        assert len(got) == 1

    def test_envelope_fields(self):
        bus = EventBus()
        seen = []
        bus.subscribe("ace.test.done", seen.append)
        event = bus.publish("ace.test.done", {"x": 1},
                            correlation_id="corr-1")
        assert seen[0].id and seen[0].ts > 0
        assert event.correlation_id == "corr-1"
        assert event.schema == "ace.test.done/1"


class TestDomainModel:
    def test_memory_record_roundtrip(self):
        record = MemoryRecord(space="user:t", kind=MemoryKind.SEMANTIC,
                               content="Факт", subject="s",
                               verification=Verification.VERIFIED)
        data = record.to_dict()
        restored = MemoryRecord.from_dict(data)
        assert restored.kind == MemoryKind.SEMANTIC
        assert restored.verification == Verification.VERIFIED

    def test_skill_global_id(self):
        skill = SkillRecord(name="demo", version=2, space="shared")
        assert skill.global_id == "shared/demo@2"
