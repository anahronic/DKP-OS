# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.epistemic — epistemic states per DKP-1-EPISTEMIC-BOUNDARIES-001.

Traceability:
  §5  Mandatory Output Classification (validity, confidence, consistency + fields)
  §5.x Mandatory Completeness Enforcement
  §7  Dispute Protocol (7.1 triggers, 7.2 behaviour)
  §10 No-Output Priority Rule
"""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum


class ValidityState(str, Enum):
    VALID = "VALID"
    CONDITIONAL = "CONDITIONAL"
    INVALID = "INVALID"


class ConfidenceState(str, Enum):
    SUFFICIENT_DATA = "SUFFICIENT_DATA"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    DEGRADED_SIGNAL = "DEGRADED_SIGNAL"


class ConsistencyState(str, Enum):
    CONSISTENT = "CONSISTENT"
    ORACLE_CONFLICT = "ORACLE_CONFLICT"
    UNRESOLVED = "UNRESOLVED"


class OutputState(str, Enum):
    """Computation-level outcome states used across engines.

    INDETERMINATE — inputs admissible but do not determine a unique result.
    SPECIFICATION_GAP — protocols define no computation for the required step.
    NO_OUTPUT — No-Output Priority Rule (EB §10): preferred over degraded
      output in critical contexts.
    NO_ATTRIBUTION — IDENTITY §4.1: attribution confidence below the minimum
      admissibility threshold; no enforcement cascade downstream.
    """
    COMPUTED = "COMPUTED"
    INDETERMINATE = "INDETERMINATE"
    SPECIFICATION_GAP = "SPECIFICATION_GAP"
    NO_OUTPUT = "NO_OUTPUT"
    NO_ATTRIBUTION = "NO_ATTRIBUTION"


MANDATORY_FIELDS = ("validity", "confidence", "consistency", "scope_ref",
                    "revalidation_required", "dispute_allowed")


@dataclass(frozen=True)
class EpistemicMetadata:
    """The full mandatory set of EB §5. An output lacking it is INVALID for
    operational use (EB §5.x), checked by :func:`is_operationally_valid`."""
    validity: ValidityState
    confidence: ConfidenceState
    consistency: ConsistencyState
    scope_ref: str
    revalidation_required: bool = False
    dispute_allowed: bool = True

    def as_dict(self) -> dict:
        d = asdict(self)
        d["validity"] = self.validity.value
        d["confidence"] = self.confidence.value
        d["consistency"] = self.consistency.value
        return d


def is_operationally_valid(meta: EpistemicMetadata) -> bool:
    """EB §5.x: completeness enforcement at the production layer."""
    return (meta.validity in (ValidityState.VALID, ValidityState.CONDITIONAL)
            and meta.confidence == ConfidenceState.SUFFICIENT_DATA
            and meta.consistency != ConsistencyState.ORACLE_CONFLICT
            and bool(meta.scope_ref))


# Canonical, deterministic JSON serialisation (sorted keys) for audit hashes.
def canonical_json(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)
