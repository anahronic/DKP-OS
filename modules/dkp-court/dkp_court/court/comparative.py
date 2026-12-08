# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.comparative — Comparative Justice mode (ТЗ §5.3).

One case heard in parallel by two independent systems:
  * Legal Court (state law of the jurisdiction, e.g. Israel);
  * DKP Justice (deterministic protocol computation).

The comparison shows: forecast vs computation, bases of decisions, liability
distribution, compensation, duration and cost, influence of uncertainty,
systemic weaknesses of both approaches.

Discipline (ТЗ §5.3): results are never fitted to each other; divergence is
not presented as automatic proof of either system's superiority.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph
from ..core.epistemic import OutputState
from ..core.impact import ChannelBounds, ImpactSet, StateReading, measure_channel
from ..core.identity import AttributionBinding, bind_responsibility
from ..core.justice import ConsequenceVector, compute_justice
from ..core.axioms import evaluate_axioms
from .legal_il import IsraelSmallClaimsEngine, LegalCourtVerdict
from .simulation import CourtSimulator, SimulationReport


@dataclass
class ComparativeResult:
    legal_court: LegalCourtVerdict
    legal_simulation: Optional[SimulationReport]
    dkp_justice: Optional[ConsequenceVector]
    dkp_gaps: List[str] = field(default_factory=list)
    dimensions: Dict[str, dict] = field(default_factory=dict)
    systemic_weaknesses: Dict[str, List[str]] = field(default_factory=dict)
    neutrality_note: str = ""

    def as_dict(self) -> dict:
        return {
            "legal_court": self.legal_court.__dict__,
            "legal_simulation": self.legal_simulation.as_dict()
            if self.legal_simulation else None,
            "dkp_justice": self.dkp_justice.as_dict() if self.dkp_justice else None,
            "dkp_gaps": self.dkp_gaps,
            "dimensions": self.dimensions,
            "systemic_weaknesses": self.systemic_weaknesses,
            "neutrality_note": self.neutrality_note,
        }


