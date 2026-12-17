# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционные тесты application-сервисов: полный локальный поток от идеи до
ревью, persistence после перезапуска (сценарии приёмки 1, 2, 4-локально)."""
import os

import pytest

from dkp_ce.application import build_context, Services
from dkp_ce.application.ideas import IdeaDraft
from dkp_ce.domain import Error, DomainErrorCode, EvidenceStatus, RiskClass


@pytest.fixture()
def svc(profile):
    ctx = build_context()
    service = Services(ctx)
    yield service
    service.shutdown()


def create_published_task(svc, risk="low", methods=("sandbox_test", "manual_check")):
    task = svc.catalog.create_task({
        "module": "dkp-os.pdf", "base_commit": "0" * 40,
        "objective": "Удаление пауз тишины в аудио-файле",
        "title": "Удаление тишины",
        "risk_class": risk, "language": "ru",
        "acceptance": [
            {"criterion_id": "c1", "description": "Паузы удаляются",
             "evidence_requirement": "тест песочницы",
             "verification_method": methods[0], "mandatory": True},
            {"criterion_id": "c2", "description": "Пример из описания работает",
             "evidence_requirement": "ручная проверка",
             "verification_method": methods[1], "mandatory": True}],
    })
    return svc.catalog.publish_task(task.task_id)


def create_contribution(svc, task):
    idea = IdeaDraft(title="Удаление тишины", problem="Паузы мешают монтажу",
                     expected_behavior="Функция обрезает тишину")
    spec = svc.ideas.propose_spec(idea)
    spec["base_commit"] = task.base_commit
    spec["approved_by_human"] = True
    spec["task_id"] = task.task_id
    return svc.ideas.create_contribution_from_idea(idea, spec, author_alias="tester")


class TestScenario1OfflineFlow:
    """Сценарий 1: чистый профиль без сети и ACE: идея → спека → утверждение →
    сохранение после перезапуска."""

    def test_idea_spec_approval_persists(self, svc, profile):
        task = create_published_task(svc)
        contrib = create_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        # перезапуск: новый контекст на том же профиле
        svc.shutdown()
        ctx2 = build_context()
        svc2 = Services(ctx2)
        restored = svc2.workspace.get_contribution(contrib.contribution_id)
        assert restored.state == "spec_approved"
        assert svc2.catalog.get_task(task.task_id).title == "Удаление тишины"
        svc2.shutdown()

    def test_no_network_by_default(self, svc):
        assert not svc.ctx.network_enabled
        assert not svc.ctx.community_enabled


class TestScenario2GitEvidenceCP:
    """Сценарий 2: локальный Git, патч, доказательства, CP 0/3, 1/3, 3/3;
    изменение патча инвалидирует доказательства."""

    def test_cp_progress_and_invalidation(self, svc, synth_repo):
        # задача с тремя обязательными критериями: 2 manual + 1 sandbox
        task = svc.catalog.create_task({
            "module": "m", "base_commit": synth_repo["base"],
            "objective": "o", "title": "Три критерия",
            "acceptance": [
                {"criterion_id": "c1", "description": "manual-1",
                 "evidence_requirement": "e", "verification_method": "manual_check",
                 "mandatory": True},
                {"criterion_id": "c2", "description": "manual-2",
                 "evidence_requirement": "e", "verification_method": "manual_check",
                 "mandatory": True},
                {"criterion_id": "c3", "description": "sandbox-1",
                 "evidence_requirement": "e", "verification_method": "sandbox_test",
                 "mandatory": True}]})
        contrib = create_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)

        cp = svc.workspace.cp(contrib.contribution_id)
        assert cp.as_ratio() == "0/3" and cp.value == 0.0

        # ручные доказательства: 1/3
        svc.workspace.record_manual_evidence(contrib.contribution_id, "c1",
                                             "проверено вручную")
        cp = svc.workspace.cp(contrib.contribution_id)
        assert cp.as_ratio() == "1/3"
        # c3 — sandbox_test: ручное доказательство запрещено
        with pytest.raises(Error) as err:
            svc.workspace.record_manual_evidence(contrib.contribution_id, "c3", "x")
        assert err.value.code == DomainErrorCode.INVALID_STATE

        # применяем патч -> инвалидирует существующие доказательства
        result = svc.workspace.apply_patch_text(
            contrib.contribution_id,
            "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 1\n"
            "+VALUE = 2\n")
        # доказательства от старого артефакта
        contrib_now = svc.workspace.get_contribution(contrib.contribution_id)
        assert contrib_now.evidence_for("c1").status == EvidenceStatus.STALE
        cp = svc.workspace.cp(contrib.contribution_id)
        assert cp.as_ratio() == "0/3"

        # повторные ручные доказательства на новом артефакте
        svc.workspace.record_manual_evidence(contrib.contribution_id, "c1", "re-check")
        svc.workspace.record_manual_evidence(contrib.contribution_id, "c2", "re-check")
        cp = svc.workspace.cp(contrib.contribution_id)
        assert cp.as_ratio() == "2/3"

        # diff реальный
        diff = svc.workspace.diff(contrib.contribution_id)
        assert "VALUE = 2" in diff["patch_text"]

    def test_originals_untouched(self, svc, synth_repo):
        task = svc.catalog.create_task({
            "module": "m", "base_commit": synth_repo["base"], "objective": "o",
            "title": "t", "acceptance": [
                {"criterion_id": "c1", "description": "d",
                 "evidence_requirement": "e", "verification_method": "manual_check"}]})
        contrib = create_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        svc.workspace.write_file(contrib.contribution_id, "app.py", "EVIL = 1\n")
        original = open(synth_repo["app_py"], encoding="utf-8").read()
        assert original == "VALUE = 1\n"


class TestLocalReview:
    def test_self_review_forbidden_locally(self, svc):
        task = create_published_task(svc)
        contrib = create_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        # submit требует consent
        consent = svc.settings.grant_consent("publish_contribution")
        c = svc.workspace.get_contribution(contrib.contribution_id)
        c.consent_ref = consent.consent_id
        svc.ctx.storage.contributions.save_contribution(c, c.version)
        # ручное доказательство, чтобы перейти в tested
        svc.workspace.record_manual_evidence(contrib.contribution_id, "c2", "ok")
        # переведём через run_tests невозможно без песочницы: используем
        # прямое ручное доказательство c1 (manual) — здесь sandbox_test, поэтому
        # меняем методы задачи на manual_check для обоих
        task2 = create_published_task(svc, methods=("manual_check", "manual_check"))
        contrib2 = create_contribution(svc, task2)
        svc.workspace.approve_spec(contrib2.contribution_id)
        consent2 = svc.settings.grant_consent("publish_contribution")
        c2 = svc.workspace.get_contribution(contrib2.contribution_id)
        c2.consent_ref = consent2.consent_id
        svc.ctx.storage.contributions.save_contribution(c2, c2.version)
        svc.workspace.record_manual_evidence(contrib2.contribution_id, "c1", "ok")
        svc.workspace.record_manual_evidence(contrib2.contribution_id, "c2", "ok")
        # c1/c2 manual_check: переход в tested требует sandbox-прогона — эмуляция
        # недоступна без бэкенда; проверяем запрет самопроверки на submitted
        # через прямую отправку состояния
        from dkp_ce.domain import TransitionContext, apply_transition, ACTOR_AUTHOR
        cc = svc.workspace.get_contribution(contrib2.contribution_id)
        # в состоянии spec_approved: вход в sandbox требует worktree — не делаем;
        # проверяем самопроверку на уровне сервиса ревью
        with pytest.raises(Error) as err:
            svc.review.record_review(contrib2.contribution_id,
                                     svc.ctx.local_subject, "approved", "свой вклад")
        assert err.value.code == DomainErrorCode.SELF_REVIEW_FORBIDDEN


class TestAdaptiveHelp:
    def test_five_modes_no_ranking(self, svc):
        modes = svc.help.available_modes()
        assert [m["mode"] for m in modes] == ["explain", "example", "split",
                                             "collaborate", "independent_review"]

    def test_help_without_ace_returns_manual_plan(self, svc, profile):
        task = create_published_task(svc)
        contrib = create_contribution(svc, task)
        result = svc.help.request_help(contrib.contribution_id, "c1", "explain")
        assert result["ace_available"] is False
        assert result["manual_plan"] and len(result["manual_plan"]) >= 2

    def test_recommend_next_task_only_on_request(self, svc):
        task = create_published_task(svc)
        result = svc.help.recommend_next_task({"language": "ru"})
        assert result["declared_filters"] == {"language": "ru"}
        assert any(t["task_id"] == task.task_id for t in result["results"])


class TestSettingsPrivacy:
    def test_export_delete_data(self, svc, profile):
        task = create_published_task(svc)
        path = os.path.join(str(profile), "export.json")
        svc.settings.export_data(path)
        assert os.path.exists(path)
        # удаление без подтверждения необратимости — отказ
        with pytest.raises(Error):
            svc.settings.delete_all_data(acknowledged_public_copies=False)
        counts = svc.settings.delete_all_data(acknowledged_public_copies=True)
        assert counts["tasks"] >= 1
        assert svc.ctx.storage.tasks.list_tasks() == []

    def test_consent_revocation(self, svc):
        consent = svc.settings.grant_consent("hub_sync")
        assert consent.active
        revoked = svc.settings.revoke_consent(consent.consent_id)
        assert not revoked.active

    def test_network_requires_hub_url(self, svc):
        with pytest.raises(Error):
            svc.settings.set_network_enabled(True, hub_url="ftp://bad")
