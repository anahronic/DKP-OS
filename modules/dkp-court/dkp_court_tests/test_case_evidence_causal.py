# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Case, evidence, causal engine tests (ТЗ §9, §10, §18)."""
import pytest

from dkp_court.core.detmath import D, Interval
from dkp_court.case.case_builder import Case, Claim, DamageAssessment, Party
from dkp_court.case.causal import (CausalEngine, CausalError, CausalHypothesis,
                                   CausalLinkType)
from dkp_court.case.evidence import (Admissibility, EvidenceGraph,
                                     OracleStatus, assess_admissibility,
                                     register_evidence)
from dkp_court.case.statements import (InvalidTransition, Statement,
                                       StatementState, evaluate)


class TestStatements:
    def test_all_eight_states_exist(self):
        assert len(StatementState) == 8

    def test_assertion_never_auto_established(self):
        st = Statement("S1", "the defendant owes me money", "A")
        assert evaluate(st, corroboration=0, contradiction=0,
                        admissible=True) == StatementState.ASSERTED
        # single corroboration is not enough
        assert evaluate(st, 1, 0, True) == StatementState.ASSERTED

    def test_admission_then_corroboration_establishes(self):
        st = Statement("S1", "x", "A")
        assert evaluate(st, 0, 0, True, admitted_by_opponent=True) == \
            StatementState.ADMITTED
        st.state = StatementState.ADMITTED
        assert evaluate(st, 2, 0, True) == StatementState.ESTABLISHED

    def test_contradiction(self):
        st = Statement("S1", "x", "A")
        assert evaluate(st, 0, 1, True) == StatementState.CONTRADICTED

    def test_inadmissible(self):
        st = Statement("S1", "x", "A")
        assert evaluate(st, 5, 0, False) == StatementState.INADMISSIBLE

    def test_transition_machine(self):
        st = Statement("S1", "x", "A")
        st.transition(StatementState.DISPUTED, "r")
        st.transition(StatementState.CORROBORATED, "r")
        st.transition(StatementState.ESTABLISHED, "r")
        with pytest.raises(InvalidTransition):
            st.transition(StatementState.ASSERTED, "cannot go back")


class TestCaseModel:
    def make_case(self):
        c = Case(case_id="C1", title="t")
        c.add_party(Party("A", "Plaintiff"))
        c.add_party(Party("B", "Defendant"))
        c.add_statement("החוזה נחתם", "A")
        c.add_statement("העבודה בוצעה", "A")
        c.add_statement("התשלום לא בוצע", "A")
        c.add_event("2026-05-01", "work started")
        c.add_event("2026-05-15", "work finished")
        c.add_claim(Claim(claim_id="CL1", party="A", kind="unpaid_services",
                          amount=6000.0))
        return c

    def test_views_separate_fact_classes(self):
        c = self.make_case()
        assert len(c.unknowns()) == 0
        for st in c.statements.values():
            st.state = StatementState.ESTABLISHED
        assert len(c.established_facts()) == 3
        c.statements[next(iter(c.statements))].state = StatementState.DISPUTED
        assert len(c.disputed_facts()) == 1

    def test_timeline_sorted(self):
        c = self.make_case()
        dates = [e.date for e in c.timeline]
        assert dates == sorted(dates)

    def test_evaluate_statement_rules(self):
        c = self.make_case()
        sid = next(iter(c.statements))
        c.evaluate_statement(sid, 0, 0, True, admitted_by_opponent=True)
        assert c.statements[sid].state == StatementState.ADMITTED


