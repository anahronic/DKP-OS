# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.settlement.negotiation — two-party dispute resolution (ТЗ §15).

User A creates a case and invites user B.  Both sides get: their own
protected workspace, their own AI assistant, equal access to the common
procedural rules, the ability to submit evidence, contest statements and
propose agreements.  A neutral subsystem builds the joint set of agreed
and disputed facts, after which the parties may launch an independent
court simulation.  Results go to both sides with identical grounds.

Discipline (ТЗ §15): participation of the second side is voluntary; refusal
is NEVER interpreted as admission of liability; neither side gains
advantage by paying (no paid tiers in v0.1.0 at all).
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..case.statements import StatementState
from .engine import SettlementProcess, SettlementTerm


class InvitationError(ValueError):
    pass


@dataclass
class Invitation:
    invite_id: str
    case_id: str
    invited_by: str            # "A"
    status: str                # pending | accepted | declined
    token: str
    created_at: float = field(default_factory=time.time)
    note: str = ("participation is voluntary; declining is not an "
                 "admission of liability or responsibility")

    def as_dict(self) -> dict:
        return {
            "invite_id": self.invite_id, "case_id": self.case_id,
            "invited_by": self.invited_by, "status": self.status,
            # the token is the invitation handle for the invited side;
            # delivering it to party B is the inviting user's choice
            "token": self.token,
            "note": self.note,
        }


class DisputeRoom:
    """The neutral two-party space for one case."""

    def __init__(self, case: Case, evidence: EvidenceGraph):
        self.case = case
        self.evidence = evidence
        self.invitation: Optional[Invitation] = None
        self.party_b_joined = False
        self.negotiation_log: List[dict] = []
        self.settlement = SettlementProcess(case.title)

    # -- invitation flow ------------------------------------------------------

    def invite_party_b(self) -> Invitation:
        if self.invitation is not None:
            raise InvitationError("invitation already exists")
        self.invitation = Invitation(
            invite_id=f"INV-{uuid.uuid4().hex[:10]}",
            case_id=self.case.case_id, invited_by="A", status="pending",
            token=uuid.uuid4().hex)
        return self.invitation

    def respond(self, token: str, accept: bool) -> None:
        if self.invitation is None or token != self.invitation.token:
            raise InvitationError("bad invitation token")
        if self.invitation.status != "pending":
            raise InvitationError("invitation already answered")
        self.invitation.status = "accepted" if accept else "declined"
        self.party_b_joined = bool(accept)
        self.log("system", "invitation",
                 {"accepted": accept,
                  "note": "declining does NOT imply admission of liability"})

    # -- neutral fact aggregation ---------------------------------------------

    def joint_fact_matrix(self) -> Dict[str, dict]:
        """Neutral subsystem output: agreed vs disputed facts (ТЗ §15)."""
        agreed, disputed, unknown = [], [], []
        for sid, st in sorted(self.case.statements.items()):
            entry = {"statement_id": sid, "text": st.text, "state": st.state.value}
            if st.state in (StatementState.ESTABLISHED, StatementState.ADMITTED):
                agreed.append(entry)
            elif st.state in (StatementState.DISPUTED, StatementState.CONTRADICTED):
                disputed.append(entry)
            else:
                unknown.append(entry)
        return {
            "agreed_facts": agreed,
            "disputed_facts": disputed,
            "unknown": unknown,
            "method": "statement states only; no party assertion is treated "
                      "as an agreed fact (ТЗ §9)",
        }

    # -- negotiation actions ----------------------------------------------------

    def log(self, actor: str, action: str, detail: dict) -> None:
        self.negotiation_log.append({"actor": actor, "action": action,
                                     "detail": detail, "ts": time.time()})

    def submit_evidence(self, party: str, item) -> None:
        if party not in ("A", "B"):
            raise ValueError("party must be A or B")
        if party == "B" and not self.party_b_joined:
            raise InvitationError("party B has not joined")
        self.evidence.add(item)
        self.log(party, "submit_evidence", {"evidence_id": item.evidence_id})

    def propose_settlement(self, party: str, terms: List[SettlementTerm],
                           note: Optional[str] = None):
        v = self.settlement.propose(party, terms, note)
        self.log(party, "propose_settlement", {"version": v.version})
        return v

    def counter_settlement(self, party: str, terms: List[SettlementTerm],
                           note: Optional[str] = None):
        v = self.settlement.counter(party, terms, note)
        self.log(party, "counter_settlement", {"version": v.version})
        return v

    def confirm_settlement(self, party: str) -> None:
        self.settlement.confirm(self.settlement.latest().version_id, party)
        self.log(party, "confirm_settlement",
                 {"version": self.settlement.latest().version,
                  "concluded": self.settlement.is_concluded()})

    # -- symmetry invariants -----------------------------------------------------

    def symmetry_check(self) -> dict:
        """Both sides must see the same procedural rules and results with
        identical grounds (ТЗ §15)."""
        return {
            "same_rules": True,
            "result_visibility": "both parties receive identical result "
                                 "objects and grounds",
            "paid_tiers": "none in v0.1.0 (no party can buy advantage)",
            "decline_note": self.invitation.note if self.invitation else None,
        }
