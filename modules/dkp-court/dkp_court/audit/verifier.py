# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.audit.verifier — fabricated-citation detection (ТЗ §24).

Detects: invented court decisions, nonexistent statutes, wrong citations.
A legal conclusion resting on an unresolved citation is BLOCKED or
explicitly flagged as unverified (ТЗ §24 discipline).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from ..corpus.search import LegalSearch


@dataclass
class CitationFinding:
    raw: str
    resolved_doc_uids: List[str]
    verified: bool
    action: str            # OK | FLAG_UNVERIFIED | BLOCK_NONEXISTENT
    detail: str = ""


CITATION_RE = [
    # Hebrew: סעיף 5 לחוק ..., or חוק X, סעיף 5, or סעיף 5(א) לחוק החוזים...
    re.compile(r"(?:סעיף|ס'\s*)\s*(\d+[א-ת]?(?:\([א-ב]\))?)\s*(?:ל-|ל)\s*(חוק|פקודת)\s+([\u0590-\u05FF\u05F3\u05F4'\"\[\]()]+[^.,;]{0,60})", re.U),
    # Hebrew: חוק X, סעיף 5
    re.compile(r"(חוק|פקודת)\s+([\u0590-\u05FF\u05F3\u05F4'\"\[\]()]+[^.,;]{0,60}?)\s*,?\s*(?:סעיף|ס'\s*)\s*(\d+[א-ת]?(?:\([א-ב]\))?)", re.U),
    # English: section 5 of the X Law / Courts Law, section 5
    re.compile(r"section\s+(\d+[A-Za-z]?)\s+of\s+(?:the\s+)?([\w\s'\[\]-]+?(?:Law|Ordinance|Regulations))", re.I | re.U),
]


class CitationVerifier:
    """Verifies every legal citation against the corpus."""

    def __init__(self, search: LegalSearch):
        self.search = search

    def extract_citations(self, text: str) -> List[str]:
        out = []
        for pat in CITATION_RE:
            for m in pat.finditer(text or ""):
                out.append(m.group(0).strip())
        return out

    def verify_one(self, citation: str) -> CitationFinding:
        res = self.search.exact_reference(citation)
        if not res.hits:
            res = self.search.full_text(citation, limit=3)
        if res.hits:
            verified = any(h.verification_status == "VERIFIED_OFFICIAL"
                           for h in res.hits)
            return CitationFinding(
                raw=citation,
                resolved_doc_uids=[h.doc_uid for h in res.hits],
                verified=verified,
                action="OK" if verified else "FLAG_UNVERIFIED",
                detail=("resolved to official corpus documents" if verified
                        else "resolved to unverified corpus entries"))
        return CitationFinding(
            raw=citation, resolved_doc_uids=[], verified=False,
            action="BLOCK_NONEXISTENT",
            detail="no corpus document resolves this citation; under ТЗ §24 "
                   "the conclusion resting on it must be blocked or "
                   "explicitly marked unverified")

    def verify_text(self, text: str) -> List[CitationFinding]:
        return [self.verify_one(c) for c in self.extract_citations(text)]


class FabricatedDecisionDetector:
    """Detects invented court decisions (ТЗ §24).

    A cited decision must carry: a court, a case number and a date; if
    the corpus holds no decision documents at all (v0.1.0 gap), any cited
    decision is FLAGGED as unverifiable — never silently accepted.
    """

    # Israeli case citations: ע"א 1234/56, ע"מ 123/45, בג"ץ 1234/56, א 123/45
    DECISION_RE = re.compile(
        r"\u05D1?[\u05D2\u05E2\u05D0][\u05F4'\"\u201D]?[\u05E5\u05D0\u05DE]?\s*"
        r"(\d{1,5}\s*/\s*\d{2,5}(?:[-\u05F3]\d{1,2})?)"
        r"|\b(?:CA|CrA|HCJ|EA)\s*(\d{1,5}/\d{2,5})", re.U)

    def __init__(self, search: LegalSearch):
        self.search = search

    def extract_decisions(self, text: str) -> List[str]:
        return [m.group(0).strip() for m in self.DECISION_RE.finditer(text or "")]

    def verify(self, text: str) -> List[CitationFinding]:
        findings = []
        corpus_has_decisions = any(
            d.doc_type == "court_decision"
            for d in self.search.store.all_documents())
        for ref in self.extract_decisions(text):
            if not corpus_has_decisions:
                findings.append(CitationFinding(
                    raw=ref, resolved_doc_uids=[], verified=False,
                    action="FLAG_UNVERIFIED",
                    detail="court decisions corpus not loaded in v0.1.0; "
                           "every cited decision is unverifiable and must "
                           "be marked as such"))
            else:
                res = self.search.full_text(ref, limit=3)
                ok = any(h.doc_type == "court_decision" for h in res.hits)
                findings.append(CitationFinding(
                    raw=ref, resolved_doc_uids=[h.doc_uid for h in res.hits],
                    verified=ok,
                    action="OK" if ok else "FLAG_UNVERIFIED",
                    detail=("resolved" if ok else
                            "decision not found in the loaded corpus")))
        return findings
