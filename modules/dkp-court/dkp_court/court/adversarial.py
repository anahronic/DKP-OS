# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.adversarial — real adversarial process (ТЗ-002 §15).

Develops the FSM into a genuine adversarial simulation:

  * AI lawyers ask questions, form strategies, present evidence, CHALLENGE
    the opponent's evidence, answer the opponent's arguments, revise their
    strategy and deliver a closing position;
  * the AI judge may request missing information and RETURN the case for
    supplementary consideration (an explicit stage re-entry, journaled);
  * interactive mode: the user acts as a party (answers questions, presents
    evidence, argues) — the process pauses at defined entry points and
    consumes the user's turns.

Nothing here is a pre-written monologue: every turn is derived from the
CURRENT case state (burden-of-proof results, evidence graph, semantic
assertions), and the transcript records the derivation.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..case.semantic import parse_case_assertions
from .burden import BurdenOfProofEngine, ElementProof, ElementState
from .legal_il import IsraelSmallClaimsEngine
from .strategy import Strategy, default_strategy_set


@dataclass
class Turn:
    turn_id: str
    actor: str                # lawyer_a | lawyer_b | judge | user_a | user_b
    kind: str                 # question | challenge | argument | answer |
                              # strategy_revision | closing | supplement_request |
                              # stage_return | evidence_presentation
    stage: str
    content: str
    derived_from: Dict = field(default_factory=dict)   # derivation trail
    ts: float = field(default_factory=time.time)

    def as_dict(self) -> dict:
        return {"turn_id": self.turn_id, "actor": self.actor, "kind": self.kind,
                "stage": self.stage, "content": self.content,
                "derived_from": self.derived_from, "ts": self.ts}


