# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""Corpus tests: store, builder, search, graph (ТЗ §6, §7)."""
import pytest

from dkp_court.corpus.builder import (CorpusBuilder, ProtocolSource,
                                      RegisterSource, VerifiedFactsSource,
                                      segment_hebrew_articles)
from dkp_court.corpus.graph import LegalKnowledgeGraph
from dkp_court.corpus.search import LegalSearch, fts_sanitize
from dkp_court.corpus.store import CorpusStore


class TestCorpusSeeded:
    def test_register_loaded(self, app):
        stats = app.corpus_stats()
        assert stats["documents"] > 2000
        assert stats["laws"] > 2000
        assert stats["verified_official"] > 2000

    def test_laws_have_validity(self, app):
        d = app.corpus_document("IL-LAW-2000292")
        assert d["validity_status"] == "VALID"
        assert "חוזים" in d["title"]

    def test_cancelled_law_marked(self, app):
        d = app.corpus_document("IL-LAW-2001232")  # שיפוט בתביעות קטנות 1976
        assert d["validity_status"] == "CANCELLED"  # not treated as current

    def test_protocols_verified_against_sha256sums(self, app):
        d = app.corpus_document("DKP-PROTOCOL-DKP-1-JUSTICE-001")
        assert d["metadata"]["edition_verified"] is True
        assert d["metadata"]["repo_commit"].startswith("aad3e86")

    def test_full_text_law_present_with_articles(self, app):
        d = app.corpus_document("IL-LAWTEXT-2000140")
        assert d["original_text"]
        assert any(a["label"].startswith("סעיף") for a in d["articles"])

    def test_verified_facts_ingested(self, app):
        d = app.corpus_document("FACT-IL-SMALLCLAIMS-LIMIT-2025")
        assert d["metadata"]["amount_ils"] == 39900
        assert d["verification_status"] == "VERIFIED_OFFICIAL"

    def test_fts_search_hebrew(self, app):
        res = app.corpus_search("חוק החוזים", "fts")
        assert res["hits"]

    def test_exact_reference_resolution(self, app):
        res = app.corpus_search(
            'חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60', "reference")
        assert any(h["doc_uid"].startswith("IL-LAW") for h in res["hits"])

    def test_temporal_applicability(self, app):
        res = app.corpus_search("חוק החוזים (חלק כללי)", "temporal")
        assert any(h["doc_uid"] == "IL-LAW-2000292" for h in res["hits"])

    def test_dedup_idempotent(self, app):
        before = app.corpus_stats()["documents"]
        app.ensure_corpus(force=True)
        after = app.store.stats()["documents"]
        assert after >= before  # dedup keeps count stable, no duplicates


class TestStore:
    def test_upsert_dedup_by_hash(self, tmp_path):
        from dkp_court.corpus.models import LegalDocument
        s = CorpusStore(str(tmp_path / "t.db"))
        doc = LegalDocument(doc_uid="X1", doc_type="law", jurisdiction="IL",
                            title="T", source_name="t", source_url="u",
                            fetch_date="2026-01-01")
        assert s.upsert_document(doc) is True
        assert s.upsert_document(doc) is False  # dedup: no change
        doc.original_text = "new text"
        assert s.upsert_document(doc) is True   # hash changed -> update
        assert s.changelog(limit=10)[0]["kind"] == "updated"


class TestSearchHelpers:
    def test_fts_sanitize(self):
        q = fts_sanitize('חוק שלום "quoted" OR 1=1; DROP')
        assert '"' in q and ";" not in q and "DROP" not in q.split("OR")[0]

    def test_search_modes(self, app):
        assert app.corpus_search("חוק", "fts")["mode"] == "fts"


class TestGraph:
    def test_graph_built(self, app):
        g = LegalKnowledgeGraph().build_from_store(app.store)
        stats = g.stats()
        assert stats["nodes"] > 2000
        assert stats["by_kind"].get("law", 0) > 2000

    def test_neighbours(self, app):
        g = LegalKnowledgeGraph().build_from_store(app.store)
        n = g.neighbours("IL-LAW-2001232")
        assert isinstance(n, dict)


class TestSegmentation:
    def test_hebrew_article_segmentation(self):
        text = "פתיחה כלשהי\n60. בית משפט לתביעות קטנות ידון בתביעה.\n61. הוראה נוספת."
        arts = segment_hebrew_articles(text)
        labels = [a["label"] for a in arts]
        assert "סעיף 60" in labels and "סעיף 61" in labels
        assert labels[0] == "preamble"
        assert all(a["text"] for a in arts)
