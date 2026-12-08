# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.legal_il — Legal Court mode, Israel small claims.

v0.2.0 audit (ТЗ-002 §8): article-by-article rework of the implemented
rules with verified normative citations, calendar-based limitation
computation (no day-count division heuristics), semantic element
evaluation (no keyword matching), burden-of-proof allocation and the
verifiable damages computation.

Normative basis (corpus doc IL-LAW-2000140 — original Reshumot text of
חוק בתי המשפט [נוסח משולב], התשמ"ד-1984; limit values per
data/corpus/verified/il_facts.json):

  s.59  the Minister designates small claims courts;
  s.60(a) jurisdiction: civil claim by an individual; amount not above the
        ordered sum (39,900 ILS from 2025-12-22 per the order series under
        s.60(c)); or an order to replace/repair a consumer product or
        cancel a transaction up to that sum; counterclaims within the
        limit; EXCLUDED: claims on rights that were assigned or
        transferred to the claimant (unless in another court's exclusive
        jurisdiction), and claims within another court's exclusive
        jurisdiction;
  s.60(b) the court may refuse/transfer when unsuitable, or the claimant
        filed more than five claims that year in that court;
  s.61  the right to sue elsewhere is preserved;
  s.62(a) evidentiary flexibility;
  s.62(b) not bound by other courts' procedure — just and speedy;
  s.63  attorney representation only with court leave;
  s.64  appeal to the District Court only with leave;
  s.65  arbitration by the judge with the parties' consent;
  s.67  venue (territorial jurisdiction) per regulations.

Limitation: חוק ההתיישנות, התשי"ח-1958 s.5(1): non-land claims prescribe
seven years after the cause of action accrued.  Computed by calendar
anniversaries (below), with Feb 29 handled per the last-day-of-month rule;
suspension provisions are NOT auto-evaluated — when the case data cannot
exclude suspension, the outcome carries an explicit caveat (§8).
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import List, Optional, Tuple

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..case.semantic import SemanticAssertion, parse_case_assertions
from ..core.epistemic import OutputState
from ..jurisdictions.israel.provider import IsraelProvider
from .burden import BurdenOfProofEngine, ClaimProof, ElementProof, ElementState
from .damages import AwardComputation, DamagesEngine, Money


# ---------------------------------------------------------------------------
# calendar computation (§8: no /365.25 heuristics)
# ---------------------------------------------------------------------------

def add_calendar_years(d: date, years: int) -> date:
    """Anniversary date; Feb 29 -> Feb 28 of the target year (last day of
    month rule)."""
    try:
        return d.replace(year=d.year + years)
    except ValueError:  # Feb 29 in a non-leap target year
        last = calendar.monthrange(d.year + years, d.month)[1]
        return date(d.year + years, d.month, last)


def limitation_expired(accrual: date, filing: date, years: int = 7) -> Tuple[bool, date]:
    """Limitation period runs to the calendar anniversary of accrual."""
    expiry = add_calendar_years(accrual, years)
    return filing > expiry, expiry


@dataclass
class LegalCourtVerdict:
    verdict: str                     # grant | grant_partial | dismiss | indeterminate
    state: OutputState
    awarded_amount: Optional[float]
    claimed_amount: float
    reason: str
    established_facts: List[str]
    applicable_norms: List[dict]
    rejected_evidence: List[str]
    reasoning_steps: List[str]
    uncertainty: dict
    elements: List[ElementProof]
    citations_verified: bool = True
    claim_proof: Optional[ClaimProof] = None
    award_computation: Optional[AwardComputation] = None
    eligibility: Optional[dict] = None
    limitation_note: str = ""

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict, "state": self.state.value,
            "awarded_amount": self.awarded_amount,
            "claimed_amount": self.claimed_amount, "reason": self.reason,
            "established_facts": self.established_facts,
            "applicable_norms": self.applicable_norms,
            "rejected_evidence": self.rejected_evidence,
            "reasoning_steps": self.reasoning_steps,
            "uncertainty": self.uncertainty,
            "elements": [e.as_dict() for e in self.elements],
            "claim_proof": self.claim_proof.as_dict() if self.claim_proof else None,
            "award_computation": self.award_computation.as_dict()
            if self.award_computation else None,
            "eligibility": self.eligibility,
            "limitation_note": self.limitation_note,
        }


