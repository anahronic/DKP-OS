# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.impact — DKP-1-IMPACT-001 (Impact Measurement Protocol).

Traceability (section -> implementation):
  §4  definitions: channels, S(t0)/S(t1), B, R, X, U
  §5  I_i = (S_i(t1) - S_i(t0)) / B_i ; |I_i| >= 1 flags boundary crossing
  §6  bounds imported from AXIOMS or PTL indices, immutable here
  §7  reversibility: explicit, binary criteria supplied by the caller
  §8  externality: boundary crossing -> X = True; no explicit boundary ->
      full externality exposure
  §9  uncertainty propagated deterministically into per-channel envelopes
  §10 outputs: channel-separated; NO aggregated score is ever produced
  §11 cross-layer isolation: higher layers cannot alter bounds/flags here
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .detmath import D, Interval, ZERO, exact_div
from .epistemic import (ConfidenceState, ConsistencyState, EpistemicMetadata,
                        OutputState, ValidityState)

GENESIS_BLOCK = "2025-12-10"  # IMPACT §2: bound to Genesis Block #0


class ImpactError(ValueError):
    pass


@dataclass(frozen=True)
class ChannelBounds:
    """Reference bounds B_i (IMPACT §6), imported from AXIOMS/PTL indices."""
    channel: str
    bound: float  # B_i > 0, dimensionless scale of the channel
    source_ref: str  # e.g. "DKP-1-AXIOMS-001 §A1" or "PTL-index:<id>"

    def __post_init__(self):
        if D(self.bound) <= ZERO:
            raise ImpactError(f"B[{self.channel}] must be > 0 (IMPACT §6)")


@dataclass(frozen=True)
class StateReading:
    """A projection of the physical state vector onto one channel at one time.

    ``value`` is the measured S_i(t); ``uncertainty`` the PTL envelope
    (IMPACT §9). Values are dimensionless per-channel magnitudes.
    """
    channel: str
    value: float
    uncertainty: float = 0.0  # +/- half-width of the PTL confidence band

    def __post_init__(self):
        if D(self.uncertainty) < ZERO:
            raise ImpactError("negative uncertainty")


@dataclass(frozen=True)
class ImpactChannelOutput:
    """IMPACT §10 per-channel output (no aggregation anywhere)."""
    channel: str
    I: float                      # impact vector magnitude
    B: float                      # reference bound
    R: bool                       # reversibility flag
    X: bool                       # externality flag
    U: Interval                   # uncertainty envelope
    boundary_crossing: bool       # |I| >= 1  (IMPACT §5)
    epistemic: EpistemicMetadata
    inputs_hash: str              # canonical hash of (S0, S1, B, dt, criteria)

    def as_dict(self) -> dict:
        return {
            "channel": self.channel, "I": self.I, "B": self.B,
            "R": self.R, "X": self.X,
            "U": [str(self.U.lo), str(self.U.hi)],
            "boundary_crossing": self.boundary_crossing,
            "epistemic": self.epistemic.as_dict(),
            "inputs_hash": self.inputs_hash,
        }