class AdversarialProcess:
    """Round-based adversarial development of a case."""

    #: stages the judge may return the case to (supplementary consideration)
    RETURN_STAGES = ("evidence_submission", "clarifications", "arguments")

    def __init__(self, engine: Optional[IsraelSmallClaimsEngine] = None,
                 burden: Optional[BurdenOfProofEngine] = None):
        self.engine = engine or IsraelSmallClaimsEngine()
        self.burden = burden or self.engine.burden
        self.transcript: List[Turn] = []
        self.pending_questions: List[Turn] = []
        self.supplement_requests: List[Turn] = []
        self.stage = "evidence_submission"

    # ---------------------------------------------------------------- state

    def _evaluate(self, case: Case, evidence: EvidenceGraph):
        """Evaluate the current state of proof (derivation source for turns)."""
        main = {
            "amount": max((c.amount or 0) for c in case.claims) if case.claims else 0,
            "claimant_kind": (case.parties.get("A").kind
                              if case.parties.get("A") else "individual"),
            "kind": case.claims[0].kind if case.claims else "unpaid_services",
            "exclusive_jurisdiction": False,
        }
        return self.engine.evaluate(case, evidence,
                                   filing_date=time.strftime("%Y-%m-%d"),
                                   principal_claim=main)

    # ------------------------------------------------------------ lawyer turns

    def lawyer_questions(self, case: Case, evidence: EvidenceGraph,
                        side: str) -> List[Turn]:
        """Questions derived from the opponent's unproven elements."""
        verdict = self._evaluate(case, evidence)
        # the lawyer asks about the elements the OPPONENT must prove
        opponent_burden = "A" if side == "lawyer_b" else "B"
        out = []
        for ep in verdict.elements:
            if ep.burden_on != opponent_burden:
                continue
            if ep.state != ElementState.ESTABLISHED:
                q = Turn(
                    turn_id=f"T-{uuid.uuid4().hex[:8]}",
                    actor=f"lawyer_{side[-1].lower()}",
                    kind="question", stage=self.stage,
                    content=(f"The {side[-1].lower() == 'a' and 'claimant' or 'respondent'} "
                             f"must prove '{ep.element_id}' "
                             f"({ep.description[:60]}…). What substantiates it? "
                             f"Missing: {ep.what_is_missing or 'evidence'}"),
                    derived_from={"element_id": ep.element_id,
                                  "state": ep.state,
                                  "burden_on": ep.burden_on})
                out.append(q)
                self.transcript.append(q)
        self.pending_questions.extend(out)
        return out

    def lawyer_challenges(self, case: Case, evidence: EvidenceGraph,
                          side: str) -> List[Turn]:
        """Challenges to the opponent's evidence: every opponent item that
        supports an UNPROVEN element without independent corroboration."""
        opponent = "B" if side == "lawyer_a" else "A"
        out = []
        for it in sorted(evidence.items.values(), key=lambda i: i.evidence_id):
            if it.submitted_by != opponent:
                continue
            supported = [sid for sid in it.supports_statement_ids
                         if sid in case.statements]
            weak = [sid for sid in supported
                    if evidence.independent_corroboration(
                        sid, case.statements[sid].party) < 2]
            if weak:
                t = Turn(
                    turn_id=f"T-{uuid.uuid4().hex[:8]}",
                    actor=f"lawyer_{side[-1].lower()}",
                    kind="challenge", stage=self.stage,
                    content=(f"Evidence {it.evidence_id} ('{it.title[:40]}') "
                             f"supports statements {weak} without independent "
                             f"corroboration{'; synthetic-content flag present' if it.synthetic_flag else ''}. "
                             f"We contest its weight."),
                    derived_from={"evidence_id": it.evidence_id,
                                  "weak_statements": weak,
                                  "synthetic_flag": bool(it.synthetic_flag)})
                out.append(t)
                self.transcript.append(t)
        return out

    def lawyer_arguments(self, case: Case, evidence: EvidenceGraph,
                          side: str) -> List[Turn]:
        """Arguments on the elements: supports what is established, attacks
        what is unproven."""
        verdict = self._evaluate(case, evidence)
        out = []
        for ep in verdict.elements:
            if ep.state == ElementState.ESTABLISHED:
                content = (f"'{ep.element_id}' is established with admissible "
                           f"evidence {ep.supporting_evidence or '—'}")
            elif ep.state == ElementState.REFUTED:
                content = (f"'{ep.element_id}' is refuted: the opposite is "
                           f"established")
            else:
                content = (f"'{ep.element_id}' remains unproven: the "
                           f"{ep.burden_on} party did not tip the balance")
            t = Turn(
                turn_id=f"T-{uuid.uuid4().hex[:8]}",
                actor=f"lawyer_{side[-1].lower()}",
                kind="argument", stage="arguments", content=content,
                derived_from={"element_id": ep.element_id,
                              "state": ep.state})
            out.append(t)
            self.transcript.append(t)
        return out

    def strategy_revision(self, case: Case, verdict, side: str) -> Turn:
        """Revise the strategy after seeing the opponent's evidence."""
        unproven = [e.element_id for e in verdict.elements
                    if e.state != ElementState.ESTABLISHED]
        if unproven:
            advice = (f"Strategy revision: prove {unproven[0]} first "
                      f"({next((e.what_is_missing for e in verdict.elements if e.element_id == unproven[0]), '')}) "
                      "or consider a partial-claim strategy")
        else:
            advice = ("Strategy revision: all elements established — maintain "
                     "the full claim; prepare for credibility challenges only")
        t = Turn(
            turn_id=f"T-{uuid.uuid4().hex[:8]}",
            actor=f"lawyer_{side[-1].lower()}",
            kind="strategy_revision", stage="arguments", content=advice,
            derived_from={"unproven": unproven})
        self.transcript.append(t)
        return t

    def closing_position(self, case: Case, verdict, side: str) -> Turn:
        unproven = [e.element_id for e in verdict.elements
                    if e.state != ElementState.ESTABLISHED]
        content = (f"Closing: the {'claim' if side == 'lawyer_a' else 'defence'} "
                   f"rests on the established elements; "
                   + (f"'{unproven}' remain unproven and cannot be relied upon"
                      if unproven else "all elements stand"))
        t = Turn(
            turn_id=f"T-{uuid.uuid4().hex[:8]}",
            actor=f"lawyer_{side[-1].lower()}",
            kind="closing", stage="closing", content=content,
            derived_from={"unproven": unproven,
                          "verdict_state": verdict.verdict})
        self.transcript.append(t)
        return t

    # ------------------------------------------------------------ judge turns

    def judge_review(self, case: Case, evidence: EvidenceGraph) -> Turn:
        """The judge reviews the state of proof: requests missing
        information and may RETURN the case for supplementary consideration
        when essential elements are unproven (§15)."""
        verdict = self._evaluate(case, evidence)
        missing = [{"element_id": e.element_id,
                    "what_is_missing": e.what_is_missing}
                   for e in verdict.elements
                   if e.state != ElementState.ESTABLISHED]
        if missing:
            request = ("; ".join(
                f"{m['element_id']} — {m['what_is_missing']}"
                for m in missing))
            t = Turn(
                turn_id=f"T-{uuid.uuid4().hex[:8]}",
                actor="judge", kind="supplement_request",
                stage=self.stage,
                content=(f"The court requires supplementary evidence on: "
                         f"{request}. The case is RETURNED for supplementary "
                         f"consideration (stage: evidence_submission)."),
                derived_from={"missing": missing,
                              "return_stage": "evidence_submission"})
            self.supplement_requests.append(t)
            self.transcript.append(t)
            self.stage = "evidence_submission"
            return t
        t = Turn(
            turn_id=f"T-{uuid.uuid4().hex[:8]}",
            actor="judge", kind="argument", stage="fact_finding",
            content=("The state of proof allows the determination to proceed; "
                     "no supplementary consideration is required"),
            derived_from={"missing": []})
        self.transcript.append(t)
        return t

    # ------------------------------------------------------- user party turns

    def user_answer(self, question: Turn, answer: str,
                    user_side: str = "user_party") -> Turn:
        """Interactive mode: the user answers a pending question."""
        if question not in self.pending_questions:
            raise ValueError("question is not pending")
        t = Turn(
            turn_id=f"T-{uuid.uuid4().hex[:8]}",
            actor=user_side, kind="answer", stage=self.stage,
            content=answer[:2000],
            derived_from={"answers_question": question.turn_id})
        self.transcript.append(t)
        self.pending_questions.remove(question)
        return t

    def user_argument(self, case: Case, text: str) -> Turn:
        t = Turn(
            turn_id=f"T-{uuid.uuid4().hex[:8]}",
            actor="user_party", kind="argument", stage="arguments",
            content=text[:2000],
            derived_from={"case_id": case.case_id})
        self.transcript.append(t)
        return t

    # ---------------------------------------------------------------- run

    def run_round(self, case: Case, evidence: EvidenceGraph) -> dict:
        """One full adversarial round: lawyers question and challenge,
        argue, the judge reviews.  Returns the round summary."""
        start = len(self.transcript)
        self.lawyer_questions(case, evidence, "lawyer_a")
        self.lawyer_questions(case, evidence, "lawyer_b")
        self.lawyer_challenges(case, evidence, "lawyer_a")
        self.lawyer_challenges(case, evidence, "lawyer_b")
        verdict = self._evaluate(case, evidence)
        self.lawyer_arguments(case, evidence, "lawyer_a")
        self.lawyer_arguments(case, evidence, "lawyer_b")
        self.strategy_revision(case, verdict, "lawyer_a")
        self.closing_position(case, verdict, "lawyer_a")
        self.closing_position(case, verdict, "lawyer_b")
        self.judge_review(case, evidence)
        return {
            "turns": [t.as_dict() for t in self.transcript[start:]],
            "pending_questions": [t.as_dict() for t in self.pending_questions],
            "stage": self.stage,
            "returned_for_supplement": bool(self.supplement_requests),
        }

    def snapshot(self) -> dict:
        return {
            "stage": self.stage,
            "turns": [t.as_dict() for t in self.transcript],
            "pending_questions": [t.as_dict() for t in self.pending_questions],
            "supplement_requests": [t.as_dict()
                                    for t in self.supplement_requests],
        }
