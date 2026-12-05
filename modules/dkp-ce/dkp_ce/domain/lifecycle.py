# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Матрица переходов жизненного цикла вклада (ТЗ §4, дорожная карта CE §05).

DRAFT → SPEC_APPROVED → SANDBOX → TESTED → SUBMITTED → REVIEWED → MERGED → RELEASED
дополнительные состояния: NEEDS_CHANGES, REJECTED, WITHDRAWN, QUARANTINED, ROLLED_BACK.

Каждый переход фиксирует допустимых исполнителей и обязательные доказательства.
Переход по действию UI или прямым вызовом API невозможен в обход матрицы:
``apply_transition`` — единственная точка смены состояния, проверяющая
исполнителя, состояние, доказательства и согласия. MERGED/RELEASED требуют
внешнего проверенного доказательства (external_evidence), а не флага клиента.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from .errors import DomainErrorCode, Error
from .model import (Consent, ConsentScope, Contribution, Evidence, EvidenceStatus,
                    RiskClass, Role, to_iso, utc_now)

# --- Состояния -------------------------------------------------------------

DRAFT = "draft"
SPEC_APPROVED = "spec_approved"
SANDBOX = "sandbox"
TESTED = "tested"
SUBMITTED = "submitted"
REVIEWED = "reviewed"
MERGED = "merged"
RELEASED = "released"
NEEDS_CHANGES = "needs_changes"
REJECTED = "rejected"
WITHDRAWN = "withdrawn"
QUARANTINED = "quarantined"
ROLLED_BACK = "rolled_back"

STATES = frozenset({DRAFT, SPEC_APPROVED, SANDBOX, TESTED, SUBMITTED, REVIEWED,
                    MERGED, RELEASED, NEEDS_CHANGES, REJECTED, WITHDRAWN,
                    QUARANTINED, ROLLED_BACK})

# Исполнители переходов (роль, от имени которой выполняется действие)
ACTOR_AUTHOR = "author"            # автор вклада (человек)
ACTOR_REVIEWER = "reviewer"        # независимый ревьюер
ACTOR_MODERATOR = "moderator"      # модератор Hub (человек)
ACTOR_SYSTEM = "system"            # система при внешнем проверенном доказательстве
ACTORS = frozenset({ACTOR_AUTHOR, ACTOR_REVIEWER, ACTOR_MODERATOR, ACTOR_SYSTEM})


@dataclass(frozen=True)
class Transition:
    """Разрешённый переход: из → в, исполнители, проверка доказательств."""
    action: str
    source: str
    target: str
    actors: frozenset
    # Проверки обязательных доказательств перехода (все должны вернуть True).
    evidence_rules: tuple = ()

    def matches(self, source: str, actor: str) -> bool:
        return source == self.source and actor in self.actors


