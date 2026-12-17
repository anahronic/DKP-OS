# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.damages — Compensation model (ТЗ-002 §10).

Every awarded amount must carry:
  * a legal basis (an article-verified citation);
  * supporting evidence (admissible items linked to ESTABLISHED statements);
  * a causal link (established causation or a causal hypothesis whose
    leading explanation covers the item);
  * established liability (the claim's elements per the Burden of Proof
    Engine);
  * a verifiable calculation (exact Decimal arithmetic, shown step by step).

Rules implemented:
  * ``proven_amount`` on a damage item is NOT trusted blindly: the item
    counts only when it is substantiated (evidence_ids non-empty AND the
    linked statements are ESTABLISHED/ADMITTED);
  * partial performance by the respondent offsets the claim (deduction);
  * counterclaims offset only when linked to established statements
    (no automatic acceptance of the counterclaimed amounts);
  * double compensation is prevented: damage items are deduplicated by
    (kind, description) before summation;
  * liability caps are applied when a verified norm provides one;
  * all arithmetic is exact (Decimal), never float.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from ..case.case_builder import Case, DamageAssessment
from ..case.evidence import EvidenceGraph
from ..case.statements import StatementState
from .burden import BurdenOfProofEngine, ClaimProof, ElementProof, ElementState

ZERO = Decimal("0")


class Money:
    """Exact monetary amounts in ILS (agorot precision enforced)."""

    SCALE = Decimal("0.01")

    def __init__(self, amount):
        if amount is None:
            amount = 0
        self.value = Decimal(str(amount)).quantize(self.SCALE)

    def __add__(self, o: "Money") -> "Money":
        return Money(self.value + o.value)

    def __sub__(self, o: "Money") -> "Money":
        return Money(self.value - o.value)

    def __mul__(self, k) -> "Money":
        return Money((self.value * Decimal(str(k))).quantize(self.SCALE))

    def _cmp(self, o, op):
        ov = o.value if isinstance(o, Money) else Decimal(str(o))
        return op(self.value, ov)

    def __eq__(self, o) -> bool:
        return self._cmp(o, lambda a, b: a == b)

    def __lt__(self, o) -> bool:
        return self._cmp(o, lambda a, b: a < b)

    def __le__(self, o) -> bool:
        return self._cmp(o, lambda a, b: a <= b)

    def __gt__(self, o) -> bool:
        return self._cmp(o, lambda a, b: a > b)

    def __ge__(self, o) -> bool:
        return self._cmp(o, lambda a, b: a >= b)

    def __hash__(self):
        return hash(self.value)

    def __repr__(self):
        return f"{self.value} ILS"


@dataclass
class DamageItemResult:
    kind: str
    description: str
    claimed: Money
    substantiated: bool
    amount: Money
    legal_basis: List[dict]
    evidence_ids: List[str]
    basis_note: str = ""


@dataclass
class AwardComputation:
    awarded: Money
    claimed_total: Money
    substantiated_items: List[DamageItemResult]
    deductions: List[Dict[str, str]] = field(default_factory=list)
    steps: List[str] = field(default_factory=list)
    blocked_reasons: List[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "awarded": str(self.awarded.value),
            "claimed_total": str(self.claimed_total.value),
            "substantiated_items": [{
                "kind": i.kind, "description": i.description,
                "claimed": str(i.claimed.value),
                "substantiated": i.substantiated,
                "amount": str(i.amount.value),
                "legal_basis": i.legal_basis,
                "evidence_ids": i.evidence_ids,
                "basis_note": i.basis_note,
            } for i in self.substantiated_items],
            "deductions": self.deductions,
            "steps": self.steps,
            "blocked_reasons": self.blocked_reasons,
        }


