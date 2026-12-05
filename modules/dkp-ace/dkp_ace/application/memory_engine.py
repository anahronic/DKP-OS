# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Memory Engine (DKP-ACE-DEV-002 §3): реальный семантический поиск.

* лексический поиск FTS5 сохранён;
* embedding-провайдер сменный (EmbeddingPort): нейросетевой GGUF через
  llama-server (/v1/embeddings) и локально обучаемый SGNS (numpy);
* гибридный поиск: слияние рангов RRF (reciprocal rank fusion) лексики и
  семантики — реальное слияние двух выдач, не имитация;
* ранжирование результата: релевантность (fusion score), достоверность
  (verified > unverified > synthetic), происхождение (source rank),
  свежесть (свежее выше при прочих равных);
* долговременное хранение проверенного опыта — verified-записи с
  evidence-ссылками переживают перезапуски (SQLite);
* устаревание и противоречия: knowledge health — contradicted/просро-
  ченные/подозрительные записи ОТДЕЛЬНО перечисляются, ничего не
  удаляется молча;
* смена embedding-модели: векторы версионированы по model_id; смена
  модели => старые векторы не используются => переиндексация (все
  записи пере-эмбеддятся), старые векторы удаляются.
"""
from __future__ import annotations

import time
from typing import Optional

from dkp_ace.adapters.embeddings import cosine
from dkp_ace.domain import MemoryKind, MemoryRecord, Verification
from dkp_ace.domain.errors import Error, ErrorCode

# веса ранжирования (документированы; не «магия» — проверяемые константы)
W_RELEVANCE = 1.0
W_VERIFICATION = {"verified": 0.45, "unverified": 0.15,
                   "contradicted": -0.3, "synthetic": -0.5}
W_SOURCE = {"user": 0.2, "ace:dream:llm": 0.05, "ace:sleep:dream": 0.05,
            "ace:chat": 0.05, "experiment": 0.02, "import": 0.0}
W_FRESHNESS_MAX = 0.1      # вклад свежести ограничен
FRESHNESS_DAYS = 30.0
RRF_K = 60                 # стандартная константа RRF


class MemoryEngine:
    """Гибридный поиск + ранжирование + здоровье знаний."""

    def __init__(self, ctx, embedder=None):
        self._ctx = ctx
        self._embedder = embedder       # EmbeddingPort | None
        self._last_indexed_model: Optional[str] = None

    # -- embedding-провайдер ------------------------------------------------------

    @property
    def embedder(self):
        return self._embedder

    def set_embedder(self, embedder) -> dict:
        """Сменить embedding-провайдер. Другая model_id => семантический
        индекс строится заново (старые векторы несовместимы)."""
        old_model = self._embedder.model_id if self._embedder else None
        self._embedder = embedder
        new_model = embedder.model_id if embedder else None
        if old_model and new_model and old_model != new_model:
            dropped = self._ctx.storage.vector_drop_model(old_model)
            self._ctx.bus.publish("ace.memory.embedder_changed", {
                "from": old_model, "to": new_model,
                "vectors_dropped": dropped})
            return {"changed": True, "old": old_model, "new": new_model,
                    "vectors_dropped": dropped,
                    "note": "требуется переиндексация (reindex())"}
        return {"changed": False, "model": new_model}

    @property
    def embedding_model_id(self) -> Optional[str]:
        return self._embedder.model_id if self._embedder else None

    # -- индексация ----------------------------------------------------------------

    def ensure_indexed(self, space: Optional[str] = None,
                       limit: int = 5000) -> dict:
        """Проиндексировать записи текущей embedding-моделью (лениво:
        только записи без вектора этой model_id)."""
        if self._embedder is None:
            return {"indexed": 0, "reason": "embedding-провайдер не настроен"}
        model_id = self._embedder.model_id
        existing = {record_id for record_id, _ in
                    self._ctx.storage.vector_get_all(model_id,
                                                      limit=limit * 2)}
        records = self._ctx.storage.memory_list(space, limit=limit)
        to_index = [r for r in records if r.record_id not in existing]
        if not to_index:
            return {"indexed": 0, "model": model_id}
        vectors = self._embedder.embed([r.content for r in to_index])
        for record, vector in zip(to_index, vectors):
            self._ctx.storage.vector_put(record.record_id, model_id,
                                         len(vector), vector)
        self._last_indexed_model = model_id
        return {"indexed": len(to_index), "model": model_id,
                "total": len(records)}

    def reindex(self, space: Optional[str] = None) -> dict:
        """Полная переиндексация текущей моделью (после смены модели)."""
        if self._embedder is None:
            return {"reindexed": 0,
                    "reason": "embedding-провайдер не настроен"}
        model_id = self._embedder.model_id
        self._ctx.storage.vector_drop_model(model_id)
        # очистка висячих векторов удалённых записей
        self._ctx.storage.vector_purge_missing()
        result = self.ensure_indexed(space)
        return {"reindexed": result.get("indexed", 0),
                "model": result.get("model", model_id),
                "total_records": result.get("total")}

    def index_status(self) -> dict:
        if self._embedder is None:
            return {"provider": None, "vectors": 0,
                    "note": "семантический поиск отключён (лексика/RRF "
                            "доступна всегда)"}
        model_id = self._embedder.model_id
        records = len(self._ctx.storage.memory_list(limit=100000))
        return {"provider": model_id, "dim": self._embedder.dim,
                "vectors": self._ctx.storage.vector_count(model_id),
                "records": records,
                "up_to_date": self._ctx.storage.vector_count(model_id)
                              >= records}

    # -- поиск -----------------------------------------------------------------------

    def search(self, space: str, query: str, limit: int = 10,
               mode: str = "hybrid",
               include_unverified: bool = True) -> list[dict]:
        """Поиск памяти: lexical | semantic | hybrid.

        hybrid: RRF-слияние лексической (FTS5) и семантической (косинус)
        выдач; затем ранжирование: релевантность, достоверность,
        происхождение, свежесть.
        """
        if mode not in ("lexical", "semantic", "hybrid"):
            raise Error(ErrorCode.INVALID_SCHEMA,
                        "mode: lexical | semantic | hybrid")
        lexical = []
        semantic = []
        if mode in ("lexical", "hybrid"):
            lexical = self._ctx.storage.memory_search_fts(query, space,
                                                           limit * 3)
        if mode in ("semantic", "hybrid") and self._embedder is not None:
            semantic = self._semantic_search(space, query, limit * 3)
        if mode == "lexical":
            candidates = {r.record_id: r for r in lexical}
        elif mode == "semantic":
            candidates = {r.record_id: r for r in semantic}
        else:
            candidates = {r.record_id: r for r in
                           list(lexical) + list(semantic)}
        if not candidates:
            return []
        query_vector = None
        if self._embedder is not None and mode in ("semantic", "hybrid"):
            query_vector = self._embed_query(query)
        results = []
        for record_id, record in candidates.items():
            if self._expired(record):
                continue
            if not include_unverified and \
                    record.verification != Verification.VERIFIED:
                continue
            entry = self._rank(record, query, lexical, semantic,
                               query_vector)
            results.append(entry)
        results.sort(key=lambda item: (-item["score"], item["record_id"]))
        return results[:limit]

    def _semantic_search(self, space: str, query: str,
                         limit: int) -> list[MemoryRecord]:
        """Реальный семантический поиск: эмбеддинг запроса + косинус по
        векторам текущей модели (никакого совпадения ключевых слов)."""
        model_id = self._embedder.model_id
        query_vector = self._embed_query(query)
        if not query_vector:
            return []
        vectors = self._ctx.storage.vector_get_all(model_id)
        if not vectors:
            return []
        scored: list[tuple[float, str]] = []
        for record_id, vector in vectors:
            scored.append((cosine(query_vector, vector), record_id))
        scored.sort(reverse=True)
        top_ids = [record_id for _, record_id in scored[:limit]]
        out = []
        for record_id in top_ids:
            record = self._ctx.storage.memory_get(record_id)
            if record is not None and record.space == space:
                out.append(record)
        return out

    def _embed_query(self, query: str) -> Optional[list[float]]:
        try:
            vectors = self._embedder.embed([query])
            return vectors[0] if vectors else None
        except Error:
            return None

    def _rank(self, record: MemoryRecord, query: str,
              lexical: list, semantic: list,
              query_vector: Optional[list[float]]) -> dict:
        """Ранжирование: RRF-релевантность + достоверность + происхождение
        + свежесть. Каждая компонента документирована и проверяема."""
        # RRF: слияние рангов двух выдач (k=60 — стандарт)
        rrf = 0.0
        for rank_list in (lexical, semantic):
            for index, item in enumerate(rank_list):
                if getattr(item, "record_id", None) == record.record_id:
                    rrf += 1.0 / (RRF_K + index + 1)
        # косинусная семантическая близость (если есть провайдер)
        semantic_sim = 0.0
        if self._embedder is not None and query_vector is not None:
            model_id = self._embedder.model_id
            for record_id, vector in self._ctx.storage.vector_get_all(
                    model_id, limit=100000):
                if record_id == record.record_id:
                    semantic_sim = cosine(query_vector, vector)
                    break
        relevance = W_RELEVANCE * (rrf + 0.25 * max(semantic_sim, 0.0))
        verification = W_VERIFICATION.get(record.verification.value, 0.0)
        source = W_SOURCE.get(record.source, 0.0)
        freshness = freshness_score(record.created_at)
        score = round(relevance + verification + source + freshness, 6)
        return {
            "record_id": record.record_id,
            "kind": record.kind.value,
            "verification": record.verification.value,
            "source": record.source,
            "subject": record.subject,
            "excerpt": record.content[:300],
            "score": score,
            "components": {
                "relevance": round(relevance, 6),
                "semantic_similarity": round(semantic_sim, 6),
                "verification": verification,
                "source": source,
                "freshness": round(freshness, 6),
            },
            "created_at": record.created_at,
        }

    # -- здоровье знаний ---------------------------------------------------------------

    def knowledge_health(self, space: Optional[str] = None) -> dict:
        """Обнаружение устаревших и противоречивых знаний: перечисляются
        ЯВНО (contradicted, просроченные TTL, устаревшие по свежести);
        ничего не удаляется молча — решения за человеком/сном.
        """
        contradicted = []
        expired = []
        stale = []
        synthetic = 0
        verified = 0
        for record in self._ctx.storage.memory_list(space, limit=100000):
            if record.verification == Verification.VERIFIED:
                verified += 1
            elif record.verification == Verification.CONTRADICTED:
                contradicted.append({
                    "record_id": record.record_id,
                    "subject": record.subject,
                    "content": record.content[:120],
                    "parent_ids": record.parent_ids[:4],
                })
            elif record.verification == Verification.SYNTHETIC:
                synthetic += 1
            if self._expired(record):
                expired.append(record.record_id)
            elif _is_stale(record):
                stale.append(record.record_id)
        return {
            "space": space or "all",
            "verified": verified,
            "contradicted": len(contradicted),
            "contradicted_items": contradicted[:20],
            "synthetic": synthetic,
            "expired_ttl": len(expired),
            "expired_ids": expired[:20],
            "stale_freshness": len(stale),
            "stale_ids": stale[:20],
            "embedding": self.index_status(),
        }

    @staticmethod
    def _expired(record: MemoryRecord) -> bool:
        if not record.expires_at:
            return False
        from dkp_ace.domain import to_iso, utc_now
        return record.expires_at <= to_iso(utc_now())


def freshness_score(created_at: str) -> float:
    """Ограниченный вклад свежести: свежие записи чуть выше; старые не
    наказываются бесконечно (знания не обязаны быть новыми)."""
    from dkp_ace.domain import to_iso, utc_now
    from datetime import datetime
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return 0.0
    age_days = (utc_now() - created).total_seconds() / 86400.0
    if age_days <= 0:
        return W_FRESHNESS_MAX
    factor = max(0.0, 1.0 - age_days / FRESHNESS_DAYS)
    return W_FRESHNESS_MAX * factor


def _is_stale(record: MemoryRecord) -> bool:
    """Устаревшая по свежести: старше 180 дней и не подтверждена."""
    if record.verification == Verification.VERIFIED:
        return False
    from datetime import datetime
    from dkp_ace.domain import utc_now
    try:
        created = datetime.fromisoformat(
            record.created_at.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return False
    return (utc_now() - created).total_seconds() / 86400.0 > 180.0
