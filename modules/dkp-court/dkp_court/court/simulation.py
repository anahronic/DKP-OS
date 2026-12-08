# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.simulation — multi-variant simulation (ТЗ §13).

Series of 1, 10, 100+ runs with varied: strategies, evidence admissibility,
interpretations of disputed facts, allowed judicial discretion ranges,
argumentation, claimed amounts.  Every run records its parameters and
component versions.

Discipline (ТЗ §13): the FREQUENCY of an outcome inside simulations is
never presented as the empirically confirmed PROBABILITY of a real court
outcome — the report separates the two explicitly.
"""
from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from ..case.case_builder import Case
from ..core.xoshiro import Xoshiro256
from ..case.evidence import Admissibility, EvidenceGraph
from ..core.epistemic import OutputState
from .legal_il import IsraelSmallClaimsEngine, LegalCourtVerdict


class SimulationError(ValueError):
    pass


@dataclass
class SimulationVariant:
    variant_id: str
    label: str
    parameters: Dict                    # explicit scenario parameters
    toggle_evidence: List[str] = field(default_factory=list)  # evidence ids
    discretion_low: float = 0.0          # judge discretion range [low, high]
    discretion_high: float = 1.0
    hypothesis_weight: Dict[str, float] = field(default_factory=dict)


@dataclass
class SimulationRun:
    run_id: str
    seed: int
    variant: SimulationVariant
    verdict: str
    awarded_amount: Optional[float]
    transcript: Dict
    component_versions: Dict[str, str] = field(default_factory=dict)


@dataclass
class SimulationReport:
    runs: List[SimulationRun]
    outcome_frequency: Dict[str, float]
    award_min: Optional[float]
    award_max: Optional[float]
    award_mean: Optional[float]
    disclaimer: str = (
        "Simulation outcome frequencies reflect the model's scenario space, "
        "NOT empirically confirmed probabilities of real court outcomes "
        "(ТЗ §13).")
    component_versions: Dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "runs": len(self.runs),
            "outcome_frequency": self.outcome_frequency,
            "award": {"min": self.award_min, "max": self.award_max,
                      "mean": self.award_mean},
            "disclaimer": self.disclaimer,
            "component_versions": self.component_versions,
            "runs_detail": [{
                "run_id": r.run_id, "seed": r.seed,
                "variant": r.variant.label,
                "verdict": r.verdict, "awarded": r.awarded_amount}
                for r in self.runs],
        }


def default_variants(n: int) -> List[SimulationVariant]:
    """A deterministic, documented variant space for small claims."""
    base = [
        SimulationVariant("V-base", "base case (facts as pleaded)", {}),
        SimulationVariant("V-pros", "pro-claimant interpretation",
                          {"interpretation": "claimant_favourable"}),
        SimulationVariant("V-cons", "pro-respondent interpretation",
                          {"interpretation": "respondent_favourable"}),
        SimulationVariant("V-noWit", "neutral witness excluded",
                          {"witness_admissible": False}),
        SimulationVariant("V-partial", "partial proven damages",
                          {"damages_proven_fraction": 0.6}),
        SimulationVariant("V-full", "full proven damages",
                          {"damages_proven_fraction": 1.0}),
        SimulationVariant("V-lowDisc", "minimal judicial discretion",
                          {"discretion": "low"}),
        SimulationVariant("V-highDisc", "wide judicial discretion",
                          {"discretion": "high"}),
        SimulationVariant("V-reduced", "reduced claim amount (80%)",
                          {"claim_scale": 0.8}),
        SimulationVariant("V-augmented", "augmented claim amount (120%)",
                          {"claim_scale": 1.2}),
    ]
    out = []
    i = 0
    while len(out) < n:
        out.append(base[i % len(base)])
        i += 1
    return out[:n]


class CourtSimulator:
    """Runs series of simulations over one case.

    All randomness is drawn from the canonical xoshiro256** PRNG
    (dkp_court.core.xoshiro — bit-identical with the DKP L8 engine, see
    benchmarks/xoshiro_golden.json), seeded deterministically from the case
    id: identical inputs always produce identical series (verified by the
    benchmark suite)."""

    def __init__(self, engine: Optional[IsraelSmallClaimsEngine] = None):
        self.engine = engine or IsraelSmallClaimsEngine()
        self.component_versions = {
            "dkp_court": "0.2.0",
            "engine": "IsraelSmallClaimsEngine",
            "rng": "xoshiro256** (canonical, l8-conformant)",
            "protocol_corpus": "DKP-1-IMPACT/IDENTITY/JUSTICE@2026-10-04",
        }

    def run_once(self, case: Case, evidence: EvidenceGraph,
                 variant: SimulationVariant, seed: int,
                 filing_date: str) -> SimulationRun:
        rng = Xoshiro256(seed)
        # 1. evidence toggles: variant may exclude specific evidence
        ev2 = EvidenceGraph()
        ev2.items = dict(evidence.items)
        ev2.edges = list(evidence.edges)
        for eid in variant.toggle_evidence:
            if eid in ev2.items:
                it = ev2.items[eid]
                it.admissibility = Admissibility.INADMISSIBLE
                it.admissibility_reason = "excluded by simulation variant"
        # 2. damages proven fraction parameter
        case2 = _scaled_case(case, variant.parameters)
        # 3. discretion range affects nothing deterministic: it is recorded
        #    and used by the scenario interpreter of indeterminate cases
        verdict = self.engine.evaluate(
            case2, ev2, filing_date=filing_date,
            principal_claim=_scaled_claim(case, variant.parameters))
        v = verdict.verdict
        award = verdict.awarded_amount
        if v == "indeterminate":
            # scenario interpreter: explicit, seeded, documented — this is
            # NOT a probability model of a real court, it samples the
            # declared discretion space of the variant
            frac = rng.uniform_range(variant.discretion_low, variant.discretion_high)
            v = "grant_partial" if frac > 0.5 else "dismiss"
            award = None
        return SimulationRun(
            run_id=f"RUN-{seed:08d}", seed=seed, variant=variant,
            verdict=v, awarded_amount=award,
            transcript=verdict.__dict__.copy(),
            component_versions=dict(self.component_versions))

    def run_series(self, case: Case, evidence: EvidenceGraph,
                   n_runs: int = 1, filing_date: Optional[str] = None,
                   variants: Optional[List[SimulationVariant]] = None,
                   base_seed: Optional[int] = None) -> SimulationReport:
        if n_runs < 1:
            raise SimulationError("n_runs must be >= 1")
        filing_date = filing_date or time.strftime("%Y-%m-%d")
        variants = variants or default_variants(n_runs)
        base_seed = base_seed if base_seed is not None else \
            int(hashlib.sha256((case.case_id + filing_date).encode()).hexdigest()[:8], 16)
        runs: List[SimulationRun] = []
        for i in range(n_runs):
            variant = variants[i % len(variants)]
            runs.append(self.run_once(case, evidence, variant,
                                      (base_seed + i) % (2 ** 31),
                                      filing_date))
        freq: Dict[str, float] = {}
        for r in runs:
            freq[r.verdict] = freq.get(r.verdict, 0) + 1
        freq = {k: v / len(runs) for k, v in sorted(freq.items())}
        awards = [r.awarded_amount for r in runs if r.awarded_amount is not None]
        return SimulationReport(
            runs=runs, outcome_frequency=freq,
            award_min=min(awards) if awards else None,
            award_max=max(awards) if awards else None,
            award_mean=(sum(awards) / len(awards)) if awards else None,
            component_versions=dict(self.component_versions))


def _scaled_case(case: Case, params: Dict) -> Case:
    """Copy the case applying scenario parameters (never mutates the original)."""
    import copy
    c2 = copy.deepcopy(case)
    frac = params.get("damages_proven_fraction")
    if frac is not None:
        for d in c2.damages:
            d.proven_amount = round((d.amount or 0) * frac, 2)
    scale = params.get("claim_scale")
    if scale is not None:
        for cl in c2.claims:
            if cl.amount is not None:
                cl.amount = round(cl.amount * scale, 2)
    if params.get("interpretation") == "claimant_favourable":
        for st in c2.statements.values():
            if st.state.value in ("DISPUTED", "UNKNOWN", "CORROBORATED"):
                _set_state(st, "ESTABLISHED")
    elif params.get("interpretation") == "respondent_favourable":
        for st in c2.statements.values():
            if st.state.value == "CORROBORATED":
                _set_state(st, "DISPUTED")
    return c2


def _set_state(statement, value: str):
    from ..case.statements import StatementState
    statement.state = StatementState(value)
    statement.note = "state set by simulation variant interpretation parameter"
    return statement.state


def _scaled_claim(case: Case, params: Dict) -> Optional[dict]:
    if not case.claims:
        return None
    scale = params.get("claim_scale", 1.0)
    amounts = [c.amount for c in case.claims if c.amount is not None]
    amount = (max(amounts) if amounts else 0) * scale
    claimant = case.parties.get("A")
    return {
        "amount": amount,
        "claimant_kind": claimant.kind if claimant else "individual",
        "kind": case.claims[0].kind,
        "exclusive_jurisdiction": False,
    }
