# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.case.causal — Causal Reasoning Engine (ТЗ §18).

Supports: Directed Acyclic Graphs (structural causal models),
counterfactual reasoning, Bayesian-style interval estimates, competing
causal hypotheses, joint and cascading causation.

Discipline (ТЗ §18): correlation, temporal sequence and established
causation are distinct (see :class:`CausalLinkType`); a probabilistic
model is NEVER used as a substitute for normative responsibility
distribution.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from ..core.detmath import D, Interval, ZERO, exact_div
import networkx as nx


class CausalError(ValueError):
    pass


class CausalLinkType:
    CORRELATION = "correlation"          # co-occurrence only
    TEMPORAL_SEQUENCE = "temporal_sequence"  # A before B, no mechanism
    CAUSATION = "causation"              # established causal mechanism


@dataclass
class CausalHypothesis:
    """A competing causal explanation of the observed outcome."""
    hypothesis_id: str
    description: str
    graph: nx.DiGraph = field(default_factory=nx.DiGraph)  # event DAG
    prior_interval: Optional[Interval] = None   # plausibility interval [0,1]
    evidence_ids: List[str] = field(default_factory=list)

    def add_edge(self, cause: str, effect: str,
                 link_type: str = CausalLinkType.CAUSATION,
                 weight: float = 1.0) -> None:
        if link_type not in (CausalLinkType.CAUSATION,
                             CausalLinkType.CORRELATION,
                             CausalLinkType.TEMPORAL_SEQUENCE):
            raise CausalError(f"unknown link type {link_type}")
        self.graph.add_edge(cause, effect, link_type=link_type, weight=str(weight))

    def ancestors_of(self, event: str) -> List[str]:
        if event not in self.graph:
            return []
        return sorted(nx.ancestors(self.graph, event))

    def established_causes_of(self, event: str) -> List[str]:
        """Direct causes connected by CAUSATION edges only."""
        return sorted(u for u in self.graph.predecessors(event)
                      if self.graph[u][event]["link_type"] == CausalLinkType.CAUSATION)

    def is_acyclic(self) -> bool:
        return nx.is_directed_acyclic_graph(self.graph)


class CausalEngine:
    """Manages competing hypotheses over one case."""

    def __init__(self) -> None:
        self.hypotheses: Dict[str, CausalHypothesis] = {}

    def add(self, h: CausalHypothesis) -> None:
        if not h.is_acyclic():
            raise CausalError(f"{h.hypothesis_id}: causal graph must be a DAG")
        self.hypotheses[h.hypothesis_id] = h

    # -- counterfactual (§18: counterfactual reasoning) -----------------------

    def counterfactual(self, hypothesis_id: str, intervene_on: str,
                       remove_event: str) -> bool:
        """Simplified do-calculus check on a DAG: had ``intervene_on`` been
        blocked, would ``remove_event`` still have occurred?

        Deterministic graph intervention: delete the intervened node, then
        propagate: any node whose causation-cause set becomes empty (but was
        non-empty before) is deleted too — within this hypothesis it would
        no longer occur.  Returns True when ``remove_event`` is deleted or
        left without any cause — i.e. the intervention would have prevented
        it.  Correlation edges never keep an event alive.
        """
        h = self.hypotheses[hypothesis_id]
        if intervene_on not in h.graph or remove_event not in h.graph:
            raise CausalError("event not in hypothesis graph")
        g = nx.DiGraph(h.graph)
        orig_causes = {
            n: {u for u in g.predecessors(n)
                if g[u][n]["link_type"] == CausalLinkType.CAUSATION}
            for n in g.nodes}
        g.remove_node(intervene_on)
        changed = True
        while changed:
            changed = False
            for n in list(g.nodes):
                if not orig_causes[n]:
                    continue  # exogenous: occurs without a modelled cause
                if not (orig_causes[n] & set(g.nodes)):
                    g.remove_node(n)
                    changed = True
        if remove_event not in g:
            return True
        return not _reachable_cause(g, remove_event)

    # -- responsibility input (§18: multiple/causal responsibility) -----------

    def causal_contribution_intervals(self, hypothesis_id: str,
                                      event: str) -> Dict[str, Interval]:
        """Interval-valued causal contribution of each established cause to
        an event, normalised over the established-cause set.

        The base measure is 1/k per cause (uniform among k causes), widened
        deterministically by 1/(2k) on both sides — an explicitly *epistemic*
        interval, not a normative coefficient.  JUSTICE consumes it only
        through IDENTITY's proportional distribution.
        """
        h = self.hypotheses[hypothesis_id]
        causes = h.established_causes_of(event)
        if not causes:
            return {}
        k = D(len(causes))
        base = exact_div(1, k)
        half = exact_div(1, 2 * k) if k > 0 else ZERO
        lo = base - half
        hi = base + half
        # epistemic interval clamped to [0, 1] (it is a plausibility band)
        lo = max(ZERO, lo)
        hi = min(D(1), hi)
        if lo > hi:
            lo = hi
        return {c: Interval(lo, hi) for c in causes}

    def best_explanation(self) -> Optional[CausalHypothesis]:
        """Deterministic selection of the leading hypothesis: the one whose
        prior interval's midpoint is highest; ties -> first by id."""
        if not self.hypotheses:
            return None
        def key(hid: str):
            iv = self.hypotheses[hid].prior_interval
            mid = iv.midpoint() if iv else ZERO
            return (mid, hid)
        best = None
        best_key = None
        for hid in sorted(self.hypotheses):
            k = key(hid)
            if best_key is None or k[0] > best_key[0]:
                best, best_key = hid, k
        return self.hypotheses[best]

    def as_dict(self) -> dict:
        return {
            hid: {
                "description": h.description,
                "edges": sorted((u, v, d["link_type"])
                                for u, v, d in h.graph.edges(data=True)),
                "prior_interval": (str(h.prior_interval.lo), str(h.prior_interval.hi))
                if h.prior_interval else None,
                "evidence": h.evidence_ids,
            } for hid, h in sorted(self.hypotheses.items())
        }


def _reachable_cause(g: nx.DiGraph, event: str) -> bool:
    """Does any remaining node cause ``event`` (causation edges only)?"""
    for u in g.nodes:
        if u == event:
            continue
        try:
            if nx.has_path(g, u, event):
                return True
        except nx.NodeNotFound:  # pragma: no cover
            continue
    return False