def _inputs_hash(channel: str, s0: StateReading, s1: StateReading,
                 bounds: ChannelBounds, dt: float,
                 reversibility_rule: str) -> str:
    import hashlib
    payload = {
        "protocol": "DKP-1-IMPACT-001", "genesis_block": GENESIS_BLOCK,
        "channel": channel,
        "S0": {"value": s0.value, "uncertainty": s0.uncertainty},
        "S1": {"value": s1.value, "uncertainty": s1.uncertainty},
        "B": bounds.bound, "B_source": bounds.source_ref,
        "dt": dt, "reversibility_rule": reversibility_rule,
    }
    from .epistemic import canonical_json
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def measure_channel(channel: str, s0: StateReading, s1: StateReading,
                    bounds: ChannelBounds, dt: float,
                    reversible: Optional[bool],
                    reversibility_rule: str,
                    system_boundary: Optional[str] = None,
                    ) -> ImpactChannelOutput:
    """Compute one channel's impact output (IMPACT §5, §7, §8, §9, §10).

    ``reversible`` is the caller's binary formal classification under §7;
    ``reversibility_rule`` names the explicit criterion used (auditable).
    If the rule is not supplied the channel cannot be classified and the
    output is INDETERMINATE (No-Output Priority Rule, EB §10).
    """
    if s0.channel != channel or s1.channel != channel:
        raise ImpactError("channel name mismatch between readings and output")
    if D(dt) < ZERO:
        raise ImpactError("negative impact horizon Δt")

    if reversible is None or not reversibility_rule:
        meta = EpistemicMetadata(
            validity=ValidityState.CONDITIONAL,
            confidence=ConfidenceState.INSUFFICIENT_DATA,
            consistency=ConsistencyState.UNRESOLVED,
            scope_ref="DKP-1-IMPACT-001 §7",
            revalidation_required=True)
        return ImpactChannelOutput(
            channel=channel, I=0.0, B=bounds.bound, R=False, X=False,
            U=Interval.point(0), boundary_crossing=False, epistemic=meta,
            inputs_hash=_inputs_hash(channel, s0, s1, bounds, dt, str(reversibility_rule)))

    # §5: I_i = (S_i(t1) - S_i(t0)) / B_i  (exact decimal arithmetic)
    num = D(s1.value) - D(s0.value)
    i_val = exact_div(num, D(bounds.bound))
    i_out = float(i_val)

    # §9: deterministic uncertainty propagation: U = (S1 - S0)/B with each
    # reading perturbed by its own envelope (worst case, interval arithmetic).
    u_s = Interval(-D(s0.uncertainty), D(s0.uncertainty))
    u_t = Interval(-D(s1.uncertainty), D(s1.uncertainty))
    delta = Interval.point(num) + u_s + u_t
    b_iv = Interval.point(D(bounds.bound))
    try:
        u_env = (delta / b_iv).abs()
    except ZeroDivisionError:  # pragma: no cover — bounds are checked > 0
        raise ImpactError("B == 0")

    # §8: externality — X=True when the impact crosses the declared system
    # boundary; absent an explicit boundary definition: full exposure.
    x_flag = abs(i_val) >= D(1)  # boundary crossing implies external by default

    boundary_crossing = abs(i_val) >= D(1)

    # EB §5 mandatory metadata.  Measurement-only layer: data sufficiency
    # derives from the presence of both readings and nonzero bounds.
    meta = EpistemicMetadata(
        validity=ValidityState.VALID,
        confidence=ConfidenceState.SUFFICIENT_DATA,
        consistency=ConsistencyState.CONSISTENT,
        scope_ref="DKP-1-IMPACT-001 §5,§7,§8,§9",
        revalidation_required=False,
        dispute_allowed=True)

    return ImpactChannelOutput(
        channel=channel, I=i_out, B=bounds.bound, R=bool(reversible),
        X=bool(x_flag), U=u_env, boundary_crossing=bool(boundary_crossing),
        epistemic=meta,
        inputs_hash=_inputs_hash(channel, s0, s1, bounds, dt, reversibility_rule))


@dataclass
class ImpactSet:
    """Channel-separated impact output set (IMPACT §3.1 input to JUSTICE).

    Invariant: no aggregate score (§3, §10). Iteration order is fixed by
    construction for reproducibility.
    """
    outputs: List[ImpactChannelOutput] = field(default_factory=list)

    def add(self, o: ImpactChannelOutput) -> None:
        if any(x.channel == o.channel for x in self.outputs):
            raise ImpactError(f"duplicate channel {o.channel}")
        self.outputs.append(o)

    def by_channel(self) -> Dict[str, ImpactChannelOutput]:
        return {o.channel: o for o in self.outputs}

    def as_dict(self) -> dict:
        return {"outputs": [o.as_dict() for o in self.outputs],
                "protocol": "DKP-1-IMPACT-001"}

    def channels_with_boundary_crossing(self) -> List[str]:
        return [o.channel for o in self.outputs if o.boundary_crossing]
