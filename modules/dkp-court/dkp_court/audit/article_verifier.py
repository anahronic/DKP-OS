# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.audit.article_verifier — Article-Level Legal Verification
(ТЗ-002 §6).

Progressive verification states:

    DOCUMENT_FOUND -> ARTICLE_FOUND -> TEXT_VERIFIED ->
    TEMPORALLY_APPLICABLE -> LEGALLY_RELEVANT -> CONCLUSION_SUPPORTED

with terminal states UNVERIFIED (any check failed / cannot proceed) and
CONTRADICTED (the source text affirms the opposite of the proposition).

Discipline (§6):
  * a matching law title is NOT confirmation of an article;
  * a full-text search hit is NOT confirmation of a legal reference;
  * every state transition is grounded in the corpus record or the stored
    article text, never in search ranking.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..corpus.search import LegalSearch
from ..corpus.store import CorpusStore


class VerificationState:
    DOCUMENT_FOUND = "DOCUMENT_FOUND"
    ARTICLE_FOUND = "ARTICLE_FOUND"
    TEXT_VERIFIED = "TEXT_VERIFIED"
    TEMPORALLY_APPLICABLE = "TEMPORALLY_APPLICABLE"
    LEGALLY_RELEVANT = "LEGALLY_RELEVANT"
    CONCLUSION_SUPPORTED = "CONCLUSION_SUPPORTED"
    UNVERIFIED = "UNVERIFIED"
    CONTRADICTED = "CONTRADICTED"


#: order of the progressive ladder (a higher number implies all lower ones)
LADDER = [VerificationState.DOCUMENT_FOUND,
          VerificationState.ARTICLE_FOUND,
          VerificationState.TEXT_VERIFIED,
          VerificationState.TEMPORALLY_APPLICABLE,
          VerificationState.LEGALLY_RELEVANT,
          VerificationState.CONCLUSION_SUPPORTED]

HEB_YEAR_RE = re.compile(r"התש[\u05D0-\u05EA\u05F3\u05F4\"']+[-\u05BE](\d{4})")
ANY_YEAR_RE = re.compile(r"\b(\d{4})\b")
ARTICLE_RE = re.compile(r"(?:סעיף|ס׳|ס'|section|s\.|статья|ст\.)\s*"
                        r"(\d{1,4}[א-ת]?(?:\s*\([א-ת1-9]\))?)", re.I | re.U)
QUOTE_RE = re.compile(r'[«»"“”„](.+?)[«»"“”„]', re.U)


@dataclass
class ArticleVerification:
    citation: str
    state: str = VerificationState.UNVERIFIED   # VerificationState
    ladder: List[str] = field(default_factory=list)   # states actually reached
    doc_uid: Optional[str] = None
    article_label: Optional[str] = None
    article_text: Optional[str] = None
    edition_year: Optional[str] = None
    event_date: Optional[str] = None
    findings: List[str] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.state == VerificationState.CONCLUSION_SUPPORTED

    def as_dict(self) -> dict:
        return {
            "citation": self.citation, "state": self.state,
            "ladder": self.ladder, "doc_uid": self.doc_uid,
            "article_label": self.article_label,
            "edition_year": self.edition_year, "event_date": self.event_date,
            "findings": self.findings,
            "verified": self.verified,
        }


