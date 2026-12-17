# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты CP — Contribution Proximity (ТЗ §5, дорожная карта CE §04).

Ключевые свойства: одинаковость на одинаковых входах, привязка к хешу
артефакта, None без обязательных критериев, неучастие необязательных.
"""
import pytest

from dkp_ce.domain import (ArtifactKind, Error, Evidence, EvidenceStatus, Role,
                           TaskSpec, compute_cp, new_id, to_iso, utc_now)
from dkp_ce.domain.model import Contribution


def make_task(**overrides) -> TaskSpec:
    data = {
        "task_id": new_id(), "module": "m", "base_commit": "0" * 40,
        "objective": "o", "title": "t",
        "acceptance": [
            {"criterion_id": "c1", "description": "one", "evidence_requirement": "e",
             "verification_method": "sandbox_test", "mandatory": True},
            {"criterion_id": "c2", "description": "two", "evidence_requirement": "e",
             "verification_method": "sandbox_test", "mandatory": True},
            {"criterion_id": "c3", "description": "three", "evidence_requirement": "e",
             "verification_method": "sandbox_test", "mandatory": False},
        ]}
    data.update(overrides)
    return TaskSpec.from_dict(data)


def make_contribution(task: TaskSpec) -> Contribution:
    contrib = Contribution(contribution_id=new_id(), task_id=task.task_id,
                           author_local_id="s1", roles=[Role.IDEA_AUTHOR])
    contrib.set_artifact({"spec": {"approved_by_human": True}},
                         kind=ArtifactKind.SPEC)
    return contrib


def add_evidence(contrib: Contribution, criterion_id: str, status=EvidenceStatus.VERIFIED):
    contrib.record_evidence(Evidence(
        criterion_id=criterion_id, artifact_hash=contrib.artifact_hash,
        status=status, verified_by="sandbox:test", method="pytest",
        verified_at=to_iso(utc_now())))


class TestCP:
    def test_zero_when_no_evidence(self):
        task = make_task()
        contrib = make_contribution(task)
        cp = compute_cp(task, contrib)
        assert cp.value == 0.0
        assert cp.as_ratio() == "0/2"
        assert cp.total == 2

    def test_one_third(self):
        task = make_task()
        contrib = make_contribution(task)
        add_evidence(contrib, "c1")
        cp = compute_cp(task, contrib)
        assert cp.value == pytest.approx(1 / 2)  # 1 из 2 обязательных
        assert cp.as_ratio() == "1/2"

    def test_all_mandatory_passing(self):
        task = make_task()
        contrib = make_contribution(task)
        add_evidence(contrib, "c1")
        add_evidence(contrib, "c2")
        cp = compute_cp(task, contrib)
        assert cp.value == 1.0
        assert cp.as_ratio() == "2/2"

    def test_optional_criteria_do_not_count(self):
        task = make_task()
        contrib = make_contribution(task)
        add_evidence(contrib, "c3")  # необязательный
        cp = compute_cp(task, contrib)
        assert cp.value == 0.0
        assert cp.total == 2

    def test_undefined_without_mandatory_criteria(self):
        task = make_task(acceptance=[
            {"criterion_id": "c1", "description": "opt", "evidence_requirement": "e",
             "mandatory": False}])
        contrib = make_contribution(task)
        cp = compute_cp(task, contrib)
        assert cp.value is None
        assert not cp.defined

    def test_stale_evidence_not_passing(self):
        task = make_task()
        contrib = make_contribution(task)
        add_evidence(contrib, "c1")
        # изменение артефакта -> STALE
        contrib.set_artifact({"spec": {"approved_by_human": True}, "new": 1},
                              kind=ArtifactKind.PATCH)
        cp = compute_cp(task, contrib)
        assert cp.value == 0.0
        stale = [c for c in cp.breakdown if c.criterion_id == "c1"][0]
        assert stale.status == "stale" or not stale.passing

    def test_failed_evidence_not_passing(self):
        task = make_task()
        contrib = make_contribution(task)
        add_evidence(contrib, "c1", status=EvidenceStatus.FAILED)
        cp = compute_cp(task, contrib)
        assert cp.value == 0.0

    def test_foreign_hash_evidence_not_passing(self):
        task = make_task()
        contrib = make_contribution(task)
        contrib.record_evidence(Evidence(
            criterion_id="c1", artifact_hash=contrib.artifact_hash,
            status=EvidenceStatus.VERIFIED, verified_by="sandbox:t"))
        contrib.set_artifact({"other": True}, kind=ArtifactKind.PATCH)
        # доказательство от старого хеша не проходит
        cp = compute_cp(task, contrib)
        assert cp.value == 0.0

    def test_deterministic_same_input_same_output(self):
        task = make_task()
        contrib1 = make_contribution(task)
        add_evidence(contrib1, "c1")
        task2 = make_task()
        contrib2 = make_contribution(task2)
        add_evidence(contrib2, "c1")
        assert compute_cp(task, contrib1).value == compute_cp(task2, contrib2).value
        # CP не зависит от человека — только от входных данных
        contrib3 = make_contribution(task)
        assert compute_cp(task, contrib3).value == 0.0

    def test_task_mismatch_rejected(self):
        task_a, task_b = make_task(), make_task()
        contrib = make_contribution(task_a)
        with pytest.raises(Error):
            compute_cp(task_b, contrib)

    def test_breakdown_is_transparent(self):
        task = make_task()
        contrib = make_contribution(task)
        add_evidence(contrib, "c1")
        cp = compute_cp(task, contrib)
        by_id = {c.criterion_id: c for c in cp.breakdown}
        assert by_id["c1"].passing is True
        assert by_id["c2"].passing is False
        assert by_id["c3"].mandatory is False
