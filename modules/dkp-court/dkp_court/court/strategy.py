# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.strategy — Strategy Optimization Engine (ТЗ §14).

Multi-criteria optimisation with an explicit Pareto frontier.  All
criteria stay separate: no arbitrary single rating is produced (ТЗ §14
discipline); trade-offs are shown, not hidden.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

CRITERIA = ("expected_legal_outcome", "expected_compensation", "cost",
            "duration_weeks", "risk_of_loss", "evidence_burden",
            "settlement_probability")


@dataclass
class Strategy:
    strategy_id: str
    name: str
    legal_basis: str                     # normative ground (verified citation)
    required_evidence: List[str]
    expected_objections: List[str]
    advantages: List[str]
    disadvantages: List[str]
    risks: List[str]
    possible_compensation: Optional[float]
    alternatives: List[str]
    uncertainty_note: str
    # optimisation criteria (all explicit, none collapsed):
    expected_legal_outcome: float = 0.0   # 0..1 (0 = dismissal, 1 = full grant)
    expected_compensation: float = 0.0    # ILS estimate
    cost: float = 0.0                      # ILS estimate (fees etc.)
    duration_weeks: float = 0.0
    risk_of_loss: float = 0.0             # 0..1
    evidence_burden: float = 0.0           # 0..1 (0 = none, 1 = heavy)
    settlement_probability: float = 0.0    # 0..1
    custom: bool = False                  # user's own strategy (ТЗ §8)

    def criteria_vector(self) -> Dict[str, float]:
        return {c: float(getattr(self, c)) for c in CRITERIA}

    def as_dict(self) -> dict:
        return {
            "strategy_id": self.strategy_id, "name": self.name,
            "legal_basis": self.legal_basis,
            "required_evidence": self.required_evidence,
            "expected_objections": self.expected_objections,
            "advantages": self.advantages, "disadvantages": self.disadvantages,
            "risks": self.risks, "possible_compensation": self.possible_compensation,
            "alternatives": self.alternatives, "uncertainty_note": self.uncertainty_note,
            "criteria": self.criteria_vector(), "custom": self.custom,
        }


# criteria where LOWER is better; all others are higher-is-better
MINIMISE = {"cost", "duration_weeks", "risk_of_loss", "evidence_burden"}


def dominates(a: Strategy, b: Strategy) -> bool:
    """Pareto dominance: a dominates b iff a is at least as good on every
    criterion and strictly better on at least one."""
    ca, cb = a.criteria_vector(), b.criteria_vector()
    at_least_as_good = True
    strictly_better = False
    for c in CRITERIA:
        va, vb = ca[c], cb[c]
        if c in MINIMISE:
            va, vb = -va, -vb
        if va < vb:
            at_least_as_good = False
        if va > vb:
            strictly_better = True
    return at_least_as_good and strictly_better


def pareto_frontier(strategies: List[Strategy]) -> List[Strategy]:
    """Non-dominated set, deterministic order by strategy_id."""
    out = []
    for s in sorted(strategies, key=lambda x: x.strategy_id):
        if not any(dominates(o, s) for o in strategies if o is not s):
            out.append(s)
    return out


@dataclass
class StrategyReport:
    strategies: List[Strategy]
    frontier: List[Strategy]
    tradeoffs: List[dict]
    note: str = ("criteria are never collapsed into a single rating; "
                 "trade-offs are explicit (ТЗ §14)")

    def as_dict(self) -> dict:
        return {
            "strategies": [s.as_dict() for s in self.strategies],
            "pareto_frontier": [s.strategy_id for s in self.frontier],
            "tradeoffs": self.tradeoffs,
            "note": self.note,
        }


def compare_tradeoffs(a: Strategy, b: Strategy) -> dict:
    """What one gains and gives up moving between two frontier strategies."""
    ca, cb = a.criteria_vector(), b.criteria_vector()
    diffs = {}
    for c in CRITERIA:
        sign = -1 if c in MINIMISE else 1
        d = (cb[c] - ca[c]) * sign   # positive = b better on this criterion
        if d != 0:
            diffs[c] = {"a": ca[c], "b": cb[c], "b_minus_a_signed": cb[c] - ca[c],
                        "better_in": "b" if d > 0 else "a"}
    return {"pair": [a.strategy_id, b.strategy_id], "diffs": diffs}


