# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Дополнительные тесты каталога/идей, синхронизации и навыков (доводка
покрытия до целевых 85%)."""
import json

import pytest

from dkp_ce.application import build_context, Services
from dkp_ce.application.ideas import IdeaDraft
from dkp_ce.domain import (Error, DomainErrorCode, ConsentScope, SkillState)


@pytest.fixture()
def svc(profile):
    ctx = build_context()
    service = Services(ctx)
    yield service
    service.shutdown()


def make_task(svc, **kwargs):
    data = {"module": "dkp-os.pdf", "base_commit": "0" * 40,
            "objective": "Удаление пауз тишины в аудио",
            "title": "Удаление тишины", "language": "ru",
            "risk_class": "low",
            "claimed_skills": ["аудио"], "estimated_minutes": 45,
            "contribution_type": "media_preset",
            "acceptance": [
                {"criterion_id": "c1", "description": "d",
                 "evidence_requirement": "e", "mandatory": True,
                 "verification_method": "manual_check"}]}
    data.update(kwargs)
    task = svc.catalog.create_task(data)
    return svc.catalog.publish_task(task.task_id)


class TestCatalogFilters:
    def test_filter_by_module_language_risk_time(self, svc):
        make_task(svc)
        make_task(svc, module="dkp-os.pdf.he", language="he", risk_class="critical",
                  estimated_minutes=200)
        assert len(svc.catalog.list_tasks({})) == 2
        assert len(svc.catalog.list_tasks({"module": "dkp-os.pdf"})) == 1
        assert len(svc.catalog.list_tasks({"language": "he"})) == 1
        assert len(svc.catalog.list_tasks({"risk_class": "critical"})) == 1
        assert len(svc.catalog.list_tasks({"max_minutes": 100})) == 1
        assert len(svc.catalog.list_tasks({"state": "any"})) == 2
        # детерминированный порядок
        ids1 = [t.task_id for t in svc.catalog.list_tasks({})]
        ids2 = [t.task_id for t in svc.catalog.list_tasks({})]
        assert ids1 == ids2

    def test_filter_by_skills_and_type(self, svc):
        make_task(svc)
        assert len(svc.catalog.list_tasks({"skills": ["аудио"]})) == 1
        assert len(svc.catalog.list_tasks({"skills": ["аудио", "код"]})) == 0
        assert len(svc.catalog.list_tasks(
            {"contribution_type": "media_preset"})) == 1
        assert len(svc.catalog.list_tasks(
            {"contribution_type": "code_patch"})) == 0

    def test_query_token_search(self, svc):
        make_task(svc)
        assert len(svc.catalog.list_tasks({"query": "тишины аудио"})) == 1
        assert len(svc.catalog.list_tasks({"query": "несуществующее"})) == 0

    def test_update_task_requires_flag_for_criteria(self, svc):
        task = make_task(svc)
        new_task = svc.catalog.update_task(task.task_id, {"objective": "новая цель"})
        assert new_task.objective == "новая цель"
        assert new_task.version == task.version + 1
        with pytest.raises(Error) as err:
            svc.catalog.update_task(task.task_id, {
                "acceptance": [
                    {"criterion_id": "c1", "description": "новый",
                     "evidence_requirement": "e", "mandatory": True,
                     "verification_method": "manual_check"}]})
        assert err.value.code == DomainErrorCode.INVALID_STATE
        updated = svc.catalog.update_task(task.task_id, {
            "acceptance": [
                {"criterion_id": "c1", "description": "новый",
                 "evidence_requirement": "e", "mandatory": True,
                 "verification_method": "manual_check"}],
            "accept_criteria_changed": True})
        assert updated.acceptance[0].description == "новый"

    def test_publish_requires_mandatory_criteria(self, svc):
        task = svc.catalog.create_task({
            "module": "m", "base_commit": "0" * 40, "objective": "o",
            "title": "no criteria", "acceptance": []})
        with pytest.raises(Error):
            svc.catalog.publish_task(task.task_id)

    def test_get_task_not_found(self, svc):
        with pytest.raises(Error):
            svc.catalog.get_task("no-such-task")


class TestIdeaWizard:
    def test_spec_proposal_includes_criteria(self, svc):
        idea = IdeaDraft(title="T", problem="P", expected_behavior="E",
                         examples="пример", contribution_type="test")
        spec = svc.ideas.propose_spec(idea, help_mode="explain")
        assert spec["approved_by_human"] is False
        assert any(c["criterion_id"] == "crit-1" for c in spec["acceptance"])
        assert any(c["criterion_id"] == "crit-2" for c in spec["acceptance"])
        assert spec["help_mode"] == "explain"

    def test_idea_validation(self, svc):
        with pytest.raises((Error, ValueError)):
            IdeaDraft(title="", problem="", expected_behavior="E")
        with pytest.raises((Error, ValueError)):
            IdeaDraft(title="T", problem="P", expected_behavior="")

    def test_duplicates_found(self, svc):
        make_task(svc)
        dups = svc.ideas.check_duplicates(
            IdeaDraft(title="x", problem="Удаление пауз тишины в аудио",
                      expected_behavior="E"))
        assert dups and dups[0]["similarity"] >= 0.5


class TestSyncFlows:
    def test_send_all_confirmed_and_resolve_conflict(self, svc):
        task = {"task_id": "t-sync-1", "module": "m", "base_commit": "0" * 40,
                "title": "T", "objective": "O", "acceptance": []}
        item = svc.sync.enqueue("publish_task", task)
        # конфликтное разрешение до отправки невозможно
        with pytest.raises(Error):
            svc.sync.resolve_conflict(item["item_id"], "keep_local")
        with pytest.raises(Error):
            svc.sync.resolve_conflict(item["item_id"], "bad-choice")
        # без сети отправка отклоняется
        svc.sync.confirm_item(item["item_id"])
        with pytest.raises(Error) as err:
            svc.sync.send_confirmed(item["item_id"])
        assert err.value.code == DomainErrorCode.NETWORK_DISABLED
        # отправка без включённой сети — reject
        svc.sync.pending()
        # preview для несуществующего элемента
        with pytest.raises(Error):
            svc.sync.preview("ghost-item")
        # повторное подтверждение подтверждённого — ошибка
        with pytest.raises(Error):
            svc.sync.confirm_item(item["item_id"])

    def test_enqueue_unknown_operation_rejected(self, svc):
        with pytest.raises(Error):
            svc.sync.enqueue("hack_the_hub", {"task_id": "x"})
        with pytest.raises(Error):
            svc.sync.enqueue("publish_task", {"nothing": True})

    def test_pull_feed_requires_network(self, svc):
        with pytest.raises(Error):
            svc.sync.pull_feed()


class TestSkillsExtra:
    def test_revoke_requires_reason(self, svc):
        import zipfile
        import tempfile, os
        fd, path = tempfile.mkstemp(suffix=".zip")
        os.close(fd)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("skill.json", json.dumps({
                "name": "S", "version": 1, "applicability": "a",
                "source_contribution_id": "c", "consent_ref": "k",
                "tests_ref": "t", "license": "AGPL-3.0-or-later"}))
        skill = svc.skills.import_package(path, reviewer_verified=True)
        with pytest.raises(Error):
            svc.skills.revoke(skill.skill_id, "")
        # ручная запись c2-подобных проверок
        with pytest.raises(Error):
            svc.skills.import_package("/nonexistent.zip", True)

    def test_export_candidate_requires_accepted(self, svc):
        # вклад не в merged/released -> INVALID_STATE (только принятые)
        from dkp_ce_tests.e2e.test_service_flows import FakeSandboxBackend, seed
        from dkp_ce.adapters.sandbox import SandboxService
        svc.ctx.sandbox = SandboxService(backends=[FakeSandboxBackend()])
        task, contrib = seed(svc, methods=("manual_check", "manual_check"))
        with pytest.raises(Error) as err:
            svc.skills.export_candidate_from_contribution(contrib.contribution_id)
        assert err.value.code == DomainErrorCode.INVALID_STATE