def _has_spec_approval(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """Спецификация утверждена человеком: в артефакте есть spec и флаг явного утверждения."""
    spec = contrib.artifact.get("spec")
    return bool(spec and spec.get("approved_by_human") is True)


def _has_sandbox_run(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """Есть выполненный запуск тестов в песочнице для текущего хеша артефакта."""
    report = ctx.sandbox_report
    return bool(report and report.get("artifact_hash") == contrib.artifact_hash
                and report.get("status") in ("completed", "failed_with_report"))


def _has_verified_evidence(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """Хотя бы одно VERIFIED-доказательство по текущей версии артефакта."""
    return any(e.passing for e in contrib.test_evidence)


def _has_review_decision(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """Есть решение независимого ревьюера по текущему хешу артефакта."""
    return ctx.review_digest == contrib.artifact_hash and ctx.reviewer_is_author is False


def _has_external_merge_evidence(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """MERGED только по внешнему проверенному доказательству (PR/merge ref), не по флагу."""
    ev = ctx.external_evidence
    if not isinstance(ev, dict):
        return False
    return (bool(ev.get("kind") in ("pr_merged", "commit_merged"))
            and bool(ev.get("ref")) and bool(ev.get("verified_by")))


def _has_external_release_evidence(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """RELEASED только по внешнему проверенному доказательству релиза (тег/релиз)."""
    ev = ctx.external_evidence
    if not isinstance(ev, dict):
        return False
    return (bool(ev.get("kind") == "release_published")
            and bool(ev.get("ref")) and bool(ev.get("verified_by")))


def _has_rework(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """Доработка: артефакт изменился после NEEDS_CHANGES (новый хеш)."""
    return ctx.rework_done is True


def _in_external_context(contrib: Contribution, ctx: "TransitionContext") -> bool:
    """Переходы внешней модерации выполняются сервером (hub) в привилегированном контуре."""
    return ctx.hub_context is True


# Матрица переходов. Порядок важен: применяется первый подходящий по (state, actor).
TRANSITIONS: tuple[Transition, ...] = (
    # --- основной поток ---
    Transition("approve_spec", DRAFT, SPEC_APPROVED, frozenset({ACTOR_AUTHOR}),
               (_has_spec_approval,)),
    Transition("enter_sandbox", SPEC_APPROVED, SANDBOX, frozenset({ACTOR_AUTHOR, ACTOR_SYSTEM}), ()),
    Transition("complete_tests", SANDBOX, TESTED, frozenset({ACTOR_SYSTEM}),
               (_has_sandbox_run, _has_verified_evidence)),
    Transition("submit", TESTED, SUBMITTED, frozenset({ACTOR_AUTHOR}),
               (_has_verified_evidence,)),
    Transition("review", SUBMITTED, REVIEWED, frozenset({ACTOR_REVIEWER}),
               (_has_review_decision,)),
    Transition("merge", REVIEWED, MERGED, frozenset({ACTOR_SYSTEM}),
               (_has_external_merge_evidence,)),
    Transition("release", MERGED, RELEASED, frozenset({ACTOR_SYSTEM}),
               (_has_external_release_evidence,)),
    # --- возвраты и особые случаи ---
    Transition("request_changes", SUBMITTED, NEEDS_CHANGES, frozenset({ACTOR_REVIEWER, ACTOR_MODERATOR}),
               ()),
    Transition("reject", SUBMITTED, REJECTED, frozenset({ACTOR_REVIEWER, ACTOR_MODERATOR}), ()),
    Transition("rework", NEEDS_CHANGES, SANDBOX, frozenset({ACTOR_AUTHOR}), (_has_rework,)),
    Transition("withdraw", DRAFT, WITHDRAWN, frozenset({ACTOR_AUTHOR}), ()),
    Transition("withdraw", SPEC_APPROVED, WITHDRAWN, frozenset({ACTOR_AUTHOR}), ()),
    Transition("withdraw", SANDBOX, WITHDRAWN, frozenset({ACTOR_AUTHOR}), ()),
    Transition("withdraw", TESTED, WITHDRAWN, frozenset({ACTOR_AUTHOR}), ()),
    Transition("withdraw", SUBMITTED, WITHDRAWN, frozenset({ACTOR_AUTHOR}), ()),
    Transition("withdraw", NEEDS_CHANGES, WITHDRAWN, frozenset({ACTOR_AUTHOR}), ()),
    # карантин — модератор Hub во внешнем контуре; смягчение требует ревью
    Transition("quarantine", SUBMITTED, QUARANTINED, frozenset({ACTOR_MODERATOR}),
               (_in_external_context,)),
    Transition("quarantine", REVIEWED, QUARANTINED, frozenset({ACTOR_MODERATOR}),
               (_in_external_context,)),
    Transition("quarantine", MERGED, QUARANTINED, frozenset({ACTOR_MODERATOR}),
               (_in_external_context,)),
    # откат релиза — внешнее доказательство + модератор
    Transition("rollback", RELEASED, ROLLED_BACK, frozenset({ACTOR_MODERATOR}),
               (_in_external_context, _has_external_release_evidence)),
    # повторная проверка после карантина/доработки ревьюером
    Transition("re_review", NEEDS_CHANGES, SUBMITTED, frozenset({ACTOR_AUTHOR}), (_has_rework,)),
    Transition("quarantine_release", QUARANTINED, SUBMITTED, frozenset({ACTOR_MODERATOR}),
               (_in_external_context,)),
    # терминальные пере-подачи: автор может начать заново из WITHDRAWN/REJECTED
    Transition("restart", WITHDRAWN, DRAFT, frozenset({ACTOR_AUTHOR}), ()),
    Transition("restart", REJECTED, DRAFT, frozenset({ACTOR_AUTHOR}), ()),
)


@dataclass
class TransitionContext:
    """Доказательства и контекст для проверки перехода.

    Сервисы заполняют контекст фактическими проверенными данными; UI не может
    подставить «флаги» напрямую — данные проверяются правилами перехода.
    """
    publish_consent: Optional[Consent] = None
    sandbox_report: Optional[dict] = None
    review_digest: str = ""
    reviewer_is_author: bool = True
    external_evidence: Optional[dict] = None
    hub_context: bool = False
    rework_done: bool = False

    @property
    def publish_consent_active(self) -> bool:
        return (self.publish_consent is not None
                and self.publish_consent.scope == ConsentScope.PUBLISH_CONTRIBUTION
                and self.publish_consent.active)


def allowed_actions(source: str, actor: str) -> list[str]:
    """Список допустимых действий из состояния для исполнителя (для UI)."""
    return sorted({t.action for t in TRANSITIONS if t.matches(source, actor)})


def apply_transition(contrib: Contribution, action: str, actor: str,
                     ctx: TransitionContext) -> Contribution:
    """Применить переход с проверкой матрицы, доказательств и согласия.

    Возвращает обновлённый вклад (версия +1, updated_at). При нарушении —
    Error(DomainErrorCode.INVALID_TRANSITION / EVIDENCE_REQUIRED /
    CONSENT_REQUIRED) без изменения вклада.
    """
    if actor not in ACTORS:
        raise Error(DomainErrorCode.INVALID_TRANSITION,
                    f"Неизвестный исполнитель: {actor}")
    candidates = [t for t in TRANSITIONS if t.action == action and t.source == contrib.state]
    if not candidates:
        raise Error(DomainErrorCode.INVALID_TRANSITION,
                    f"Переход {action!r} из состояния {contrib.state!r} не определён")
    transition = candidates[0]
    if actor not in transition.actors:
        raise Error(DomainErrorCode.FORBIDDEN_TRANSITION,
                    f"Действие {action!r} из {contrib.state!r} недоступно исполнителю {actor!r}")
    # отправка публикации требует явного действующего согласия (ТЗ §4, §7)
    if action == "submit" and not ctx.publish_consent_active:
        raise Error(DomainErrorCode.CONSENT_REQUIRED,
                    "Отправка требует действующего согласия на публикацию")
    failed_rules: list[str] = []
    for rule in transition.evidence_rules:
        if not rule(contrib, ctx):
            failed_rules.append(getattr(rule, "__name__", str(rule)))
    if failed_rules:
        raise Error(DomainErrorCode.EVIDENCE_REQUIRED,
                    "Недостаточно доказательств для перехода "
                    f"{action!r}: {', '.join(failed_rules)}")
    contrib.state = transition.target
    contrib.version += 1
    contrib.updated_at = to_iso(utc_now())
    return contrib


def evidence_invalidation(contrib: Contribution, tasks: dict) -> list[str]:
    """Какие доказательства инвалидируются при изменении артефакта.

    Возвращает список criterion_id, чьи VERIFIED-доказательства стали STALE
    (вызывается из Contribution.set_artifact, домен сам помечает STALE).
    """
    return [e.criterion_id for e in contrib.test_evidence if e.status == EvidenceStatus.STALE]


def required_reviews(risk_class: RiskClass) -> int:
    """Число независимых ревьюеров для класса риска (критические — два, ТЗ §8)."""
    return 2 if risk_class == RiskClass.CRITICAL else 1


def is_independent_reviewer(review: dict, contrib: Contribution) -> bool:
    """Ревьюер не является автором (по любой из ролей автора)."""
    if review.get("reviewer_id") == contrib.author_local_id:
        return False
    if contrib.author_alias and review.get("reviewer_id") == contrib.author_alias:
        return False
    if Role.REVIEWER in contrib.roles and review.get("reviewer_id") == contrib.author_local_id:
        return False
    return True
