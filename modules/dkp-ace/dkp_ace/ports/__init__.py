# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Порты DKP-ACE: инференс, память, песочница (ACE-R02/R04/R07/R11).

Порты — типизированные протоколы; реализация — в adapters. Ядро зависит
только от портов; смена движка не меняет память и права (дорожная карта §03).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional, Protocol, runtime_checkable

from .host_services import CancelToken, SandboxGuarantees


# -- инференс (ACE-R04) --------------------------------------------------------

@dataclass(frozen=True)
class GenerateRequest:
    """Запрос генерации: промпт + параметры, привязанные к модели."""
    prompt: str
    system: str = ""
    max_tokens: int = 256
    temperature: float = 0.7
    top_k: int = 40
    top_p: float = 0.9
    seed: int | None = None      # где поддерживается — детерминизм
    context_limit: int = 2048


@dataclass(frozen=True)
class GenerationChunk:
    """Потоковый кусок: текст, число токенов, флаг завершения."""
    text: str
    tokens: int = 1
    finished: bool = False
    finish_reason: str = ""       # ""|stop|length|context_overflow|cancelled


@dataclass(frozen=True)
class InferenceCapabilities:
    """Честные возможности движка: только то, что реально работает."""
    provider: str
    available: bool
    model: str = ""
    quantization: str = ""
    context_limit: int = 0
    streaming: bool = False
    cancellation: bool = False
    deterministic_seed: bool = False
    engine_kind: str = ""         # "statistical_ngram" | "gguf_llm" | ...
    note: str = ""


@runtime_checkable
class InferencePort(Protocol):
    """Единый интерфейс движка (дорожная карта §03): generate/cancel/
    capabilities/health. Никакого скрытого облачного fallback."""

    def capabilities(self) -> InferenceCapabilities: ...
    def health(self) -> dict: ...
    def generate(self, request: GenerateRequest,
                 token: CancelToken | None = None,
                 on_chunk: Callable[[GenerationChunk], None] | None = None
                 ) -> GenerationChunk: ...


# -- память (ACE-R07; контракт 16) ------------------------------------------------

@runtime_checkable
class MemoryIndexPort(Protocol):
    """Сменный векторный индекс: НЕ имитация — если провайдер embedding
    недоступен, поиск честно деградирует до FTS (hybrid=False)."""

    def fit(self, records: list[tuple[str, str]]) -> None: ...
    def search(self, query: str, limit: int) -> list[tuple[str, float]]: ...


# -- песочница (ACE-R11; контракт 6) ------------------------------------------------

@runtime_checkable
class SandboxManagerPort(Protocol):
    def levels(self) -> list[SandboxGuarantees]: ...
    def run(self, spec: dict, token: CancelToken | None = None) -> dict: ...


__all__ = [
    "CancelToken", "GenerateRequest", "GenerationChunk",
    "InferenceCapabilities", "InferencePort", "MemoryIndexPort",
    "SandboxManagerPort", "SandboxGuarantees",
]
