# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Независимое вычислительное ядро DKP-ACE: статистическая n-граммная модель.

Это РЕАЛЬНАЯ локальная языковая модель классического типа (n-граммная
статистика с бэкоффом), а не имитация:
* обучение = честный подсчёт частот n-грамм по разрешённому корпусу
  (веса не входят в поставку; корпус предоставляется пользователем/тестом);
* генерация = выборка из посчитанных условных распределений (trigram →
  bigram → unigram, temperature, seed => детерминизм);
* оценка = честная кросс-энтропия/perplexity на отложенном тексте —
  реальная метрика «обучения на проверенном опыте» (E3);
* потоковая выдача по словам, отмена между токенами.

capabilities честно описывают движок как statistical_ngram: это НЕ
нейросетевой LLM; нейросетевой путь — adapters/llamacpp.py (ACE-R04).
"""
from __future__ import annotations

import json
import math
import os
import random
import re
from collections import Counter
from typing import Iterable, Optional

from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.ports import (GenerateRequest, GenerationChunk,
                           InferenceCapabilities)

_WORD_RE = re.compile(r"[\w\u0400-\u04FF]+|[.,!?;:]")
_SOS = "<s>"
_EOS = "</s>"
_UNK = "<unk>"
MAX_N = 3
# максимум vocab/контекста: защита от раздувания на больших корпусах
MAX_VOCAB = 60_000


def tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def detokenize(tokens: Iterable[str]) -> str:
    """Сборка текста: пунктуация прижимается к предыдущему слову."""
    out = ""
    for token in tokens:
        if token in (".", ",", "!", "?", ";", ":"):
            out += token
        else:
            out += (" " if out and not out.endswith(("(", "[", '"')) else "") + token
    return out.strip()


class NGramModel:
    """Счётная n-граммная модель (n=1..3) с нормализованной смесью
    уровней (trigram 0.6 / bigram 0.3 / unigram 0.1) — честная
    интерполяция, а не аддитивный «бэкофф», где униграммная масса
    разбавляет точные контексты.

    «Веса» — Counter n-грамм; сериализация — JSON (детерминированно,
    проверяемо; никакие pickle remote code не загружаются — ACE-R09).
    """

    def __init__(self):
        self.unigrams: Counter = Counter()
        self.bigrams: Counter = Counter()
        self.trigrams: Counter = Counter()
        self.total_tokens = 0
        self.vocab: set[str] = set()
        # индексы контекстов (перестраиваются после train/load)
        self._bi_index: dict[str, Counter] = {}
        self._tri_index: dict[tuple[str, str], Counter] = {}
        self._indexed_signature: tuple = ()

    # -- обучение ---------------------------------------------------------------

    def train(self, corpus: Iterable[str]) -> dict:
        """Обучить модель на корпусе (строки текста). Возвращает статистику."""
        docs = 0
        for line in corpus:
            text = str(line).strip()
            if not text:
                continue
            docs += 1
            words = [_SOS, _SOS] + tokenize(text) + [_EOS]
            self.vocab.update(words)
            for i, word in enumerate(words):
                if word == _SOS:
                    continue
                self.unigrams[word] += 1
                self.total_tokens += 1
                if i >= 1:
                    self.bigrams[(words[i - 1], word)] += 1
                if i >= 2:
                    self.trigrams[(words[i - 2], words[i - 1], word)] += 1
        # ограничение словаря (защита от раздувания)
        if len(self.vocab) > MAX_VOCAB:
            keep = {w for w, _ in self.unigrams.most_common(MAX_VOCAB)}
            keep.update({_SOS, _EOS, _UNK})
            self.vocab = keep
            self.unigrams = Counter({w: c for w, c in self.unigrams.items()
                                     if w in keep})
            self.bigrams = Counter({k: c for k, c in self.bigrams.items()
                                    if k[1] in keep and k[0] in keep})
            self.trigrams = Counter({k: c for k, c in self.trigrams.items()
                                     if all(t in keep for t in k)})
        self._rebuild_indexes()
        return {"documents": docs, "tokens": self.total_tokens,
                "vocab": len(self.vocab)}

    def extend(self, corpus: Iterable[str]) -> dict:
        """Дообучение (консолидация проверенного опыта; ACE-R09)."""
        stats = self.train(corpus)
        stats["extended"] = True
        return stats

    def _rebuild_indexes(self) -> None:
        """Контекстные индексы для O(кандидатов) распределений."""
        self._bi_index = {}
        for (w1, w2), count in self.bigrams.items():
            self._bi_index.setdefault(w1, Counter())[w2] = count
        self._tri_index = {}
        for (w1, w2, w3), count in self.trigrams.items():
            self._tri_index.setdefault((w1, w2), Counter())[w3] = count
        self._indexed_signature = (len(self.bigrams), len(self.trigrams))

    def _ensure_indexes(self) -> None:
        signature = (len(self.bigrams), len(self.trigrams))
        if signature != self._indexed_signature:
            self._rebuild_indexes()

    # -- распределения -----------------------------------------------------------

    # веса смеси уровней (интерполяция; сумма 1.0)
    W_TRI, W_BI, W_UNI = 0.6, 0.3, 0.1

    def distribution(self, context: list[str]) -> dict[str, float]:
        """Условное распределение следующего слова: нормализованная
        смесь trigram/bigram/unigram. Честные вероятности."""
        self._ensure_indexes()
        context = [w for w in context if w != _SOS][-2:]
        dist: Counter = Counter()
        n_total = max(1, self.total_tokens)
        # униграммный уровень
        for word, count in self.unigrams.items():
            if word != _SOS:
                dist[word] += self.W_UNI * (count / n_total)
        # биграммный уровень
        if context:
            continuations = self._bi_index.get(context[-1])
            if continuations:
                total = sum(continuations.values())
                for word, count in continuations.items():
                    dist[word] += self.W_BI * (count / total)
        # триграммный уровень
        if len(context) >= 2:
            continuations = self._tri_index.get((context[-2], context[-1]))
            if continuations:
                total = sum(continuations.values())
                for word, count in continuations.items():
                    dist[word] += self.W_TRI * (count / total)
        if not dist:
            dist[_EOS] = 1.0
        return dict(dist)

    def _sample(self, dist: dict[str, float], temperature: float,
                rng: random.Random, top_k: int) -> str:
        # temperature: T→0 — argmax (детерминизм правил), T=1 — вероятности
        temperature = max(1e-3, float(temperature))
        items = sorted(dist.items(), key=lambda kv: -kv[1])[:max(1, top_k)]
        words = [w for w, _ in items]
        weights = [math.pow(p, 1.0 / temperature) for _, p in items]
        return rng.choices(words, weights=weights, k=1)[0]

    # -- генерация ------------------------------------------------------------------

    def generate(self, prompt: str, max_tokens: int = 64,
                 temperature: float = 0.7, top_k: int = 40,
                 seed: Optional[int] = None) -> list[str]:
        rng = random.Random(seed if seed is not None else 0)
        context = [_SOS, _SOS] + tokenize(prompt)
        words: list[str] = []
        for _ in range(max_tokens):
            dist = self.distribution(context)
            word = self._sample(dist, temperature, rng, top_k)
            if word == _EOS:
                break
            words.append(word)
            context.append(word)
        return words

    # -- оценка (реальная метрика обучения; E3) ----------------------------------------

    def perplexity(self, text: str) -> float:
        """Перплексия текста по нормализованной смеси (недостижимое слово
        получает эпсилон; модель без обучения честно «плоха» — высокая
        перплексия, а не красивые 2.0)."""
        self._ensure_indexes()
        words = [_SOS, _SOS] + tokenize(text) + [_EOS]
        log_prob = 0.0
        count = 0
        epsilon = 1e-9
        for i in range(2, len(words)):
            context = words[max(0, i - 2):i]
            target = words[i]
            dist = self.distribution(context)
            prob = dist.get(target, 0.0)
            prob = max(prob, epsilon)
            log_prob += math.log2(prob)
            count += 1
        if count == 0:
            return float("inf")
        cross_entropy = -log_prob / count
        return math.pow(2.0, cross_entropy)

    # -- сериализация (JSON, детерминированно) ------------------------------------------

    def to_json(self) -> str:
        return json.dumps({
            "n": MAX_N, "total_tokens": self.total_tokens,
            "vocab": sorted(self.vocab),
            "unigrams": dict(self.unigrams),
            "bigrams": {f"{w1}|{w2}": c for (w1, w2), c in self.bigrams.items()},
            "trigrams": {f"{w1}|{w2}|{w3}": c
                         for (w1, w2, w3), c in self.trigrams.items()},
        }, ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "NGramModel":
        data = json.loads(raw)
        model = cls()
        model.total_tokens = int(data.get("total_tokens", 0))
        model.vocab = set(data.get("vocab", []))
        model.unigrams = Counter({k: int(v) for k, v in
                                  data.get("unigrams", {}).items()})
        model.bigrams = Counter({tuple(k.split("|")): int(v) for k, v in
                                 data.get("bigrams", {}).items()})
        model.trigrams = Counter({tuple(k.split("|")): int(v) for k, v in
                                  data.get("trigrams", {}).items()})
        return model

    def save(self, path: str) -> None:
        from dkp_ace.storage.sqlite_store import write_atomic
        write_atomic(path, self.to_json().encode("utf-8"))

    @classmethod
    def load(cls, path: str) -> "NGramModel":
        if not os.path.isfile(path):
            raise Error(ErrorCode.MODEL_NOT_FOUND, f"Модель не найдена: {path}")
        with open(path, encoding="utf-8") as fh:
            return cls.from_json(fh.read())


class NGramEngine:
    """Движок InferencePort на NGramModel: потоковая генерация, отмена,
    детерминизм по seed, честные capabilities."""

    provider = "ngram"

    def __init__(self, model: Optional[NGramModel] = None):
        self._model = model or NGramModel()

    @property
    def model(self) -> NGramModel:
        return self._model

    def replace_model(self, model: NGramModel) -> None:
        self._model = model

    # -- InferencePort -----------------------------------------------------------

    def capabilities(self) -> InferenceCapabilities:
        trained = self._model.total_tokens > 0
        return InferenceCapabilities(
            provider=self.provider, available=trained,
            model="ngram-ru-mixed" if trained else "",
            quantization="counts",
            # лимит промпта (модель статистическая: смотрит на последние
            # 2 слова, промпт не ограничен архитектурой — только входом)
            context_limit=32768,
            streaming=True, cancellation=True, deterministic_seed=True,
            engine_kind="statistical_ngram",
            note="Статистическая n-граммная модель (не нейросетевой LLM); "
                 "учитывает последние 2 слова контекста; обучена на "
                 "разрешённом корпусе пользователя" if trained
                 else "Модель не обучена: зарегистрируйте корпус и обучите")

    def health(self) -> dict:
        return {"provider": self.provider,
                "status": "ok" if self._model.total_tokens > 0
                          else "not_trained",
                "tokens": self._model.total_tokens,
                "vocab": len(self._model.vocab)}

    def generate(self, request: GenerateRequest, token=None,
                 on_chunk=None) -> GenerationChunk:
        from dkp_ace.ports.host_services import CancelToken
        token = token or CancelToken()
        if self._model.total_tokens == 0:
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "Модель не обучена: нет разрешённого корпуса")
        if request.max_tokens <= 0:
            raise Error(ErrorCode.INVALID_SCHEMA, "max_tokens должен быть > 0")
        rng = random.Random(request.seed if request.seed is not None else 0)
        context = [_SOS, _SOS] + tokenize(request.prompt)
        words: list[str] = []
        produced = 0
        for _ in range(min(request.max_tokens, 4096)):
            if token.cancelled:
                if on_chunk:
                    on_chunk(GenerationChunk(
                        text="", tokens=0, finished=True,
                        finish_reason="cancelled"))
                return GenerationChunk(text=detokenize(words),
                                        tokens=produced, finished=True,
                                        finish_reason="cancelled")
            dist = self._model.distribution(context)
            word = self._model._sample(dist, request.temperature, rng,
                                       request.top_k)
            if word == _EOS:
                break
            words.append(word)
            context.append(word)
            produced += 1
            if on_chunk:
                on_chunk(GenerationChunk(text=word + " ", tokens=1))
        text = detokenize(words)
        if on_chunk:
            on_chunk(GenerationChunk(text="", tokens=0, finished=True,
                                     finish_reason="stop"))
        return GenerationChunk(text=text, tokens=produced, finished=True,
                                finish_reason="stop")
