# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.identity — DKP-1-IDENTITY-001 (Identity & Subject Protocol).

Traceability (section -> implementation):
  §3.1 Subject — functional definition; humans, legal entities, collectives,
      automated systems, hybrid assemblies.
  §3.3 Responsibility — persistent causal linkage, independent of intent.
  §4   Identity Binding Invariant — every impact has >= 1 attributable
      subject through an auditable causal chain.
  §4.1 Minimum Attribution Confidence — NO_ATTRIBUTION with
      INSUFFICIENT_DATA preferred over degraded attribution; no enforcement
      cascade downstream.
  §5   Delegation transfers execution, not responsibility; automated
      mechanisms are proxy-subjects, attributed to the originating subject.
  §6   Collective subjects — responsibility distributed proportionally to
      measurable causal contribution.
  §7   Temporal persistence conditions (a/b/c).
  §8   Cascading impact attribution conditions (a/b/c).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .detmath import D, ZERO, exact_div
from .epistemic import (ConfidenceState, ConsistencyState, EpistemicMetadata,
                        OutputState, ValidityState)


class IdentityError(ValueError):
    pass


MIN_ATTRIBUTION_CONFIDENCE = D("0.5")  # configurable per DKP-8-SIMULATION-001 calibration


@dataclass(frozen=True)
class Subject:
    subject_id: str
    kind: str  # human | legal_entity | collective | automated_system | hybrid
    proxy_for: Optional[str] = None  # automated systems: originating subject (§5)

    def effective_id(self) -> str:
        """§5: proxy-subjects attribute to their originating subject."""
        return self.proxy_for or self.subject_id


@dataclass(frozen=True)
class AttributionBinding:
    """§3.2 + §4: causal binding of one subject to one impact channel."""
    channel: str
    subject_id: str
    weight: float            # responsibility weight, 0 < w, sum per channel = 1
    causal_chain: str       # auditable description / reference of the chain (§4)
    temporal_persistence: bool = True   # §7
    cascade: bool = False    # §8 cascading attribution


@dataclass(frozen=True)
class ResponsibilityOutput:
    """§4 output per channel: attribution set + epistemic metadata."""
    channel: str
    bindings: List[AttributionBinding]
    state: OutputState       # COMPUTED | NO_ATTRIBUTION | INDETERMINATE
    epistemic: EpistemicMetadata
    reason: Optional[str] = None
    confidence: float = 1.0

    def weights(self) -> Dict[str, float]:
        return {b.subject_id: float(b.weight) for b in self.bindings}

    def as_dict(self) -> dict:
        return {
            "channel": self.channel,
            "state": self.state.value,
            "bindings": [
                {"subject": b.subject_id, "weight": str(b.weight),
                 "causal_chain": b.causal_chain, "cascade": b.cascade}
                for b in self.bindings],
            "confidence": str(self.confidence),
            "reason": self.reason,
            "epistemic": self.epistemic.as_dict(),
        }


def bind_responsibility(channel: str,
                        proposals: List[AttributionBinding],
                        confidence: float = 1.0,
                        ) -> ResponsibilityOutput:
    """Compute the responsibility binding for one impact channel.

    Implements §4 (every impact attributable), §4.1 (NO_ATTRIBUTION
    preferred over degraded attribution), §6 (proportional distribution).

    Normalisation: if proposed weights do not sum to 1 they are renormalised
    proportionally to their measurable causal contribution (§6); the raw
    weights are retained in the bindings list before normalisation via
    :func:`normalise_weights`.
    """
    scope = "DKP-1-IDENTITY-001 §4,§4.1,§6"
    if not proposals:
        meta = EpistemicMetadata(
            validity=ValidityState.CONDITIONAL,
            confidence=ConfidenceState.INSUFFICIENT_DATA,
            consistency=ConsistencyState.UNRESOLVED,
            scope_ref=scope, revalidation_required=True)
        # §4.1b: no enforcement cascade — caller must defer enforcement.
        return ResponsibilityOutput(
            channel=channel, bindings=[], state=OutputState.NO_ATTRIBUTION,
            epistemic=meta, reason="no attribution proposals supplied",
            confidence=0.0)

    if D(confidence) < MIN_ATTRIBUTION_CONFIDENCE:
        meta = EpistemicMetadata(
            validity=ValidityState.CONDITIONAL,
            confidence=ConfidenceState.INSUFFICIENT_DATA,
            consistency=ConsistencyState.UNRESOLVED,
            scope_ref=scope, revalidation_required=True)
        return ResponsibilityOutput(
            channel=channel, bindings=[], state=OutputState.NO_ATTRIBUTION,
            epistemic=meta, reason="attribution confidence below minimum "
                                   "admissibility threshold",
            confidence=confidence)

    weights = normalise_weights([float(p.weight) for p in proposals])
    bindings = [
        AttributionBinding(
            channel=p.channel, subject_id=p.subject_id,
            weight=weights[i], causal_chain=p.causal_chain,
            temporal_persistence=p.temporal_persistence, cascade=p.cascade)
        for i, p in enumerate(proposals)
    ]
    meta = EpistemicMetadata(
        validity=ValidityState.VALID,
        confidence=ConfidenceState.SUFFICIENT_DATA,
        consistency=ConsistencyState.CONSISTENT,
        scope_ref=scope, revalidation_required=False)
    return ResponsibilityOutput(
        channel=channel, bindings=bindings, state=OutputState.COMPUTED,
        epistemic=meta, confidence=confidence)


def normalise_weights(weights: List[float]) -> List[float]:
    """§6: distribution proportional to measurable causal contribution.

    Deterministic: renormalisation uses exact decimal division; ties keep
    input order (stable).  Zero-sum input raises (cannot distribute).
    """
    if not weights:
        return []
    raw = [D(w) for w in weights]
    if any(w < ZERO for w in raw):
        raise IdentityError("negative responsibility weight")
    total = sum(raw)
    if total == ZERO:
        raise IdentityError("responsibility weights sum to zero")
    return [float(exact_div(w, total)) for w in raw]
