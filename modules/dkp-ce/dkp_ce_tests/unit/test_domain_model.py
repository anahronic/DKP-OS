# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit-тесты доменной модели (ТЗ §4)."""
import pytest

from dkp_ce.domain import (ArtifactKind, Attachment, Consent, ConsentScope,
                           Contribution, Evidence, EvidenceStatus, HelpMode,
                           Review, ReviewDecision, RiskClass, Role, Skill,
                           TaskSpec, AuditEvent, Error, new_id, to_iso, utc_now)
from dkp_ce.domain.model import from_iso, sha256_hex


def make_task(**kwargs) -> TaskSpec:
    defaults = dict(
        task_id=new_id(), module="dkp-os.pdf", base_commit="0" * 40,
        objective="Цель задачи", title="Заголовок",
        acceptance=[{"criterion_id": "c1", "description": "Критерий один",
                     "evidence_requirement": "тест",
                     "verification_method": "sandbox_test"},
                    {"criterion_id": "c2", "description": "Критерий два",
                     "evidence_requirement": "скриншот",
                     "verification_method": "manual_check"}])
    defaults.update(kwargs)
    return TaskSpec.from_dict(defaults)


def make_contribution(task: TaskSpec, **kwargs) -> Contribution:
    defaults = dict(contribution_id=new_id(), task_id=task.task_id,
                    author_local_id="local-subject-1",
                    roles=[Role.IDEA_AUTHOR])
    defaults.update(kwargs)
    contrib = Contribution(**defaults)
    contrib.set_artifact({"spec": {"approved_by_human": True},
                          "worktree": {"path": "/tmp/wt", "branch": "ce/x",
                                       "base_commit": task.base_commit}},
                         kind=ArtifactKind.SPEC)
    return contrib


class TestTaskSpec:
    def test_valid_task(self):
        task = make_task()
        assert task.mandatory_criteria and len(task.acceptance) == 2

    def test_invalid_module_rejected(self):
        with pytest.raises(ValueError):
            make_task(module="Bad Module")

    def test_invalid_base_commit_rejected(self):
        with pytest.raises(ValueError):
            make_task(base_commit="xyz")

    def test_duplicate_criterion_ids_rejected(self):
        data = {"acceptance": [
            {"criterion_id": "c1", "description": "a", "evidence_requirement": "x"},
            {"criterion_id": "c1", "description": "b", "evidence_requirement": "y"}]}
        with pytest.raises(ValueError):
            make_task(**data)

    def test_roundtrip_dict(self):
        task = make_task()
        restored = TaskSpec.from_dict(task.to_dict())
        assert restored.content_hash() == task.content_hash()

    def test_empty_criteria_means_no_mandatory(self):
        task = make_task(acceptance=[])
        assert task.mandatory_criteria == []


class TestContribution:
    def test_alias_optional_and_validated(self):
        task = make_task()
        assert make_contribution(task).author_alias is None
        with pytest.raises(ValueError):
            make_contribution(task, author_alias="bad/alias|chars")

    def test_set_artifact_invalidates_evidence(self):
        task = make_task()
        contrib = make_contribution(task)
        evidence = Evidence(criterion_id="c1", artifact_hash=contrib.artifact_hash,
                           status=EvidenceStatus.VERIFIED,
                           verified_by="sandbox:test", method="pytest")
        contrib.record_evidence(evidence)
        assert contrib.evidence_for("c1").passing
        # изменение артефакта -> прежнее доказательство STALE
        contrib.set_artifact({"spec": {"approved_by_human": True},
                               "worktree": {"path": "/tmp/wt2", "branch": "ce/y",
                                             "base_commit": task.base_commit}},
                              kind=ArtifactKind.PATCH)
        assert contrib.evidence_for("c1").status == EvidenceStatus.STALE
        assert not contrib.evidence_for("c1").passing

    def test_evidence_with_foreign_hash_rejected(self):
        task = make_task()
        contrib = make_contribution(task)
        foreign = Evidence(criterion_id="c1", artifact_hash="b" * 64,
                           status=EvidenceStatus.VERIFIED, verified_by="sandbox:x")
        with pytest.raises(Exception):
            contrib.record_evidence(foreign)

    def test_public_projection_hides_local_id(self):
        task = make_task()
        contrib = make_contribution(task)
        public = contrib.public_projection()
        assert "author_local_id" not in public
        assert "author_local_id" in contrib.to_dict()


class TestConsent:
    def test_consent_expiry(self):
        consent = Consent(consent_id=new_id(), subject="s",
                          scope=ConsentScope.PUBLISH_CONTRIBUTION,
                          expires_at=to_iso(utc_now().replace(year=2100)))
        assert consent.active
        # истёкшее согласие: создано в прошлом, срок в прошлом
        expired = Consent(
            consent_id=new_id(), subject="s",
            scope=ConsentScope.PUBLISH_CONTRIBUTION,
            created_at="2020-01-01T00:00:00Z",
            expires_at="2021-01-01T00:00:00Z")
        assert not expired.active

    def test_revoke(self):
        consent = Consent(consent_id=new_id(), subject="s",
                          scope=ConsentScope.SKILL_EXPORT,
                          expires_at=to_iso(utc_now().replace(year=2100)))
        consent.revoke()
        assert not consent.active