class TestEvidence:
    def test_registration_hash_scope(self):
        ev = register_evidence(b"contract text", "contract", "Contract", "A")
        assert len(ev.sha256) == 64
        assert "NOT authenticity" in ev.hash_scope  # ТЗ §10 honesty
        assert ev.oracle_status == OracleStatus.NOT_PTL_VERIFIED

    def test_hash_changes_with_content(self):
        a = register_evidence(b"x", "contract", "A1", "A")
        b = register_evidence(b"y", "contract", "A2", "A")
        assert a.sha256 != b.sha256

    def test_synthetic_flag_never_declares_forged(self):
        ev = register_evidence(b"image-bytes", "photo", "P", "A")
        ev.synthetic_flag = "possible_synthetic"
        assess_admissibility(ev)
        assert ev.authenticity == "UNASSESSED"  # never "forged"
        assert any("flag is an indication" in r for r in ev.reliability_limits)

    def test_bad_kind_rejected(self):
        with pytest.raises(ValueError):
            register_evidence(b"x", "not_a_kind", "T", "A")

    def test_independent_corroboration(self):
        g = EvidenceGraph()
        a = register_evidence(b"a", "contract", "A's contract", "A")
        b = register_evidence(b"b", "correspondence", "B's messages", "B")
        n = register_evidence(b"c", "witness_statement", "neutral witness", "neutral")
        for it in (a, b, n):
            assess_admissibility(it)
            it.supports_statement_ids = ["ST-1"]
            g.add(it)
        assert g.independent_corroboration("ST-1", "A") == 2  # B + neutral
        assert g.independent_corroboration("ST-1", "B") == 2  # A + neutral

    def test_same_party_evidence_not_independent(self):
        g = EvidenceGraph()
        a1 = register_evidence(b"1", "contract", "own1", "A")
        a2 = register_evidence(b"2", "photo", "own2", "A")
        for it in (a1, a2):
            assess_admissibility(it)
            it.supports_statement_ids = ["ST-1"]
            g.add(it)
        assert g.independent_corroboration("ST-1", "A") == 0

    def test_contradiction_graph(self):
        g = EvidenceGraph()
        a = register_evidence(b"a", "photo", "A", "A")
        b = register_evidence(b"b", "photo", "B", "B")
        assess_admissibility(a)
        assess_admissibility(b)   # must be assessed before it can count
        g.add(a)
        g.add(b)
        g.link(a.evidence_id, b.evidence_id, "contradicts")
        assert g.contradictions_of("ST-1") == 0
        b.contradicts_statement_ids = ["ST-1"]
        assert g.contradictions_of("ST-1") == 1

    def test_duplicate_collapses(self):
        g = EvidenceGraph()
        a = register_evidence(b"a", "contract", "A", "A")
        b = register_evidence(b"b", "contract", "dup", "B")
        for it in (a, b):
            assess_admissibility(it)
            it.supports_statement_ids = ["ST-1"]
            g.add(it)
        g.link(b.evidence_id, a.evidence_id, "duplicates")
        assert g.independent_corroboration("ST-1", "A") == 1

    def test_bad_relation_rejected(self):
        g = EvidenceGraph()
        a = register_evidence(b"a", "contract", "A", "A")
        g.add(a)
        with pytest.raises(ValueError):
            g.link(a.evidence_id, a.evidence_id, "friendship")


class TestCausal:
    def make_hypothesis(self):
        h = CausalHypothesis("H1", "water damage from broken pipe")
        h.add_edge("pipe_burst", "water_damage")
        h.add_edge("tenant_negligence", "pipe_burst")
        h.add_edge("old_building", "pipe_burst", CausalLinkType.CORRELATION)
        return h

    def test_dag_enforced(self):
        h = self.make_hypothesis()
        eng = CausalEngine()
        eng.add(h)
        bad = CausalHypothesis("H2", "cycle")
        bad.add_edge("a", "b")
        bad.add_edge("b", "a")
        with pytest.raises(CausalError):
            eng.add(bad)

    def test_established_causes_only_causation_edges(self):
        h = self.make_hypothesis()
        causes = h.established_causes_of("pipe_burst")
        assert causes == ["tenant_negligence"]  # correlation edge excluded

    def test_counterfactual(self):
        eng = CausalEngine()
        eng.add(self.make_hypothesis())
        # blocking the sole causation cause prevents the downstream damage
        assert eng.counterfactual("H1", "tenant_negligence",
                                  "water_damage") is True
        # an independent cause keeps the event alive: not prevented
        h2 = CausalHypothesis("H2", "other")
        h2.add_edge("flood", "water_damage")
        h2.add_edge("pipe_burst", "water_damage")
        h2.add_edge("tenant_negligence", "pipe_burst")
        eng.add(h2)
        assert eng.counterfactual("H2", "flood", "water_damage") is False
        assert eng.counterfactual("H2", "tenant_negligence",
                                  "water_damage") is False
        with pytest.raises(CausalError):
            eng.counterfactual("H2", "nonexistent_event", "water_damage")

    def test_contribution_intervals_normalised(self):
        eng = CausalEngine()
        h = self.make_hypothesis()
        eng.add(h)
        ivs = eng.causal_contribution_intervals("H1", "pipe_burst")
        assert set(ivs) == {"tenant_negligence"}
        # k=1: interval around 1.0 clamped to [0.5, 1.0]
        lo, hi = ivs["tenant_negligence"].lo, ivs["tenant_negligence"].hi
        assert lo == D("0.5") and hi == D(1)
        # k=2: interval around 0.5 with +/-0.25
        h3 = CausalHypothesis("H3", "two causes")
        h3.add_edge("c1", "event")
        h3.add_edge("c2", "event")
        eng.add(h3)
        ivs2 = eng.causal_contribution_intervals("H3", "event")
        assert ivs2["c1"].lo == D("0.25") and ivs2["c1"].hi == D("0.75")

    def test_best_explanation_deterministic(self):
        eng = CausalEngine()
        from dkp_court.core.detmath import Interval, D
        h1 = CausalHypothesis("H1", "a", prior_interval=Interval(D("0.4"), D("0.6")))
        h2 = CausalHypothesis("H2", "b", prior_interval=Interval(D("0.1"), D("0.2")))
        eng.add(h1)
        eng.add(h2)
        assert eng.best_explanation() is h1
        eng2 = CausalEngine()
        eng2.add(h2)
        eng2.add(h1)
        assert eng2.best_explanation() is h1  # order-independent
