# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Validation Program tests (ТЗ-002 §19–21): levels, blind vault,
selective prediction, uncertainty dimensions."""
import pytest

from dkp_court.validation.program import (BlindVault, LEVELS,
                                          ValidationError,
                                          classify_uncertainty,
                                          selective_prediction)

CASE = {
    "case_id": "REAL-001",
    "category": "unpaid_services",
    "facts": ["work performed", "no payment received"],
    "chronology": [{"date": "2026-05-01", "event": "work"}],
    "claims": [{"kind": "unpaid_services", "amount": 5000.0}],
    "evidence_summary": ["invoice", "messages"],
}
DECISION = {"verdict": "grant_partial", "awarded_amount": 3500.0,
            "decision_date": "2026-09-01"}


@pytest.fixture
def vault(tmp_path):
    return BlindVault(str(tmp_path / "blind.db"))


class TestLevels:
    def test_levels_defined(self):
        assert LEVELS[1] == "unit_tests"
        assert LEVELS[6] == "real_dispute_resolution_outcomes"


class TestBlindVault:
    def test_import_and_blinding(self, vault):
        vault.import_case(CASE, level=4, decision=DECISION)
        materials = vault.case_materials("REAL-001")
        # the engine NEVER sees the decision fields
        assert "verdict" not in materials
        assert "decision" not in materials
        assert "awarded_amount" not in materials
        assert materials["facts"] == CASE["facts"]

    def test_reveal_requires_prediction_first(self, vault):
        vault.import_case(CASE, level=4, decision=DECISION)
        with pytest.raises(ValidationError):
            vault.reveal_decision("REAL-001")   # blinding discipline

    def test_prediction_then_reveal(self, vault):
        vault.import_case(CASE, level=4, decision=DECISION)
        vault.record_prediction("REAL-001", {"verdict": "grant"},
                                 {"model": "test"})
        revealed = vault.reveal_decision("REAL-001")
        assert revealed["verdict"] == "grant_partial"
        assert revealed["awarded_amount"] == 3500.0

    def test_decision_not_in_db_plaintext(self, vault, tmp_path):
        vault.import_case(CASE, level=4, decision=DECISION)
        raw = open(str(tmp_path / "blind.db"), "rb").read()
        assert b"grant_partial" not in raw   # encrypted + key-locked

    def test_level4_requires_decision(self, vault):
        with pytest.raises(ValidationError):
            vault.import_case(CASE, level=4, decision=None)

    def test_missing_fields_rejected(self, vault):
        bad = dict(CASE)
        del bad["chronology"]
        with pytest.raises(ValidationError):
            vault.import_case(bad, level=4, decision=DECISION)

    def test_reconstructed_flag_persists(self, vault):
        vault.import_case(CASE, level=4, decision=DECISION,
                          reconstructed_from_decision=True)
        m = vault.case_materials("REAL-001")
        assert m["_reconstructed_from_decision"] is True

    def test_levels_present(self, vault):
        vault.import_case(CASE, level=4, decision=DECISION)
        assert vault.levels_present() == {4: 1}


class TestSelectivePrediction:
    def test_all_predicted(self):
        sp = selective_prediction([("grant", "grant"), ("dismiss", "grant")])
        assert sp.n_predicted == 2 and sp.n_abstained == 0
        assert sp.accuracy == 0.5
        assert sp.prediction_rate == 1.0

    def test_abstention_counted(self):
        sp = selective_prediction([("grant", "grant"), None, None])
        assert sp.n_predicted == 1 and sp.n_abstained == 2
        assert sp.accuracy == 1.0
        assert sp.prediction_rate == pytest.approx(1 / 3)

    def test_all_abstained(self):
        sp = selective_prediction([None, None])
        assert sp.accuracy is None  # no accuracy without predictions
        assert sp.prediction_rate == 0.0

    def test_note_present(self):
        sp = selective_prediction([], [])
        assert "prediction rate" in sp.as_dict()["note"]


class TestUncertaintyDimensions:
    def test_all_sufficient(self):
        r = classify_uncertainty(0.9, True, True, True, True)
        assert r["abstain"] is None
        assert r["dimensions"]["fact_extraction_confidence"] == "SUFFICIENT"

    def test_corpus_blocks(self):
        r = classify_uncertainty(0.9, False, True, True, True)
        assert r["abstain"] == "insufficient corpus coverage"
        assert r["abstention_note"]

    def test_facts_block(self):
        r = classify_uncertainty(None, True, True, True, True)
        assert r["abstain"] == "insufficient fact-extraction confidence"

    def test_empirical_probability_never_claimed(self):
        r = classify_uncertainty(0.9, True, True, True, True)
        assert r["dimensions"]["empirical_outcome_probability"] == \
            "NOT_ESTABLISHED"
