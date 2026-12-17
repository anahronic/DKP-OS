# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.core.error — DKP-4-ERROR-001 + JUSTICE §11 (Dispute Exception Clause).

Traceability:
  JUSTICE §11  Temporal re-evaluation: TTL-bounded cycles; Dispute Exception
              Clause — new admissible data (EB §7.1) SHALL NOT be rejected on
              TTL grounds; valid dispute initiates re-evaluation regardless
              of elapsed time; no in-place mutation; comparative delta.
  DKP-4-ERROR  error correction / appeal mechanism through which disputes are
              submitted.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, List, Optional

from .epistemic import OutputState


class DisputeError(ValueError):
    pass


@dataclass(frozen=True)
class DisputeEvent:
    """EB §7.1 trigger + JUSTICE §11 Dispute Exception Clause inputs."""
    dispute_id: str
    trigger: str          # new_admissible_data | oracle_inconsistency | scope_violation | measurement_integrity
    new_data_summary: str
    submitted_through: str = "DKP-4-ERROR-001 appeal mechanism"  # JUSTICE §11(c)
    timestamp: float = field(default_factory=lambda: time.time())

    def is_valid(self) -> bool:
        """JUSTICE §11 validity conditions (a)+(b): introduces new admissible
        data not present in prior evaluation, or alleges oracle
        inconsistency / scope violation / measurement integrity challenge."""
        if self.trigger not in ("new_admissible_data", "oracle_inconsistency",
                                "scope_violation", "measurement_integrity"):
            return False
        return bool(self.new_data_summary)


@dataclass(frozen=True)
class ReEvaluationRecord:
    """EB §7.2: original preserved; new event; deterministic recompute; delta."""
    original_output: dict
    new_output: dict
    delta: dict
    dispute: Optional[DisputeEvent]


class JusticeLedger:
    """Append-only ledger of evaluations (EB §7.2: no in-place mutation).

    Previous results are never overwritten; a dispute creates a new
    evaluation event and records the comparative delta.
    """

    def __init__(self) -> None:
        self._entries: List[dict] = []
        self._by_action: dict = {}

    def record(self, action_id: str, output: dict) -> None:
        entry = {"action_id": action_id, "output": output,
                 "timestamp": time.time(), "kind": "evaluation"}
        self._entries.append(entry)
        self._by_action.setdefault(action_id, []).append(entry)

    def history(self, action_id: str) -> List[dict]:
        return [dict(e) for e in self._by_action.get(action_id, [])]

    def latest(self, action_id: str) -> Optional[dict]:
        h = self._by_action.get(action_id)
        return dict(h[-1]["output"]) if h else None

    def file_dispute(self, action_id: str, dispute: DisputeEvent,
                     recompute, base_inputs: dict) -> ReEvaluationRecord:
        """EB §7.2 + JUSTICE §11.

        ``recompute`` is a callable ``base_inputs -> dict`` producing the
        deterministic recomputation under updated admissible inputs.
        Returns the comparative record; the original stays untouched.
        """
        if not dispute.is_valid():
            raise DisputeError("invalid dispute event (JUSTICE §11 a/b)")
        original = self.latest(action_id)
        if original is None:
            raise DisputeError("no prior evaluation to dispute")
        new_output = recompute(base_inputs)
        delta = _delta(original, new_output)
        rec = ReEvaluationRecord(original_output=original, new_output=new_output,
                                 delta=delta, dispute=dispute)
        self._entries.append({
            "action_id": action_id, "output": new_output,
            "timestamp": time.time(), "kind": "re-evaluation",
            "dispute": dispute.dispute_id, "delta": delta})
        self._by_action.setdefault(action_id, []).append(self._entries[-1])
        return rec


def _delta(a: dict, b: dict) -> dict:
    """Deterministic structural diff (deterministic keys ordering)."""
    out: dict = {}
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if isinstance(va, dict) and isinstance(vb, dict):
            sub = _delta(va, vb)
            if sub:
                out[k] = sub
        elif va != vb:
            out[k] = {"before": va, "after": vb}
    return out