class StrategyOptimizer:
    """Generates the strategy set for a case, computes the frontier and
    trade-off analyses.  User may choose, merge (union of evidence and
    criteria weighted averages) or propose custom strategies."""

    def __init__(self, strategies: Optional[List[Strategy]] = None):
        self._pool: List[Strategy] = list(strategies or [])

    def add(self, s: Strategy) -> None:
        self._pool.append(s)

    def merge(self, strategy_ids: List[str]) -> Optional[Strategy]:
        """Merge several strategies (ТЗ §8): union of evidence, mean of
        criteria (a documented aggregation of USER-CHOSEN strategies, not
        a hidden rating)."""
        chosen = [s for s in self._pool if s.strategy_id in strategy_ids]
        if len(chosen) < 2:
            return None
        merged = Strategy(
            strategy_id="MERGED-" + "+".join(sorted(strategy_ids))[:60],
            name="Merged: " + " + ".join(s.name for s in chosen),
            legal_basis="; ".join(s.legal_basis for s in chosen),
            required_evidence=sorted({e for s in chosen
                                      for e in s.required_evidence}),
            expected_objections=sorted({o for s in chosen
                                        for o in s.expected_objections}),
            advantages=sorted({a for s in chosen for a in s.advantages}),
            disadvantages=sorted({d for s in chosen for d in s.disadvantages}),
            risks=sorted({r for s in chosen for r in s.risks}),
            possible_compensation=max((s.possible_compensation or 0)
                                      for s in chosen) or None,
            alternatives=[s.strategy_id for s in chosen],
            uncertainty_note="merged strategy: aggregation of user-selected "
                             "strategies; criteria are arithmetic means",
            custom=True)
        for c in CRITERIA:
            vals = [getattr(s, c) for s in chosen]
            setattr(merged, c, sum(vals) / len(vals))
        self._pool.append(merged)
        return merged

    def report(self) -> StrategyReport:
        frontier = pareto_frontier(self._pool)
        tradeoffs = [compare_tradeoffs(frontier[i], frontier[i + 1])
                     for i in range(len(frontier) - 1)]
        return StrategyReport(strategies=list(self._pool), frontier=frontier,
                               tradeoffs=tradeoffs)


def default_strategy_set(case_amount: float, proven_ratio: float,
                         evidence_strength: float) -> List[Strategy]:
    """Deterministic default strategy set for a small civil claim.

    Parameters are explicit case features, not hidden preferences.
    """
    s = []
    s.append(Strategy(
        strategy_id="S1-full-claim",
        name="Claim the full amount in the small claims forum",
        legal_basis="IL Courts Law 5744-1984 s.60; Contracts Law (Remedies) "
                    "5731-1970 s.1 (register IL-LAW-2000293)",
        required_evidence=["contract", "payment records", "correspondence"],
        expected_objections=["defence of full performance", "statute of limitations"],
        advantages=["simple, fast, cheap forum", "no attorney needed (s.63)"],
        disadvantages=["monetary cap", "no representation without leave"],
        risks=["credibility findings on unproven elements"],
        possible_compensation=case_amount,
        alternatives=["S2-partial", "S3-negotiate"],
        uncertainty_note="outcome depends on evidence states",
        expected_legal_outcome=proven_ratio,
        expected_compensation=case_amount * proven_ratio,
        cost=max(50.0, case_amount * 0.01),
        duration_weeks=8,
        risk_of_loss=1 - proven_ratio,
        evidence_burden=evidence_strength,
        settlement_probability=0.4 + 0.2 * proven_ratio))
    s.append(Strategy(
        strategy_id="S2-partial",
        name="Claim only the provable part",
        legal_basis="as S1; partial recovery doctrine",
        required_evidence=["proof of the proven part"],
        expected_objections=["defence on the unclaimed part"],
        advantages=["higher win probability", "lower risk"],
        disadvantages=["gives up unproven part"],
        risks=["opponent claims full defence"],
        possible_compensation=case_amount * proven_ratio,
        alternatives=["S1-full-claim"],
        uncertainty_note="",
        expected_legal_outcome=min(1.0, proven_ratio + 0.2),
        expected_compensation=case_amount * proven_ratio,
        cost=max(50.0, case_amount * 0.01),
        duration_weeks=6,
        risk_of_loss=max(0.0, 0.8 - proven_ratio),
        evidence_burden=max(0.0, evidence_strength - 0.2),
        settlement_probability=0.6))
    s.append(Strategy(
        strategy_id="S3-negotiate",
        name="Demand letter + structured negotiation first",
        legal_basis="voluntary settlement; Courts Law s.65 arbitration "
                    "option",
        required_evidence=["the same evidence set"],
        expected_objections=["low-ball counteroffers"],
        advantages=["cheapest", "fast", "preserves relations"],
        disadvantages=["no coercion", "opponent may stall"],
        risks=["limitation clock keeps running (7 years)"],
        possible_compensation=case_amount * 0.8,
        alternatives=["S1-full-claim"],
        uncertainty_note="",
        expected_legal_outcome=0.5,
        expected_compensation=case_amount * 0.8,
        cost=0.0,
        duration_weeks=2,
        risk_of_loss=0.5 * (1 - proven_ratio),
        evidence_burden=0.3,
        settlement_probability=0.75))
    return s
