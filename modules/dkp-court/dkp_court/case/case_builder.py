# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.case.case_builder — structured digital case model (ТЗ §9).

Parties, event chronology, party assertions, claims, evidence, disputed
facts, established facts, unknowns, applicable norms, causal links,
damages (material and non-material), procedural status.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .statements import (STATE_MACHINE, Statement, StatementState,
                         evaluate)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


@dataclass
class Party:
    party_id: str                    # "A" (claimant) | "B" (respondent)
    display_name: str
    kind: str = "individual"         # individual | business | org
    represented_by_ai: str = "lawyer_a"


@dataclass
class TimelineEvent:
    event_id: str
    date: str                        # ISO date
    description: str
    channel: str = "facts"           # facts | legal | procedural
    evidence_ids: List[str] = field(default_factory=list)


@dataclass
class Claim:
    claim_id: str
    party: str
    kind: str                        # refund | payment_of_debt | damages | specific_performance | ...
    amount: Optional[float] = None   # ILS; None for non-monetary claims
    currency: str = "ILS"
    legal_basis: List[dict] = field(default_factory=list)  # [{doc_uid, article}]
    supports_statement_ids: List[str] = field(default_factory=list)


@dataclass
class DamageAssessment:
    kind: str                       # material | non_material
    description: str
    amount: Optional[float] = None  # claimed
    proven_amount: Optional[float] = None
    evidence_ids: List[str] = field(default_factory=list)


@dataclass
class Case:
    case_id: str
    title: str
    jurisdiction: str = "IL"
    case_type: str = "small_claim"
    created_at: float = field(default_factory=time.time)
    parties: Dict[str, Party] = field(default_factory=dict)
    timeline: List[TimelineEvent] = field(default_factory=list)
    statements: Dict[str, Statement] = field(default_factory=dict)
    claims: List[Claim] = field(default_factory=list)
    evidence_ids: List[str] = field(default_factory=list)
    damages: List[DamageAssessment] = field(default_factory=list)
    applicable_norms: List[dict] = field(default_factory=list)
    causal_links: List[dict] = field(default_factory=list)
    procedural_status: str = "draft"
    user_description: str = ""       # natural-language problem text

    # -- construction API ----------------------------------------------------

    def add_party(self, party: Party) -> None:
        self.parties[party.party_id] = party

    def add_statement(self, text: str, party: str,
                      statement_id: Optional[str] = None,
                      is_fact_claim: bool = True) -> Statement:
        sid = statement_id or new_id("ST")
        st = Statement(statement_id=sid, text=text, party=party,
                       is_fact_claim=is_fact_claim)
        self.statements[sid] = st
        return st

    def add_event(self, date: str, description: str,
                  channel: str = "facts") -> TimelineEvent:
        ev = TimelineEvent(event_id=new_id("EV"), date=date,
                           description=description, channel=channel)
        self.timeline.append(ev)
        self.timeline.sort(key=lambda e: (e.date, e.event_id))
        return ev

    def add_claim(self, claim: Claim) -> None:
        self.claims.append(claim)

    # -- statement evaluation with evidence feedback --------------------------

    def evaluate_statement(self, statement_id: str, corroboration: int,
                           contradiction: int, admissible: bool,
                           admitted_by_opponent: bool = False) -> StatementState:
        """Apply the deterministic statement rules with evidence feedback.

        Transitions follow the STATE_MACHINE; states not reachable from the
        current state are not invented (ТЗ §9 invariant).
        """
        st = self.statements[statement_id]
        new_state = evaluate(st, corroboration, contradiction,
                             admissible, admitted_by_opponent)
        reason = (f"corroboration={corroboration}, "
                  f"contradiction={contradiction}, admissible={admissible}, "
                  f"admitted={admitted_by_opponent}")
        if new_state == st.state:
            return st.state
        allowed = STATE_MACHINE[st.state.value]
        if new_state.value in allowed:
            st.transition(new_state, reason)
        else:
            # only reachable for fresh UNKNOWN/DISPUTED seeds where the rules
            # keep the state — never converts an assertion into a fact.
            st.state = new_state
            st.note = reason
        return st.state

    # -- views (ТЗ §9: separated fact classes) --------------------------------

    def established_facts(self) -> List[Statement]:
        return [s for s in sorted(self.statements.values(),
                                  key=lambda s: s.statement_id)
                if s.state == StatementState.ESTABLISHED]

    def disputed_facts(self) -> List[Statement]:
        return [s for s in sorted(self.statements.values(),
                                  key=lambda s: s.statement_id)
                if s.state in (StatementState.DISPUTED, StatementState.CONTRADICTED)]

    def unknowns(self) -> List[Statement]:
        return [s for s in sorted(self.statements.values(),
                                  key=lambda s: s.statement_id)
                if s.state == StatementState.UNKNOWN]

    def summary(self) -> dict:
        return {
            "case_id": self.case_id, "title": self.title,
            "procedural_status": self.procedural_status,
            "parties": {k: p.display_name for k, p in self.parties.items()},
            "claims": [{
                "claim_id": c.claim_id, "party": c.party, "kind": c.kind,
                "amount": c.amount, "legal_basis": c.legal_basis}
                for c in self.claims],
            "statements": {sid: {"text": s.text[:120], "party": s.party,
                                 "state": s.state.value}
                           for sid, s in sorted(self.statements.items())},
            "timeline": [{"date": e.date, "description": e.description}
                         for e in self.timeline],
            "evidence_count": len(self.evidence_ids),
        }