class TestReview:
    def test_reasons_mandatory_for_decision(self):
        with pytest.raises(ValueError):
            Review(review_id=new_id(), contribution_id=new_id(),
                   reviewer_id="rev1", decision=ReviewDecision.APPROVED,
                   reasons="", artifact_digest="a" * 64, policy_version="ce-1.0.0")

    def test_valid_review(self):
        review = Review(review_id=new_id(), contribution_id=new_id(),
                        reviewer_id="rev1", decision=ReviewDecision.CHANGES_REQUESTED,
                        reasons="критерий 1 не проверен",
                        artifact_digest=sha256_hex(b"x"), policy_version="ce-1.0.0")
        assert review.decision == ReviewDecision.CHANGES_REQUESTED


class TestAuditChain:
    def test_integrity_chain(self):
        ev1 = AuditEvent(event_id=new_id(), actor="local_user",
                         operation="task.create", resource="task:x",
                         decision="allow", policy_version="ce-1.0.0",
                         created_at=to_iso(utc_now()), prev_hash="")
        h1 = ev1.compute_integrity()
        ev2 = AuditEvent.from_dict({
            "event_id": new_id(), "actor": "local_user",
            "operation": "task.publish", "resource": "task:x",
            "decision": "allow", "policy_version": "ce-1.0.0",
            "created_at": to_iso(utc_now()), "prev_hash": h1})
        assert ev2.verify()
        # подделка метаданных ломает integrity
        forged = AuditEvent.from_dict({**ev2.to_dict(), "actor": "attacker"})
        assert not forged.verify()

    def test_metadata_size_limit(self):
        with pytest.raises(ValueError):
            AuditEvent(event_id=new_id(), actor="a", operation="op",
                       resource="r", decision="allow", policy_version="v",
                       created_at=to_iso(utc_now()),
                       metadata={"blob": "x" * 10000})


class TestAttachment:
    def test_attachment_path_safety(self):
        with pytest.raises(ValueError):
            Attachment(attachment_id=new_id(), name="f.txt", size=10, mime="text/plain",
                       sha256="a" * 64, workspace_path="../escape.txt")
        with pytest.raises(ValueError):
            Attachment(attachment_id=new_id(), name="f.txt", size=10, mime="text/plain",
                       sha256="a" * 64, workspace_path="/abs/path")
        ok = Attachment(attachment_id=new_id(), name="f.txt", size=10,
                        mime="text/plain", sha256="a" * 64,
                        workspace_path="workspace/f.txt")
        assert ok.publication_consent is False


class TestTimeHandling:
    def test_iso_roundtrip(self):
        now = utc_now().replace(microsecond=0)  # to_iso хранит секунды
        assert from_iso(to_iso(now)) == now

    def test_iso_rejects_garbage(self):
        with pytest.raises(ValueError):
            from_iso("not-a-date")


class TestErrorContract:
    def test_machine_codes_stable(self):
        from dkp_ce.domain.errors import DomainErrorCode
        codes = {c.value for c in DomainErrorCode}
        assert "self_review_forbidden" in codes
        assert "policy_denied" in codes
        assert "consent_required" in codes

    def test_error_recovery_mapping(self):
        from dkp_ce.domain.errors import Error, DomainErrorCode, Recovery
        err = Error(DomainErrorCode.SANDBOX_UNAVAILABLE, "нет бэкенда")
        assert err.recovery == Recovery.USER_ACTION
        err2 = Error(DomainErrorCode.INTERNAL, "упало")
        assert err2.recovery == Recovery.FATAL


class TestHelpModes:
    def test_all_five_modes_present(self):
        assert {m.value for m in HelpMode} == {
            "explain", "example", "split", "collaborate", "independent_review"}


class TestCriterionTestCommand:
    """CE-F05: команда проверки критерия — часть утверждённой спецификации."""

    def _criterion(self, **over):
        from dkp_ce.domain.model import AcceptanceCriterion
        data = {"criterion_id": "c1", "description": "d", "evidence_requirement": "e"}
        data.update(over)
        return AcceptanceCriterion(**data)

    def test_round_trip_and_hash_compatibility(self):
        from dkp_ce.domain.model import AcceptanceCriterion
        with_cmd = self._criterion(test_command="python -m pytest -q tests/test_a.py")
        assert AcceptanceCriterion.from_dict(with_cmd.to_dict()) == with_cmd
        # без команды словарь прежний — хеш содержимого старых спецификаций не меняется
        assert "test_command" not in self._criterion().to_dict()

    def test_command_only_for_sandbox_test_and_single_line(self):
        import pytest as _pytest
        with _pytest.raises(ValueError):
            self._criterion(verification_method="manual_check", test_command="python -m pytest")
        for bad in ("python -m pytest\nrm -rf /", " python -m pytest", "x" * 501):
            with _pytest.raises(ValueError):
                self._criterion(test_command=bad)
