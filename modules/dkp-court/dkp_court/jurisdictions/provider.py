# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.jurisdictions.provider — Jurisdiction Provider Interface (ТЗ §21).

Nothing Israel-specific may live in the universal kernel; every
jurisdiction ships as a self-contained package with: corpus references,
source hierarchy, precedent rules, procedural model, evidence rules,
responsibility rules, calendar/limits, currency, document forms and
applicability limits.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class SourceHierarchy:
    """Hierarchy of legal sources with precedence (ТЗ §21)."""
    levels: List[Dict[str, str]] = field(default_factory=list)
    # [{level: "1", kind: "basic_law", description: "..."}, ...]


@dataclass
class MonetaryLimit:
    kind: str                     # small_claims_limit | fee_percent | ...
    amount: Optional[float]
    effective_from: str
    effective_to: Optional[str] = None
    currency: str = "ILS"
    legal_basis: str = ""
    verification: str = "VERIFIED_OFFICIAL"   # or VERIFIED_SECONDARY
    sources: List[dict] = field(default_factory=list)


@dataclass
class CauseOfAction:
    action_id: str
    name: str
    elements: List[Dict[str, str]]   # [{id, description, doc_uid, article}]
    typical_remedies: List[str] = field(default_factory=list)
    allowed_in_small_claims: bool = True


@dataclass
class LimitationRule:
    years: float
    legal_basis: str
    notes: str = ""


class JurisdictionProvider(ABC):
    """The contract every jurisdiction package must implement."""

    code: str = "??"
    display_name: str = "Unknown"

    @abstractmethod
    def source_hierarchy(self) -> SourceHierarchy: ...

    @abstractmethod
    def monetary_limits(self, on_date: Optional[str] = None) -> List[MonetaryLimit]: ...

    @abstractmethod
    def small_claims_eligibility(self, claim: dict, filing_date: str,
                                 claimant_claims_this_year: int = 0) -> dict:
        """Jurisdiction check: competence over the claim (amount, claimant
        kind, claim type, yearly filing limits)."""

    @abstractmethod
    def limitation(self, action_id: str, cause_of_action_date: str) -> LimitationRule: ...

    @abstractmethod
    def causes_of_action(self) -> List[CauseOfAction]: ...

    @abstractmethod
    def procedure_model(self) -> List[str]:
        """Jurisdiction-specific stage list for the CourtFSM."""

    @abstractmethod
    def evidence_rules(self) -> dict: ...

    @abstractmethod
    def currency(self) -> str: ...

    @abstractmethod
    def document_forms(self) -> List[dict]: ...

    @abstractmethod
    def applicability_limits(self) -> List[str]:
        """Hard limits of what the system may autonomously process here
        (ТЗ §29: no criminal, family, life-threatening cases)."""
