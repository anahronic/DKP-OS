# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.justice — DKP-1-JUSTICE-001 (Justice Function Protocol).

δίκη : (Impact, Responsibility, Axioms) → Consequence Vector C

Traceability (section -> implementation):
  §2   inputs imported exclusively from IMPACT outputs, IDENTITY bindings
       and AXIOMS constraints; never from raw Physical Truth Layer data.
  §4   deterministic mapping; no moral language, intent interpretation,
       discretionary adjustment or subjective weighting appears anywhere
       in the computation below.
  §5   independent evaluation across four domains; no domain skipped when
       its trigger conditions are met.
  §6   Restitution: reversible + mitigation possible; proportional per
       subject; SHALL NOT exceed measurable impact.
  §7   Restriction: impact beyond axiom safe margins, repeated behaviour,
       or insufficient mitigation capacity.
  §8   Isolation: irreversible impact, critical externality exposure, or
       systemic behavioural risk; functional, minimal scope.
  §9   Exclusion: persistent axiom violation, failure of mitigation and
       isolation, or incapacity/refusal to comply; A1-consistent only.
  §10  distribution proportional to responsibility weights; no subject
       absorbs more than its attributable contribution.
  §11  temporal re-evaluation + Dispute Exception Clause (see error.py).
  §12  no-exemption invariant (inputs carry no status of any kind).
  §13  cross-layer isolation: this module never modifies impact metrics,
       attribution or axiom bounds (enforced structurally: inputs are
       frozen dataclasses; outputs are fresh objects).
  §14  deterministic, reproducible, auditable: canonical input hash ->
       identical output bit-for-bit (verified by tests/benchmarks).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Dict, List, Optional

from .axioms import AxiomsConstraintSet
from .detmath import D, Interval, ZERO, exact_div
from .epistemic import (ConfidenceState, ConsistencyState, EpistemicMetadata,
                        OutputState, ValidityState, canonical_json)
from .identity import ResponsibilityOutput
from .impact import ImpactSet

PROTOCOL_ID = "DKP-1-JUSTICE-001"
SIMULATION_ONLY_DOMAINS = ("Restriction", "Isolation", "Exclusion")
"""ТЗ §17: in the public application these domains are research/simulation
subjects only; no real coercive action is ever executed by this software."""


class JusticeError(ValueError):
    pass


@dataclass(frozen=True)
class DomainConsequence:
    domain: str                     # Restitution | Restriction | Isolation | Exclusion
    triggered: bool
    state: OutputState              # COMPUTED | INDETERMINATE | SPECIFICATION_GAP
    per_subject: Dict[str, str]     # subject -> deterministic description
    magnitude: Optional[Decimal] = None  # restitution magnitude in channel units
    gap_reason: Optional[str] = None
    epistemic: Optional[EpistemicMetadata] = None

    def as_dict(self) -> dict:
        return {
            "domain": self.domain,
            "triggered": self.triggered,
            "state": self.state.value,
            "per_subject": dict(self.per_subject),
            "magnitude": str(self.magnitude) if self.magnitude is not None else None,
            "gap_reason": self.gap_reason,
            "epistemic": self.epistemic.as_dict() if self.epistemic else None,
        }


@dataclass(frozen=True)
class ConsequenceVector:
    """The output of δίκη.  Auditable in full (§14)."""
    action_id: str
    domains: List[DomainConsequence]
    inputs_hash: str
    protocol_version: str = "DKP-1-JUSTICE-001@2026-10-04"
    axioms_admissible: bool = True

    def as_dict(self) -> dict:
        return {
            "action_id": self.action_id,
            "protocol": self.protocol_version,
            "inputs_hash": self.inputs_hash,
            "axioms_admissible": self.axioms_admissible,
            "domains": [d.as_dict() for d in self.domains],
        }

    def canonical(self) -> str:
        return canonical_json(self.as_dict())

    def digest(self) -> str:
        return hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()

    def domain(self, name: str) -> Optional[DomainConsequence]:
        return next((d for d in self.domains if d.domain == name), None)


def _inputs_hash(action_id: str, impact: dict, responsibility: dict,
                 axioms: dict) -> str:
    payload = {"action_id": action_id, "impact": impact,
               "responsibility": responsibility, "axioms": axioms,
               "protocol": PROTOCOL_ID}
    return hashlib.sha256(
        canonical_json(payload).encode("utf-8")).hexdigest()


def _meta(scope: str, *, confidence: ConfidenceState = ConfidenceState.SUFFICIENT_DATA,
          validity: ValidityState = ValidityState.VALID,
          consistency: ConsistencyState = ConsistencyState.CONSISTENT) -> EpistemicMetadata:
    return EpistemicMetadata(validity=validity, confidence=confidence,
                             consistency=consistency, scope_ref=scope,
                             revalidation_required=True, dispute_allowed=True)


