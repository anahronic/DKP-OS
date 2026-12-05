# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ревью вкладов (ТЗ §3 «Review»; CE-6).

Правила:
* ревьюер не автор: самопроверка запрещена (локально и на Hub);
* решение привязано к digest артефакта; изменение артефакта делает ревью
  неприменимым (digest не совпадает);
* для CRITICAL-задач нужно два независимых APPROVED-ревью (ТЗ §8);
* замечания обязательны (проверяемые причины), решение → доработка → повтор;
* MERGED/RELEASED — только по внешнему проверенному доказательству
  (external_evidence), не по флагу клиента.
"""
from __future__ import annotations

from typing import Optional

from dkp_ce.domain import (Contribution, Error, DomainErrorCode, Review,
                          ReviewDecision, RiskClass, TransitionContext,
                          apply_transition, ACTOR_AUTHOR, ACTOR_MODERATOR,
                          ACTOR_REVIEWER, ACTOR_SYSTEM, is_independent_reviewer,
                          required_reviews, new_id)
from dkp_ce.domain.events import DomainEvent
from dkp_ce.domain.lifecycle import SUBMITTED, NEEDS_CHANGES, MERGED
from dkp_ce.policy.gate import Actor


class ReviewService:
    """Локальные решения ревью (для Hub-ревью тот же домен применяется на сервере)."""

    def __init__(self, ctx):
        self._ctx = ctx

    def _get(self, contribution_id: str) -> Contribution:
        contrib = self._ctx.storage.contributions.get_contribution(contribution_id)
        if contrib is None:
            raise Error(DomainErrorCode.NOT_FOUND, f"Вклад не найден: {contribution_id}")
        return contrib

    def _task_of(self, contrib: Contribution):
        task = self._ctx.storage.tasks.get_task(contrib.task_id)
        if task is None:
            raise Error(DomainErrorCode.NOT_FOUND, "Задача вклада не найдена")
        return task

    # -- отправка на ревью --------------------------------------------------------

    def submit_for_review(self, contribution_id: str) -> Contribution:
        """Отправить вклад (TESTED → SUBMITTED). Требует согласие и VERIFIED-доказательства."""
        self._ctx.policy.authorize(self._ctx.actor(), "contribution.transition",
                                    f"contribution:{contribution_id}")
        contrib = self._get(contribution_id)
        consent = None
        if contrib.consent_ref:
            consent = self._ctx.storage.consents.get_consent(contrib.consent_ref)
        ctx = TransitionContext(publish_consent=consent)
        contrib = apply_transition(contrib, "submit", ACTOR_AUTHOR, ctx)
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        self._ctx.events.publish(DomainEvent("contribution.submitted", {
            "contribution_id": contribution_id}))
        return contrib

    # -- решение ревьюера -----------------------------------------------------------

    def record_review(self, contribution_id: str, reviewer_id: str,
                      decision: str, reasons: str) -> Review:
        """Записать решение независимого ревьюера.

        Проверки: ревьюер != автор; digest = текущий хеш артефакта; для
        CRITICAL — второе ревью при approve.
        """
        self._ctx.policy.authorize(self._ctx.actor(), "contribution.transition",
                                    f"contribution:{contribution_id}")
        contrib = self._get(contribution_id)
        task = self._task_of(contrib)
        review_dict = {
            "reviewer_id": reviewer_id,
            "contribution_id": contribution_id,
            "decision": decision,
            "reasons": reasons,
            "artifact_digest": contrib.artifact_hash,
            "policy_version": self._ctx.policy.version,
        }
        if not is_independent_reviewer(review_dict, contrib):
            raise Error(DomainErrorCode.SELF_REVIEW_FORBIDDEN,
                        "Автор не может ревьюить собственный вклад")
        review = Review(review_id=new_id(), contribution_id=contribution_id,
                        reviewer_id=reviewer_id, decision=ReviewDecision(decision),
                        reasons=reasons, artifact_digest=contrib.artifact_hash,
                        policy_version=self._ctx.policy.version)
        self._ctx.storage.reviews.save_review(review)
        contrib.review_refs = list(contrib.review_refs) + [review.review_id]
        old_version = contrib.version
        self._ctx.storage.contributions.save_contribution(contrib, old_version)
        self._ctx.events.publish(DomainEvent("contribution.review_recorded", {
            "contribution_id": contribution_id, "decision": decision}))

        # Применяем переход по матрице от лица ревьюера
        ctx = TransitionContext(review_digest=review.artifact_digest,
                                reviewer_is_author=False)
        if decision == ReviewDecision.APPROVED.value:
            needed = required_reviews(task.risk_class)
            # _approvals_for учитывает только что записанное ревью
            approvals = self._approvals_for(contrib)
            if len(approvals) >= needed:
                apply_transition(contrib, "review", ACTOR_REVIEWER, ctx)
            # иначе: ревью записано, вклад ожидает второго независимого ревью
            # (состояние остаётся submitted — MERGED невозможен без reviewed)
        elif decision == ReviewDecision.CHANGES_REQUESTED.value:
            apply_transition(contrib, "request_changes", ACTOR_REVIEWER, ctx)
        elif decision == ReviewDecision.REJECTED.value:
            apply_transition(contrib, "reject", ACTOR_REVIEWER, ctx)
        else:
            raise Error(DomainErrorCode.INVALID_SCHEMA, f"Неизвестное решение: {decision}")
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1
                                                           if contrib.version > old_version
                                                           else old_version)
        return review

    def _approvals_for(self, contrib: Contribution) -> list[Review]:
        reviews = self._ctx.storage.reviews.list_reviews(contrib.contribution_id)
        return [r for r in reviews
                if r.decision == ReviewDecision.APPROVED
                and r.artifact_digest == contrib.artifact_hash]

    # -- доработка -----------------------------------------------------------------

    def rework(self, contribution_id: str) -> Contribution:
        """Доработка после NEEDS_CHANGES: вернуться в SANDBOX (артефакт должен измениться)."""
        contrib = self._get(contribution_id)
        rework_done = bool(contrib.artifact.get("patch_applied_at"))
        ctx = TransitionContext(rework_done=rework_done)
        contrib = apply_transition(contrib, "rework", ACTOR_AUTHOR, ctx)
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        return contrib

    # -- внешние доказательства (Hub / GitHub) ----------------------------------------

    def merge_with_external_evidence(self, contribution_id: str,
                                      external_evidence: dict) -> Contribution:
        """MERGED: только внешнее проверенное доказательство (pr_merged/commit_merged).

        Вызывается сервисом синхронизации после фактического события в
        внешнем контуре (например, PR слит и это подтверждено Hub), не UI-флагом.
        """
        self._ctx.policy.authorize(Actor.service("hub"),
                                    "contribution.transition", f"contribution:{contribution_id}")
        contrib = self._get(contribution_id)
        ctx = TransitionContext(external_evidence=external_evidence)
        contrib = apply_transition(contrib, "merge", ACTOR_SYSTEM, ctx)
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        return contrib

    def release_with_external_evidence(self, contribution_id: str,
                                       external_evidence: dict) -> Contribution:
        """RELEASED: только внешнее проверенное доказательство релиза."""
        self._ctx.policy.authorize(Actor.service("hub"),
                                    "contribution.transition", f"contribution:{contribution_id}")
        contrib = self._get(contribution_id)
        if contrib.state != MERGED:
            raise Error(DomainErrorCode.INVALID_STATE, "RELEASED возможен только из MERGED")
        ctx = TransitionContext(external_evidence=external_evidence)
        contrib = apply_transition(contrib, "release", ACTOR_SYSTEM, ctx)
        self._ctx.storage.contributions.save_contribution(contrib, contrib.version - 1)
        return contrib

    def list_reviews(self, contribution_id: str) -> list[Review]:
        return self._ctx.storage.reviews.list_reviews(contribution_id)
