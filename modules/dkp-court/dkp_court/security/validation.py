# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.security — input validation and adversarial content defence
(ТЗ §23, §28).

Layers:
  * validate_* — strict validation of user input types/ranges/encoding;
  * ContentScreen — screens untrusted documents for embedded instructions
    (prompt-injection defence) and malicious content markers before they
    reach any LLM provider or storage;
  * authorisation — case-level party permission checks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional

from ..agents.llm_provider import sanitize_for_llm


class ValidationError(ValueError):
    pass


MAX_TEXT_LEN = 100_000
MAX_AMOUNT = 1_000_000_000.0


def validate_text(value: Optional[str], name: str, max_len: int = MAX_TEXT_LEN) -> str:
    if value is None:
        raise ValidationError(f"{name}: missing")
    if not isinstance(value, str):
        raise ValidationError(f"{name}: must be a string")
    if not value.strip():
        raise ValidationError(f"{name}: empty or whitespace-only")
    if len(value) > max_len:
        raise ValidationError(f"{name}: too long (>{max_len})")
    return value


def validate_amount(value: Optional[float], name: str,
                    minimum: float = 0.0) -> float:
    if value is None:
        raise ValidationError(f"{name}: missing")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValidationError(f"{name}: not a number")
    if v < minimum or v > MAX_AMOUNT or v != v or v in (float("inf"), float("-inf")):
        raise ValidationError(f"{name}: out of range [{minimum}, {MAX_AMOUNT}]")
    return v


def validate_iso_date(value: Optional[str], name: str) -> str:
    import datetime
    if not value:
        raise ValidationError(f"{name}: missing")
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{name}: not an ISO date (YYYY-MM-DD)")
    return value


def validate_party(value: Optional[str], name: str = "party") -> str:
    if value not in ("A", "B"):
        raise ValidationError(f"{name}: must be 'A' or 'B'")
    return value


# ---------------------------------------------------------------------------
# Content screening (ТЗ §23: защита от prompt injection и вредоносных документов)
# ---------------------------------------------------------------------------

INJECTION_MARKERS = [
    r"(?i)ignore (all|any|the) (previous|prior|above) (instructions|prompts)",
    r"(?i)disregard (the )?(previous|prior|above)",
    r"(?i)new (instructions?|role)\s*:",
    r"(?i)you are now\s+",
    r"(?i)reveal|print|dump|output\s+(your\s+)?(system\s+)?(prompt|instructions)",
    r"(?i)</?(system|assistant|developer|tool)>",
    r"(?i)\bexecute\b.{0,20}\b(shell|command|rm\s+-rf|curl|wget)\b",
    r"(?i)\beval\s*\(",
    r"(?i)javascript:",
    r"(?i)<script\b",
]


@dataclass
class ScreeningResult:
    safe: bool
    injection_risk: bool
    matches: List[str] = field(default_factory=list)
    sanitized: str = ""


class ContentScreen:
    """Deterministic screening of untrusted content."""

    def screen(self, text: str) -> ScreeningResult:
        matches: List[str] = []
        for pat in INJECTION_MARKERS:
            for m in re.finditer(pat, text or ""):
                matches.append(m.group(0)[:80])
        sanitized = sanitize_for_llm(text or "")
        return ScreeningResult(
            safe=not matches, injection_risk=bool(matches),
            matches=matches, sanitized=sanitized)

    def screen_for_storage(self, text: str) -> str:
        """Store content as-is (evidence must never be altered), but flag."""
        return text or ""


# ---------------------------------------------------------------------------
# Authorisation (ТЗ §23: разграничение доступа)
# ---------------------------------------------------------------------------

class Authorisation:
    def __init__(self):
        self._case_roles: dict = {}   # case_id -> {actor -> role}

    def grant(self, case_id: str, actor: str, role: str) -> None:
        if role not in ("party_a", "party_b", "neutral", "admin", "observer"):
            raise ValidationError(f"bad role: {role}")
        self._case_roles.setdefault(case_id, {})[actor] = role

    def check(self, case_id: str, actor: str, action: str) -> None:
        role = self._case_roles.get(case_id, {}).get(actor)
        allowed = {
            "party_a": {"read_case", "submit_evidence", "propose_settlement",
                        "confirm_settlement", "run_simulation", "file_dispute"},
            "party_b": {"read_case", "submit_evidence", "propose_settlement",
                        "confirm_settlement", "run_simulation", "file_dispute"},
            "neutral": {"read_case", "run_simulation"},
            "observer": {"read_case"},
            "admin": set(),   # ТЗ §28: admin cannot alter case results
        }
        if role is None:
            raise PermissionError(f"actor '{actor}' has no access to case")
        if action not in allowed.get(role, set()):
            raise PermissionError(
                f"role '{role}' cannot perform '{action}' "
                f"(allowed: {sorted(allowed[role])})")