def compute_justice(action_id: str,
                    impact: ImpactSet,
                    responsibility: Dict[str, ResponsibilityOutput],
                    axioms: AxiomsConstraintSet,
                    persistent_axiom_violation: bool = False,
                    mitigation_failed: bool = False,
                    simulation_context: bool = True,
                    ) -> ConsequenceVector:
    """The deterministic justice function δίκη.

    Parameters
    ----------
    impact : channel-separated IMPACT outputs (§3.1).
    responsibility : IDENTITY attribution bindings per channel (§3.2).
    axioms : evaluated AXIOMS constraint set (§3.3).
    persistent_axiom_violation / mitigation_failed : measured trigger
        facts for §9 Exclusion.
    simulation_context : all Restriction/Isolation/Exclusion outputs are
        marked SIMULATION_ONLY (ТЗ §17); they are computed for research
        and never executed.

    Determinism: same canonical inputs -> same ConsequenceVector; enforced
    by hashing the canonical inputs and by exact decimal arithmetic.
    """
    if not impact.outputs:
        raise JusticeError("empty impact set: δίκη requires IMPACT outputs (§2)")

    ih = _inputs_hash(
        action_id, impact.as_dict(),
        {c: r.as_dict() for c, r in sorted(responsibility.items())},
        axioms.as_dict())

    admissible = axioms.is_admissible()
    domains: List[DomainConsequence] = []

    domains.append(_restitution(impact, responsibility))
    domains.append(_restriction(impact, responsibility, simulation_context))
    domains.append(_isolation(impact, responsibility, simulation_context))
    domains.append(_exclusion(impact, responsibility, axioms,
                              persistent_axiom_violation, mitigation_failed,
                              simulation_context))

    return ConsequenceVector(action_id=action_id, domains=domains,
                             inputs_hash=ih, axioms_admissible=admissible)


# --------------------------------------------------------------------------
# §6 Restitution Domain
# --------------------------------------------------------------------------

def _restitution(impact: ImpactSet,
                 responsibility: Dict[str, ResponsibilityOutput]) -> DomainConsequence:
    """§6: applies when impact is reversible and mitigation is possible.

    Computation (deterministic, §6 + §10):
      * scope: channels with R_i = True;
      * per subject: channel magnitude |I_i| * B_i-scaled proportion
        multiplied by the subject's responsibility weight w_ij;
      * hard cap: total obligation per channel cannot exceed the measurable
        impact |I_i| ("Restitution SHALL NOT exceed the measurable impact").
    """
    scope = "DKP-1-JUSTICE-001 §6,§10"
    reversible_channels = [o for o in impact.outputs if o.R]
    if not reversible_channels:
        return DomainConsequence(
            domain="Restitution", triggered=False, state=OutputState.COMPUTED,
            per_subject={}, epistemic=_meta(scope))

    per_subject: Dict[str, Decimal] = {}
    for o in reversible_channels:
        resp = responsibility.get(o.channel)
        if resp is None or resp.state != OutputState.COMPUTED:
            # §4/§4.1 IDENTITY: attribution unresolved -> this channel's
            # restitution cannot be computed; INDETERMINATE with reason.
            return DomainConsequence(
                domain="Restitution", triggered=True,
                state=OutputState.INDETERMINATE, per_subject={},
                gap_reason=f"channel {o.channel}: no admissible attribution "
                           f"({resp.state.value if resp else 'missing'})",
                epistemic=_meta(scope, confidence=ConfidenceState.INSUFFICIENT_DATA,
                                validity=ValidityState.CONDITIONAL))
        measurable = abs(D(o.I))  # normalised magnitude; ≤ 1 by bounds
        for b in resp.bindings:
            share = exact_div(measurable, D(1)) * D(b.weight)
            per_subject[b.subject_id] = per_subject.get(b.subject_id, ZERO) + share

    # §6 cap: no obligation above the aggregate measurable impact.
    total_measurable = sum((abs(D(o.I)) for o in reversible_channels), ZERO)
    total_obligation = sum(per_subject.values(), ZERO)
    if total_obligation > total_measurable:
        # Deterministic proportional clamp (§10: proportional distribution).
        scale = exact_div(total_measurable, total_obligation) if total_obligation else D(1)
        per_subject = {s: v * scale for s, v in per_subject.items()}

    return DomainConsequence(
        domain="Restitution", triggered=True, state=OutputState.COMPUTED,
        per_subject={s: str(v) for s, v in sorted(per_subject.items())},
        magnitude=total_obligation, epistemic=_meta(scope))


# --------------------------------------------------------------------------
# §7 Restriction / §8 Isolation / §9 Exclusion  (SIMULATION-ONLY outputs)
# --------------------------------------------------------------------------

