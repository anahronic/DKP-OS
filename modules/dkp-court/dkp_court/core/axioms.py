# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.axioms — DKP-1-AXIOMS-001 (Axioms Protocol).

Traceability (section -> implementation):
  §3   Axiom structure: forbidden states or hard priority orderings — they
       are constraints, never utility terms.
  §4   Core axioms A1..A7 with A1a (risk symmetry).
  §5   Evaluation rules: constraints evaluated before any optimisation;
       not additive; conflicts resolved only by higher priority.
  §6   Fixed non-negotiable priority ordering (table mirrored below).
  §7   Prohibited interpretations (no weighted trade-offs) — the engine
       exposes *constraint evaluation only* and no score of any kind.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Dict, List, Optional


class AxiomPriority(IntEnum):
    """AXIOMS §6 — fixed, non-negotiable priority ordering."""
    A1 = 1  # Preservation of Life
    A2 = 2  # Systemic Sustainability
    A3 = 3  # Physical Reality Supremacy
    A4 = 4  # Irreversibility Aversion
    A5 = 5  # Externality Accountability
    A6 = 6  # Truth Priority
    A7 = 7  # Minimum Suffering Constraint


AXIOM_DESCRIPTIONS: Dict[str, str] = {
    "A1": "Preservation of Life",
    "A1a": "Risk Symmetry and Voluntary Lethal Risk",
    "A2": "Systemic Sustainability",
    "A3": "Physical Reality Supremacy",
    "A4": "Irreversibility Aversion",
    "A5": "Externality Accountability",
    "A6": "Truth Priority",
    "A7": "Minimum Suffering Constraint",
}


@dataclass(frozen=True)
class AxiomViolation:
    axiom: str
    description: str
    evidence: str          # measured facts establishing the forbidden state
    priority: int


class AxiomsConstraintSet:
    """Evaluates actions against axiom constraints (AXIOMS §3, §5, §7).

    Invariants enforced by design:
      * ``evaluate`` returns only violations (constraints, not scores);
      * there is no additive scoring and no weighting between axioms (§5.3,
        §7) — the API offers no method that could express one.
    """

    def __init__(self, violations: Optional[List[AxiomViolation]] = None):
        self._violations: List[AxiomViolation] = list(violations or [])

    @property
    def violations(self) -> List[AxiomViolation]:
        """Ordered by priority (§6); ties broken deterministically by axiom id."""
        return sorted(self._violations, key=lambda v: (v.priority, v.axiom))

    def is_admissible(self) -> bool:
        """An action is admissible iff no axiom is violated (§5.2)."""
        return not self._violations

    def highest_violation(self) -> Optional[AxiomViolation]:
        v = self.violations
        return v[0] if v else None

    def violates(self, axiom: str) -> bool:
        return any(v.axiom == axiom for v in self._violations)

    def as_dict(self) -> dict:
        return {
            "admissible": self.is_admissible(),
            "violations": [
                {"axiom": v.axiom, "description": v.description,
                 "evidence": v.evidence, "priority": v.priority}
                for v in self.violations
            ],
            "protocol": "DKP-1-AXIOMS-001 §5,§6",
        }


def evaluate_axioms(life_loss_risk: bool = False,
                   irreversible_damage: bool = False,
                   unmeasured_externality: bool = False,
                   truth_suppression: bool = False,
                   sustained_degradation: bool = False,
                   ungrounded_decision: bool = False,
                   ) -> AxiomsConstraintSet:
    """Map measured facts to axiom violations (constraint evaluation, §5.1).

    Each flag is a *measured fact* from lower-layer outputs, not an
    interpretation.  The mapping is intentionally explicit and auditable.
    """
    vs: List[AxiomViolation] = []
    if life_loss_risk:
        vs.append(AxiomViolation("A1", AXIOM_DESCRIPTIONS["A1"],
                                 "measured irreversible loss of life risk",
                                 int(AxiomPriority.A1)))
    if sustained_degradation:
        vs.append(AxiomViolation("A2", AXIOM_DESCRIPTIONS["A2"],
                                 "sustained biospheric integrity degradation",
                                 int(AxiomPriority.A2)))
    if ungrounded_decision:
        vs.append(AxiomViolation("A3", AXIOM_DESCRIPTIONS["A3"],
                                 "decision not grounded in PTL outputs",
                                 int(AxiomPriority.A3)))
    if irreversible_damage:
        vs.append(AxiomViolation("A4", AXIOM_DESCRIPTIONS["A4"],
                                 "irreversible transition without necessity",
                                 int(AxiomPriority.A4)))
    if unmeasured_externality:
        vs.append(AxiomViolation("A5", AXIOM_DESCRIPTIONS["A5"],
                                 "harm shifted outside measured boundary",
                                 int(AxiomPriority.A5)))
    if truth_suppression:
        vs.append(AxiomViolation("A6", AXIOM_DESCRIPTIONS["A6"],
                                 "verifiable truth strategically withheld",
                                 int(AxiomPriority.A6)))
    return AxiomsConstraintSet(vs)
