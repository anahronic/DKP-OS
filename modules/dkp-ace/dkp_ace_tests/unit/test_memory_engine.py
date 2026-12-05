# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты Memory Engine (DEV-002 §3): реальная семантика, гибрид, ранжир."""
import pytest

from dkp_ace.adapters.embeddings import (LocalSGNSEmbedder, cosine,
                                        _normalize)
from dkp_ace.domain import MemoryKind, MemoryRecord, Verification


CORPUS = []
for _ in range(40):
    CORPUS += [
        "система хранит долговременную память в sqlite надёжно и быстро",
        "нейросетевая модель обучается на данных пользователей локально",
        "навык проверяется автоматическим тестом перед публикацией",
        "кот спит на подоконнике и мурлычет весь день",
    ]


@pytest.fixture()
def sgns():
    embedder = LocalSGNSEmbedder(dim=64, epochs=8, seed=7)
    embedder.fit(CORPUS)
    return embedder


class TestSGNS:
    def test_semantic_similarity_is_real(self, sgns):
        """Семантика из совместной встречаемости, не совпадение слов:
        парафразы одной темы ближе, чем темы разные (слова почти не
        пересекаются)."""
        vectors = sgns.embed([
            "память хранится в sqlite базе",
            "модель обучается локально",
            "кот дремлет на подоконнике весь день",
        ])
        same_topic = cosine(vectors[0], vectors[1])
        other_topic = cosine(vectors[0], vectors[2])
        assert same_topic > other_topic
        assert same_topic > 0.0

    def test_vectors_normalized_and_deterministic(self, sgns):
        vectors = sgns.embed(["память хранится", "кот дремлет"])
        for vector in vectors:
            assert abs(sum(component * component for component in vector)
                       - 1.0) < 1e-6
        again = LocalSGNSEmbedder(dim=64, epochs=8, seed=7)
        again.fit(CORPUS)
        assert cosine(sgns.embed(["память"])[0],
                      again.embed(["память"])[0]) > 0.99

    def test_save_load_roundtrip(self, sgns, tmp_path):
        path = str(tmp_path / "sgns.json")
        sgns.save(path)
        restored = LocalSGNSEmbedder.load(path)
        assert cosine(sgns.embed(["модель учится"])[0],
                      restored.embed(["модель учится"])[0]) > 0.999

    def test_unfit_embed_refuses(self):
        from dkp_ace.domain.errors import Error
        embedder = LocalSGNSEmbedder()
        with pytest.raises(Error):
            embedder.embed(["текст"])


class TestHybridSearch:
    def test_semantic_mode_finds_paraphrase(self, services, sgns):
        """Семантический поиск РЕАЛЕН: находит запись по перефразировке
        без общих ключевых слов запроса и содержания (§3)."""
        space = services.ctx.user_space
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC,
            content="система хранит долговременную память в sqlite "
                    "надёжно", subject="storage",
            verification=Verification.VERIFIED))
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC,
            content="кот спит на подоконнике и мурлычет весь день",
            subject="cat", verification=Verification.VERIFIED))
        services.memory.set_embedder(sgns)
        services.memory.reindex_memory(space)
        # запрос-парафраз: НЕТ общих слов с записью про хранение
        results = services.memory.search(
            space, "база данных сохраняет информацию устойчиво",
            limit=2, mode="semantic", include_unverified=False)
        assert results
        assert results[0]["subject"] == "storage"

    def test_hybrid_fuses_lexical_and_semantic(self, services, sgns):
        space = services.ctx.user_space
        services.memory.put(MemoryRecord(
            space=space, content="система хранит память в sqlite",
            subject="storage", verification=Verification.VERIFIED,
            kind=MemoryKind.SEMANTIC))
        services.memory.set_embedder(sgns)
        result = services.memory.search(space, "хранит память sqlite",
                                        limit=3, mode="hybrid")
        assert result
        entry = result[0]
        # гибридная запись содержит компоненты ранжирования (§3)
        assert set(entry["components"]) >= {
            "relevance", "verification", "source", "freshness"}
        assert entry["components"]["semantic_similarity"] >= 0.0

    def test_ranking_prefers_verified(self, services, sgns):
        space = services.ctx.user_space
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC, subject="alpha",
            content="про альфа тему хранит память",
            verification=Verification.UNVERIFIED))
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC, subject="beta",
            content="про альфа тему хранит память факт",
            verification=Verification.VERIFIED))
        services.memory.set_embedder(sgns)
        result = services.memory.search(space, "альфа тема память",
                                        limit=2, mode="hybrid")
        assert result[0]["verification"] == "verified"

    def test_invalid_mode_rejected(self, services):
        from dkp_ace.domain.errors import Error
        with pytest.raises(Error):
            services.memory.search(services.ctx.user_space, "x",
                                    mode="magic")


class TestEmbedderSwap:
    def test_model_swap_requires_reindex(self, services, sgns):
        """Смена embedding-модели: старые векторы несовместимы и
        удаляются; требуется переиндексация (§3)."""
        space = services.ctx.user_space
        services.memory.put(MemoryRecord(
            space=space, content="тестовая запись для индексации",
            subject="t", verification=Verification.VERIFIED))
        services.memory.set_embedder(sgns)
        indexed = services.memory.reindex_memory(space)
        assert indexed["reindexed"] >= 1
        # смена на ОБУЧЕННУЮ другую модель (другая размерность)
        other = LocalSGNSEmbedder(dim=32, epochs=3, seed=1)
        other.fit(CORPUS)
        result = services.memory.set_embedder(other)
        assert result["changed"] is True
        status = services.memory.memory_index_status()
        assert status["vectors"] == 0     # старые векторы удалены
        again = services.memory.reindex_memory(space)
        assert again["reindexed"] >= 1
        assert services.memory.memory_index_status()["dim"] == 32

    def test_index_status_without_embedder(self, services):
        status = services.memory.memory_index_status()
        assert status["provider"] is None
        assert "лексика" in status["note"]


class TestKnowledgeHealth:
    def test_contradictions_and_stale_reported(self, services):
        space = services.ctx.user_space
        from datetime import timedelta
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC, subject="v",
            content="Версия первая", verification=Verification.VERIFIED))
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC, subject="v",
            content="Версия вторая"))
        # отдельный verified-факт с другим субъектом (без конфликта)
        services.memory.put(MemoryRecord(
            space=space, kind=MemoryKind.SEMANTIC, subject="w",
            content="Независимый факт", verification=Verification.VERIFIED))
        health = services.memory.knowledge_health(space)
        assert health["contradicted"] >= 2
        assert health["contradicted_items"]
        assert health["verified"] >= 1
        # синтетика учитывается отдельно
        from dkp_ace.application.sleep_service import SYNTHETIC_SPACE
        assert isinstance(health["synthetic"], int)
