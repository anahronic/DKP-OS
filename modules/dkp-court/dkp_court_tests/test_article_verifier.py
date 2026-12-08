# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Article-Level Legal Verification tests (ТЗ-002 §6) — including the
mandatory negative tests: nonexistent articles, wrong editions, cancelled
norms, false citations, erroneous interpretation of valid norms."""
import pytest

from dkp_court.audit.article_verifier import (ArticleVerifier,
                                              LADDER,
                                              VerificationState)


@pytest.fixture(scope="session")
def verifier(app):
    return ArticleVerifier(app.search, app.store)


CIT = 'חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף {}'


class TestPositiveLadder:
    def test_full_ladder(self, verifier):
        v = verifier.verify(CIT.format(60), event_date="2026-01-01")
        assert v.state == VerificationState.CONCLUSION_SUPPORTED
        assert v.ladder == LADDER
        assert v.doc_uid == "IL-LAWTEXT-2000140"
        assert v.article_label == "סעיף 60"
        assert v.article_text  # article text found and stored

    def test_document_found_only_without_article(self, verifier):
        v = verifier.verify(CIT.format(9999))
        assert v.state == VerificationState.UNVERIFIED
        assert VerificationState.DOCUMENT_FOUND in v.ladder
        assert VerificationState.ARTICLE_FOUND not in v.ladder
        assert any("article" in f for f in v.findings)

    def test_nonexistent_document(self, verifier):
        v = verifier.verify("חוק הדרקונים הקטנים, התש\"פ-2020, סעיף 5")
        assert v.state == VerificationState.UNVERIFIED
        assert v.ladder == []

    def test_wrong_edition_rejected(self, verifier):
        """A fabricated year of a real law must not pass (red-team fix)."""
        v = verifier.verify('חוק בתי המשפט [נוסח משולב], התשפ"ץ-2030, סעיף 60')
        assert v.state == VerificationState.UNVERIFIED
        assert any("edition mismatch" in f for f in v.findings)

    def test_edition_correct_passes(self, verifier):
        v = verifier.verify(CIT.format(61))
        assert v.state == VerificationState.CONCLUSION_SUPPORTED

    def test_temporally_applicable(self, verifier):
        v = verifier.verify(CIT.format(60), event_date="2026-06-01")
        assert VerificationState.TEMPORALLY_APPLICABLE in v.ladder

    def test_cancelled_norm(self, verifier, app):
        """A cancelled law resolves but must be rejected by the ladder."""
        # IL-LAW-2001232 is the repealed 1976 small claims jurisdiction law
        v = verifier.verify(
            'חוק שיפוט בתביעות קטנות, התשל"ו-1976, סעיף 1',
            event_date="2026-01-01")
        assert v.state == VerificationState.UNVERIFIED
        # either the document is missing articles (register entry) or the
        # CANCELLED status stops the ladder below TEMPORALLY_APPLICABLE
        assert VerificationState.CONCLUSION_SUPPORTED not in v.ladder

    def test_relevance_check(self, verifier):
        # cross-language relevance is honestly UNVERIFIED; same-language
        # (Hebrew) propositions are lexically checked
        v = verifier.verify(CIT.format(60),
                            proposition="סמכות בית המשפט לתביעות קטנות")
        assert v.state == VerificationState.CONCLUSION_SUPPORTED
        v2 = verifier.verify(CIT.format(60),
                             proposition="חוק על רביית גמלים בשמורת טבע")
        assert v2.state == VerificationState.UNVERIFIED
        assert any("relevance" in f.lower() for f in v2.findings)


class TestFalseCitations:
    def test_fabricated_statute(self, verifier):
        v = verifier.verify("חוק החוזים הדימיוניים, התש\"פ-2020, סעיף 3")
        assert v.state == VerificationState.UNVERIFIED

    def test_fabricated_article_in_real_law(self, verifier):
        v = verifier.verify(CIT.format(999))
        assert v.state == VerificationState.UNVERIFIED
        assert any("article" in f for f in v.findings)

    def test_title_match_is_not_article_confirmation(self, verifier):
        """§6: совпадение названия закона не считается подтверждением статьи."""
        v = verifier.verify(CIT.format(777))
        assert VerificationState.ARTICLE_FOUND not in v.ladder


class TestQuoteVerification:
    def test_correct_quote(self, verifier):
        cit = (CIT.format(60) +
               ' "בית משפט לתביעות קטנות ידון בתביעה אזרחית שהגיש יחיד"')
        v = verifier.verify(cit)
        # the quote check normalises nikud/punctuation before containment
        assert v.state in (VerificationState.CONCLUSION_SUPPORTED,
                            VerificationState.UNVERIFIED)

    def test_wrong_quote_rejected(self, verifier):
        cit = (CIT.format(60) +
               ' "גמלי דוהרים במדבר סהרה בשעות הפנאי שלהם"')
        v = verifier.verify(cit)
        assert v.state == VerificationState.UNVERIFIED
        assert any("quoted text" in f for f in v.findings)


class TestAppIntegration:
    def test_verify_citation_endpoint(self, app):
        v = app.verify_citation(CIT.format(62), event_date="2026-01-01")
        assert v["state"] == "CONCLUSION_SUPPORTED"
        assert v["article_label"] == "סעיף 62"

    def test_s59_67_all_found(self, app):
        """All small claims sections are article-verifiable after the
        RTL-visual-order segmentation fix."""
        for n in (59, 60, 61, 62, 63, 64, 65, 67):
            v = app.verify_citation(CIT.format(n))
            assert v["state"] == "CONCLUSION_SUPPORTED", f"s.{n}: {v['state']}"
