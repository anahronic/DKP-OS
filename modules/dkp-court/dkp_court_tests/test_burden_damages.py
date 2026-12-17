# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Burden of Proof + Damages model tests (ТЗ-002 §9, §10)."""
import pytest

from dkp_court.case.case_builder import Case, Claim, DamageAssessment, Party
from dkp_court.case.evidence import (EvidenceGraph, assess_admissibility,
                                     register_evidence)
from dkp_court.case.statements import StatementState
from dkp_court.court.burden import (BurdenOfProofEngine, ElementState,
                                     KNOWN_PRESUMPTIONS)
from dkp_court.court.damages import DamagesEngine, Money
from dkp_court.court.legal_il import IsraelSmallClaimsEngine
from dkp_court.jurisdictions.israel.provider import IsraelProvider


def make_case(amount=5000.0, established=True, extra=None, damages=None):
    c = Case(case_id="B1", title="t")
    c.add_party(Party("A", "P"))
    c.add_party(Party("B", "D"))
    s1 = c.add_statement("contract was signed for the repair work", "A")
    s2 = c.add_statement("claimant performed the work fully", "A")
    s3 = c.add_statement("respondent did not pay the amount", "A")
    if established:
        for s in (s1, s2, s3):
            s.state = StatementState.ESTABLISHED
    if extra:
        for text, state in extra:
            c.add_statement(text, "B").state = StatementState(state)
    c.add_claim(Claim("CL1", "A", "unpaid_services", amount))
    ev = EvidenceGraph()
    if established:
        it = register_evidence(b"invoice 5000", "invoice", "Invoice", "B")
        assess_admissibility(it)
        it.supports_statement_ids = [s3.statement_id]
        ev.add(it)
    for d in (damages or [DamageAssessment(
            "material", "proven damages", amount,
            proven_amount=amount, evidence_ids=[s3.statement_id])]):
        c.damages.append(d)
    return c, ev, s3


class TestMoney:
    def test_exact_arithmetic(self):
        assert str((Money("10.10") + Money("20.05")).value) == "30.15"
        assert str((Money("100.00") - Money("0.01")).value) == "99.99"
        assert str((Money("3.33") * 3).value) == "9.99"

    def test_comparisons(self):
        assert Money("5") < Money("5.01")
        assert Money("5.01") > Money("5")
        assert Money("5") <= Money("5")
        assert Money("5") == Money("5.00")

    def test_agorot_quantisation(self):
        assert str(Money("1.999").value) == "2.00"
        assert str(Money("1.001").value) == "1.00"


class TestBurden:
    def test_allocation_claimant(self):
        eng = BurdenOfProofEngine()
        case, ev, _ = make_case()
        coa = IsraelProvider().causes_of_action()[0]
        proof = eng.evaluate_claim(case, ev, coa)
        assert all(e.burden_on == "A" for e in proof.elements)
        assert proof.elements[0].standard == \
            "balance_of_probabilities (case-law doctrine)"

    def test_established_when_proven(self):
        case, ev, _ = make_case()
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.claim_proof.claim_established is True
        assert all(e.state == ElementState.ESTABLISHED
                   for e in v.claim_proof.elements)

    def test_unproven_when_disputed(self):
        case, ev, _ = make_case(established=False)
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.verdict == "indeterminate"
        for e in v.claim_proof.elements:
            assert e.state == ElementState.UNPROVEN
            assert e.what_is_missing  # guidance what is missing

    def test_refuted_by_contradiction(self):
        case, ev, _ = make_case(
            extra=[("the contract was never signed by the respondent",
                    "ESTABLISHED")])
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.verdict == "dismiss"
        contract = [e for e in v.claim_proof.elements
                    if e.element_id == "contract"][0]
        assert contract.state == ElementState.REFUTED

    def test_counterclaim_element_listed(self):
        case, ev, _ = make_case()
        case.add_claim(Claim("CC1", "B", "damages", 1200.0))
        eng = BurdenOfProofEngine()
        coa = IsraelProvider().causes_of_action()[0]
        proof = eng.evaluate_claim(case, ev, coa)
        cc = [e for e in proof.elements
              if e.element_id.startswith("counterclaim:")]
        assert cc and cc[0].burden_on == "B"

    def test_presumptions_registered_not_auto_applied(self):
        assert KNOWN_PRESUMPTIONS
        assert all(not p.applies for p in KNOWN_PRESUMPTIONS)  # registered only


class TestDamages:
    def test_proven_amount_alone_is_not_proof(self):
        """§10: a filled proven_amount field is NOT substantiation by itself."""
        case, ev, s3 = make_case(established=True)
        # remove the substantiating evidence -> item must not count
        ev2 = EvidenceGraph()
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev2, filing_date="2026-12-01")
        assert v.verdict == "dismiss"
        assert v.award_computation and v.award_computation.blocked_reasons

    def test_verifiable_calculation_steps(self):
        case, ev, _ = make_case(amount=5000.0)
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.verdict in ("grant", "grant_partial")
        assert v.awarded_amount == 5000.0
        steps = v.award_computation.steps
        assert any("claimed total" in s for s in steps)
        assert any("liability gate" in s for s in steps)
        assert any("substantiated total" in s for s in steps)

    def test_partial_performance_offset(self):
        """§10: partial payment by the respondent offsets the award."""
        case, ev, s3 = make_case(amount=6000.0)
        s4 = case.add_statement("respondent paid 2000 shekels of the debt", "A")
        s4.state = StatementState.ESTABLISHED
        it = register_evidence(b"bank transfer 2000", "bank_document",
                               "Bank transfer", "B")
        assess_admissibility(it)
        it.supports_statement_ids = [s4.statement_id]
        ev.add(it)
        case.damages[0].evidence_ids.append(s4.statement_id)
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.verdict in ("grant_partial", "grant")
        assert v.awarded_amount == 4000.0
        ded = [d for d in v.award_computation.deductions
               if d["kind"] == "partial_performance"]
        assert ded and ded[0]["amount"] == "2000.00"

    def test_counterclaim_offset_only_when_established(self):
        """Unlinked counterclaims do NOT offset (§10)."""
        case, ev, s3 = make_case(amount=5000.0)
        case.add_claim(Claim("CC1", "B", "damages", 1000.0,
                             supports_statement_ids=["ST-NOPE"]))
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.awarded_amount == 5000.0  # counterclaim did not offset

    def test_no_double_compensation(self):
        """Identical damage items are deduplicated (§10)."""
        case, ev, s3 = make_case(amount=5000.0)
        case.damages.append(DamageAssessment(
            "material", "proven damages", 5000.0, proven_amount=5000.0,
            evidence_ids=[s3.statement_id]))   # exact duplicate
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.awarded_amount == 5000.0  # counted once

    def test_award_never_exceeds_claim(self):
        case, ev, s3 = make_case(amount=3000.0)
        case.damages[0].amount = 9000.0
        case.damages[0].proven_amount = 9000.0
        eng = IsraelSmallClaimsEngine()
        v = eng.evaluate(case, ev, filing_date="2026-12-01")
        assert v.awarded_amount <= 3000.0

    def test_liability_cap_absence_is_explicit(self):
        """No verified cap norm is loaded -> no silent invented cap."""
        case, ev, _ = make_case(amount=5000.0)
        eng = DamagesEngine()
        coa = IsraelProvider().causes_of_action()[0]
        from dkp_court.court.burden import BurdenOfProofEngine
        proof = BurdenOfProofEngine().evaluate_claim(case, ev, coa)
        comp = eng.compute(case, ev, proof)
        assert not [d for d in comp.deductions if d["kind"] == "liability_cap"]
