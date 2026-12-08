# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.corpus.search — hybrid legal search (ТЗ §7).

Search modes: full-text (FTS5/BM25), structured (filters), exact legal
reference, temporal applicability.  Semantic/vector search is a planned
adapter (ADR-0007): not silently substituted — semantic similarity is
never treated as proof of legal applicability (ТЗ §7).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from .store import CorpusStore


def fts_sanitize(query: str) -> str:
    """Make arbitrary user input safe for FTS5 MATCH (quoted phrase terms)."""
    terms = re.findall(r"[\w\u0590-\u05FF]+", query)
    if not terms:
        return ""
    return " ".join(f'"{t}"' for t in terms[:12])


@dataclass
class SearchHit:
    doc_uid: str
    title: str
    doc_type: str
    jurisdiction: str
    validity_status: Optional[str]
    verification_status: str
    score: float = 0.0
    snippet: str = ""
    source_url: str = ""


@dataclass
class SearchResults:
    hits: List[SearchHit] = field(default_factory=list)
    mode: str = "fts"
    query: str = ""
    note: str = ""


class LegalSearch:
    def __init__(self, store: CorpusStore):
        self.store = store

    # -- full text ----------------------------------------------------------
    def full_text(self, query: str, limit: int = 20) -> SearchResults:
        q = fts_sanitize(query)
        if not q:
            return SearchResults(mode="fts", query=query, note="empty query")
        try:
            docs = self.store.search_fts(q, limit)
        except Exception as e:
            return SearchResults(mode="fts", query=query, note=f"error: {e}")
        hits = [SearchHit(
            doc_uid=d.doc_uid, title=d.title, doc_type=d.doc_type,
            jurisdiction=d.jurisdiction, validity_status=d.validity_status,
            verification_status=d.verification_status, score=0.0,
            snippet=_snippet(d, query), source_url=d.source_url) for d in docs]
        return SearchResults(hits=hits, mode="fts", query=query)

    # -- exact legal reference ---------------------------------------------
    REF_PATTERNS = [
        # חוק בתי המשפט [נוסח משולב], התשמ"ד-1984, סעיף 60
        re.compile(r"(?P<title>.+?),\s*(?:התש[^\s,]*[-\u05BE]\s*\d{4}).*?(?:סעיף|ס'\s*)\s*(?P<article>\d+[א-ת]?)", re.U),
        # Hebrew variant: סעיף 60 לחוק בתי המשפט ... 1984
        re.compile(r"(?:סעיף|ס'\s*)\s*(?P<article>\d+[א-ת]?)\s*(?:ל-|ל)\s*(?:חוק|פקודת)\s*(?P<title>.+?)(?:[,.\s]|$)", re.U),
        # English: Courts Law [Consolidated Version], 1984, section 60
        re.compile(r"(?P<title>.+?),\s*(?P<year>\d{4}).*?(?:section|s\.)\s*(?P<article>\d+)", re.I | re.U),
    ]

    def exact_reference(self, reference: str) -> SearchResults:
        """Find a document by exact legal reference and highlight the article.

        This is the lookup used by the citation verifier (ТЗ §24): a cited
        norm must resolve to a real corpus document AND the cited year must
        match the resolved edition, or it is UNVERIFIED (red-team finding:
        a fabricated year of a real law must not pass as verified).
        """
        for pat in self.REF_PATTERNS:
            m = pat.search(reference)
            if not m:
                continue
            title = m.group("title").strip()
            article = m.group("article")
            year = (m.groupdict().get("year")
                    or _hebrew_year(reference) or "")
            docs = self.store.find_by_title(_canonical_title_guess(title)) \
                or self._fuzzy_register(title)
            hits = []
            for d in docs:
                # edition consistency: the cited year must equal the year of
                # the resolved document (title year or validity_start year)
                doc_year = _doc_year(d)
                edition_ok = (not year) or (not doc_year) or \
                    (str(year) == str(doc_year))
                hit = SearchHit(
                    doc_uid=d.doc_uid, title=d.title, doc_type=d.doc_type,
                    jurisdiction=d.jurisdiction,
                    validity_status=d.validity_status,
                    verification_status=d.verification_status if edition_ok
                    else "EDITION_MISMATCH",
                    score=1.0 if article in [a["label"] for a in d.articles] else 0.5,
                    snippet=next((a["text"][:300] for a in d.articles
                                  if a["label"] == article), ""),
                    source_url=d.source_url)
                hits.append(hit)
            if hits:
                return SearchResults(hits=hits, mode="reference",
                                      query=reference)
        return SearchResults(mode="reference", query=reference,
                             note="reference pattern not resolved")

    def _fuzzy_register(self, title: str) -> list:
        """Register lookups tolerate quote-style differences in Hebrew years
        (״ vs ") and stray whitespace (frequent citation variants)."""
        def norm(s: str) -> str:
            return (s.replace("\u05f4", '"').replace("\u05f3", "'")
                     .replace("[", "(").replace("]", ")")
                     .replace("  ", " ").strip())
        rows = self.store.db.execute("SELECT doc_uid, title FROM documents").fetchall()
        nt = norm(title)
        return [self.store.get(r["doc_uid"]) for r in rows
                if norm(r["title"]) == nt
                and self.store.get(r["doc_uid"]) is not None]

    # -- temporal applicability (ТЗ §6.3) ------------------------------------
    def applicable_laws(self, title: str, on_date: str) -> SearchResults:
        docs = self.store.applicable_at(_canonical_title_guess(title) or title, on_date)
        hits = [SearchHit(doc_uid=d.doc_uid, title=d.title, doc_type=d.doc_type,
                          jurisdiction=d.jurisdiction,
                          validity_status=d.validity_status,
                          verification_status=d.verification_status,
                          snippet=f"validity {d.validity_start} .. {d.validity_end or 'open'}",
                          source_url=d.source_url) for d in docs]
        return SearchResults(hits=hits, mode="temporal",
                             query=f"{title} @ {on_date}")

    # -- structured ----------------------------------------------------------
    def structured(self, doc_type: Optional[str] = None,
                   jurisdiction: Optional[str] = None,
                   validity_status: Optional[str] = None,
                   title_contains: str = "", limit: int = 50) -> SearchResults:
        sql = "SELECT doc_uid, title, doc_type, jurisdiction, validity_status, verification_status FROM documents WHERE 1=1"
        args: list = []
        if doc_type:
            sql += " AND doc_type=?"; args.append(doc_type)
        if jurisdiction:
            sql += " AND jurisdiction=?"; args.append(jurisdiction)
        if validity_status:
            sql += " AND validity_status=?"; args.append(validity_status)
        if title_contains:
            sql += " AND title LIKE ?"; args.append(f"%{title_contains}%")
        sql += " ORDER BY title LIMIT ?"; args.append(limit)
        hits = [SearchHit(doc_uid=r["doc_uid"], title=r["title"],
                          doc_type=r["doc_type"], jurisdiction=r["jurisdiction"],
                          validity_status=r["validity_status"],
                          verification_status=r["verification_status"])
                for r in self.store.db.execute(sql, args)]
        return SearchResults(hits=hits, mode="structured", query=str(args))


def _canonical_title_guess(title: str) -> str:
    """Heuristic canonicalisation of a cited title to register form."""
    return title.strip()


HEBREW_YEAR_RE = re.compile(r"התש[\u05D0-\u05EA\u05F3\u05F4\"']+[-\u05BE](\d{4})")
ANY_YEAR_RE = re.compile(r"\b(\d{4})\b")


def _hebrew_year(reference: str) -> Optional[str]:
    m = HEBREW_YEAR_RE.search(reference)
    return m.group(1) if m else None


def _doc_year(doc) -> Optional[str]:
    """The year of the resolved edition: from the title (..., התשפ"ג-2023)
    or from the validity start date."""
    m = ANY_YEAR_RE.search(doc.title or "")
    if m:
        return m.group(1)
    if doc.validity_start:
        return doc.validity_start[:4]
    return None


def _snippet(doc, query: str) -> str:
    text = doc.original_text or ""
    if not text:
        return ""
    terms = [t for t in re.findall(r"[\w\u0590-\u05FF]+", query) if len(t) > 2]
    for term in terms:
        i = text.find(term)
        if i >= 0:
            return text[max(0, i - 60):i + 140].replace("\n", " ")
    return text[:140].replace("\n", " ")
