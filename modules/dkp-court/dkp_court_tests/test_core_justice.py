# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Deterministic kernel tests: JUSTICE, AXIOMS, epistemic states, disputes."""
import pytest

from dkp_court.core.axioms import evaluate_axioms
from dkp_court.core.epistemic import (ConfidenceState, ConsistencyState,
                                      EpistemicMetadata, OutputState,
                                      ValidityState, is_operationally_valid)
from dkp_court.core.error import DisputeError, DisputeEvent, JusticeLedger
from dkp_court.core.identity import AttributionBinding, bind_responsibility
from dkp_court.core.impact import (ChannelBounds, ImpactSet, StateReading,
                                   measure_channel)
from dkp_court.core.justice import JusticeError, compute_justice


def make_impact(amount=0.5, reversible=True, bound=1.0):
    iset = ImpactSet()
    iset.add(measure_channel(
        channel="economic_assets",
        s0=StateReading("economic_assets", float(bound)),
        s1=StateReading("economic_assets", float(bound) - amount),
        bounds=ChannelBounds("economic_assets", bound, "test"),
        dt=0.0, reversible=reversible,
        reversibility_rule="monetary loss restorable by payment (assumption)"))
    return iset


def make_resp():
    return {"economic_assets": bind_responsibility(
        "economic_assets",
        [AttributionBinding("economic_assets", "B", 1.0, "chain")])}


class TestAxioms:
    def test_admissible_when_clean(self):
        a = evaluate_axioms()
        assert a.is_admissible()
        assert a.as_dict()["admissible"] is True

    def test_violations_ordered_by_priority(self):
        a = evaluate_axioms(unmeasured_externality=True, life_loss_risk=True,
                            truth_suppression=True)
        vs = [v.axiom for v in a.violations]
        assert vs == ["A1", "A5", "A6"]  # priority ordering (§6)
        assert not a.is_admissible()

    def test_no_scoring_api(self):
        a = evaluate_axioms(life_loss_risk=True)
        assert not hasattr(a, "score")


class TestJustice:
    def test_restitution_proportional_and_capped(self):
        iset = make_impact(0.5)
        resp = {"economic_assets": bind_responsibility("economic_assets", [
            AttributionBinding("economic_assets", "B", 1.0, "c")])}
        cv = compute_justice("A1", iset, resp, evaluate_axioms())
        rest = cv.domain("Restitution")
        assert rest.triggered and rest.state == OutputState.COMPUTED
        assert list(rest.per_subject.keys()) == ["B"]
        # obligation ≤ measurable impact (§6 cap)
        assert float(rest.magnitude) <= 0.5 + 1e-12

    def test_multi_subject_proportional_distribution(self):
        iset = make_impact(0.4)
        resp = {"economic_assets": bind_responsibility("economic_assets", [
            AttributionBinding("economic_assets", "S1", 3.0, "c"),
            AttributionBinding("economic_assets", "S2", 1.0, "c")])}
        cv = compute_justice("A2", iset, resp, evaluate_axioms())
        rest = cv.domain("Restitution")
        s1, s2 = float(rest.per_subject["S1"]), float(rest.per_subject["S2"])
        assert abs(s1 - 0.3) < 1e-9 and abs(s2 - 0.1) < 1e-9  # 3:1 split

    def test_unattributed_channel_restitution_indeterminate(self):
        iset = make_impact(0.5)
        cv = compute_justice("A3", iset, {}, evaluate_axioms())
        assert cv.domain("Restitution").state == OutputState.INDETERMINATE

    def test_all_four_domains_present(self):
        cv = compute_justice("A4", make_impact(), make_resp(),
                             evaluate_axioms())
        assert [d.domain for d in cv.domains] == [
            "Restitution", "Restriction", "Isolation", "Exclusion"]

    def test_irreversible_impact_triggers_isolation_simonly(self):
        cv = compute_justice("A5", make_impact(reversible=False), make_resp(),
                             evaluate_axioms(), simulation_context=True)
        assert cv.domain("Isolation").triggered
        # non-simulation context: coercive domains are NO_OUTPUT (ТЗ §17)
        cv2 = compute_justice("A5b", make_impact(reversible=False), make_resp(),
                              evaluate_axioms(), simulation_context=False)
        assert cv2.domain("Isolation").state == OutputState.NO_OUTPUT

    def test_exclusion_blocked_by_A1(self):
        cv = compute_justice(
            "A6", make_impact(), make_resp(),
            evaluate_axioms(life_loss_risk=True),
            persistent_axiom_violation=True, simulation_context=True)
        assert cv.domain("Exclusion").state == OutputState.NO_OUTPUT
        assert "A1" in (cv.domain("Exclusion").gap_reason or "")

    def test_empty_impact_rejected(self):
        with pytest.raises(JusticeError):
            compute_justice("A7", ImpactSet(), {}, evaluate_axioms())

    def test_full_determinism(self):
        def run():
            cv = compute_justice("A8", make_impact(0.3), make_resp(),
                                 evaluate_axioms())
            return cv.digest()
        assert run() == run() == run()


class TestEpistemic:
    def test_operational_validity(self):
        m = EpistemicMetadata(ValidityState.VALID, ConfidenceState.SUFFICIENT_DATA,
                              ConsistencyState.CONSISTENT, "scope")
        assert is_operationally_valid(m)
        bad = EpistemicMetadata(ValidityState.VALID,
                                ConfidenceState.INSUFFICIENT_DATA,
                                ConsistencyState.CONSISTENT, "scope")
        assert not is_operationally_valid(bad)  # EB §5.x completeness
        noscope = EpistemicMetadata(ValidityState.VALID,
                                    ConfidenceState.SUFFICIENT_DATA,
                                    ConsistencyState.CONSISTENT, "")
        assert not is_operationally_valid(noscope)


class TestDisputeLedger:
    def test_dispute_re_evaluation_no_mutation(self):
        ledger = JusticeLedger()
        original = {"result": 1, "meta": "x"}
        ledger.record("act1", original)
        ev = DisputeEvent("D1", "new_admissible_data", "new bank record")
        rec = ledger.file_dispute("act1", ev,
                                  lambda inputs: {"result": 2, "meta": "y"},
                                  {})
        assert rec.original_output == original  # preserved unchanged
        assert rec.delta == {"result": {"before": 1, "after": 2},
                             "meta": {"before": "x", "after": "y"}}
        assert ledger.latest("act1")["result"] == 2

    def test_invalid_dispute_rejected(self):
        ledger = JusticeLedger()
        ledger.record("a", {"r": 1})
        with pytest.raises(DisputeError):
            ledger.file_dispute("a", DisputeEvent("D", "garbage", ""),
                                lambda x: {}, {})

    def test_dispute_of_unknown_action_rejected(self):
        ledger = JusticeLedger()
        with pytest.raises(DisputeError):
            ledger.file_dispute("nope",
                                DisputeEvent("D", "new_admissible_data", "x"),
                                lambda i: {}, {})

    def test_history_preserved(self):
        ledger = JusticeLedger()
        ledger.record("a", {"v": 1})
        ledger.file_dispute("a", DisputeEvent("D", "new_admissible_data", "n"),
                            lambda i: {"v": 2}, {})
        assert len(ledger.history("a")) == 2
