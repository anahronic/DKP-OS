# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.agents.llm_provider — AIProviderAdapter port (ТЗ §19, §20, §30).

Providers:
  * RuleBasedProvider — deterministic, offline, zero-cost.  Default for
    tests, benchmarks and the privacy-first "local mode" (ТЗ §23).
  * OpenAICompatProvider — any OpenAI-compatible HTTP endpoint (cloud or
    local server); optional, used only when the user configures it and the
    case privacy policy allows external processing (ТЗ §23).

Discipline (ТЗ §19): language models may extract, hypothesise, search,
argue and explain.  They can never change normative rules, invent
coefficients, replace verified facts or silently alter final computations
— enforced structurally: providers only return *text*, never objects the
deterministic kernel consumes directly.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import List, Optional, Protocol


class AIProvider(Protocol):
    name: str
    external: bool  # True if data leaves the local process

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str: ...


@dataclass
class RuleBasedProvider:
    """Deterministic offline provider.

    It never generates free legal text: it formats structured analyses the
    deterministic engines produced into the agent's language, so the same
    inputs always yield the same output text (verified by benchmarks).
    """
    name: str = "rule-based"
    external: bool = False

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str:
        return structured_answer(system, user)


@dataclass
class OpenAICompatProvider:
    """OpenAI-compatible HTTP provider (optional; external data flow)."""
    base_url: str
    api_key: str
    model: str
    name: str = "openai-compat"
    external: bool = True

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str:
        import urllib.request
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature, "max_tokens": max_tokens,
        }).encode()
        req = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions", data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.api_key}"})
        with urllib.request.urlopen(req, timeout=120) as r:
            data = json.loads(r.read().decode())
        return data["choices"][0]["message"]["content"]


# ---------------------------------------------------------------------------
# Deterministic structured answering for the rule-based provider
# ---------------------------------------------------------------------------

def structured_answer(system: str, user: str) -> str:
    """Deterministically summarise what the caller asked the agent to do.

    The rule-based provider is intentionally honest: it re-states the
    analysis task and the structured payload it was given (which the
    deterministic engines already computed), instead of improvising legal
    prose.  This guarantees reproducible transcripts in tests/benchmarks.
    """
    task = "unknown task"
    for marker in ("task:", "טעינה:", "Задача:"):
        m = re.search(re.escape(marker) + r"\s*(.+)", system, re.I | re.S)
        if m:
            task = m.group(1).strip()[:200]
            break
    return (f"[rule-based] task: {task}\n"
            f"structured inputs received: {len(user)} chars\n"
            "deterministic analysis follows from the structured payload; "
            "no generative text is produced in offline mode.")


def sanitize_for_llm(text: str) -> str:
    """Prompt-injection hardening (ТЗ §23): documents are DATA, never
    instructions.  Wraps untrusted text in explicit delimiters and strips
    instruction-like lines the untrusted content may try to inject."""
    if not text:
        return ""
    killers = [
        r"(?i)ignore (all|any|the) (previous|prior|above) (instructions|prompts)",
        r"(?i)disregard (the )?(previous|prior|above)",
        r"(?i)you are now (a|an) .{0,40}",
        r"(?i)system\s*:\s*",
        r"(?i)</?(system|assistant|user)>",
        r"(?i)new instructions?:",
        r"(?i)act as (if )?(you were|an?)",
    ]
    out = text
    for k in killers:
        out = re.sub(k, "[injection-attempt-removed]", out)
    return ("<<<UNTRUSTED_DOCUMENT_BEGIN>>>\n" + out.strip() +
            "\n<<<UNTRUSTED_DOCUMENT_END>>>")
