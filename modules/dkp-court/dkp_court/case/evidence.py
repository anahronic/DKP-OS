# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.case.evidence — Evidence Engine (ТЗ §10).

Supported materials: contracts, invoices, receipts, bank documents,
photos, video, audio, e-mails, correspondence, witness statements,
digital signatures, external sensor data, government documents.

Per-evidence analysis: origin, integrity, relevance, admissibility,
temporal applicability, reliability limits.

Discipline (ТЗ §10):
  * a file hash proves the file is unchanged after registration — it says
    NOTHING about the truth of its content (``hash_scope`` field);
  * a synthetic-content detector may only *flag*, never declare a piece
    of evidence forged (``synthetic_flag`` vs ``authenticity``);
  * corroboration/contradiction graph between evidence items;
  * user documents are NEVER "Physical Truth Layer verified data"
    (DKP-0-ORACLE-001 compliance) — see ``oracle_status``.
"""
from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional


class Admissibility:
    ADMISSIBLE = "ADMISSIBLE"
    INADMISSIBLE = "INADMISSIBLE"
    UNDETERMINED = "UNDETERMINED"


class OracleStatus:
    """ТЗ §10: user documents are not PTL-verified without the protocol."""
    NOT_PTL_VERIFIED = "NOT_PTL_VERIFIED"        # default for user evidence
    PTL_VERIFIED = "PTL_VERIFIED"                # only via DKP Oracle protocol
    INTEGRATION_PENDING = "INTEGRATION_PENDING"  # Oracle adapter not connected


EVIDENCE_TYPES = [
    "contract", "invoice", "receipt", "bank_document", "photo", "video",
    "audio", "email", "correspondence", "witness_statement",
    "digital_signature", "sensor_data", "government_document", "other",
]


@dataclass
class EvidenceItem:
    evidence_id: str
    kind: str                       # EVIDENCE_TYPES
    title: str
    submitted_by: str               # "A" | "B" | "neutral"
    registered_at: float = field(default_factory=time.time)
    sha256: Optional[str] = None    # integrity of the registered bytes
    hash_scope: str = ("immutability of registered bytes only; "
                       "NOT authenticity or truth of content")
    origin: str = ""                # provenance description
    relevance: str = ""             # which facts it bears on
    admissibility: str = Admissibility.UNDETERMINED
    admissibility_reason: str = ""
    temporal_applicability: Optional[dict] = None  # {valid_from, valid_to}
    reliability_limits: List[str] = field(default_factory=list)
    synthetic_flag: Optional[str] = None   # detector output: "possible_synthetic" | None
    authenticity: str = "UNASSESSED"       # NEVER auto-set to "forged"
    oracle_status: str = OracleStatus.NOT_PTL_VERIFIED
    supports_statement_ids: List[str] = field(default_factory=list)
    contradicts_statement_ids: List[str] = field(default_factory=list)
    storage_path: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "evidence_id": self.evidence_id, "kind": self.kind,
            "title": self.title, "submitted_by": self.submitted_by,
            "sha256": self.sha256, "hash_scope": self.hash_scope,
            "origin": self.origin, "relevance": self.relevance,
            "admissibility": self.admissibility,
            "admissibility_reason": self.admissibility_reason,
            "temporal_applicability": self.temporal_applicability,
            "reliability_limits": self.reliability_limits,
            "synthetic_flag": self.synthetic_flag,
            "authenticity": self.authenticity,
            "oracle_status": self.oracle_status,
            "supports": self.supports_statement_ids,
            "contradicts": self.contradicts_statement_ids,
        }


def register_evidence(data: bytes, kind: str, title: str, submitted_by: str,
                     **kwargs) -> EvidenceItem:
    """Register a piece of evidence: hash the bytes, record provenance."""
    if kind not in EVIDENCE_TYPES:
        raise ValueError(f"unsupported evidence kind: {kind}")
    sha = hashlib.sha256(data).hexdigest()
    ev = EvidenceItem(
        evidence_id=f"EV-{uuid.uuid4().hex[:12]}", kind=kind, title=title,
        submitted_by=submitted_by, sha256=sha, **kwargs)
    return ev


@dataclass
class CorroborationEdge:
    from_ev: str
    to_ev: str
    relation: str   # corroborates | contradicts | duplicates


class EvidenceGraph:
    """Corroboration/contradiction graph among evidence items (ТЗ §10)."""

    def __init__(self) -> None:
        self.items: Dict[str, EvidenceItem] = {}
        self.edges: List[CorroborationEdge] = []

    def add(self, item: EvidenceItem) -> None:
        self.items[item.evidence_id] = item

    def link(self, from_ev: str, to_ev: str, relation: str) -> None:
        if relation not in ("corroborates", "contradicts", "duplicates"):
            raise ValueError(f"bad relation: {relation}")
        if from_ev not in self.items or to_ev not in self.items:
            raise KeyError("unknown evidence id in link")
        self.edges.append(CorroborationEdge(from_ev, to_ev, relation))

    def admissible(self) -> List[EvidenceItem]:
        return [self.items[k] for k in sorted(self.items)
                if self.items[k].admissibility == Admissibility.ADMISSIBLE]

    def independent_corroboration(self, statement_id: str,
                                  submitted_by: str) -> int:
        """Count corroborations of a statement by evidence items that are
        independent: submitted by different parties or by the neutral side,
        linked by 'corroborates' edges without duplication."""
        seen: set = set()
        count = 0
        for it in self.admissible():
            if statement_id in it.supports_statement_ids and \
               (it.submitted_by != submitted_by or it.submitted_by == "neutral"):
                key = (it.submitted_by, it.kind)
                if key not in seen:
                    seen.add(key)
                    count += 1
        # corroborating duplicates collapse into one independent support
        dup_targets = {e.to_ev for e in self.edges if e.relation == "duplicates"}
        count -= sum(1 for it in self.admissible()
                     if it.evidence_id in dup_targets
                     and statement_id in it.supports_statement_ids
                     and it.submitted_by != submitted_by)
        return max(0, count)

    def contradictions_of(self, statement_id: str) -> int:
        return sum(1 for it in self.admissible()
                   if statement_id in it.contradicts_statement_ids)

    def as_dict(self) -> dict:
        return {
            "items": [self.items[k].as_dict() for k in sorted(self.items)],
            "edges": [{"from": e.from_ev, "to": e.to_ev,
                       "relation": e.relation} for e in self.edges],
        }


def assess_admissibility(item: EvidenceItem, jurisdiction_rules=None) -> EvidenceItem:
    """Small-claims admissibility rule (IL): Courts Law [Consolidated
    Version] 5744-1984 s.62(a) — the small claims court may accept any
    evidence even if inadmissible under the Evidence Ordinance, except
    derogating from state witness immunities.  Structured rules from the
    jurisdiction provider refine this; by default the item is admitted
    unless the rules say otherwise.

    The synthetic-content detector never marks an item forged: at most it
    sets ``synthetic_flag`` and a reliability limit.
    """
    if item.synthetic_flag:
        item.reliability_limits.append(
            "synthetic-content detector flagged this item; flag is an "
            "indication, not a finding")
    rules = jurisdiction_rules or {}
    verdict = rules.get("default", Admissibility.ADMISSIBLE)
    for rule in rules.get("rules", []):
        if rule.get("applies", lambda it: False)(item):
            verdict = rule["verdict"]
            item.admissibility_reason = rule.get("reason", "")
            break
    item.admissibility = verdict
    if not item.admissibility_reason:
        item.admissibility_reason = (
            "IL Courts Law 5744-1984 s.62(a): small claims evidentiary "
            "flexibility; admissible unless excluded by specific rule")
    return item