class IsraelSmallClaimsEngine:
    """Rules engine for IL small claims (v0.2.0 audited pipeline)."""

    def __init__(self, provider: Optional[IsraelProvider] = None):
        self.provider = provider or IsraelProvider()
        self.burden = BurdenOfProofEngine(self.provider)
        self.damages = DamagesEngine(self.burden)

    # ---------------------------------------------------------------- evaluate

    def evaluate(self, case: Case, evidence: EvidenceGraph,
                 filing_date: str, claimant_claims_this_year: int = 0,
                 principal_claim: Optional[dict] = None,
                 assertions: Optional[List[SemanticAssertion]] = None) -> LegalCourtVerdict:
        claims = case.claims
        if not claims:
            return self._no_claims()
        main = principal_claim or self._principal_claim(case)
        steps: List[str] = []

        # ---- 1. competence (s.59-60) ------------------------------------
        elig = self.provider.small_claims_eligibility(
            main, filing_date, claimant_claims_this_year)
        steps.append(f"competence: eligible={elig['eligible']} "
                     f"({elig['legal_basis']})")
        if not elig["eligible"]:
            return self._ineligible(steps, case, main, elig)

        # ---- 2. limitation (calendar computation) -----------------------
        accrual = self._accrual_date(case)
        limitation = self.provider.limitation("main", accrual or filing_date)
        barred = False
        limit_note = ""
        if accrual:
            d1 = date.fromisoformat(accrual)
            d2 = date.fromisoformat(filing_date)
            barred, expiry = limitation_expired(d1, d2, int(limitation.years))
            steps.append(
                f"limitation: accrual {d1.isoformat()}, expiry "
                f"{expiry.isoformat()} (calendar anniversary; "
                f"{limitation.legal_basis})")
            if barred:
                limit_note = (
                    "suspension/acknowledgment circumstances of the "
                    "Limitation Law are not auto-evaluated; the court may "
                    "hear the claim if a suspension ground is established")
                return self._time_barred(steps, case, main, limitation,
                                          expiry, limit_note)
            if add_calendar_years(d1, int(limitation.years) - 1) <= d2:
                limit_note = ("filed in the final year of the limitation "
                              "period; verify suspension facts (§8 discipline)")

        # ---- 3. cause of action elements (semantic engine) ----------------
        action_id = main.get("cause_of_action") or self._infer_action(claims)
        coa = next((c for c in self.provider.causes_of_action()
                    if c.action_id == action_id), None)
        if assertions is None:
            assertions = [a for p in parse_case_assertions(case)
                          for a in p.assertions]
        proof: Optional[ClaimProof] = None
        findings: List[ElementProof] = []
        if coa:
            claim_obj = next((c for c in claims if c.party == "A"), claims[0])
            proof = self.burden.evaluate_claim(
                case, evidence, coa, assertions=assertions, claim=claim_obj)
            findings = proof.elements
            steps.append(f"elements of {coa.action_id}: " + ", ".join(
                f"{e.element_id}={e.state}" for e in findings))

        # ---- 4. venue advisory (s.67) ------------------------------------
        venue_note = self._venue_check(case, steps)

        # ---- 5. verdict mapping ------------------------------------------
        rejected = [it.evidence_id for it in
                    (evidence.items[k] for k in sorted(evidence.items))
                    if it.admissibility == "INADMISSIBLE"]
        computation = None
        if proof is None:
            verdict, state = "indeterminate", OutputState.INDETERMINATE
            reason = "no matching cause of action for the claim kind"
            award = None
        elif proof.refuted:
            verdict, state = "dismiss", OutputState.COMPUTED
            reason = ("an essential element is REFUTED by admissible "
                      "evidence (the opposite fact is established)")
            award = 0.0
        elif proof.claim_established:
            computation = self.damages.compute(
                case, evidence, proof, legal_basis_lookup=self._norm_lookup(coa))
            for s in computation.steps:
                steps.append(f"award: {s}")
            award = float(computation.awarded.value)
            claimed = computation.claimed_total.value
            if computation.blocked_reasons and award == 0:
                verdict, state = "dismiss", OutputState.COMPUTED
                reason = ("liability established but no damage item was "
                          "substantiated by linked established statements "
                          "and admissible evidence")
            elif award >= claimed - Decimal("0.005") and claimed > 0:
                verdict, state = "grant", OutputState.COMPUTED
                reason = ("all elements established to the applicable "
                          "standard and the substantiated damages equal the "
                          "claim; full award with verifiable computation")
            elif award > 0:
                verdict, state = "grant_partial", OutputState.COMPUTED
                reason = ("all elements established; the substantiated "
                          "damages are lower than claimed — partial award "
                          "with verifiable computation")
            else:
                verdict, state = "dismiss", OutputState.COMPUTED
                reason = ("elements established but no substantiated damage")
        else:
            verdict, state = "indeterminate", OutputState.INDETERMINATE
            award = None
            unproven = [e.element_id for e in proof.elements
                        if e.state != ElementState.ESTABLISHED]
            reason = ("essential elements are not proven to the applicable "
                      f"standard ({unproven}); the outcome turns on "
                      "credibility/discretion findings outside the "
                      "deterministic engine — see the simulation layer "
                      "(discretion is modelled, not forbidden)")
        steps.append(f"verdict mapping: {verdict}")

        norms = self._norms(coa, findings)
        return LegalCourtVerdict(
            verdict=verdict, state=state, awarded_amount=award,
            claimed_amount=float(sum((c.amount or 0) for c in claims
                                      if c.party == "A")),
            reason=reason,
            established_facts=[s.statement_id for s in case.established_facts()],
            applicable_norms=norms, rejected_evidence=rejected,
            reasoning_steps=steps,
            uncertainty=self._uncertainty(verdict, award, findings, venue_note,
                                          limit_note),
            elements=findings, citations_verified=True,
            claim_proof=proof, award_computation=computation,
            eligibility=elig, limitation_note=limit_note)

    # ---------------------------------------------------------------- helpers

    def _principal_claim(self, case: Case) -> dict:
        claims = case.claims
        claimant = case.parties.get("A")
        return {
            "amount": max((c.amount or 0) for c in claims),
            "claimant_kind": claimant.kind if claimant else "individual",
            "kind": claims[0].kind,
            "exclusive_jurisdiction": False,
            "assigned_right": getattr(claims[0], "assigned_right", False),
        }

    def _no_claims(self) -> LegalCourtVerdict:
        return LegalCourtVerdict(
            verdict="indeterminate", state=OutputState.INDETERMINATE,
            awarded_amount=None, claimed_amount=0.0,
            reason="no claims formed",
            established_facts=[], applicable_norms=[], rejected_evidence=[],
            reasoning_steps=["case has no claims"],
            uncertainty={"kind": "structurally_incomplete"}, elements=[])

    def _ineligible(self, steps, case, main, elig) -> LegalCourtVerdict:
        return LegalCourtVerdict(
            verdict="indeterminate", state=OutputState.INDETERMINATE,
            awarded_amount=None,
            claimed_amount=float(main.get("amount") or 0),
            reason="claim not eligible for the small claims forum: "
                   + "; ".join(f"{k}={v}" for k, v in elig["checks"].items()
                               if not v)
                   + f". {elig['consequence_if_ineligible']}",
            established_facts=[s.statement_id for s in case.established_facts()],
            applicable_norms=[{"doc_uid": "IL-LAW-2000140", "article": "60",
                               "note": "small claims jurisdiction; assigned-"
                                       "right and exclusive-jurisdiction "
                                       "exclusions"}],
            rejected_evidence=[], reasoning_steps=steps,
            uncertainty={"kind": "procedural",
                         "note": "proceed in the ordinary Magistrates Court "
                                 "track; outside the simulated forum"},
            elements=[], eligibility=elig)

    def _time_barred(self, steps, case, main, limitation, expiry,
                     note) -> LegalCourtVerdict:
        return LegalCourtVerdict(
            verdict="dismiss", state=OutputState.COMPUTED,
            awarded_amount=0.0,
            claimed_amount=float(main.get("amount") or 0),
            reason=(f"claim time-barred: filed after the calendar "
                    f"anniversary {expiry.isoformat()} of the accrual date "
                    f"({limitation.years} years, {limitation.legal_basis})"),
            established_facts=[s.statement_id for s in case.established_facts()],
            applicable_norms=[{"doc_uid": "IL-LAW-LIMITATION-1958",
                              "article": "5(1)",
                              "note": "seven-year limitation, non-land "
                                      "claims; register-level citation"}],
            rejected_evidence=[], reasoning_steps=steps,
            uncertainty={"kind": "limitation_suspension",
                         "note": note or limitation.notes},
            elements=[], limitation_note=note)

    def _accrual_date(self, case: Case) -> Optional[str]:
        dates = [e.date for e in case.timeline if e.channel == "facts"]
        return min(dates) if dates else None

    def _infer_action(self, claims) -> str:
        kinds = {c.kind for c in claims}
        if kinds & {"refund", "replace_or_repair_product", "cancel_transaction"}:
            return "refund_defective_goods"
        if kinds & {"payment_of_debt", "unpaid_services"}:
            return "unpaid_services"
        if kinds & {"damages"}:
            return "property_damage"
        return "unpaid_services"

    def _venue_check(self, case: Case, steps: List[str]) -> str:
        """s.67 venue: territorial jurisdiction per regulations.  Advisory
        only (waivable by the respondent); the engine does not treat venue
        as competence."""
        has_venue_facts = any(
            e.channel == "facts" and any(
                k in e.description.lower() for k in
                ("residence", "מגורים", "местожительство", "business",
                 "עסק", "адрес", "occurred", "התרחש", "תל אביב", "jerusalem",
                 "haifa", "be'er sheva", "beer sheva"))
            for e in case.timeline)
        if not has_venue_facts:
            steps.append("venue: no territorial facts stated (s.67 advisory: "
                         "venue is the respondent's residence/place of "
                         "business or the place the cause of action arose; "
                         "waivable, not competence)")
            return ("venue facts not stated; territorial jurisdiction "
                    "advisory (s.67)")
        steps.append("venue: territorial facts stated; venue check passes "
                     "as advisory")
        return ""

    def _norm_lookup(self, coa):
        def lookup(dmg):
            if coa is None:
                return [{"note": "no cause of action matched"}]
            return [{"doc_uid": el["doc_uid"], "article": el["article"],
                     "note": f"element {el['id']} of {coa.action_id}"}
                    for el in coa.elements]
        return lookup

    def _norms(self, coa, findings) -> List[dict]:
        norms = [
            {"doc_uid": "IL-LAW-2000140", "article": "60",
             "note": "small claims jurisdiction incl. assigned-right and "
                     "exclusive-jurisdiction exclusions"},
            {"doc_uid": "IL-LAW-2000140", "article": "62",
             "note": "evidentiary flexibility of the small claims forum"},
            {"doc_uid": "IL-LAW-2000140", "article": "63",
             "note": "representation only with court leave"},
            {"doc_uid": "IL-LAW-2000140", "article": "64",
             "note": "appeal to the District Court only with leave"},
        ]
        if coa:
            for el in coa.elements:
                norms.append({"doc_uid": el["doc_uid"], "article": el["article"],
                              "note": f"element {el['id']} of {coa.action_id}"})
        return norms

    def _uncertainty(self, verdict: str, award: Optional[float],
                     findings: List[ElementProof], venue_note: str,
                     limit_note: str) -> dict:
        unproven = [e.element_id for e in findings
                    if e.state != ElementState.ESTABLISHED]
        return {
            "verdict": verdict,
            "unproven_elements": unproven,
            "venue_note": venue_note or None,
            "limitation_note": limit_note or None,
            "costs_note": ("filing fee 1% of the claim (minimum ~50 ILS) is "
                          "VERIFIED_SECONDARY — verify the current official "
                          "schedule; costs awards are discretionary and are "
                          "not auto-computed in v0.2.0"),
            "note": ("deterministic engine result; credibility/discretion "
                     "questions are quantified ONLY by the simulation "
                     "layer and are NOT probability statements about real "
                     "courts (ТЗ §13)"),
        }
