# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Программа юридической валидации в DKP OS (S-25 §8.5): обезличивание, разделение данных, слепая проверка,
сравнение с решениями, оценки юристов, точность и неопределённость, воспроизводимость, смена ключа."""
from __future__ import annotations

import pytest

from dkp_court.privacy.casestore import SecureCaseStore
from dkp_court.validation.study import (DISCLAIMER, VERDICTS, StudyError, ValidationStudy, court_predictor,
                                        identifier_findings)


@pytest.fixture
def study(tmp_path, monkeypatch):
    monkeypatch.delenv("DKP_COURT_MASTER_KEY", raising=False)
    cs = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
    yield ValidationStudy(cs)
    cs.db.close()


def case(cid, level=4, verdict="grant", amount=5000.0, **over):
    c = {"case_id": cid, "level": level, "category": "deposit",
         "facts": f"Арендодатель не вернул залог {amount:.0f} шекелей после окончания аренды ({cid}).",
         "chronology": ["2026-01-01 договор", "2026-03-01 конец аренды"], "claims": ["возврат залога"],
         "evidence_summary": "договор аренды, переписка", "filing_date": "2026-04-01",
         "decision": {"verdict": verdict, "awarded_amount": amount if verdict != "dismiss" else 0,
                      "decision_date": "2026-06-01"}}
    c.update(over)
    return c


class TestImportAndAnonymisation:
    def test_direct_identifiers_refused_without_echoing_values(self, study):
        bad = case("V-1", facts="Истец: ivan@example.com, т.з. 000000018, тел. 052-123-4567")
        with pytest.raises(StudyError) as e:
            study.import_cases({"cases": [bad, case("V-2")]})
        msg = str(e.value)
        assert "не обезличено" in msg and "email" in msg and "israeli_id" in msg and "phone" in msg
        assert "ivan@example.com" not in msg and "000000018" not in msg
        assert study.case_ids() == []                       # набор целиком: при ошибке — ничего

    def test_israeli_id_check_digit_and_card_luhn(self):
        assert {f["kind"] for f in identifier_findings("ид 000000018")} == {"israeli_id"}
        assert identifier_findings("сумма 123456789 шекелей") == []        # 9 цифр без контрольной — не номер
        assert {f["kind"] for f in identifier_findings("карта 4111 1111 1111 1111")} == {"payment_card"}

    def test_levels_4_plus_need_hidden_decision_and_fields_are_checked(self, study):
        with pytest.raises(StudyError, match="нужно решение"):
            study.import_cases({"cases": [case("V-1", decision=None)]})
        with pytest.raises(StudyError, match="verdict"):
            study.import_cases({"cases": [case("V-1", verdict="won")]})
        with pytest.raises(StudyError, match="псевдоним"):
            study.import_cases({"cases": [case("../x")]})
        r = study.import_cases({"cases": [case("V-1"), case("S-1", level=2, decision=None)]})
        assert r == {"imported": 2, "levels": {"2": 1, "4": 1}, "with_decision": 1}

    def test_materials_and_decisions_encrypted_at_rest(self, study, tmp_path):
        study.import_cases({"cases": [case("V-1", facts="Уникальная фраза о залоге 31337")]})
        raw = (tmp_path / "cases.db").read_bytes()
        assert "31337".encode() not in raw and b"grant" not in raw and b"decision_date" not in raw


class TestBlinding:
    def test_engine_path_never_sees_decision(self, study):
        study.import_cases({"cases": [case("V-1")]})
        m = study.materials("V-1")
        assert "decision" not in m and "verdict" not in str(m)
        with pytest.raises(StudyError, match="после записанного прогноза"):
            study.reveal("V-1")

    def test_no_reimport_after_prediction_and_late_predictions_excluded(self, study):
        study.import_cases({"cases": [case("V-1")]})
        study.record_prediction("V-1", {"verdict": "dismiss"}, {"seed": 1})
        with pytest.raises(StudyError, match="слепую проверку"):
            study.import_cases({"cases": [case("V-1", verdict="dismiss")]})
        assert study.reveal("V-1")["verdict"] == "grant"
        late = study.record_prediction("V-1", {"verdict": "grant"}, {"seed": 1})
        assert late["after_reveal"] is True
        rep = study.report(4)["levels"]["4"]
        assert rep["predicted"] == 1 and rep["accuracy"] == 0.0           # учтён только слепой прогноз

    def test_prediction_journal_is_hash_chained(self, study):
        study.import_cases({"cases": [case("V-1"), case("V-2")]})
        study.record_prediction("V-1", {"verdict": "grant"}, {"seed": 1})
        study.record_prediction("V-2", {"verdict": "grant"}, {"seed": 2})
        assert study.verify_chain()["ok"] and study.verify_chain()["predictions"] == 2
        study.db.execute("UPDATE validation_predictions SET prediction='{\"verdict\": \"dismiss\"}' WHERE seq=1")
        study.db.commit()
        assert study.verify_chain() == {"ok": False, "predictions": 0, "broken_at": 1}


class TestReport:
    def test_accuracy_with_coverage_interval_award_error_and_calibration(self, study):
        study.import_cases({"cases": [case("V-1"), case("V-2"), case("V-3", verdict="dismiss"), case("V-4"),
                                      case("V-5", reconstructed_from_decision=True), case("S-1", level=2,
                                                                                         decision=None)]})
        f = {"grant": 0.8, "grant_partial": 0.1, "dismiss": 0.1}
        study.record_prediction("V-1", {"verdict": "grant", "frequencies": f, "awarded_amount": 4000}, {})
        study.record_prediction("V-2", {"verdict": "grant", "frequencies": f, "awarded_amount": 5000}, {})
        study.record_prediction("V-3", {"verdict": "grant", "frequencies": f}, {})
        study.record_prediction("V-4", {"abstain": "недостаточное нормативное покрытие"}, {})
        study.record_prediction("V-5", {"verdict": "grant"}, {})
        rep = study.report()
        assert rep["status"] == "experimental" and rep["disclaimer"] == DISCLAIMER
        assert set(rep["levels"]) == {"2", "4"}                            # уровни не смешиваются
        l4 = rep["levels"]["4"]
        assert l4["cases_scored"] == 4 and l4["predicted"] == 3 and l4["abstained"] == 1
        assert l4["prediction_rate"] == 0.75 and abs(l4["accuracy"] - 2 / 3) < 1e-9
        lo, hi = l4["accuracy_ci95"]
        assert 0 < lo < 2 / 3 < hi < 1
        assert l4["award_mae"] == 500.0 and l4["award_cases"] == 2
        assert l4["excluded"]["reconstructed_from_decision"] == 1
        assert l4["confusion"]["grant"]["dismiss"] == 1 and l4["confusion"]["grant"]["grant"] == 2
        assert l4["brier_score"] > 0 and l4["calibration_error"] is not None and "не эмпирические" in \
            l4["probability_note"]
        assert l4["abstention_reasons"] == {"недостаточное нормативное покрытие": 1}
        assert rep["levels"]["2"]["excluded"]["not_predicted"] == 1


class TestExperts:
    def test_blind_reviews_means_and_agreement(self, study):
        study.import_cases({"cases": [case("V-1")]})
        study.record_prediction("V-1", {"verdict": "grant"}, {})
        packet = study.review_packet("V-1")
        assert "decision" not in str(packet["materials"]) and packet["system_output"] == {"verdict": "grant"}
        study.add_reviews([
            {"case_id": "V-1", "reviewer": "lawyer-a", "scores": {"legal_basis": 4, "citations": 5},
             "saw_decision": False, "notes": "основание верное"},
            {"case_id": "V-1", "reviewer": "lawyer-b", "scores": {"legal_basis": 4, "citations": 3},
             "saw_decision": False},
            {"case_id": "V-1", "reviewer": "lawyer-c", "scores": {"legal_basis": 1}, "saw_decision": True}])
        ex = study.report(4)["levels"]["4"]["experts"]
        assert ex["reviews"] == 3 and ex["blind_reviews"] == 2 and ex["reviewers"] == 3
        assert ex["blind_means"]["legal_basis"] == {"mean": 4.0, "n": 2}       # не слепая оценка не смешана
        assert ex["agreement"]["pairs"] == 2 and ex["agreement"]["exact"] == 0.5
        for bad in ({"scores": {"legal_basis": 6}}, {"scores": {"style": 3}}, {"saw_decision": "no"},
                    {"reviewer": "Иван Петров"}):
            rv = {"case_id": "V-1", "reviewer": "lawyer-d", "scores": {"legal_basis": 3}, "saw_decision": False}
            rv.update(bad)
            with pytest.raises(StudyError):
                study.add_reviews([rv])


class TestKeysAndReproducibility:
    def test_key_rotation_reencrypts_validation_data(self, study):
        study.import_cases({"cases": [case("V-1")]})
        study.record_prediction("V-1", {"verdict": "grant"}, {})
        study.add_reviews([{"case_id": "V-1", "reviewer": "lawyer-a", "scores": {"reasoning": 3},
                            "saw_decision": False, "notes": "заметка"}])
        old = study.cs.keyring.current
        r = study.cs.rotate_master_key()
        assert r["validation_reencrypted"] == 3 and study.cs.keyring.keys == [study.cs.keyring.current] != [old]
        assert study.materials("V-1")["category"] == "deposit" and study.reveal("V-1")["verdict"] == "grant"

    def test_interrupted_rotation_keeps_data_readable(self, study):
        study.import_cases({"cases": [case("V-1")]})
        study.cs.keyring.rotate()                 # новый ключ записан, перешифровка не состоялась (сбой)
        assert study.materials("V-1")["category"] == "deposit"

    def test_court_prediction_is_deterministic_and_reproducible(self, study, tmp_path, monkeypatch):
        from dkp_court.api.app import CourtApp
        monkeypatch.delenv("DKP_COURT_CORPUS", raising=False)
        app = CourtApp(data_dir=str(tmp_path / "app"), build_corpus=False)
        try:
            app.ensure_corpus()
            study.import_cases({"cases": [case("V-1")]})
            predict = court_predictor(app, {"provenance_sha256": None})
            p1, s1 = predict(study.materials("V-1"), {"n_runs": 5})
            p2, s2 = predict(study.materials("V-1"), {"n_runs": 5})
            assert (p1, s1) == (p2, s2)
            assert p1.get("verdict") in VERDICTS or isinstance(p1.get("abstain"), str)   # честный отказ допустим
            assert s1["filing_date"] == "2026-04-01" and s1["components"]["dkp_court"]
            study.record_prediction("V-1", p1, s1)
            again = study.reproduce("V-1", predict)
            assert again["reproducible"] and again["same_model_state"]
            assert app.case_store.db.execute("SELECT COUNT(*) FROM cases").fetchone()[0] == 0   # дел не создано
        finally:
            app.store.db.close()
            app.case_store.db.close()
