# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.corpus.coverage — Coverage Reports (ТЗ-002 §5).

Independent completeness metrics, NEVER collapsed into a single number:

  * register entries;
  * full texts (official + open consolidated, separately);
  * current/consolidated editions vs historical ones;
  * verified articles (article-level, text stored);
  * court decisions and binding precedents;
  * per-dispute-category normative coverage.

If the coverage for a category is insufficient, a reliable legal forecast
is BLOCKED and the missing sources are reported (see
CourtApp.reliable_forecast).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


#: norms required per dispute category (priority list of ТЗ-002 §4)
CATEGORY_REQUIRED_NORMS: Dict[str, List[dict]] = {
    "unpaid_services": [
        {"doc_uid": "IL-LAW-2000292", "title_hint": "חוק החוזים (חלק כללי)",
         "role": "contract formation"},
        {"doc_uid": "IL-LAW-2000293", "title_hint": "חוק החוזים (תרופות)",
         "role": "remedies for breach"},
        {"doc_uid": "IL-LAW-2000140", "title_hint": "חוק בתי המשפט",
         "role": "small claims forum"},
    ],
    "refund_defective_goods": [
        {"doc_uid": "IL-LAW-2000390", "title_hint": "חוק המכר",
         "role": "conformity of goods"},
        {"doc_uid": "IL-LAW-2000140", "title_hint": "חוק בתי המשפט",
         "role": "small claims forum"},
    ],
    "property_damage": [
        {"doc_uid": "IL-LAW-2000884", "title_hint": "פקודת הנזיקין",
         "role": "negligence"},
    ],
    "tenancy_deposit": [
        {"doc_uid": "IL-LAW-2000140", "title_hint": "חוק בתי המשפט",
         "role": "small claims forum"},
        {"doc_uid": None, "title_hint": "חוק השכירות והשאילה",
         "role": "lease terms and deposit"},
    ],
    "unjust_enrichment": [
        {"doc_uid": "IL-LAW-2001155",
         "title_hint": "חוק עשיית עושר ולא במשפט",
         "role": "unjust enrichment"},
    ],
    "small_claim": [
        {"doc_uid": "IL-LAW-2000140", "title_hint": "חוק בתי המשפט",
         "role": "small claims forum"},
    ],
}


@dataclass
class NormCoverage:
    role: str
    doc_uid: Optional[str]
    title_hint: str
    register_entry: bool
    full_text_official: bool
    full_text_open_consolidated: bool
    verified_articles: int
    status: str           # FULL_TEXT_OFFICIAL | OPEN_TEXT_ONLY | REGISTER_ONLY | MISSING

    def as_dict(self) -> dict:
        return {
            "role": self.role, "doc_uid": self.doc_uid,
            "title_hint": self.title_hint,
            "register_entry": self.register_entry,
            "full_text_official": self.full_text_official,
            "full_text_open_consolidated": self.full_text_open_consolidated,
            "verified_articles": self.verified_articles,
            "status": self.status,
        }


@dataclass
class CategoryCoverage:
    category: str
    norms: List[NormCoverage] = field(default_factory=list)

    @property
    def sufficient_for_reliable_forecast(self) -> bool:
        """Reliable forecast requires: every required norm resolves with an
        article-verified text (official or open consolidated) available."""
        return bool(self.norms) and all(
            n.verified_articles > 0 and
            (n.full_text_official or n.full_text_open_consolidated)
            for n in self.norms)

    def as_dict(self) -> dict:
        return {
            "category": self.category,
            "sufficient_for_reliable_forecast":
                self.sufficient_for_reliable_forecast,
            "norms": [n.as_dict() for n in self.norms],
            "missing": [n.as_dict() for n in self.norms
                        if n.status == "MISSING"],
        }


class CoverageReportBuilder:
    """Builds per-category coverage reports from the corpus store."""

    def __init__(self, store, jurisdiction=None):
        self.store = store
        self.jurisdiction = jurisdiction

    def report(self, category: Optional[str] = None) -> dict:
        stats = self.store.stats()
        counts = {
            "register_entries": stats.get("laws", 0),
            "full_texts_total": stats.get("with_full_text", 0),
            "full_texts_official": self._count(
                "verification_status='VERIFIED_OFFICIAL' AND original_text "
                "IS NOT NULL"),
            "full_texts_open_consolidated": self._count(
                "verification_status='OPEN_CONSOLIDATED_UNOFFICIAL'"),
            "court_decisions": self._count("doc_type='court_decision'"),
            "binding_precedents": self._count(
                "doc_type='court_decision' AND "
                "metadata_json LIKE '%supreme%'"),
            "verified_articles": self._verified_articles(),
        }
        categories = {}
        for cat in sorted(CATEGORY_REQUIRED_NORMS):
            if category and cat != category:
                continue
            categories[cat] = self.category_coverage(cat).as_dict()
        insufficient = {c: [n for n in v["norms"]
                            if n["status"] == "MISSING" or
                            n["verified_articles"] == 0]
                        for c, v in categories.items()
                        if not v["sufficient_for_reliable_forecast"]}
        return {
            "counts": counts,
            "note": ("independent metrics, never collapsed into one number; "
                     "register entries are NOT legal documents by "
                     "themselves (ТЗ-002 §3)"),
            "categories": categories,
            "insufficient_categories": {
                c: [{"role": n["role"], "title_hint": n["title_hint"],
                     "status": n["status"]}
                    for n in norms] for c, norms in insufficient.items()},
        }

    def category_coverage(self, category: str) -> CategoryCoverage:
        cov = CategoryCoverage(category=category)
        for req in CATEGORY_REQUIRED_NORMS.get(category, []):
            doc = None
            if req["doc_uid"]:
                doc = self.store.get(req["doc_uid"])
            if doc is None:
                # fallback: locate by title hint
                for d in self.store.find_by_title(req["title_hint"]):
                    doc = d
                    break
            if doc is None:
                cov.norms.append(NormCoverage(
                    role=req["role"], doc_uid=req["doc_uid"],
                    title_hint=req["title_hint"],
                    register_entry=False, full_text_official=False,
                    full_text_open_consolidated=False,
                    verified_articles=0, status="MISSING"))
                continue
            has_text = bool(doc.original_text)
            official = (doc.verification_status == "VERIFIED_OFFICIAL"
                         and has_text)
            open_text = (doc.verification_status ==
                         "OPEN_CONSOLIDATED_UNOFFICIAL" and has_text)
            verified_articles = sum(
                1 for a in doc.articles if a.get("text"))
            if official:
                status = "FULL_TEXT_OFFICIAL"
            elif open_text:
                status = "OPEN_TEXT_ONLY"
            elif has_text:
                status = "FULL_TEXT_OTHER"
            else:
                status = "REGISTER_ONLY"
            cov.norms.append(NormCoverage(
                role=req["role"], doc_uid=doc.doc_uid,
                title_hint=req["title_hint"],
                register_entry=True,
                full_text_official=official,
                full_text_open_consolidated=open_text,
                verified_articles=verified_articles,
                status=status))
        return cov

    def _count(self, where: str) -> int:
        return self.store.db.execute(
            f"SELECT COUNT(*) FROM documents WHERE {where}").fetchone()[0]

    def _verified_articles(self) -> int:
        return self.store.db.execute(
            "SELECT COUNT(*) FROM articles WHERE text IS NOT NULL AND "
            "text != ''").fetchone()[0]
