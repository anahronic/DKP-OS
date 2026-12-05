# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты матрицы переходов жизненного цикла (ТЗ §4; ACCEPTANCE: unauthorized
transition, self-review, forged evidence)."""
import pytest

from dkp_ce.domain import (ACTOR_AUTHOR, ACTOR_MODERATOR, ACTOR_REVIEWER,
                           ACTOR_SYSTEM, DRAFT, Error, DomainErrorCode,
                           RiskClass, Role, SPEC_APPROVED, SUBMITTED, TESTED,
                           TransitionContext, apply_transition, required_reviews,
                           is_independent_reviewer)
from dkp_ce.domain.lifecycle import (MERGED, NEEDS_CHANGES, QUARANTINED,
                                     RELEASED, ROLLED_BACK, SANDBOX, STATES,
                                     WITHDRAWN, TRANSITIONS, allowed_actions)
from dkp_ce.domain.model import (ArtifactKind, Consent, ConsentScope, Contribution,
                                 Evidence, EvidenceStatus, TaskSpec, new_id,
                                 to_iso, utc_now)


def make_task(risk="low", methods=("sandbox_test", "manual_check")) -> TaskSpec:
    return TaskSpec.from_dict({
        "task_id": new_id(), "module": "m", "base_commit": "0" * 40,
        "objective": "o", "title": "t", "risk_class": risk,
        "acceptance": [
            {"criterion_id": "c1", "description": "d1", "evidence_requirement": "e",
             "verification_method": methods[0], "mandatory": True},
            {"criterion_id": "c2", "description": "d2", "evidence_requirement": "e",
             "verification_method": methods[1], "mandatory": True}]})


def make_contribution(task: TaskSpec, state: str = "draft") -> Contribution:
    contrib = Contribution(contribution_id=new_id(), task_id=task.task_id,
                           author_local_id="subject-1", roles=[Role.IDEA_AUTHOR],
                           state=state)
    contrib.set_artifact({"spec": {"approved_by_human": True},
                          "worktree": {"path": "/wt", "branch": "ce/x",
                                        "base_commit": task.base_commit}},
                         kind=ArtifactKind.SPEC)
    return contrib


class TestMainFlow:
    def test_full_flow_with_evidence(self):
        task = make_task()
        contrib = make_contribution(task)
        ctx = TransitionContext()
        contrib = apply_transition(contrib, "approve_spec", ACTOR_AUTHOR, ctx)
        assert contrib.state == SPEC_APPROVED
        contrib = apply_transition(contrib, "enter_sandbox", ACTOR_AUTHOR, ctx)
        assert contrib.state == SANDBOX
        # сначала тесты без доказательств -> отказ
        with pytest.raises(Error) as err:
            apply_transition(contrib, "complete_tests", ACTOR_SYSTEM,
                             TransitionContext())
        assert err.value.code == DomainErrorCode.EVIDENCE_REQUIRED
        # добавляем VERIFIED-доказательство по текущему хешу
        contrib.record_evidence(Evidence(
            criterion_id="c1", artifact_hash=contrib.artifact_hash,
            status=EvidenceStatus.VERIFIED, verified_by="sandbox:container:docker",
            method="pytest", verified_at=to_iso(utc_now())))
        report = {"artifact_hash": contrib.artifact_hash, "status": "completed"}
        contrib = apply_transition(contrib, "complete_tests", ACTOR_SYSTEM,
                                   TransitionContext(sandbox_report=report))
        assert contrib.state == TESTED
        # submit требует согласия
        with pytest.raises(Error) as err:
            apply_transition(contrib, "submit", ACTOR_AUTHOR, TransitionContext())
        assert err.value.code == DomainErrorCode.CONSENT_REQUIRED
        consent = Consent(consent_id=new_id(), subject="subject-1",
                          scope=ConsentScope.PUBLISH_CONTRIBUTION,
                          expires_at=to_iso(utc_now().replace(year=2100)))
        contrib = apply_transition(contrib, "submit", ACTOR_AUTHOR,
                                   TransitionContext(publish_consent=consent))
        assert contrib.state == SUBMITTED
        # review
        ctx_review = TransitionContext(review_digest=contrib.artifact_hash,
                                      reviewer_is_author=False)
        contrib = apply_transition(contrib, "review", ACTOR_REVIEWER, ctx_review)
        assert contrib.state == "reviewed"
        # merge только по внешнему доказательству
        with pytest.raises(Error):
            apply_transition(contrib, "merge", ACTOR_SYSTEM, TransitionContext())
        evidence = {"kind": "pr_merged", "ref": "github.com/x/pull/1",
                    "verified_by": "hub"}
        contrib = apply_transition(contrib, "merge", ACTOR_SYSTEM,
                                   TransitionContext(external_evidence=evidence))
        assert contrib.state == MERGED
        release = {"kind": "release_published", "ref": "v1.6.0", "verified_by": "owner"}
        contrib = apply_transition(contrib, "release", ACTOR_SYSTEM,
                                   TransitionContext(external_evidence=release))
        assert contrib.state == RELEASED


class TestForbiddenTransitions:
    def test_no_skip_by_ui_or_api(self):
        task = make_task()
        contrib = make_contribution(task)
        # скип: draft -> submitted напрямую невозможен
        with pytest.raises(Error) as err:
            apply_transition(contrib, "submit", ACTOR_AUTHOR, TransitionContext())
        assert err.value.code == DomainErrorCode.INVALID_TRANSITION

    def test_wrong_actor_forbidden(self):
        task = make_task()
        contrib = make_contribution(task)
        with pytest.raises(Error) as err:
            apply_transition(contrib, "approve_spec", ACTOR_REVIEWER,
                             TransitionContext())
        assert err.value.code == DomainErrorCode.FORBIDDEN_TRANSITION

    def test_unknown_actor(self):
        task = make_task()
        contrib = make_contribution(task)
        with pytest.raises(Error):
            apply_transition(contrib, "approve_spec", "hacker", TransitionContext())

    def test_forged_external_evidence_rejected(self):
        task = make_task()
        contrib = make_contribution(task, state="reviewed")
        fake = {"kind": "pr_merged"}  # нет ref/verified_by
        with pytest.raises(Error):
            apply_transition(contrib, "merge", ACTOR_SYSTEM,
                             TransitionContext(external_evidence=fake))

    def test_quarantine_requires_hub_context(self):
        task = make_task()
        contrib = make_contribution(task, state="submitted")
        with pytest.raises(Error):
            apply_transition(contrib, "quarantine", ACTOR_MODERATOR,
                             TransitionContext(hub_context=False))
        contrib = apply_transition(contrib, "quarantine", ACTOR_MODERATOR,
                                   TransitionContext(hub_context=True))
        assert contrib.state == QUARANTINED

    def test_withdraw_by_author_only(self):
        task = make_task()
        contrib = make_contribution(task, state="sandbox")
        with pytest.raises(Error):
            apply_transition(contrib, "withdraw", ACTOR_REVIEWER, TransitionContext())
        contrib = apply_transition(contrib, "withdraw", ACTOR_AUTHOR,
                                   TransitionContext())
        assert contrib.state == WITHDRAWN

    def test_needs_changes_then_rework_requires_new_artifact(self):
        task = make_task()
        contrib = make_contribution(task, state="needs_changes")
        with pytest.raises(Error):
            apply_transition(contrib, "rework", ACTOR_AUTHOR,
                             TransitionContext(rework_done=False))
        contrib.artifact["patch_applied_at"] = to_iso(utc_now())
        contrib.set_artifact(contrib.artifact, kind=ArtifactKind.PATCH)
        contrib = apply_transition(contrib, "rework", ACTOR_AUTHOR,
                                    TransitionContext(rework_done=True))
        assert contrib.state == SANDBOX


class TestReviewRules:
    def test_two_reviews_for_critical(self):
        assert required_reviews(RiskClass.CRITICAL) == 2
        assert required_reviews(RiskClass.LOW) == 1
        assert required_reviews(RiskClass.MEDIUM) == 1

    def test_author_cannot_be_independent_reviewer(self):
        task = make_task()
        contrib = make_contribution(task)
        assert not is_independent_reviewer(
            {"reviewer_id": "subject-1"}, contrib)
        assert not is_independent_reviewer(
            {"reviewer_id": contrib.author_alias}, contrib) if contrib.author_alias else True
        assert is_independent_reviewer({"reviewer_id": "other"}, contrib)


class TestMatrixIntegrity:
    def test_all_states_covered(self):
        reachable = {t.source for t in TRANSITIONS} | {t.target for t in TRANSITIONS}
        assert reachable == STATES

    def test_allowed_actions_listing(self):
        assert "approve_spec" in allowed_actions("draft", ACTOR_AUTHOR)
        assert "withdraw" in allowed_actions("sandbox", ACTOR_AUTHOR)
        assert not allowed_actions("draft", ACTOR_SYSTEM)
