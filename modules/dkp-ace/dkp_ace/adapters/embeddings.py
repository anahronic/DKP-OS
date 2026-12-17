# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Реальные embedding-провайдеры DKP-ACE (DEV-002 §3).

Семантический поиск — РЕАЛЬНЫЙ, не имитация ключевыми словами:

1. ``LlamaEmbeddingProvider`` — настоящая нейросетевая embedding-модель
   (GGUF, например Qwen3-Embedding) через llama-server /v1/embeddings
   (loopback). Веса пользователь ставит отдельно (в поставке их нет);
   в среде разработки фактически проверен Qwen3-Embedding-0.6B Q8_0.

2. ``LocalSGNSEmbedder`` — локально ОБУЧАЕМЫЕ векторы слов (skip-gram с
   negative sampling, чистый numpy): семантика из совместной встречаемо-
   сти слов в разрешённом корпусе; обучается на данных пользователя,
   всегда офлайн. Это честная локальная модель (не предобученная нейро-
   сеть и не подсчёт ключевых слов): вектор предложения — взвешенное
   (idf) усреднение векторов слов.

Оба возвращают нормированные векторы; косинусная близость считается
честно. Смена embedding-модели = смена model_id; индекс переиндексируется
(старые векторы с другим model_id не используются).
"""
from __future__ import annotations

import json
import math
import os
import random
import urllib.error
import urllib.request
from typing import Optional, Protocol, runtime_checkable

import numpy as np

from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.adapters.ngram import tokenize

_EPS = 1e-9


@runtime_checkable
class EmbeddingPort(Protocol):
    """Сменный провайдер эмбеддингов: model_id, dim, embed()."""

    @property
    def model_id(self) -> str: ...

    @property
    def dim(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class LlamaEmbeddingProvider:
    """Нейросетевые эмбеддинги через llama-server (OpenAI /v1/embeddings).

    Требует отдельный llama-server с embedding-моделью (например,
    Qwen3-Embedding GGUF) — веса пользователь ставит сам; запросы только
    на 127.0.0.1 (ACE-R13).
    """

    def __init__(self, port: int, model_name: str = "", dim: int = 1024):
        self._port = port
        self._model = model_name or "embedding"
        self._dim = dim

    @property
    def model_id(self) -> str:
        return f"llama:{self._model}:{self._dim}d"

    @property
    def dim(self) -> int:
        return self._dim

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = json.dumps({"model": self._model, "input": texts},
                             ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self._port}/v1/embeddings", data=payload,
            method="POST")
        request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        f"Embedding-сервер недоступен: "
                        f"{type(exc).__name__}") from exc
        vectors = []
        for item in data.get("data", []):
            vector = item.get("embedding", [])
            if len(vector) != self._dim:
                self._dim = len(vector)   # фактическая размерность модели
            vectors.append(_normalize(vector))
        if len(vectors) != len(texts):
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "Embedding-сервер вернул не все векторы")
        return vectors


class LocalSGNSEmbedder:
    """Локально обучаемые семантические векторы (SGNS, numpy).

    Реальная обученная модель: skip-gram negative sampling на корпусе
    пользователя (совместная встречаемость => близкие векторы у слов из
    схожих контекстов; перефразировки дают близкие векторы предложений).
    Никаких предобученных весов: обучение детерминировано (seed), модель
    сериализуется в JSON.
    """

    def __init__(self, dim: int = 64, epochs: int = 8,
                 negatives: int = 5, window: int = 4, lr: float = 0.05,
                 seed: int = 7):
        self.dim = dim
        self.epochs = epochs
        self.negatives = negatives
        self.window = window
        self.lr = lr
        self.seed = seed
        self._vocab: dict[str, int] = {}
        self._counts: dict[str, int] = {}
        self._vectors: Optional[np.ndarray] = None   # [V, dim]
        self._idf: dict[str, float] = {}

    @property
    def model_id(self) -> str:
        return f"local-sgns:{self.dim}d:e{self.epochs}"

    def fit(self, corpus: list[str]) -> dict:
        """Обучить векторы на корпусе (строки текста)."""
        rng = random.Random(self.seed)
        docs = [tokenize(text) for text in corpus if text.strip()]
        if not docs:
            raise Error(ErrorCode.INVALID_SCHEMA, "Корпус пуст")
        # словарь + частоты
        self._counts = {}
        for words in docs:
            for word in words:
                self._counts[word] = self._counts.get(word, 0) + 1
        vocab = sorted(self._counts)
        self._vocab = {word: i for i, word in enumerate(vocab)}
        # idf (для взвешенного усреднения предложений)
        total_docs = len(docs)
        doc_freq: dict[str, int] = {}
        for words in docs:
            for word in set(words):
                doc_freq[word] = doc_freq.get(word, 0) + 1
        self._idf = {word: math.log((total_docs + 1) / (df + 1)) + 1.0
                     for word, df in doc_freq.items()}
        # обучающие пары (центр, контекст) в пределах окна
        pairs: list[tuple[int, int]] = []
        for words in docs:
            ids = [self._vocab[w] for w in words if w in self._vocab]
            for i, center in enumerate(ids):
                for j in range(max(0, i - self.window),
                               min(len(ids), i + self.window + 1)):
                    if j != i:
                        pairs.append((center, ids[j]))
        if not pairs:
            pairs = [(0, 0)]
        v = len(vocab)
        generator = np.random.default_rng(self.seed)
        self._vectors = (generator.random((v, self.dim)) - 0.5) / self.dim
        weights = np.asarray([self._counts[w] for w in vocab],
                            dtype=np.float64)
        weights = weights / weights.sum()
        # каноничный SGNS: раздельные матрицы центра (W) и контекста (C);
        # итоговый вектор слова = W[word] + C[word]
        generator = np.random.default_rng(self.seed)
        w_matrix = (generator.random((v, self.dim)) - 0.5) / self.dim
        c_matrix = (generator.random((v, self.dim)) - 0.5) / self.dim
        lr = self.lr
        vocab_size = v
        for _ in range(self.epochs):
            rng.shuffle(pairs)
            for center, context in pairs:
                # положительная пара
                _sgns_update(w_matrix, c_matrix, center, context, 1.0, lr)
                # отрицательные примеры из шумового распределения
                for _ in range(self.negatives):
                    negative = _sample_index(rng, weights)
                    if negative != center and negative != context:
                        _sgns_update(w_matrix, c_matrix, center, negative,
                                     0.0, lr)
        self._vectors = w_matrix + c_matrix
        return {"vocab": v, "pairs": len(pairs), "dim": self.dim,
                "epochs": self.epochs, "documents": total_docs}

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Вектор предложения: idf-взвешенное среднее векторов слов
        (нормированное). Слова вне словаря честно пропускаются."""
        if self._vectors is None:
            raise Error(ErrorCode.INVALID_STATE,
                        "SGNS-модель не обучена: fit(корпус)")
        out = []
        for text in texts:
            words = [w for w in tokenize(text) if w in self._vocab]
            if not words:
                out.append([0.0] * self.dim)
                continue
            weight = np.asarray([self._idf.get(w, 1.0) for w in words])
            vectors = self._vectors[[self._vocab[w] for w in words]]
            pooled = (vectors * weight[:, None]).sum(axis=0) / \
                max(weight.sum(), _EPS)
            out.append(_normalize(pooled.tolist()))
        return out

    # -- сериализация (JSON, детерминированно) --------------------------------

    def save(self, path: str) -> None:
        from dkp_ace.storage.sqlite_store import write_atomic
        data = {
            "dim": self.dim, "epochs": self.epochs,
            "vocab": sorted(self._vocab),
            "idf": self._idf,
            "vectors": self._vectors.tolist() if self._vectors is not None
                       else [],
        }
        write_atomic(path, json.dumps(data, ensure_ascii=False).encode())

    @classmethod
    def load(cls, path: str) -> "LocalSGNSEmbedder":
        if not os.path.isfile(path):
            raise Error(ErrorCode.MODEL_NOT_FOUND, f"Модель не найдена: {path}")
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        model = cls(dim=int(data["dim"]), epochs=int(data["epochs"]))
        model._vocab = {word: i for i, word in
                        enumerate(data.get("vocab", []))}
        model._idf = data.get("idf", {})
        vectors = data.get("vectors", [])
        model._vectors = np.asarray(vectors, dtype=np.float64) if vectors \
            else None
        return model


