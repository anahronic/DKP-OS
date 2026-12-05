# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Доменный слой DKP-CE: чистый Python, без Qt и инфраструктуры."""
from .model import (AIProvenance, AcceptanceCriterion, ArtifactKind, Attachment,
                    Consent, ConsentScope, Contribution, ContributionType, Evidence,
                    EvidenceStatus, HelpMode, Job, JobBudget, JobStatus, Review,
                    ReviewDecision, RiskClass, Role, Skill, SkillState, TaskSpec,
                    TaskState, AuditEvent, DomainError, new_id, sha256_hex, to_iso,
                    from_iso, utc_now, canonical_json)
from .errors import DomainErrorCode, Error, Recovery
from .events import DomainEvent, EventBus, EVENT_CATALOG
from .lifecycle import (ACTOR_AUTHOR, ACTOR_MODERATOR, ACTOR_REVIEWER, ACTOR_SYSTEM,
                        DRAFT, MERGED, NEEDS_CHANGES, QUARANTINED, REJECTED, RELEASED,
                        ROLLED_BACK, SANDBOX, SPEC_APPROVED, STATES, SUBMITTED, TESTED,
                        WITHDRAWN, Transition, TransitionContext, allowed_actions,
                        apply_transition, is_independent_reviewer, required_reviews)
from .cp import CPResult, CPCriterion, compute_cp, cp_str

__all__ = [
    "AIProvenance", "AcceptanceCriterion", "ArtifactKind", "Attachment", "Consent",
    "ConsentScope", "Contribution", "ContributionType", "Evidence", "EvidenceStatus",
    "HelpMode", "Job", "JobBudget", "JobStatus", "Review", "ReviewDecision",
    "RiskClass", "Role", "Skill", "SkillState", "TaskSpec", "TaskState", "AuditEvent",
    "DomainError", "new_id", "sha256_hex", "to_iso", "from_iso", "utc_now",
    "canonical_json", "DomainErrorCode", "Error", "Recovery", "DomainEvent",
    "EventBus", "EVENT_CATALOG", "ACTOR_AUTHOR", "ACTOR_MODERATOR", "ACTOR_REVIEWER",
    "ACTOR_SYSTEM", "DRAFT", "MERGED", "NEEDS_CHANGES", "QUARANTINED", "REJECTED",
    "RELEASED", "ROLLED_BACK", "SANDBOX", "SPEC_APPROVED", "STATES", "SUBMITTED",
    "TESTED", "WITHDRAWN", "Transition", "TransitionContext", "allowed_actions",
    "apply_transition", "is_independent_reviewer", "required_reviews", "CPResult",
    "CPCriterion", "compute_cp", "cp_str",
]
