# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сервис чата (ACE-R14): потоковая генерация, отмена, provenance, L1.

* потоковая выдача в UI (on_chunk), видимый Stop (CancelToken);
* история диалога — рабочая память (kind=working, TTL — сессия);
* L1: по явному решению пользователя в промпт включается проверенный
  контекст памяти (только verified, только разрешённый scope);
* каждый ответ сопровождается provenance (движок, модель, детерминизм);
  вывод движка — недоверенные данные, никогда не «применяется» сам.
"""
from __future__ import annotations

import threading
from typing import Callable, Optional

from dkp_ace.ports import (GenerateRequest, GenerationChunk,
                           InferenceCapabilities)
from dkp_ace.ports.host_services import CancelToken
from dkp_ace.domain import MemoryKind, MemoryRecord, Verification, to_iso, utc_now
from dkp_ace.domain.errors import Error, ErrorCode

MAX_HISTORY_TURNS = 20


class ChatService:
    def __init__(self, ctx):
        self._ctx = ctx
        self._tokens: dict[str, CancelToken] = {}
        self._lock = threading.RLock()

    # -- генерация -----------------------------------------------------------------

    def chat(self, prompt: str, space: Optional[str] = None,
             use_memory: bool = False, system: str = "",
             max_tokens: int = 256, temperature: float = 0.7,
             seed: Optional[int] = None, on_chunk: Optional[Callable] = None,
             token=None) -> dict:
        """Один ход диалога: (возможно) память → генерация → provenance.

        Возвращает {answer, provenance, cancelled, memory_used}.
        ``token`` — токен отмены вызывающего (DKP OS: задача планировщика);
        иначе свой.
        """
        self._ctx.authorize("inference.generate", "inference:*")
        if not prompt.strip():
            raise Error(ErrorCode.INVALID_SCHEMA, "Пустой промпт")
        chat_id = _new_id()
        token = token if token is not None else CancelToken()
        with self._lock:
            self._tokens[chat_id] = token

        memory_context = ""
        if use_memory:
            # L1: только проверенные записи разрешённого пространства
            # (по умолчанию — личное пространство пользователя)
            memory_context = self._ctx.memory.retrieval_context(
                space or self._ctx.user_space, prompt, max_chars=1200)

        engine = self._ctx.models
        effective_prompt = prompt
        if memory_context:
            effective_prompt = f"{memory_context}\n\nЗапрос: {prompt}"
        request = GenerateRequest(
            prompt=effective_prompt, system=system,
            max_tokens=max_tokens, temperature=temperature, seed=seed,
            context_limit=_engine_context(engine))
        try:
            chunk = engine.generate(request, token=token, on_chunk=on_chunk)
            caps = _active_caps(engine)
            provenance = {
                "provider": caps.provider,
                "model": caps.model or "ngram",
                "engine_kind": caps.engine_kind,
                "deterministic": caps.deterministic_seed and seed is not None,
                "memory_used": bool(memory_context),
                "note": "Вывод движка — предложенные данные, не факт; "
                        "применение — отдельное решение человека",
            }
            return {"answer": chunk.text, "provenance": provenance,
                    "cancelled": chunk.finish_reason == "cancelled",
                    "memory_used": bool(memory_context), "chat_id": chat_id}
        finally:
            with self._lock:
                self._tokens.pop(chat_id, None)

    def cancel(self, chat_id: str) -> bool:
        token = self._tokens.get(chat_id)
        if token is None:
            return False
        token.cancel()
        return True

    def cancel_all(self) -> int:
        with self._lock:
            tokens = list(self._tokens.values())
        for token in tokens:
            token.cancel()
        return len(tokens)

    # -- история как рабочая память ---------------------------------------------------

    def remember_turn(self, space: str, prompt: str, answer: str) -> None:
        """Сохранить ход диалога в рабочую память (короткий TTL)."""
        record = MemoryRecord(
            space=space, kind=MemoryKind.WORKING,
            content=f"Q: {prompt[:400]}\nA: {answer[:800]}",
            source="ace:chat", subject="chat_turn",
            verification=Verification.UNVERIFIED,
            expires_at=_iso_plus_minutes(12 * 60))
        self._ctx.storage.memory_put(record)


def _engine_context(engine) -> int:
    for cap in engine.capabilities():
        if cap.available:
            return cap.context_limit or 2048
    return 2048


def _active_caps(engine) -> InferenceCapabilities:
    for cap in engine.capabilities():
        if cap.available:
            return cap
    return engine.capabilities()[0]


def _new_id() -> str:
    import uuid
    return uuid.uuid4().hex[:12]


def _iso_plus_minutes(minutes: int) -> str:
    from datetime import timedelta
    return to_iso(utc_now() + timedelta(minutes=minutes))