class ComparativeJustice:
    """Runs both systems on the same case and diffs them honestly."""

    def __init__(self, engine: Optional[IsraelSmallClaimsEngine] = None,
                 simulator: Optional[CourtSimulator] = None):
        self.engine = engine or IsraelSmallClaimsEngine()
        self.simulator = simulator or CourtSimulator(self.engine)

    def compare(self, case: Case, evidence: EvidenceGraph,
                filing_date: str,
                n_simulations: int = 10,
                dkp_impact: Optional[ImpactSet] = None,
                dkp_responsibility: Optional[Dict] = None) -> ComparativeResult:
        verdict = self.engine.evaluate(case, evidence, filing_date=filing_date)
        sim = self.simulator.run_series(case, evidence, n_simulations,
                                        filing_date=filing_date)

        dkp: Optional[ConsequenceVector] = None
        gaps: List[str] = []
        if dkp_impact is None:
            # No IMPACT inputs supplied: DKP Justice cannot be computed —
            # honest SPECIFICATION_GAP / insufficient data, never invented.
            gaps.append(
                "DKP Justice requires outputs of DKP-1-IMPACT-001 (channel-"
                "separated physical measurements) and DKP-1-IDENTITY-001 "
                "attribution; a civil case's party evidence is not PTL data "
                "(ТЗ §5.2), so δίκη returns INDETERMINATE for ordinary "
                "civil disputes until PTL-integrated measurements exist.")
        else:
            dkp = compute_justice(
                action_id=f"case:{case.case_id}",
                impact=dkp_impact,
                responsibility=dkp_responsibility or {},
                axioms=evaluate_axioms())
            for d in dkp.domains:
                if d.state in (OutputState.SPECIFICATION_GAP, OutputState.INDETERMINATE):
                    gaps.append(f"{d.domain}: {d.gap_reason}")

        dims = self._dimensions(verdict, sim, dkp, gaps)
        return ComparativeResult(
            legal_court=verdict, legal_simulation=sim, dkp_justice=dkp,
            dkp_gaps=gaps, dimensions=dims,
            systemic_weaknesses=self._weaknesses(verdict, dkp, gaps),
            neutrality_note=(
                "The two systems are computed independently; divergence is "
                "reported, not judged (ТЗ §5.3). Neither result is fitted "
                "to the other."))

    def _dimensions(self, verdict: LegalCourtVerdict,
                    sim: SimulationReport, dkp: Optional[ConsequenceVector],
                    gaps: List[str]) -> Dict[str, dict]:
        dims: Dict[str, dict] = {}
        if verdict.state == OutputState.COMPUTED:
            dims["outcome_basis"] = {
                "legal_court": "statutory elements + evidence states",
                "dkp": "protocol computation" if dkp else "not computable"}
        else:
            dims["outcome_basis"] = {
                "legal_court": "indeterminate (credibility-dependent)",
                "dkp": "protocol computation" if dkp else "not computable"}
        dims["liability_distribution"] = {
            "legal_court": "binary winner/loser with contributory nuances "
                          "outside the small-claims model",
            "dkp": "proportional to responsibility weights per channel "
                   "(DKP-1-JUSTICE §10)"
                   if dkp else "requires IDENTITY attribution inputs"}
        dims["compensation"] = {
            "legal_court": {
                "verdict": verdict.verdict,
                "awarded": verdict.awarded_amount,
                "simulation_range": [sim.award_min, sim.award_max],
            },
            "dkp": ({"restitution": (dkp.domain("Restitution").as_dict()
                                     if dkp.domain("Restitution") else None)}
                    if dkp else "not computable"),
        }
        dims["duration_and_cost"] = {
            "legal_court": {
                "estimate": "weeks to months (small claims are designed to "
                            "be fast); fee 1% of claim (minimum ~50 ILS)",
                "cost_note": "fee schedule is secondary-verified; see "
                             "jurisdiction provider"},
            "dkp": {"estimate": "seconds (deterministic computation)",
                    "cost_note": "computation cost only"},
        }
        dims["uncertainty_influence"] = {
            "legal_court": "unproven elements make outcomes credibility-"
                           "dependent; simulations quantify the declared "
                           "scenario space only",
            "dkp": ("epistemic metadata + uncertainty envelopes propagate "
                    "into the consequence vector" if dkp else
                    "no computation without PTL inputs"),
        }
        return dims

    def _weaknesses(self, verdict: LegalCourtVerdict,
                    dkp: Optional[ConsequenceVector],
                    gaps: List[str]) -> Dict[str, List[str]]:
        legal: List[str] = []
        if verdict.state == OutputState.INDETERMINATE:
            legal.append("outcome depends on judicial credibility findings "
                         "that the deterministic model refuses to fabricate")
        legal.append("small-claims forum excludes corporate claimants, "
                    "attorney representation (without leave) and "
                    "over-limit claims")
        dkp_w: List[str] = list(gaps)
        dkp_w.append("DKP Justice computes consequences, not enforceable "
                     "state-sanctioned remedies: it lacks a state enforcement "
                     "apparatus in v0.1.0")
        return {"legal_court": legal, "dkp_justice": dkp_w}


def build_civil_impact_set(amount_ils: float,
                           bounds_value: Optional[float] = None
                           ) -> tuple:
    """EXPERIMENTAL RESEARCH MAPPING of a monetary civil loss onto an
    IMPACT channel (ТЗ-002 §16 audit).

    v0.2.0 fixes the v0.1.0 deviation: the Israeli small-claims monetary
    limit (39,900 ILS) is NO LONGER used as a default bound — an external
    jurisdictional limit must never act as a Dikenocracy normative
    threshold.  The bound is now an explicitly supplied research parameter
    (caller-declared, caller-owned); without one, a neutral research
    normalization of 1,000,000 units is used and reported back so the
    caller labels the result as experimental.

    Returns (ImpactSet, bound_used).  The mapping is NOT a protocol rule;
    normative δίκη requires PTL-verified impact measurements
    (INTEGRATION_PENDING, see OracleAdapter).
    """
    bound = float(bounds_value) if bounds_value else 1_000_000.0
    iset = ImpactSet()
    o = measure_channel(
        channel="economic_assets",
        s0=StateReading(channel="economic_assets", value=bound),
        s1=StateReading(channel="economic_assets",
                        value=bound - float(amount_ils)),
        bounds=ChannelBounds(channel="economic_assets", bound=bound,
                             source_ref="EXPERIMENTAL RESEARCH MAPPING — "
                                        "caller-supplied bound, not a "
                                        "Dikenocracy normative threshold "
                                        "(ТЗ-002 §16 fix)"),
        dt=0.0,
        reversible=True,
        reversibility_rule="monetary loss is restorable by payment "
                           "(research modelling assumption)")
    iset.add(o)
    return iset, bound