def _normalize(text: str) -> str:
    """Canonical form for containment comparisons: strip punctuation,
    diacritics-like marks and repeated whitespace; casefold."""
    t = re.sub(r"[\u0591-\u05C7\u05F3\u05F4]", "", text or "")   # nikud, gershayim
    t = re.sub(r"[«»\"“”„'׳,.:;()\[\]{}<>!?—–\-]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip().casefold()


class ArticleVerifier:
    """Verifies legal citations down to article/section level."""

    def __init__(self, search: LegalSearch, store: Optional[CorpusStore] = None):
        self.search = search
        self.store = store or search.store

    # -- public API ----------------------------------------------------------

    def verify(self, citation: str, event_date: Optional[str] = None,
               proposition: Optional[str] = None,
               conclusion: Optional[str] = None) -> ArticleVerification:
        """Full verification ladder for one citation.

        ``event_date`` — the date the cited norm must be in force (edition
        check).  ``proposition`` — what the citation is claimed to establish
        (relevance check).  ``conclusion`` — the legal conclusion claimed to
        follow (support check; conservative).
        """
        v = ArticleVerification(citation=citation, event_date=event_date)

        # ---- 1. DOCUMENT_FOUND ------------------------------------------
        doc, doc_year = self._resolve_document(citation)
        if doc is None:
            v.state = VerificationState.UNVERIFIED
            v.findings.append("no corpus document resolves the citation "
                              "(title/edition)")
            return v
        v.doc_uid = doc.doc_uid
        v.edition_year = doc_year
        v.ladder.append(VerificationState.DOCUMENT_FOUND)

        # edition consistency: the cited year must match the resolved edition
        cited_year = HEB_YEAR_RE.search(citation) or ANY_YEAR_RE.search(citation)
        if cited_year and doc_year and cited_year.group(1) != str(doc_year):
            v.state = VerificationState.UNVERIFIED
            v.findings.append(
                f"edition mismatch: citation says {cited_year.group(1)}, "
                f"resolved edition is {doc_year}")
            return v

        # ---- 2. ARTICLE_FOUND ---------------------------------------------
        article_label, article_text = self._find_article(doc, citation)
        if article_label is None:
            v.state = VerificationState.UNVERIFIED
            v.ladder.append(VerificationState.DOCUMENT_FOUND)
            v.findings.append(
                "the specific article was not found in the resolved document "
                "(title match alone is not article verification)")
            return v
        v.article_label = article_label
        v.ladder.append(VerificationState.ARTICLE_FOUND)

        # ---- 3. TEXT_VERIFIED -------------------------------------------
        quote = self._extract_quote(citation)
        if article_text:
            if quote and _normalize(quote) not in _normalize(article_text):
                v.state = VerificationState.UNVERIFIED
                v.ladder.append(VerificationState.ARTICLE_FOUND)
                v.findings.append("the quoted text is not contained in the "
                                  "article text of the resolved document")
                return v
            v.article_text = article_text[:400]
            v.ladder.append(VerificationState.TEXT_VERIFIED)
        else:
            # register-level document without article text: cannot verify text
            v.state = VerificationState.UNVERIFIED
            v.ladder.append(VerificationState.ARTICLE_FOUND)
            v.findings.append(
                "resolved document has no article text stored "
                "(register entry only): text cannot be verified")
            return v

        # ---- 4. TEMPORALLY_APPLICABLE -------------------------------------
        if event_date:
            ok, why = self._temporal_check(doc, event_date)
            if not ok:
                v.state = VerificationState.UNVERIFIED
                v.ladder.append(VerificationState.TEXT_VERIFIED)
                v.findings.append(f"not applicable on {event_date}: {why}")
                return v
        if doc.validity_status == "CANCELLED":
            v.state = VerificationState.UNVERIFIED
            v.ladder.append(VerificationState.TEXT_VERIFIED)
            v.findings.append("the resolved document edition is marked "
                              "CANCELLED in the register")
            return v
        v.ladder.append(VerificationState.TEMPORALLY_APPLICABLE)

        # ---- 5. LEGALLY_RELEVANT ------------------------------------------
        if proposition:
            if not self._relevant(article_text or "", proposition):
                v.state = VerificationState.UNVERIFIED
                v.ladder.append(VerificationState.TEMPORALLY_APPLICABLE)
                v.findings.append(
                    "the article text shares no normative terms with the "
                    "proposition (relevance not established)")
                return v
        v.ladder.append(VerificationState.LEGALLY_RELEVANT)

        # ---- 6. CONCLUSION_SUPPORTED -----------------------------------
        if conclusion is not None:
            verdict, why = self._supports(article_text or "", conclusion)
            if verdict == "CONTRADICTED":
                v.state = VerificationState.CONTRADICTED
                v.findings.append(why)
                return v
            if verdict == "UNSUPPORTED":
                v.state = VerificationState.UNVERIFIED
                v.ladder.append(VerificationState.LEGALLY_RELEVANT)
                v.findings.append(why)
                return v
        v.state = VerificationState.CONCLUSION_SUPPORTED
        v.ladder.append(VerificationState.CONCLUSION_SUPPORTED)
        return v

    # -- internals -----------------------------------------------------------

    def _resolve_document(self, citation: str):
        """Resolve the citation to a corpus document with article text,
        preferring full-text editions over register entries."""
        res = self.search.exact_reference(citation)
        if not res.hits:
            res = self.search.full_text(citation, limit=5)
        best = None
        for h in res.hits:
            doc = self.store.get(h.doc_uid)
            if doc is None:
                continue
            if doc.verification_status == "EDITION_MISMATCH":
                continue
            if best is None or (doc.articles and not best.articles):
                best = doc
            elif doc.articles and best.articles and \
                    len(doc.original_text or "") > len(best.original_text or ""):
                best = doc
        if best is None:
            return None, None
        year = ANY_YEAR_RE.search(best.title or "")
        return best, (year.group(1) if year else
                      (best.validity_start[:4] if best.validity_start else None))

    def _find_article(self, doc, citation: str):
        """Locate the cited article in the document's stored articles.
        Returns (label, text) or (None, None)."""
        m = ARTICLE_RE.search(citation)
        if not m:
            return None, None
        raw = m.group(1).strip()
        label = self._canonical_label(raw)
        for a in doc.articles:
            if self._canonical_label(a.get("label", "")) == label:
                return a.get("label"), a.get("text", "")
        # fallback for full-text docs without segmentation: pattern search
        if doc.original_text:
            # article text in raw extractions starts with the number at a
            # line start; find the section and take until the next one
            num = re.match(r"(\d+)", raw)
            if num:
                pat = re.compile(
                    r"^\s*" + re.escape(num.group(1)) +
                    r"\s*[.\u05c4\u05b7]\s", re.M)
                mm = pat.search(doc.original_text)
                if mm:
                    nxt = pat.search(doc.original_text, mm.end())
                    seg = doc.original_text[mm.start():nxt.start() if nxt else mm.end() + 2000]
                    return label, seg[:4000]
        return None, None

    @staticmethod
    def _canonical_label(raw: str) -> str:
        digits = re.match(r"(\d+)", raw.strip())
        if not digits:
            return raw.strip()
        num = digits.group(1)
        sub = re.findall(r"\(([א-ת1-9])\)", raw)
        suffix = re.search(r"(\d+)([א-ת])", raw)
        label = f"סעיף {num}"
        if suffix and suffix.group(2):
            label += suffix.group(2)
        if sub:
            label += f"({sub[0]})"
        return label

    @staticmethod
    def _extract_quote(citation: str) -> Optional[str]:
        m = QUOTE_RE.search(citation)
        return m.group(1).strip() if m and len(m.group(1)) > 15 else None

    @staticmethod
    def _temporal_check(doc, event_date: str):
        if doc.validity_start and event_date < doc.validity_start:
            return False, (f"edition entered into force {doc.validity_start}, "
                           f"after the event")
        if doc.validity_end and event_date > doc.validity_end:
            return False, (f"edition ceased {doc.validity_end}, before the event")
        return True, ""

    # conservative lexical relevance between article text and proposition
    NORM_STOPWORDS = {"the", "of", "and", "a", "to", "in", "shall", "בית",
                      "משפט", "חוק", "החוק", "и", "в", "на", "не", "что",
                      "с", "по", "the"}

    @classmethod
    def _relevant(cls, article_text: str, proposition: str) -> bool:
        at = {w for w in re.findall(r"[\w\u0590-\u05FF]+",
                                    _normalize(article_text))
              if len(w) > 3 and w not in cls.NORM_STOPWORDS}
        pt = {w for w in re.findall(r"[\w\u0590-\u05FF]+",
                                    _normalize(proposition))
              if len(w) > 3 and w not in cls.NORM_STOPWORDS}
        if not pt:
            return True   # no proposition: nothing to contradict relevance
        return bool(at & pt)

    @staticmethod
    def _supports(article_text: str, conclusion: str):
        """Conservative conclusion support: explicit contradiction markers
        (negated duty in the article vs asserted obligation in the
        conclusion) -> CONTRADICTED; otherwise a shared-norm check that
        REFUSES to confirm entailment semantics it cannot read."""
        neg_art = re.search(r"לא|אינו|אסור|לרבות לא|not|אסור ש", article_text or "")
        obligation_conc = re.search(
            r"חייב|מחויב|обязан|должен|must|obliged|shall pay|חייב לשלם",
            conclusion or "", re.I)
        if neg_art and obligation_conc and not re.search(
                r"אלא אם|unless|если только", article_text or ""):
            # crude and conservative: only flags when the article text
            # contains a prohibition and the conclusion asserts an
            # obligation about the same normative subject
            shared = ArticleVerifier._relevant(article_text, conclusion)
            if shared:
                return "CONTRADICTED", (
                    "the article text contains prohibitive language while "
                    "the conclusion asserts an obligation; automated "
                    "entailment cannot confirm support")
        if not ArticleVerifier._relevant(article_text, conclusion):
            return "UNSUPPORTED", ("the article text shares no normative "
                                   "terms with the conclusion")
        return "SUPPORTED", ""
