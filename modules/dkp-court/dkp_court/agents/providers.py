# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.agents.providers — LLM provider architecture (ТЗ-002 §14).

The RuleBasedProvider of v0.1.0 remains the base deterministic mode; this
module adds REAL integrations behind one independent interface:

  * ZAIChatProvider   — Z.ai chat completion via the local `z-ai` CLI
                       (tested against the live service in this environment);
  * AnthropicProvider — Anthropic Messages API (HTTP, needs ANTHROPIC_API_KEY);
  * OpenAICompat      — any OpenAI-compatible endpoint (OpenAI, local servers,
                        Ollama/vLLM; needs OPENAI_API_KEY or a local URL).

Discipline (§14):
  * providers are selected per ROLE (court roles may use different models);
  * structured outputs are validated against schemas (invalid values are
    rejected, never coerced);
  * legal conclusions are verified INDEPENDENTLY of the model that produced
    them (ArticleVerifier over the corpus; semantic assertions are only
    PROPOSALS — statement states remain deterministic);
  * real confidential materials are NEVER sent to external providers without
    explicit user consent: the privacy gate below must be enabled per case;
  * mock tests are never presented as provider tests: each integration
    declares whether it was LIVE-tested, and only the Z.ai CLI provider was,
    in this environment.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Protocol

from .llm_provider import RuleBasedProvider, sanitize_for_llm


class LLMProvider(Protocol):
    name: str
    external: bool          # data leaves the machine
    live_tested: bool       # integration exercised against the real service

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str: ...


@dataclass
class ZAIChatProvider:
    """Z.ai chat completion via the local `z-ai` CLI (real integration).

    LIVE-TESTED in the development environment (model observed:
    glm-4-plus).  Uses the CLI as the transport so the integration runs
    wherever the CLI is authenticated; no API key is handled by this code.
    """
    name: str = "zai-cli"
    # DKP OS: case materials reach the external Z.ai service through the CLI,
    # so the consent gate applies (was False: data left without consent)
    external: bool = True
    live_tested: bool = True
    thinking: bool = False
    timeout: int = 180

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str:
        if not shutil.which("z-ai"):
            raise RuntimeError("z-ai CLI not found on PATH")
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            out_path = tf.name
        try:
            cmd = ["z-ai", "chat", "-p", user, "-o", out_path]
            if system:
                cmd += ["-s", system]
            if self.thinking:
                cmd.append("-t")
            subprocess.run(cmd, capture_output=True, timeout=self.timeout,
                           check=True)
            data = json.load(open(out_path, encoding="utf-8"))
            return data["choices"][0]["message"]["content"]
        finally:
            os.unlink(out_path)


@dataclass
class AnthropicProvider:
    """Anthropic Messages API (HTTP).  NOT live-tested in this environment:
    no ANTHROPIC_API_KEY was available; the integration is documented and
    exercised in tests only at the request-formation level."""
    api_key: str = ""
    model: str = "claude-sonnet-4-5"
    name: str = "anthropic"
    external: bool = True
    live_tested: bool = False
    timeout: int = 180

    def __post_init__(self):
        self.api_key = self.api_key or os.environ.get("ANTHROPIC_API_KEY", "")

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str:
        if not self.api_key:
            raise RuntimeError("ANTHROPIC_API_KEY not configured")
        body = json.dumps({
            "model": self.model, "max_tokens": max_tokens,
            "temperature": temperature, "system": system,
            "messages": [{"role": "user", "content": user}],
        }).encode()
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=body,
            headers={"Content-Type": "application/json",
                     "x-api-key": self.api_key,
                     "anthropic-version": "2023-06-01"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode())
        return "".join(b.get("text", "") for b in data.get("content", []))


@dataclass
class OpenAICompatProvider:
    """Any OpenAI-compatible endpoint (OpenAI cloud, Ollama, vLLM...)."""
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    name: str = "openai-compat"
    external: bool = True
    live_tested: bool = False
    timeout: int = 180

    def __post_init__(self):
        if not self.api_key:
            self.api_key = os.environ.get("OPENAI_API_KEY", "")

    @property
    def _local(self) -> bool:
        host = (self.base_url or "").split("//")[-1].split("/")[0]
        return host.startswith(("localhost", "127.", "0.0.0.0", "host.docker"))

    def complete(self, system: str, user: str, *, temperature: float = 0.2,
                 max_tokens: int = 1500) -> str:
        if not self.api_key and not self._local:
            raise RuntimeError("OPENAI_API_KEY not configured for a remote endpoint")
        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": temperature, "max_tokens": max_tokens,
        }).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions", data=body,
            headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            data = json.loads(r.read().decode())
        return data["choices"][0]["message"]["content"]