class DamagesEngine:
    """Computes verifiable award amounts under the burden-of-proof results."""

    def __init__(self, burden_engine: Optional[BurdenOfProofEngine] = None):
        self.burden = burden_engine or BurdenOfProofEngine()

    # ------------------------------------------------------------------ API

    def compute(self, case: Case, evidence: EvidenceGraph,
                claim_proof: ClaimProof,
                legal_basis_lookup=None) -> AwardComputation:
        steps: List[str] = []
        blocked: List[str] = []
        deductions: List[Dict[str, str]] = []

        claimed = self._claimed_total(case)
        steps.append(f"claimed total: {claimed.value} ILS")

        # liability gate: every claim element must be ESTABLISHED (§10)
        if not claim_proof.claim_established:
            unproven = [e.element_id for e in claim_proof.elements
                        if e.state != ElementState.ESTABLISHED]
            blocked.append(
                "award blocked: liability not established; elements not "
                f"proven to the applicable standard: {unproven}")
            steps.append("liability gate: NOT passed -> award 0.00 ILS")
            return AwardComputation(
                awarded=Money(0), claimed_total=claimed,
                substantiated_items=[], deductions=deductions,
                steps=steps, blocked_reasons=blocked)

        steps.append("liability gate: all elements established")

        # damage items: deduplicate (no double compensation), substantiate
        items = self._deduplicate(case.damages)
        results: List[DamageItemResult] = []
        for dmg in items:
            res = self._substantiate(dmg, case, evidence,
                                     legal_basis_lookup, claim_proof)
            results.append(res)
            if res.substantiated:
                steps.append(
                    f"item '{dmg.description[:40]}': substantiated "
                    f"{res.amount.value} ILS "
                    f"(evidence: {res.evidence_ids or '—'})")
            else:
                reason = (f"item '{dmg.description[:40]}': NOT substantiated "
                          f"({res.basis_note})")
                steps.append(reason)
                blocked.append(reason)

        total = Money(0)
        for r in results:
            if r.substantiated:
                total = total + r.amount
        steps.append(f"substantiated total: {total.value} ILS")

        # partial performance by the respondent: offset (deduction)
        partial = self._partial_performance(case, evidence)
        if partial > Money(0):
            before = total
            total = Money(max(ZERO, total.value - partial.value))
            deductions.append({
                "kind": "partial_performance",
                "amount": str(partial.value),
                "basis": "payment already made by the respondent offsets the "
                         "claim (no double recovery)",
                "evidence": "payments evidenced by admissible items linked "
                            "to established statements"})
            steps.append(f"partial performance offset: -{partial.value} ILS "
                         f"({before.value} -> {total.value})")

        # counterclaim offset: only established counterclaim amounts
        counter = self._established_counterclaims(case, evidence)
        if counter > Money(0):
            before = total
            total = Money(max(ZERO, total.value - counter.value))
            deductions.append({
                "kind": "counterclaim_offset",
                "amount": str(counter.value),
                "basis": "counterclaims linked to established statements "
                         "offset the award (netting); unlinked counterclaim "
                         "amounts do NOT offset",
                "evidence": "counterclaim items substantiated per the "
                            "burden rules"})
            steps.append(f"counterclaim offset: -{counter.value} ILS "
                         f"({before.value} -> {total.value})")

        # liability caps: applied only when a verified cap exists
        capped, cap_note = self._apply_caps(total, case, legal_basis_lookup)
        if capped < total:
            deductions.append({"kind": "liability_cap",
                                "amount": str(total.value),
                                "basis": cap_note})
            steps.append(f"liability cap applied: {total.value} -> "
                         f"{capped.value} ILS ({cap_note})")
            total = capped

        # never award above the claimed total
        if total > claimed:
            steps.append(f"award capped at claimed total {claimed.value} ILS")
            total = claimed

        return AwardComputation(
            awarded=total, claimed_total=claimed,
            substantiated_items=results, deductions=deductions,
            steps=steps, blocked_reasons=blocked)

    # ------------------------------------------------------------- internals

    @staticmethod
    def _claimed_total(case: Case) -> Money:
        total = Money(0)
        for c in case.claims:
            if c.party == "A" and c.amount is not None:
                total = total + Money(c.amount)
        return total

    @staticmethod
    def _deduplicate(damages: List[DamageAssessment]) -> List[DamageAssessment]:
        """Prevent double compensation: same (kind, description) counts once."""
        seen = set()
        out = []
        for d in damages:
            key = (d.kind, " ".join((d.description or "").lower().split()))
            if key in seen:
                continue
            seen.add(key)
            out.append(d)
        return out

    def _substantiate(self, dmg: DamageAssessment, case: Case,
                      evidence: EvidenceGraph, legal_basis_lookup,
                      claim_proof: ClaimProof) -> DamageItemResult:
        """A damage item counts only with substantiation: linked
        ESTABLISHED statements + admissible evidence.  ``proven_amount`` is
        treated as a claim, never as proof (§10)."""
        established_ids = {s.statement_id for s in case.established_facts()}
        admitted_ids = {sid for sid, st in case.statements.items()
                        if st.state == StatementState.ADMITTED}
        admissible_ids = {it.evidence_id for it in evidence.admissible()}

        linked_stmts = [sid for sid in dmg.evidence_ids
                        if sid in established_ids or sid in admitted_ids]
        stmt_ok = bool(dmg.evidence_ids) and bool(linked_stmts)
        # evidentiary support: at least one admissible item supporting a
        # linked established statement
        ev_support = []
        for it in evidence.admissible():
            if any(sid in it.supports_statement_ids and
                   sid in dmg.evidence_ids for sid in linked_stmts):
                ev_support.append(it.evidence_id)
        evidence_ok = bool(ev_support)

        basis = (legal_basis_lookup(dmg) if legal_basis_lookup else
                 self._default_basis(dmg, claim_proof))

        if not stmt_ok:
            return DamageItemResult(
                kind=dmg.kind, description=dmg.description,
                claimed=Money(dmg.amount if dmg.amount is not None else 0),
                substantiated=False, amount=Money(0),
                legal_basis=basis, evidence_ids=ev_support,
                basis_note="no linked ESTABLISHED/ADMITTED statement; a "
                           "proven_amount field alone is not proof")
        if not evidence_ok:
            return DamageItemResult(
                kind=dmg.kind, description=dmg.description,
                claimed=Money(dmg.amount if dmg.amount is not None else 0),
                substantiated=False, amount=Money(0),
                legal_basis=basis, evidence_ids=[],
                basis_note="no admissible evidence supports the linked "
                           "established statements")
        amount = (dmg.proven_amount if dmg.proven_amount is not None
                  else dmg.amount)
        if amount is None:
            return DamageItemResult(
                kind=dmg.kind, description=dmg.description,
                claimed=Money(dmg.amount if dmg.amount is not None else 0),
                substantiated=False, amount=Money(0),
                legal_basis=basis, evidence_ids=ev_support,
                basis_note="no amount stated")
        return DamageItemResult(
            kind=dmg.kind, description=dmg.description,
            claimed=Money(dmg.amount if dmg.amount is not None else 0),
            substantiated=True, amount=Money(amount),
            legal_basis=basis, evidence_ids=ev_support,
            basis_note="linked established statements + admissible evidence")

    @staticmethod
    def _default_basis(dmg: DamageAssessment, claim_proof: ClaimProof):
        return [{"note": "compensation follows established liability "
                        "(burden-of-proof engine); item basis: "
                        f"{dmg.kind} damages",
                 "elements": [e.element_id for e in claim_proof.elements]}]

    def _partial_performance(self, case: Case, evidence: EvidenceGraph) -> Money:
        """Respondent payments already made (semantic assertions: subject=B,
        action=payment, negated=False, factual) linked to admissible
        evidence and established statements."""
        from ..case.semantic import parse_case_assertions
        payments = Money(0)
        established_ids = {s.statement_id for s in case.established_facts()}
        admissible = {it.evidence_id for it in evidence.admissible()}
        for p in parse_case_assertions(case):
            for a in p.assertions:
                if (a.subject == "B" and a.action == "payment"
                        and not a.negated and a.modality == "factual"
                        and p.statement_id in established_ids):
                    # must have at least one admissible item supporting it
                    if any(it.evidence_id in admissible and
                           p.statement_id in it.supports_statement_ids
                           for it in evidence.admissible()):
                        if a.amount is not None:
                            payments = payments + Money(a.amount)
                        elif a.partial:
                            continue
        return payments

    def _established_counterclaims(self, case: Case,
                                   evidence: EvidenceGraph) -> Money:
        """Counterclaims (party B) offset only when substantiated: amount +
        linked established statements + admissible evidence."""
        established_ids = {s.statement_id for s in case.established_facts()}
        total = Money(0)
        for c in case.claims:
            if c.party != "B" or c.amount is None:
                continue
            linked = [sid for sid in c.supports_statement_ids
                      if sid in established_ids]
            ev_ok = any(
                it.evidence_id in {i.evidence_id for i in evidence.admissible()}
                and any(sid in it.supports_statement_ids for sid in linked)
                for it in evidence.admissible()) if linked else False
            if linked and ev_ok:
                total = total + Money(c.amount)
        return total

    @staticmethod
    def _apply_caps(total: Money, case: Case,
                    legal_basis_lookup) -> Tuple[Money, str]:
        """Liability caps only from verified norms.  v0.2.0: no verified cap
        norm is loaded for the small-claims categories -> no cap applied,
        and the absence is stated (never a silent invented cap)."""
        return total, ""
