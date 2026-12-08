# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.agents.base — isolated agent roles (ТЗ §11).

Every role has: its own context, access rights and restrictions.
Confidential information of one party is never passed to the opponent or
the judge without a procedural basis (see :class:`AgentAccessLog` and
:class:`ContextFilter`).

Discipline (ТЗ §11): agent count is not a proxy for objectivity; agreeing
outputs of several models are NOT independent confirmation of a fact.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

from ..case.case_builder import Case
from .llm_provider import AIProvider, RuleBasedProvider, sanitize_for_llm


class AccessError(PermissionError):
    pass


ROLE_IDS = ("lawyer_a", "lawyer_b", "judge", "opposition", "examiner",
            "auditor", "mediator", "appeal_reviewer")

ROLE_RIGHTS: Dict[str, Set[str]] = {
    "lawyer_a": {"party_a_confidential", "shared", "public"},
    "lawyer_b": {"party_b_confidential", "shared", "public"},
    "judge": {"shared", "public"},
    "opposition": {"shared", "public"},
    "examiner": {"shared", "public"},
    "auditor": {"shared", "public", "normative"},
    "mediator": {"shared", "public"},
    "appeal_reviewer": {"shared", "public", "normative"},
}


@dataclass
class AgentMessage:
    role: str
    stage: str
    content: str
    ts: float = field(default_factory=time.time)
    visibility: str = "shared"     # party_a_confidential | party_b_confidential | shared | public


@dataclass
class AgentAccessLog:
    """Journal of every document/evidence an agent accessed (ТЗ §23)."""
    entries: List[Dict] = field(default_factory=list)

    def record(self, role: str, resource: str, action: str) -> None:
        self.entries.append({"role": role, "resource": resource,
                             "action": action, "ts": time.time()})

    def violations(self) -> List[Dict]:
        out = []
        for e in self.entries:
            allowed = ROLE_RIGHTS.get(e["role"], set())
            if e["resource"].startswith("confidential:") and \
               e["resource"] not in allowed and "confidential" not in allowed:
                out.append(e)
        return out


class ContextFilter:
    """Enforces per-role visibility over case materials.

    Party-confidential statements/evidence are visible only to that
    party's lawyer; the judge sees only what is procedurally shared.
    """

    def __init__(self, case: Case):
        self.case = case
        self.confidential_parties: Dict[str, Set[str]] = {"A": set(), "B": set()}
        # confidential resources are declared by the parties
        self._declared: Dict[str, str] = {}  # resource_id -> visibility

    def declare(self, resource_id: str, visibility: str) -> None:
        if visibility not in ("party_a_confidential", "party_b_confidential",
                               "shared", "public"):
            raise AccessError(f"bad visibility {visibility}")
        self._declared[resource_id] = visibility

    def visible_to(self, role: str) -> Dict[str, str]:
        allowed = ROLE_RIGHTS.get(role, set())
        return {rid: vis for rid, vis in self._declared.items()
                if vis in allowed}

    def check(self, role: str, resource_id: str) -> None:
        vis = self._declared.get(resource_id, "public")
        if vis not in ROLE_RIGHTS.get(role, set()):
            raise AccessError(
                f"role '{role}' cannot access '{resource_id}' (visibility "
                f"'{vis}'); disclosure would violate ТЗ §11 isolation")


class Agent:
    """Base class for all court roles."""

    def __init__(self, role: str, provider: Optional[AIProvider] = None,
                 log: Optional[AgentAccessLog] = None):
        if role not in ROLE_IDS:
            raise ValueError(f"unknown role {role}")
        self.role = role
        self.provider: AIProvider = provider or RuleBasedProvider()
        self.log = log or AgentAccessLog()
        self.context: List[AgentMessage] = []   # private context per agent

    def system_prompt(self) -> str:
        return (f"task: court simulation role '{self.role}'. "
                f"You analyse only the structured payload you receive. "
                f"You never change normative rules, never invent citations, "
                f"never treat party assertions as established facts.")

    def receive(self, message: AgentMessage, context_filter: ContextFilter,
                resource_ids: Optional[List[str]] = None) -> None:
        for rid in resource_ids or []:
            context_filter.check(self.role, rid)   # raises on violation
            self.log.record(self.role, rid, "read")
        self.context.append(message)

    def ask(self, payload: str) -> str:
        sanitized = sanitize_for_llm(payload)
        return self.provider.complete(self.system_prompt(), sanitized)
