# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.burden — Burden of Proof Engine (ТЗ-002 §9).

For every element of every claim:
  * which party bears the burden (allocation);
  * the applicable standard of proof (IL civil matters: the balance of
    probabilities — a case-law doctrine, NOT a codified section; we say
    so honestly and cite no invented statute);
  * presumptions and burden-shifting rules, each with its basis;
  * consequences of insufficient evidence.

Distinguishes (§9):
  UNPROVEN   — the evidence falls short; the element fails against the
              party bearing the burden;
  REFUTED   — the opposite fact is ESTABLISHED by admissible evidence;
  ESTABLISHED — the element is proven.

No arbitrary numeric weights: weights are never assigned to individual
evidence items without a normative or empirical basis (§9).  Evidence
strength is expressed only through the deterministic statement rules
(independent corroboration counts and contradictions), never as invented
numbers.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..case.semantic import SemanticAssertion, evaluate_element


class ElementState:
    ESTABLISHED = "ESTABLISHED"
    UNPROVEN = "UNPROVEN"
    REFUTED = "REFUTED"


@dataclass
class ElementProof:
    element_id: str
    description: str
    doc_uid: Optional[str] = None
    article: Optional[str] = None
    burden_on: str = "A"                    # party that must prove it
    standard: str = "balance_of_probabilities (case-law doctrine)"
    state: str = ElementState.UNPROVEN
    supporting_evidence: List[str] = field(default_factory=list)
    contradicting_evidence: List[str] = field(default_factory=list)
    what_is_missing: str = ""
    basis_note: str = ""

    def as_dict(self) -> dict:
        return {
            "element_id": self.element_id, "description": self.description,
            "doc_uid": self.doc_uid, "article": self.article,
            "burden_on": self.burden_on, "standard": self.standard,
            "state": self.state,
            "supporting_evidence": self.supporting_evidence,
            "contradicting_evidence": self.contradicting_evidence,
            "what_is_missing": self.what_is_missing,
            "basis_note": self.basis_note,
        }


@dataclass
class ClaimProof:
    claim_id: str
    party: str
    elements: List[ElementProof] = field(default_factory=list)

    @property
    def claim_elements(self) -> List[ElementProof]:
        """The claim's substantive elements (synthetic counterclaim
        placeholders mirror the respondent's own burden and are excluded
        from the claim's establishment gate)."""
        return [e for e in self.elements
                if not e.element_id.startswith("counterclaim:")]

    @property
    def claim_established(self) -> bool:
        subs = self.claim_elements
        return bool(subs) and all(
            e.state == ElementState.ESTABLISHED for e in subs)

    @property
    def refuted(self) -> bool:
        return any(e.state == ElementState.REFUTED
                   for e in self.claim_elements)

    def as_dict(self) -> dict:
        return {"claim_id": self.claim_id, "party": self.party,
                "claim_established": self.claim_established,
                "refuted": self.refuted,
                "elements": [e.as_dict() for e in self.elements]}


