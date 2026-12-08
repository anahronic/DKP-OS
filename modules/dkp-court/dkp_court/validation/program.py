# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.validation.program — Scientific Validation Program (ТЗ-002 §19–21).

Six validation LEVELS, never mixed:

  Level 1  Unit tests                    (deterministic logic)
  Level 2  Synthetic legal scenarios     (rule-labelled; logic-level only)
  Level 3  Independent expert-labelled cases
  Level 4  Historical real court cases   (retrospective; blinding enforced)
  Level 5  Prospective real court cases   (prediction recorded before outcome)
  Level 6  Real dispute resolution outcomes (system-led resolutions)

Real-case import (§19) with BLINDING: the importer stores the decision
SEPARATELY and hash-locked; the evaluation engine never sees it; the
decision is revealed only to the scorer after predictions are recorded.
Reconstruction from final decisions alone is NOT treated as an independent
predictive experiment (recorded as such on import).

Calibration & abstention (§21): separate uncertainty dimensions
(fact-extraction confidence, corpus coverage, evidence reliability, legal
qualification, judicial discretion, empirically confirmed outcome
probability); selective prediction metrics (accuracy together with the
prediction rate); honest refusal when data is insufficient.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


class ValidationError(ValueError):
    pass


LEVELS = {
    1: "unit_tests",
    2: "synthetic_legal_scenarios",
    3: "expert_labelled_cases",
    4: "historical_real_cases",
    5: "prospective_real_cases",
    6: "real_dispute_resolution_outcomes",
}

#: uncertainty dimensions (§21) — never collapsed into one score
UNCERTAINTY_DIMENSIONS = (
    "fact_extraction_confidence",   # семантическое извлечение фактов
    "corpus_coverage",              # полнота юридической базы
    "evidence_reliability",          # достоверность доказательств
    "legal_qualification",           # неопределённость квалификации
    "judicial_discretion",           # вариативность судебного усмотрения
    "empirical_outcome_probability" # эмпирически подтверждённая вероятность
)

REQUIRED_CASE_FIELDS = ("case_id", "category", "facts", "chronology",
                        "claims", "evidence_summary")
DECISION_FIELDS = ("verdict", "awarded_amount", "decision_date")


def _blind_key(secret: bytes, case_id: str) -> bytes:
    return hashlib.sha256(secret + b"blind:" + case_id.encode()).digest()


