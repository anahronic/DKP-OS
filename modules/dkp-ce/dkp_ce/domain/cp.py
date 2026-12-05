# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contribution Proximity (CP) — ТЗ §5, дорожная карта CE §04.

CP = (число обязательных критериев с проверенным прохождением доказательства) /
     (число обязательных критериев).

Свойства (проверяются тестами):
* CP не определён (None), если обязательных критериев нет;
* доказательство привязано к точной версии артефакта: STALE/UNVERIFIED/FAILED и
  доказательства с чужим artifact_hash не считаются прохождением;
* CP — это прогресс выбранной задачи, НЕ оценка человека, НЕ вероятность успеха
  и НЕ прогноз конверсии; одинаковые входные данные дают одинаковый CP;
* CP не используется для ранжирования людей и не влияет на доступ к функциям.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .errors import Error, DomainErrorCode
from .model import Contribution, EvidenceStatus, TaskSpec


@dataclass(frozen=True)
class CPCriterion:
    """Промежуточный результат по одному критерию (для прозрачной панели)."""
    criterion_id: str
    description: str
    mandatory: bool
    passing: bool
    status: str                      # evidence status или "no_evidence"
    stale_reason: str = ""


@dataclass(frozen=True)
class CPResult:
    """Результат CP: значение и прозрачная разбивка по критериям."""
    value: Optional[float]            # None, если обязательных критериев нет
    passed: int
    total: int
    breakdown: tuple[CPCriterion, ...]

    @property
    def defined(self) -> bool:
        return self.value is not None

    def as_ratio(self) -> str:
        """Человекочитаемо: «2/3» (используется UI и тестами приёмки)."""
        return f"{self.passed}/{self.total}"


def _evidence_passing(contrib: Contribution, criterion_id: str) -> tuple[bool, str, str]:
    """(проходит, статус, причина). Прохождение — только VERIFIED по текущему хешу."""
    evidence = contrib.evidence_for(criterion_id)
    if evidence is None:
        return False, "no_evidence", ""
    if evidence.status == EvidenceStatus.STALE:
        return False, evidence.status.value, "artifact_changed"
    if evidence.status == EvidenceStatus.FAILED:
        return False, evidence.status.value, ""
    if evidence.status == EvidenceStatus.UNVERIFIED:
        return False, evidence.status.value, ""
    if evidence.status == EvidenceStatus.VERIFIED:
        if evidence.artifact_hash != contrib.artifact_hash:
            return False, "stale", "artifact_hash_mismatch"
        return True, evidence.status.value, ""
    return False, evidence.status.value, ""


def compute_cp(task: TaskSpec, contrib: Contribution) -> CPResult:
    """Вычислить CP вклада по обязательным критериям задачи.

    Только детерминированная функция входных данных: одинаковые входы дают
    одинаковый результат; никакого профилирования и оценки человека.
    """
    if task.task_id != contrib.task_id:
        raise Error(DomainErrorCode.INVALID_STATE,
                    "CP вычисляется только для вклада своей задачи")
    mandatory = task.mandatory_criteria
    breakdown: list[CPCriterion] = []
    passed = 0
    for criterion in task.acceptance:
        if criterion.mandatory:
            ok, status, reason = _evidence_passing(contrib, criterion.criterion_id)
            if ok:
                passed += 1
            breakdown.append(CPCriterion(criterion.criterion_id, criterion.description,
                                         True, ok, status, reason))
        else:
            # Необязательные критерии не влияют на CP, но показываются.
            ok, status, reason = _evidence_passing(contrib, criterion.criterion_id)
            breakdown.append(CPCriterion(criterion.criterion_id, criterion.description,
                                         False, ok, status, reason))
    total = len(mandatory)
    value = (passed / total) if total > 0 else None
    return CPResult(value=value, passed=passed, total=total,
                    breakdown=tuple(breakdown))


def cp_str(cp: CPResult) -> str:
    """Строка для UI: «CP 2/3» или «CP не определён»."""
    if not cp.defined:
        return "CP: n/a"
    return f"CP: {cp.passed}/{cp.total}"