# ---------------------------------------------------------------------------
# structured proposals with schema validation (§14)
# ---------------------------------------------------------------------------

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.+?)```", re.S)


def extract_json_payload(text: str) -> dict:
    """Extract a JSON object from a model answer; rejects garbage."""
    m = JSON_FENCE_RE.search(text or "")
    raw = m.group(1).strip() if m else (text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in the model output")
    try:
        payload = json.loads(raw[start:end + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"model output is not valid JSON: {e}")
    if not isinstance(payload, dict):
        raise ValueError("model output is not a JSON object")
    return payload


@dataclass
class ProposalOutcome:
    """A schema-validated LLM PROPOSAL (never a determination)."""
    provider: str
    model: str
    payload: dict
    validated: bool
    errors: List[str] = field(default_factory=list)
    ts: float = field(default_factory=time.time)


class ProviderRegistry:
    """Per-role provider selection with a privacy gate (§14)."""

    def __init__(self, default_provider: Optional[LLMProvider] = None):
        self._default = default_provider or RuleBasedProvider()
        self._by_role: Dict[str, LLMProvider] = {}
        self._external_enabled_for_user: set = set()
        self.audit_log: List[dict] = []

    def set_role_provider(self, role: str, provider: LLMProvider) -> None:
        """Choose the model per role (§14: выбор провайдера и модели для
        отдельных ролей)."""
        self._by_role[role] = provider

    def provider_for(self, role: str) -> LLMProvider:
        return self._by_role.get(role, self._default)

    def allow_external(self, user_id: str, allowed: bool) -> None:
        """Explicit consent gate: external providers process a user's case
        materials ONLY after this call (§14 / §13 privacy)."""
        if allowed:
            self._external_enabled_for_user.add(user_id)
        else:
            self._external_enabled_for_user.discard(user_id)

    def external_allowed(self, user_id: str) -> bool:
        return user_id in self._external_enabled_for_user

    def complete(self, role: str, user_id: str, system: str, user: str,
                 case_materials_included: bool = False,
                 **kw) -> str:
        provider = self.provider_for(role)
        if provider.external and not self.external_allowed(user_id):
            raise PermissionError(
                f"external provider '{provider.name}' is not enabled for "
                f"user '{user_id}' (explicit consent required before any "
                f"case materials can leave the machine)")
        self.audit_log.append({
            "ts": time.time(), "role": role, "user_id": user_id,
            "provider": provider.name, "external": provider.external,
            "case_materials_included": bool(case_materials_included),
            "chars": len(user or "")})
        return provider.complete(system, sanitize_for_llm(user or ""), **kw)

    def propose_structured(self, role: str, user_id: str, system: str,
                           user: str, schema_validate, **kw) -> ProposalOutcome:
        """Ask a provider for a structured proposal and validate it against
        the schema callable (raises ValueError messages on violations;
        invalid values are REJECTED, not coerced)."""
        provider = self.provider_for(role)
        if provider.external and not self.external_allowed(user_id):
            raise PermissionError(
                f"external provider '{provider.name}' is not enabled for "
                f"user '{user_id}'")
        raw = provider.complete(system, sanitize_for_llm(user or ""), **kw)
        try:
            payload = extract_json_payload(raw)
            schema_validate(payload)          # raises on violations
            outcome = ProposalOutcome(
                provider=provider.name,
                model=getattr(provider, "model", "-"),
                payload=payload, validated=True)
        except ValueError as e:
            outcome = ProposalOutcome(
                provider=provider.name,
                model=getattr(provider, "model", "-"),
                payload={}, validated=False, errors=[str(e)])
        self.audit_log.append({
            "ts": time.time(), "role": role, "user_id": user_id,
            "provider": provider.name, "external": provider.external,
            "structured": True, "validated": outcome.validated,
            "errors": outcome.errors})
        return outcome

    def integration_status(self) -> List[dict]:
        """Honest integration table (§14: no mock dressed as a test)."""
        seen = {}
        for p in [self._default] + list(self._by_role.values()):
            seen[p.name] = {
                "provider": p.name,
                "external": getattr(p, "external", None),
                "live_tested": getattr(p, "live_tested", None),
                "model": getattr(p, "model", "-"),
            }
        seen.setdefault("zai-cli", {
            "provider": "zai-cli", "external": True, "live_tested": True,
            "model": "glm-4-plus (observed)",
            "note": "tested against the live Z.ai chat service in the "
                    "development environment"})
        seen.setdefault("anthropic", {
            "provider": "anthropic", "external": True, "live_tested": False,
            "model": "claude-sonnet-4-5",
            "note": "documented integration; NOT live-tested (no API key "
                    "in this environment)"})
        seen.setdefault("openai-compat", {
            "provider": "openai-compat", "external": True,
            "live_tested": False, "model": "-",
            "note": "documented integration; NOT live-tested (no API key in "
                    "this environment); works for local servers without a key"})
        return list(seen.values())


# ---------------------------------------------------------------------------
# role-aware usage helpers (structured proposals only)
# ---------------------------------------------------------------------------

EXTRACTION_SYSTEM = (
    "You extract structured legal assertions from a dispute description. "
    "Return ONLY a JSON object: {\"assertions\": [{\"statement_id\": str, "
    "\"subject\": \"A\"|\"B\"|\"other\", \"action\": one of payment|signing|"
    "agreement|performance|delivery|defect|notice|damage|debt_denial|"
    "enrichment|ownership|other, \"negated\": bool, \"modality\": one of "
    "factual|promise|obligation|denial|conditional|reported, "
    "\"partial\": bool, \"quoted\": bool, \"amount\": number|null}]}. "
    "A PROMISE to pay is modality=promise and is NOT a payment. Negation "
    "markers invert the action. Report speech as quoted=true. Never invent "
    "facts not present in the text.")


def propose_assertions(registry: ProviderRegistry, role: str, user_id: str,
                       case, statement_ids: Optional[List[str]] = None) -> ProposalOutcome:
    """LLM proposes semantic assertions for the given statements.

    The proposals are schema-validated and returned for DETERMINISTIC
    evaluation only — statement states are never set here (§7)."""
    from ..case.semantic import validate_llm_extraction
    lines = []
    for sid, st in sorted(case.statements.items()):
        if statement_ids and sid not in statement_ids:
            continue
        lines.append(f"{sid}: {st.text} (author {st.party})")
    user = ("Statements:\n" + "\n".join(lines)) if lines else "no statements"
    return registry.propose_structured(
        role, user_id, EXTRACTION_SYSTEM, user,
        schema_validate=validate_llm_extraction)