class BlindVault:
    """Stores real-case decisions hash-locked away from the evaluation path.

    The engine receives case materials WITHOUT the decision; the decision
    is revealed only through :meth:`reveal_decision` for scoring, after the
    prediction is recorded (append-only).  The hash lock prevents casual
    leakage through exports/backups of the cases table: the decision and
    its key live in different stores, and the key is required to even
    verify a guessed decision."""

    def __init__(self, vault_path: str):
        os.makedirs(os.path.dirname(os.path.abspath(vault_path)) or ".",
                    exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(vault_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS cases (
            case_id TEXT PRIMARY KEY,
            level INTEGER NOT NULL,
            payload TEXT NOT NULL,          -- case materials (no decision)
            decision_blob BLOB,             -- encrypted decision
            decision_tag BLOB,              -- HMAC key-commitment
            imported_at REAL NOT NULL,
            source_note TEXT,
            reconstructed_from_decision INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS predictions (
            prediction_id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL,
            predicted_at REAL NOT NULL,
            payload TEXT NOT NULL,          -- the recorded prediction
            model_state TEXT NOT NULL       -- component versions + corpus hash
        );
        """)
        self.db.commit()
        self._secret = os.urandom(32)

    def import_case(self, case: dict, level: int,
                    decision: Optional[dict] = None,
                    reconstructed_from_decision: bool = False,
                    source_note: str = "") -> None:
        """Import a real case (§19).  ``decision`` goes to the blind vault;
        the case payload stored for the engine contains NO decision fields.
        Cases reconstructed from final decisions alone are marked and are
        never treated as independent predictive experiments."""
        if level not in LEVELS:
            raise ValidationError(f"unknown level {level}")
        for f in REQUIRED_CASE_FIELDS:
            if f not in case:
                raise ValidationError(f"case missing required field '{f}'")
        payload = {k: v for k, v in case.items()
                   if k not in ("decision", "outcome")}
        if level >= 4 and decision is None:
            raise ValidationError("levels 4+ require the decision (stored "
                                  "blind)")
        if level >= 4:
            for f in DECISION_FIELDS:
                if f not in decision:
                    raise ValidationError(f"decision missing '{f}'")
        key = _blind_key(self._secret, case["case_id"])
        blob = _xor_bytes(json.dumps(decision, ensure_ascii=False,
                                     sort_keys=True).encode(), key) \
            if decision else b""
        tag = hmac.new(key, blob, hashlib.sha256).digest() if decision else b""
        with self._lock:
            self.db.execute(
                """INSERT OR REPLACE INTO cases
                   (case_id, level, payload, decision_blob, decision_tag,
                    imported_at, source_note, reconstructed_from_decision)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (case["case_id"], level,
                 json.dumps(payload, ensure_ascii=False), blob, tag,
                 time.time(), source_note[:500],
                 int(bool(reconstructed_from_decision))))
            self.db.commit()

    def case_materials(self, case_id: str) -> Optional[dict]:
        """Engine-side materials: NO decision fields (blinding)."""
        with self._lock:
            row = self.db.execute(
                "SELECT payload, level, reconstructed_from_decision "
                "FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if not row:
            return None
        data = json.loads(row["payload"])
        data["_level"] = row["level"]
        data["_reconstructed_from_decision"] = bool(
            row["reconstructed_from_decision"])
        return data

    def record_prediction(self, case_id: str, prediction: dict,
                          model_state: dict) -> None:
        with self._lock:
            self.db.execute(
                "INSERT OR REPLACE INTO predictions "
                "(prediction_id, case_id, predicted_at, payload, model_state) "
                "VALUES (?,?,?,?,?)",
                (f"P-{case_id}-{int(time.time())}", case_id, time.time(),
                 json.dumps(prediction, ensure_ascii=False, sort_keys=True),
                 json.dumps(model_state, ensure_ascii=False, sort_keys=True)))
            self.db.commit()

    def prediction_of(self, case_id: str) -> Optional[dict]:
        with self._lock:
            row = self.db.execute(
                "SELECT payload FROM predictions WHERE case_id=? "
                "ORDER BY predicted_at LIMIT 1", (case_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def reveal_decision(self, case_id: str) -> Optional[dict]:
        """Scorer-side reveal: only valid AFTER a prediction exists
        (blinding discipline: prediction first, reveal second)."""
        with self._lock:
            if not self.db.execute(
                    "SELECT 1 FROM predictions WHERE case_id=?",
                    (case_id,)).fetchone():
                raise ValidationError(
                    "blinding discipline: reveal_decision requires a "
                    "recorded prediction first")
            row = self.db.execute(
                "SELECT decision_blob, decision_tag, reconstructed_from_decision "
                "FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if not row or not row["decision_blob"]:
            return None
        key = _blind_key(self._secret, case_id)
        if not hmac.compare_digest(
                hmac.new(key, row["decision_blob"], hashlib.sha256).digest(),
                row["decision_tag"]):
            raise ValidationError("decision integrity check failed")
        return json.loads(_xor_bytes(row["decision_blob"], key).decode())

    def levels_present(self) -> Dict[int, int]:
        with self._lock:
            rows = self.db.execute(
                "SELECT level, COUNT(*) n FROM cases GROUP BY level").fetchall()
        return {r["level"]: r["n"] for r in rows}


def _xor_bytes(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


# ---------------------------------------------------------------------------
# selective prediction (§21): accuracy together with the prediction rate
# ---------------------------------------------------------------------------

@dataclass
class SelectivePrediction:
    n_total: int
    n_predicted: int
    n_abstained: int
    accuracy: Optional[float]
    prediction_rate: float
    abstention_reasons: Dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "n_total": self.n_total, "n_predicted": self.n_predicted,
            "n_abstained": self.n_abstained,
            "accuracy": self.accuracy,
            "prediction_rate": self.prediction_rate,
            "abstention_reasons": self.abstention_reasons,
            "note": ("accuracy is reported TOGETHER with the prediction "
                     "rate (selective prediction); a higher accuracy at a "
                     "lower coverage is not comparable without both "
                     "numbers (ТЗ-002 §21)"),
        }


def selective_prediction(outcomes: List[Optional[Tuple[str, str]]],
                         abstention_reasons: Optional[List[str]] = None
                         ) -> SelectivePrediction:
    """``outcomes``: per case None (abstention) or (predicted, actual)."""
    n = len(outcomes)
    predicted = [oa for oa in outcomes if oa is not None]
    correct = sum(1 for p, a in predicted if p == a)
    acc = (correct / len(predicted)) if predicted else None
    reasons: Dict[str, int] = {}
    for r in (abstention_reasons or []):
        reasons[r] = reasons.get(r, 0) + 1
    return SelectivePrediction(
        n_total=n, n_predicted=len(predicted), n_abstained=n - len(predicted),
        accuracy=acc,
        prediction_rate=(len(predicted) / n) if n else 0.0,
        abstention_reasons=reasons)


def classify_uncertainty(fact_confidence: Optional[float],
                         corpus_sufficient: bool,
                         evidence_reliable: bool,
                         legal_qualification_clear: bool,
                         discretion_framed: bool) -> Dict[str, object]:
    """Explicit per-dimension uncertainty classification (§21): each
    dimension reported separately; the system abstains from a reliable
    forecast when the corpus coverage or fact extraction is insufficient.

    Returns a dict with each dimension's state and an abstention decision
    WITH its reason (never a silent refusal)."""
    dims = {
        "fact_extraction_confidence":
            "SUFFICIENT" if fact_confidence is not None and
            fact_confidence >= 0.5 else "INSUFFICIENT",
        "corpus_coverage":
            "SUFFICIENT" if corpus_sufficient else "INSUFFICIENT",
        "evidence_reliability":
            "RELIABLE" if evidence_reliable else "CONTESTED",
        "legal_qualification":
            "DETERMINED" if legal_qualification_clear else "UNDETERMINED",
        "judicial_discretion":
            "FRAMED" if discretion_framed else "UNFRAMED",
        "empirical_outcome_probability":
            "NOT_ESTABLISHED",   # never claimed without a real-case corpus
    }
    abstain = None
    if dims["corpus_coverage"] == "INSUFFICIENT":
        abstain = "insufficient corpus coverage"
    elif dims["fact_extraction_confidence"] == "INSUFFICIENT":
        abstain = "insufficient fact-extraction confidence"
    return {
        "dimensions": dims,
        "abstain": abstain,
        "abstention_note": ("a refusal from this check is a correct "
                            "abstention, not an error (§21)") if abstain
        else None,
    }