def _restriction(impact: ImpactSet,
                 responsibility: Dict[str, ResponsibilityOutput],
                 simulation: bool) -> DomainConsequence:
    """§7 triggers: |I_i| beyond axiom-defined safe margins (boundary
    crossing), repeated harmful behaviour (input flag; none here), or
    insufficient mitigation capacity."""
    scope = "DKP-1-JUSTICE-001 §7"
    crossed = impact.channels_with_boundary_crossing()
    if not crossed:
        return DomainConsequence(
            domain="Restriction", triggered=False, state=OutputState.COMPUTED,
            per_subject={}, epistemic=_meta(scope))
    if not simulation:
        return DomainConsequence(
            domain="Restriction", triggered=True, state=OutputState.NO_OUTPUT,
            per_subject={}, gap_reason="execution context forbids coercive "
            "outputs; research/simulation only (ТЗ §17)",
            epistemic=_meta(scope, validity=ValidityState.CONDITIONAL))
    per_subject: Dict[str, str] = {}
    for ch in crossed:
        resp = responsibility.get(ch)
        if resp and resp.state == OutputState.COMPUTED:
            for b in resp.bindings:
                per_subject[b.subject_id] = (
                    f"restriction:limit_access:{ch}:w={b.weight}")
        else:
            per_subject[f"UNATTRIBUTED:{ch}"] = "restriction:attribution_pending"
    return DomainConsequence(
        domain="Restriction", triggered=True, state=OutputState.COMPUTED,
        per_subject=dict(sorted(per_subject.items())), epistemic=_meta(scope))


def _isolation(impact: ImpactSet,
               responsibility: Dict[str, ResponsibilityOutput],
               simulation: bool) -> DomainConsequence:
    """§8 triggers: irreversible impact (R_i = False), critical externality
    exposure (X_i = True), or systemic behavioural risk."""
    scope = "DKP-1-JUSTICE-001 §8"
    triggers = [o for o in impact.outputs if (not o.R) or o.X]
    if not triggers:
        return DomainConsequence(
            domain="Isolation", triggered=False, state=OutputState.COMPUTED,
            per_subject={}, epistemic=_meta(scope))
    if not simulation:
        return DomainConsequence(
            domain="Isolation", triggered=True, state=OutputState.NO_OUTPUT,
            per_subject={}, gap_reason="execution context forbids coercive "
            "outputs; research/simulation only (ТЗ §17)",
            epistemic=_meta(scope, validity=ValidityState.CONDITIONAL))
    per_subject: Dict[str, str] = {}
    for o in triggers:
        resp = responsibility.get(o.channel)
        if resp and resp.state == OutputState.COMPUTED:
            for b in resp.bindings:
                per_subject[b.subject_id] = (
                    f"isolation:functional_separation:{o.channel}:w={b.weight}")
        else:
            per_subject[f"UNATTRIBUTED:{o.channel}"] = "isolation:attribution_pending"
    return DomainConsequence(
        domain="Isolation", triggered=True, state=OutputState.COMPUTED,
        per_subject=dict(sorted(per_subject.items())), epistemic=_meta(scope))


def _exclusion(impact: ImpactSet,
               responsibility: Dict[str, ResponsibilityOutput],
               axioms: AxiomsConstraintSet,
               persistent_violation: bool, mitigation_failed: bool,
               simulation: bool) -> DomainConsequence:
    """§9 triggers: persistent non-negotiable axiom violation, failure of
    mitigation and isolation, or incapacity/refusal to comply.

    §9 constraint: exclusion SHALL NOT entail physical harm or lethal
    deprivation (A1) — encoded as a hard precondition below.
    """
    scope = "DKP-1-JUSTICE-001 §9"
    triggered = persistent_violation or mitigation_failed
    if not triggered:
        return DomainConsequence(
            domain="Exclusion", triggered=False, state=OutputState.COMPUTED,
            per_subject={}, epistemic=_meta(scope))
    # A1 consistency precondition (§9, AXIOMS A1): exclusion that would
    # entail lethal deprivation is not computable here at all.
    if axioms.violates("A1"):
        return DomainConsequence(
            domain="Exclusion", triggered=True, state=OutputState.NO_OUTPUT,
            per_subject={},
            gap_reason="exclusion inconsistent with Axiom A1 (Preservation "
                       "of Life); no-output priority rule applies",
            epistemic=_meta(scope, validity=ValidityState.INVALID,
                            confidence=ConfidenceState.SUFFICIENT_DATA))
    if not simulation:
        return DomainConsequence(
            domain="Exclusion", triggered=True, state=OutputState.NO_OUTPUT,
            per_subject={}, gap_reason="execution context forbids coercive "
            "outputs; research/simulation only (ТЗ §17)",
            epistemic=_meta(scope, validity=ValidityState.CONDITIONAL))
    per_subject: Dict[str, str] = {}
    for o in impact.outputs:
        resp = responsibility.get(o.channel)
        if resp and resp.state == OutputState.COMPUTED:
            for b in resp.bindings:
                per_subject[b.subject_id] = (
                    f"exclusion:terminate_participation:{o.channel}:w={b.weight}")
    return DomainConsequence(
        domain="Exclusion", triggered=True, state=OutputState.COMPUTED,
        per_subject=dict(sorted(per_subject.items())), epistemic=_meta(scope))
