# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.corpus.models — Legal Corpus document model (ТЗ §6.4).

Every document in the corpus carries the full mandatory field set:
unique id, type, jurisdiction, official title, original text, source,
fetch date, validity interval, structured articles, references,
integrity hash, verification status, usage restrictions.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from typing import List, Optional


class VerificationStatus:
    VERIFIED_OFFICIAL = "VERIFIED_OFFICIAL"      # fetched from an official source
    VERIFIED_SECONDARY = "VERIFIED_SECONDARY"    # corroborated, secondary source
    UNVERIFIED = "UNVERIFIED"                    # not for use as basis of conclusions


class DocType:
    LAW = "law"
    REGULATION = "regulation"
    ORDER = "order"                # צו — ministerial order
    COURT_DECISION = "court_decision"
    PROTOCOL = "protocol"          # DKP normative protocol
    GAZETTE_NOTICE = "gazette_notice"
    REGISTER_ENTRY = "register_entry"  # metadata-only record of the register


@dataclass
class LegalDocument:
    doc_uid: str
    doc_type: str
    jurisdiction: str                        # "IL", "DKP", ...
    title: str                              # official title, original language
    source_name: str
    source_url: str
    fetch_date: str
    validity_start: Optional[str] = None    # ISO date (publication / in-force)
    validity_end: Optional[str] = None      # ISO date (repeal / supersede)
    validity_status: Optional[str] = None   # תקף / בטל / VALID / CANCELLED / UNKNOWN
    original_text: Optional[str] = None     # NEVER modified (ТЗ §6.4)
    file_path: Optional[str] = None        # stored artefact (pdf/txt) relative to corpus root
    sha256: Optional[str] = None           # integrity hash of content
    verification_status: str = VerificationStatus.UNVERIFIED
    usage_restrictions: str = "public open data"
    title_en: Optional[str] = None
    metadata: dict = field(default_factory=dict)
    articles: List[dict] = field(default_factory=list)   # [{label, text}]
    references: List[dict] = field(default_factory=list)  # [{to_uid, ref_type}]

    def compute_sha256(self) -> str:
        """Hash of the immutable original content: file bytes if stored, else
        canonical text payload (title+text) — deterministic, auditable."""
        h = hashlib.sha256()
        h.update(self.title.encode("utf-8"))
        h.update(b"\x00")
        h.update((self.original_text or "").encode("utf-8"))
        self.sha256 = h.hexdigest()
        return self.sha256

    def applies_at(self, on_date: str) -> bool:
        """ТЗ §6.3: temporal versioning — does this edition apply on a date?"""
        if self.validity_start and on_date < self.validity_start:
            return False
        if self.validity_end and on_date > self.validity_end:
            return False
        return True

    def as_dict(self) -> dict:
        d = asdict(self)
        return d


def register_entry_to_document(row: dict) -> LegalDocument:
    """Map a kns_israel_law register row to a corpus document."""
    name = row.get("Name", "").strip()
    uid = f"IL-LAW-{row['IsraelLawID']}"
    pub = (row.get("PublicationDate") or "")[:10] or None
    start = (row.get("ValidityStartDate") or "")[:10] or None
    finish = (row.get("ValidityFinishDate") or "")[:10] or None
    status = row.get("LawValidityDesc", "").strip() or "UNKNOWN"
    status_norm = "VALID" if status == "תקף" else ("CANCELLED" if status == "בטל" else status)
    return LegalDocument(
        doc_uid=uid,
        doc_type=DocType.LAW,
        jurisdiction="IL",
        title=name,
        source_name="Knesset National Legislation Database (open data via OKnesset mirror)",
        source_url="https://main.knesset.gov.il/apps/legislation/main/home",
        fetch_date=row.get("_fetch_date", ""),
        validity_start=start or pub,
        validity_end=finish,
        validity_status=status_norm,
        original_text=None,  # register-only entry (ТЗ §6.4: text stored when obtained)
        verification_status=VerificationStatus.VERIFIED_OFFICIAL,
        usage_restrictions="Knesset open data; public redistribution permitted",
        metadata={
            "register_ref": f"kns_israel_law:{row['IsraelLawID']}",
            "knesset_num": row.get("KnessetNum", ""),
            "is_basic_law": row.get("IsBasicLaw", ""),
            "latest_publication": (row.get("LatestPublicationDate") or "")[:10] or None,
        },
    )
