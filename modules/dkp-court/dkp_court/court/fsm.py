# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.court.fsm — the court process as a finite state machine (ТЗ §12).

16 stages, adapted per jurisdiction and case type via the Jurisdiction
Provider.  Agents can NEVER alter the procedural rules: transitions are
validated against this module's frozen table.

The user observes the process in real time (event log), may intervene
within the selected mode and submit additional evidence at the stages
that allow it (``user_entry_points``).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


class ProcessError(ValueError):
    pass


STAGES = [
    ("registration", "Registration of the case"),
    ("competence", "Determination of competence"),
    ("claims", "Formation of claims"),
    ("defence", "Respondent's position"),
    ("evidence_submission", "Presentation of evidence"),
    ("disputed_matters", "Determination of disputed matters"),
    ("admissibility", "Admissibility of evidence"),
    ("clarifications", "Clarifying questions"),
    ("arguments", "Presentation of arguments"),
    ("objections", "Objections"),
    ("closing", "Closing positions"),
    ("fact_finding", "Establishment of factual circumstances"),
    ("norm_application", "Application of normative rules"),
    ("decision", "Formation of the decision"),
    ("audit", "Independent audit"),
    ("review", "Re-examination or closure"),
]

STAGE_ORDER = [s[0] for s in STAGES]

# stages at which the user may inject actions (ТЗ §12)
USER_ENTRY_POINTS = {
    "evidence_submission": ["submit_evidence"],
    "clarifications": ["answer_question"],
    "arguments": ["add_argument"],
    "closing": ["add_statement"],
}


class CourtFSM:
    """One case's process instance."""

    def __init__(self, jurisdiction_stages: Optional[List[str]] = None):
        self.stages = list(jurisdiction_stages or STAGE_ORDER)
        self.idx = 0
        self.events: List[dict] = []
        self._handlers: Dict[str, Callable] = {}
        self.completed = False

    @property
    def current_stage(self) -> str:
        return self.stages[self.idx]

    def on(self, stage: str, handler: Callable) -> None:
        if stage not in self.stages:
            raise ProcessError(f"stage {stage} not in this process")
        self._handlers[stage] = handler

    def log(self, actor: str, action: str, detail: dict) -> None:
        self.events.append({"stage": self.current_stage, "actor": actor,
                            "action": action, "detail": detail,
                            "ts": time.time(), "seq": len(self.events)})

    def user_action(self, action: str, detail: dict) -> None:
        allowed = USER_ENTRY_POINTS.get(self.current_stage, [])
        if action not in allowed:
            raise ProcessError(
                f"user action '{action}' not allowed at stage "
                f"'{self.current_stage}' (allowed: {allowed})")
        self.log("user", action, detail)

    def advance(self) -> dict:
        """Run the current stage's handler and move to the next stage.
        Returns the stage result recorded by the handler."""
        stage = self.current_stage
        handler = self._handlers.get(stage)
        result: dict = {}
        if handler is not None:
            result = handler(self) or {}
            if not isinstance(result, dict):
                raise ProcessError(f"handler for {stage} must return a dict")
        self.log("system", "stage_complete", {"result_keys": sorted(result)})
        if self.idx < len(self.stages) - 1:
            self.idx += 1
        else:
            self.completed = True
        return result

    def run(self) -> List[dict]:
        results = []
        while not self.completed:
            results.append(self.advance())
        return results

    def snapshot(self) -> dict:
        return {
            "current_stage": self.current_stage,
            "stage_index": self.idx,
            "stages": self.stages,
            "completed": self.completed,
            "events": self.events,
        }


def is_valid_transition(from_stage: str, to_stage: str) -> bool:
    """The only legal movement is to the immediately next stage (or the
    review stage via a dispute).  Frozen table — agents cannot modify it."""
    if from_stage not in STAGE_ORDER or to_stage not in STAGE_ORDER:
        return False
    if to_stage == "review":
        return True  # dispute re-entry (DKP-4-ERROR)
    return STAGE_ORDER.index(to_stage) == STAGE_ORDER.index(from_stage) + 1