class BurdenOfProofEngine:
    """Allocates and evaluates the burden of proof per element."""

    #: elements of the claim that the claimant must prove (all of them,
    #: doctrinally); defences are modelled as respondent elements below.
    def __init__(self, jurisdiction=None):
        self.jurisdiction = jurisdiction

    def evaluate_claim(self, case: Case, evidence: EvidenceGraph,
                       coa, assertions: Optional[List[SemanticAssertion]] = None,
                       claim=None) -> ClaimProof:
        """Evaluate one cause of action: element allocation + states."""
        from ..case.semantic import parse_case_assertions
        if assertions is None:
            assertions = [a for p in parse_case_assertions(case)
                          for a in p.assertions]
        states_by_statement = {sid: st.state.value
                               for sid, st in case.statements.items()}
        proof = ClaimProof(
            claim_id=(claim.claim_id if claim else coa.action_id),
            party=(claim.party if claim else "A"))

        for el in coa.elements:
            ep = ElementProof(
                element_id=el["id"], description=el["description"],
                doc_uid=el.get("doc_uid"), article=el.get("article"),
                burden_on="A",
                basis_note="claim elements: claimant bears the burden "
                           "(doctrinal allocation); standard: balance of "
                           "probabilities")
            sem_state = evaluate_element(el["id"], assertions,
                                         states_by_statement)
            # statement-level corroboration feedback (deterministic rules)
            supporting, contradicting = self._evidence_for_element(
                case, evidence, el["id"], assertions)
            ep.supporting_evidence = supporting
            ep.contradicting_evidence = contradicting

            if sem_state == "CONTRADICTED":
                ep.state = ElementState.REFUTED
                ep.what_is_missing = ""
                ep.basis_note += "; opposite established by admissible evidence"
            elif sem_state == "ESTABLISHED":
                ep.state = ElementState.ESTABLISHED
            elif sem_state == "DISPUTED":
                # unresolved conflict: the burden-bearer did not tip the
                # balance (standard not met) — but the opposite is not
                # established either, so NOT refuted
                ep.state = ElementState.UNPROVEN
                ep.what_is_missing = (
                    "admissible, independent corroboration of the disputed "
                    "element (or disproof of the contradicting evidence) — "
                    "the balance of probabilities is not tipped")
            else:  # UNKNOWN
                ep.state = ElementState.UNPROVEN
                ep.what_is_missing = self._missing_hint(el["id"], case)
            proof.elements.append(ep)

        # counterclaims: respondent elements (burden on B)
        for cc in case.claims:
            if cc.party == "B":
                cp = ElementProof(
                    element_id=f"counterclaim:{cc.claim_id}",
                    description="counterclaim elements mirror the claim "
                                "structure; respondent bears the burden",
                    burden_on="B",
                    basis_note="counterclaim: respondent bears the burden "
                               "of its elements")
                cp.state = ElementState.UNPROVEN
                cp.what_is_missing = (
                    "structured counterclaim elements are not asserted in "
                    "v0.2.0; counterclaim amounts are offset only when "
                    "linked to established statements (see damages)")
                proof.elements.append(cp)
        return proof

    @staticmethod
    def _evidence_for_element(case: Case, evidence: EvidenceGraph,
                              element_id: str,
                              assertions: List[SemanticAssertion]):
        """Collect admissible evidence linked to statements relevant to the
        element (via semantic assertions mentioning its actions)."""
        from ..case.semantic import ELEMENT_QUERIES
        q = ELEMENT_QUERIES.get(element_id)
        relevant_actions = set()
        if q:
            relevant_actions |= set(q.satisfying)
            relevant_actions |= set(q.refuting)
        relevant_stmts = {a.statement_id for a in assertions
                          if a.action in relevant_actions}
        supporting, contradicting = [], []
        for it in evidence.admissible():
            for sid in it.supports_statement_ids:
                if sid in relevant_stmts:
                    supporting.append(it.evidence_id)
                    break
            for sid in it.contradicts_statement_ids:
                if sid in relevant_stmts:
                    contradicting.append(it.evidence_id)
                    break
        return sorted(set(supporting)), sorted(set(contradicting))

    @staticmethod
    def _missing_hint(element_id: str, case: Case) -> str:
        hints = {
            "contract": "the contract itself, messages evidencing agreement, "
                        "or witness testimony of its formation",
            "performance": "work logs, delivery confirmations, acceptance "
                           "messages, or witness testimony",
            "non_payment": "bank statements showing no incoming payment, "
                           "payment demands and their non-response",
            "transaction": "receipt, invoice, or order confirmation",
            "defect": "expert opinion or photos documenting the defect and "
                      "its timing",
            "notice": "the written notice itself and proof of delivery",
            "damage": "repair bills, valuation, or photos of the damage",
            "causation": "evidence linking the breach to the damage",
        }
        return hints.get(element_id, "admissible evidence of the element")


class Presumption:
    """A codified or doctrinal presumption, applied only with its basis.

    v0.2.0 registers presumptions declaratively; automatic application
    requires the presumption's statutory text in the corpus."""
    def __init__(self, name: str, basis: str, shifts_burden_to: str,
                 applies: bool = False, note: str = ""):
        self.name = name
        self.basis = basis
        self.shifts_burden_to = shifts_burden_to
        self.applies = applies
        self.note = note

    def as_dict(self) -> dict:
        return {"name": self.name, "basis": self.basis,
                "shifts_burden_to": self.shifts_burden_to,
                "applies": self.applies, "note": self.note}


KNOWN_PRESUMPTIONS = [
    Presumption(
        name="regularity of a dated signed document",
        basis="doctrinal (evidentiary presumptions of regularity; case law)",
        shifts_burden_to="B",
        note="applies when an original signed document by the opponent is "
             "submitted; v0.2.0 registers it, automated application "
             "requires the governing evidentiary text in the corpus"),
]
