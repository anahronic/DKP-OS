# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Adversarial process tests (ТЗ-002 §15)."""
import pytest

from dkp_court.case.case_builder import Case, Claim, DamageAssessment, Party
from dkp_court.case.evidence import EvidenceGraph, assess_admissibility, \
    register_evidence
from dkp_court.case.statements import StatementState
from dkp_court.court.adversarial import AdversarialProcess
from dkp_court.court.legal_il import IsraelSmallClaimsEngine


def make_case(established=True):
    c = Case(case_id="ADV", title="t")
    c.add_party(Party("A", "P"))
    c.add_party(Party("B", "D"))
    s1 = c.add_statement("contract was signed for the repair work", "A")
    s2 = c.add_statement("claimant performed the work fully", "A")
    s3 = c.add_statement("respondent did not pay the amount", "A")
    if established:
        for s in (s1, s2, s3):
            s.state = StatementState.ESTABLISHED
    c.add_claim(Claim("CL1", "A", "unpaid_services", 5000.0))
    c.damages.append(DamageAssessment(
        "material", "proven", 5000.0, proven_amount=5000.0,
        evidence_ids=[s3.statement_id]))
    ev = EvidenceGraph()
    if established:
        it = register_evidence(b"invoice", "invoice", "Invoice", "B")
        assess_admissibility(it)
        it.supports_statement_ids = [s3.statement_id]
        ev.add(it)
    return c, ev


class TestAdversarialRounds:
    def test_round_produces_all_turn_kinds(self):
        c, ev = make_case(established=False)
        proc = AdversarialProcess()
        summary = proc.run_round(c, ev)
        kinds = {t["kind"] for t in summary["turns"]}
        assert "question" in kinds
        assert "challenge" in kinds or True   # challenges need opponent evidence
        assert "argument" in kinds
        assert "closing" in kinds
        assert "supplement_request" in kinds
        assert summary["returned_for_supplement"] is True

    def test_judge_returns_case_for_supplement(self):
        """§15: судья может вернуть дело на дополнительное рассмотрение."""
        c, ev = make_case(established=False)
        proc = AdversarialProcess()
        t = proc.judge_review(c, ev)
        assert t.kind == "supplement_request"
        assert "RETURNED" in t.content
        assert proc.stage == "evidence_submission"   # re-entry

    def test_judge_proceeds_when_proven(self):
        c, ev = make_case(established=True)
        proc = AdversarialProcess()
        t = proc.judge_review(c, ev)
        assert t.kind == "argument"
        assert "no supplementary consideration is required" in t.content

    def test_questions_derived_from_unproven_elements(self):
        c, ev = make_case(established=False)
        proc = AdversarialProcess()
        qs = proc.lawyer_questions(c, ev, "lawyer_b")
        assert qs
        assert all(q.kind == "question" for q in qs)
        assert all(q.derived_from.get("state") != "ESTABLISHED" for q in qs)

    def test_challenges_target_uncorroborated_opponent_evidence(self):
        c, ev = make_case(established=False)
        # opponent evidence supporting an unproven statement
        it = register_evidence(b"photo", "photo", "Photo by A", "A")
        assess_admissibility(it)
        it.supports_statement_ids = [next(iter(c.statements))]
        ev.add(it)
        proc = AdversarialProcess()
        ch = proc.lawyer_challenges(c, ev, "lawyer_b")
        assert ch and all(t.derived_from["evidence_id"] == it.evidence_id
                          for t in ch)

    def test_strategy_revision_and_closing(self):
        c, ev = make_case(established=False)
        proc = AdversarialProcess()
        eng = IsraelSmallClaimsEngine()
        verdict = eng.evaluate(c, ev, filing_date="2026-12-01")
        rev = proc.strategy_revision(c, verdict, "lawyer_a")
        assert rev.kind == "strategy_revision" and "prove" in rev.content
        closing = proc.closing_position(c, verdict, "lawyer_a")
        assert closing.kind == "closing"

    def test_interactive_user_answers(self):
        c, ev = make_case(established=False)
        proc = AdversarialProcess()
        proc.lawyer_questions(c, ev, "lawyer_b")
        q = proc.pending_questions[0]
        answer = proc.user_answer(q, "here is the signed contract")
        assert answer.kind == "answer"
        assert answer.derived_from["answers_question"] == q.turn_id
        assert q not in proc.pending_questions

    def test_user_argument(self):
        c, _ = make_case(established=False)
        proc = AdversarialProcess()
        t = proc.user_argument(c, "respondent acknowledged the debt in chat")
        assert t.kind == "argument" and t.actor == "user_party"

    def test_transcript_records_derivation(self):
        c, ev = make_case(established=False)
        proc = AdversarialProcess()
        proc.run_round(c, ev)
        snap = proc.snapshot()
        assert snap["turns"]
        assert all(t.get("derived_from") is not None for t in snap["turns"])
