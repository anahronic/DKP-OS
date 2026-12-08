# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Coverage Reports + forecast gating tests (ТЗ-002 §5)."""
import pytest


class TestCoverageMetrics:
    def test_independent_counts(self, app):
        """Metrics are separate — never collapsed into one number."""
        rep = app.coverage_report()
        counts = rep["counts"]
        assert "register_entries" in counts
        assert "full_texts_official" in counts
        assert "full_texts_open_consolidated" in counts
        assert "court_decisions" in counts
        assert "verified_articles" in counts
        assert counts["register_entries"] > 2000
        assert counts["full_texts_official"] >= 2

    def test_register_entries_not_full_documents(self, app):
        """§3: register entries are NOT legal documents by themselves."""
        rep = app.coverage_report()
        assert "never collapsed" in rep["note"]

    def test_category_coverage(self, app):
        rep = app.coverage_report("unpaid_services")
        cat = rep["categories"]["unpaid_services"]
        roles = {n["role"] for n in cat["norms"]}
        assert "contract formation" in roles
        assert cat["sufficient_for_reliable_forecast"] in (True, False)

    def test_missing_norm_reported(self, app):
        """A category with an absent norm reports it explicitly."""
        from dkp_court.corpus.coverage import CATEGORY_REQUIRED_NORMS, \
            CoverageReportBuilder
        CATEGORY_REQUIRED_NORMS["nonexistent_test_cat"] = [
            {"doc_uid": "IL-LAW-9999999", "title_hint": "חוק לא קיים",
             "role": "absent norm"}]
        try:
            builder = CoverageReportBuilder(app.store)
            cat = builder.category_coverage("nonexistent_test_cat").as_dict()
            assert cat["sufficient_for_reliable_forecast"] is False
            assert cat["missing"][0]["status"] == "MISSING"
        finally:
            del CATEGORY_REQUIRED_NORMS["nonexistent_test_cat"]

    def test_reliable_forecast_gating(self, app):
        """§5: недостаточное покрытие блокирует достоверный прогноз."""
        from dkp_court.corpus.coverage import CATEGORY_REQUIRED_NORMS
        r = app.create_case(None, "deposit dispute",
                            "השוכר לא החזיר פיקדון של 4000 שקלים")
        cid = r["case_id"]
        # whatever the coverage outcome, the result must carry it explicitly
        out = app.reliable_forecast(None, cid, 5)
        assert "blocked" in out
        assert "coverage" in out
        if out["blocked"]:
            assert out["reason"]
            assert "insufficient" in out["reason"]
        else:
            assert out["forecast"]["runs"] == 5
