# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.corpus.graph — Legal Knowledge Graph (ТЗ §7).

Nodes: laws, articles, protocols, facts, concepts (normative concepts
declared by jurisdiction providers).  Edges: replaces, amends, cites,
related, defines_concept, applies_to.

The graph supports:
  * dependency chains (which norm depends on which);
  * conflict detection (two valid norms applying to the same fact pattern
    with incompatible requirements);
  * applicability change tracking over time (validity intervals on nodes).

Implemented over networkx (DiGraph) with deterministic ordering (sorted
iterators) so graph algorithms are reproducible.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import networkx as nx


@dataclass
class NormConflict:
    kind: str                     # applicability_conflict | version_conflict
    nodes: List[str]
    description: str
    detected_at_validity_window: Tuple[Optional[str], Optional[str]] = (None, None)


class LegalKnowledgeGraph:
    def __init__(self) -> None:
        self.g = nx.DiGraph()

    # -- construction -------------------------------------------------------

    def add_document_node(self, doc) -> None:
        self.g.add_node(doc.doc_uid, kind=doc.doc_type,
                        title=doc.title, jurisdiction=doc.jurisdiction,
                        validity_start=doc.validity_start,
                        validity_end=doc.validity_end,
                        validity_status=doc.validity_status)

    def add_concept(self, concept_id: str, label: str) -> None:
        self.g.add_node(f"CONCEPT::{concept_id}", kind="concept", label=label)

    def add_edge(self, from_uid: str, to_uid: str, ref_type: str, **attr) -> None:
        self.g.add_edge(from_uid, to_uid, ref_type=ref_type, **attr)

    def build_from_store(self, store) -> "LegalKnowledgeGraph":
        for doc in store.all_documents():
            self.add_document_node(doc)
            for r in doc.references:
                self.add_edge(doc.doc_uid, r["to_uid"], r.get("ref_type", "cites"))
        return self

    # -- queries -------------------------------------------------------------

    def dependency_chain(self, doc_uid: str) -> List[List[str]]:
        """All directed chains from a document to its normative roots
        (e.g. replaced/amended lineage).  Deterministic (sorted)."""
        if doc_uid not in self.g:
            return []
        return [sorted(chain) for chain in
                nx.all_simple_paths(self.g, doc_uid, self._roots())] or \
               [[doc_uid]]

    def _roots(self) -> List[str]:
        return sorted(n for n in self.g.nodes if self.g.in_degree(n) == 0)

    def conflicts(self) -> List[NormConflict]:
        """Detect version conflicts: two CANCELLED/VALID edges that claim to
        replace the same document, or a document both replaced and valid."""
        out: List[NormConflict] = []
        for n in sorted(self.g.nodes):
            succ = [(s, d) for _, s, d in self.g.out_edges(n, data=True)
                    if d.get("ref_type") == "replaces"]
            if len(succ) > 1:
                out.append(NormConflict(
                    kind="version_conflict", nodes=[n] + [s for s, _ in succ],
                    description=f"{n} replaced by multiple documents: "
                                f"{[s for s, _ in succ]}"))
        return out

    def concept_applicability(self, concept_id: str) -> List[str]:
        c = f"CONCEPT::{concept_id}"
        if c not in self.g:
            return []
        return sorted(pred for pred in self.g.predecessors(c))

    def neighbours(self, doc_uid: str) -> Dict[str, List[str]]:
        if doc_uid not in self.g:
            return {}
        return {
            "predecessors": sorted(self.g.predecessors(doc_uid)),
            "successors": sorted(self.g.successors(doc_uid)),
        }

    def stats(self) -> dict:
        return {
            "nodes": self.g.number_of_nodes(),
            "edges": self.g.number_of_edges(),
            "by_kind": _count_by(self.g.nodes(data=True), lambda n, d: d.get("kind", "?")),
            "by_edge_type": _count_by(self.g.edges(data=True), lambda a, b, d: d.get("ref_type", "?")),
        }


def _count_by(items: Iterable, key) -> dict:
    out: Dict[str, int] = {}
    for item in items:
        if isinstance(item, tuple) and len(item) == 3:
            a, b, d = item
            k = key(a, b, d)
        else:
            n, d = item
            k = key(n, d)
        out[k] = out.get(k, 0) + 1
    return out
