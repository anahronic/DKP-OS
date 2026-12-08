# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.case.statements — statement states (ТЗ §9).

ASSERTED / ADMITTED / DISPUTED / CORROBORATED / CONTRADICTED /
ESTABLISHED / UNKNOWN / INADMISSIBLE.

Invariant (ТЗ §9): an assertion of a party is NEVER automatically
converted into an established fact; the transition into ESTABLISHED
requires corroboration by admissible evidence (see :func:`evaluate`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class StatementState(str, Enum):
    ASSERTED = "ASSERTED"
    ADMITTED = "ADMITTED"
    DISPUTED = "DISPUTED"
    CORROBORATED = "CORROBORATED"
    CONTRADICTED = "CONTRADICTED"
    ESTABLISHED = "ESTABLISHED"
    UNKNOWN = "UNKNOWN"
    INADMISSIBLE = "INADMISSIBLE"


STATE_MACHINE = {
    # state -> allowed next states (deterministic transitions only)
    "ASSERTED": {"ADMITTED", "DISPUTED", "CORROBORATED", "CONTRADICTED",
                 "INADMISSIBLE", "UNKNOWN"},
    "ADMITTED": {"ESTABLISHED", "CONTRADICTED", "INADMISSIBLE"},
    "DISPUTED": {"CORROBORATED", "CONTRADICTED", "UNKNOWN", "INADMISSIBLE"},
    "CORROBORATED": {"ESTABLISHED", "CONTRADICTED", "INADMISSIBLE"},
    "CONTRADICTED": {"UNKNOWN", "INADMISSIBLE"},
    "ESTABLISHED": {"CONTRADICTED", "INADMISSIBLE"},  # re-opened by new evidence only
    "UNKNOWN": {"CORROBORATED", "CONTRADICTED", "DISPUTED", "INADMISSIBLE"},
    "INADMISSIBLE": set(),
}


class InvalidTransition(ValueError):
    pass


@dataclass
class Statement:
    statement_id: str
    text: str
    party: str                       # "A" | "B" | "neutral"
    state: StatementState = StatementState.ASSERTED
    evidence_ids: List[str] = field(default_factory=list)
    contradicted_by: List[str] = field(default_factory=list)
    is_fact_claim: bool = True       # vs legal argument
    note: Optional[str] = None

    def transition(self, to_state: StatementState, reason: str) -> None:
        if to_state not in STATE_MACHINE[self.state.value]:
            raise InvalidTransition(
                f"{self.statement_id}: {self.state.value} -> {to_state.value} "
                f"is not a legal transition ({reason})")
        self.state = to_state
        self.note = reason


def evaluate(statement: Statement, corroboration: int, contradiction: int,
             admissible: bool, admitted_by_opponent: bool = False) -> StatementState:
    """Deterministic statement evaluation (ТЗ §9 discipline).

    Rules:
      * inadmissible content (e.g. inadmissible evidence) -> INADMISSIBLE;
      * admission by the opponent moves ASSERTED -> ADMITTED;
      * corroboration by >= 2 independent admissible items -> CORROBORATED;
      * ADMITTED + CORROBORATED -> ESTABLISHED (never by assertion alone);
      * contradiction by admissible evidence -> CONTRADICTED;
      * otherwise the previous state persists (no invention of facts).
    """
    if not admissible:
        return StatementState.INADMISSIBLE
    if contradiction > 0 and corroboration == 0:
        return StatementState.CONTRADICTED
    admitted = (admitted_by_opponent or
                statement.state == StatementState.ADMITTED)
    if corroboration >= 2 and admitted:
        return StatementState.ESTABLISHED
    if admitted_by_opponent and statement.state == StatementState.ASSERTED:
        return StatementState.ADMITTED
    if corroboration >= 2:
        return StatementState.CORROBORATED
    return statement.state