def _normalize(vector: list[float]) -> list[float]:
    array = np.asarray(vector, dtype=np.float64)
    norm = float(np.linalg.norm(array))
    if norm < _EPS:
        return [0.0] * len(array)
    return (array / norm).tolist()


def cosine(a: list[float], b: list[float]) -> float:
    """Косинусная близость (векторы нормированы; защита от нулей)."""
    va, vb = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom < _EPS:
        return 0.0
    return float(np.dot(va, vb) / denom)


def _sample_index(rng: random.Random, weights: np.ndarray) -> int:
    """Отрицательный пример из шумового распределения (unigram^0.75)."""
    noise = np.power(weights, 0.75)
    noise = noise / noise.sum()
    threshold = rng.random()
    cumulative = 0.0
    for index, weight in enumerate(noise):
        cumulative += float(weight)
        if cumulative >= threshold:
            return index
    return len(noise) - 1


def _sgns_update(w_matrix: np.ndarray, c_matrix: np.ndarray,
                 center: int, context: int, label: float,
                 lr: float) -> None:
    """Один шаг SGNS: градиент логистической функции по обеим матрицам."""
    center_vec = w_matrix[center]
    context_vec = c_matrix[context]
    dot = float(np.dot(center_vec, context_vec))
    score = 1.0 / (1.0 + math.exp(-max(min(dot, 30.0), -30.0)))
    gradient = (score - label) * lr
    w_matrix[center] -= gradient * context_vec
    c_matrix[context] -= gradient * center_vec
