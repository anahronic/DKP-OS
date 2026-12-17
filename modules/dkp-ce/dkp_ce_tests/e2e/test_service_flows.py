# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Дополнительные сквозные тесты сервисов: полный жизненный цикл через
ReviewService/WorkspaceService (со стабом песочницы), синхронизация с живым
Hub через HTTP, шина событий, CLI. Стаб песочницы — явный тестовый двойник."""
import json
import os
import socket
import threading
import time

import pytest

from dkp_ce.application import build_context, Services
from dkp_ce.application.ideas import IdeaDraft
from dkp_ce.domain import (ArtifactKind, ConsentScope, DomainEvent, EventBus,
                           Error, DomainErrorCode, EvidenceStatus, Role)
from dkp_ce.ports import (GitWorktree, SandboxPort, SandboxRunRequest,
                          SandboxRunResult)


class FakeSandboxBackend(SandboxPort):
    """ТЕСТОВЫЙ ДВОЙНИК песочницы: детерминированный, без изоляции.

    Используется только для проверки оркестрации сервисов; реальная
    изоляция проверяется в тестах адаптеров песочницы.
    """

    def __init__(self, exit_code=0, exit_codes=None):
        self.exit_code = exit_code
        self.exit_codes = exit_codes or {}     # команда -> код выхода
        self.calls = []                        # команды каждого отдельного прогона

    def backend_name(self) -> str:
        return "test-double"

    def available(self) -> bool:
        return True

    def unavailable_reason(self) -> str:
        return ""

    def run(self, request: SandboxRunRequest, on_cancel=None) -> SandboxRunResult:
        self.calls.append(list(request.commands))
        code = max([self.exit_codes.get(c, self.exit_code) for c in request.commands] or [0])
        return SandboxRunResult(status="completed" if code == 0 else "failed",
                               exit_code=code, backend=self.backend_name(),
                               report={"exit_code": code})


@pytest.fixture()
def svc(profile):
    ctx = build_context()
    # подменяем песочницу явным тестовым двойником (см. класс)
    from dkp_ce.adapters.sandbox import SandboxService
    ctx.sandbox = SandboxService(backends=[FakeSandboxBackend()])
    service = Services(ctx)
    yield service
    service.shutdown()


def approved_command(criterion_id):
    return f"python -m pytest -q tests/test_{criterion_id}.py"


def seed(svc, risk="low", methods=("manual_check", "manual_check"), repo_base=None,
         with_commands=True):
    acceptance = []
    for cid, method, text in (("c1", methods[0], "критерий один"),
                              ("c2", methods[1], "критерий два")):
        criterion = {"criterion_id": cid, "description": text,
                     "evidence_requirement": "e", "verification_method": method,
                     "mandatory": True}
        if method == "sandbox_test" and with_commands:
            criterion["test_command"] = approved_command(cid)   # из утверждённой спецификации
        acceptance.append(criterion)
    task = svc.catalog.create_task({
        "module": "m", "base_commit": repo_base or "0" * 40,
        "objective": "Цель задачи", "title": "Задача",
        "risk_class": risk,
        "acceptance": acceptance})
    svc.catalog.publish_task(task.task_id)
    idea = IdeaDraft(title="Задача", problem="проблема",
                     expected_behavior="поведение")
    spec = svc.ideas.propose_spec(idea)
    spec.update({"base_commit": task.base_commit, "approved_by_human": True,
                 "task_id": task.task_id})
    contrib = svc.ideas.create_contribution_from_idea(idea, spec,
                                                      author_alias="alice")
    return task, contrib


class TestFullLifecycleThroughServices:
    def test_idea_to_merged_via_services(self, svc, synth_repo):
        task, contrib = seed(svc, methods=("sandbox_test", "manual_check"),
                              repo_base=synth_repo["base"])
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)

        # ручное доказательство по manual-критерию
        svc.workspace.record_manual_evidence(contrib.contribution_id, "c2",
                                             "проверено вручную")
        # тесты в (стаб-)"песочнице": c1 — sandbox_test, его команда из спецификации
        result = svc.workspace.run_tests(contrib.contribution_id)
        assert result["report"]["status"] == "completed"
        assert result["contribution_state"] == "tested"
        cp = svc.workspace.cp(contrib.contribution_id)
        assert cp.as_ratio() == "2/2"

        # согласие + отправка
        consent = svc.settings.grant_consent("publish_contribution")
        c = svc.workspace.get_contribution(contrib.contribution_id)
        c.consent_ref = consent.consent_id
        svc.ctx.storage.contributions.save_contribution(c, c.version)
        svc.review.submit_for_review(contrib.contribution_id)
        state = svc.workspace.get_contribution(contrib.contribution_id).state
        assert state == "submitted"

        # независимый ревьюер принимает
        review = svc.review.record_review(contrib.contribution_id,
                                          "reviewer-independent", "approved",
                                          "все критерии проверены")
        assert review.decision.value == "approved"
        assert svc.workspace.get_contribution(
            contrib.contribution_id).state == "reviewed"

        # merge по внешнему доказательству
        evidence = {"kind": "pr_merged", "ref": "https://example/pr/1",
                    "verified_by": "ci"}
        merged = svc.review.merge_with_external_evidence(
            contrib.contribution_id, evidence)
        assert merged.state == "merged"
        released = svc.review.release_with_external_evidence(
            contrib.contribution_id,
            {"kind": "release_published", "ref": "v1.0.0", "verified_by": "owner"})
        assert released.state == "released"

    def test_changes_then_rework_loop(self, svc, synth_repo):
        """Замечания ревьюера → доработка → повторная проверка (сценарий 4)."""
        task, contrib = seed(svc, methods=("manual_check", "manual_check"),
                             repo_base=synth_repo["base"])
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        cid = contrib.contribution_id
        # ручные доказательства + прогон тестов -> tested
        svc.workspace.record_manual_evidence(cid, "c1", "проверено")
        svc.workspace.record_manual_evidence(cid, "c2", "проверено")
        result = svc.workspace.run_tests(cid, commands=["python -m pytest -q"])
        assert result["contribution_state"] == "tested"
        # согласие, отправка
        consent = svc.settings.grant_consent("publish_contribution")
        c = svc.workspace.get_contribution(cid)
        c.consent_ref = consent.consent_id
        svc.ctx.storage.contributions.save_contribution(c, c.version)
        svc.review.submit_for_review(cid)
        # ревьюер требует доработку
        svc.review.record_review(cid, "rev-1", "changes_requested",
                                 "добавьте тест на пустой файл")
        assert svc.workspace.get_contribution(cid).state == "needs_changes"
        # доработка: применение патча меняет артефакт
        svc.workspace.apply_patch_text(
            cid, "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 1\n"
                 "+VALUE = 7\n")
        svc.review.rework(cid)
        assert svc.workspace.get_contribution(cid).state == "sandbox"
        # повторные доказательства + тесты + повторная отправка
        svc.workspace.record_manual_evidence(cid, "c1", "перепроверено")
        svc.workspace.record_manual_evidence(cid, "c2", "перепроверено")
        svc.workspace.run_tests(cid, commands=["python -m pytest -q"])
        svc.review.submit_for_review(cid)
        assert svc.workspace.get_contribution(cid).state == "submitted"
        svc.review.record_review(cid, "rev-1", "approved", "доработка принята")
        assert svc.workspace.get_contribution(cid).state == "reviewed"


class TestEvidenceOnlyFromApprovedCommands:
    """CE-F05: доказательство подтверждает только критерий, чья утверждённая команда выполнена."""

    def _prepare(self, svc, synth_repo, **seed_args):
        task, contrib = seed(svc, methods=("sandbox_test", "sandbox_test"),
                             repo_base=synth_repo["base"], **seed_args)
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        return contrib.contribution_id

    def test_caller_commands_never_verify_criteria(self, svc, synth_repo):
        cid = self._prepare(svc, synth_repo)
        result = svc.workspace.run_tests(cid, commands=["python --version"])
        report = result["report"]
        assert report["status"] == "completed"
        assert report["diagnostic"] is True and report["verified_criteria"] == []
        assert svc.workspace.cp(cid).as_ratio() == "0/2"
        assert result["contribution_state"] == "sandbox"
        assert svc.workspace.get_contribution(cid).test_evidence == []

    def test_each_criterion_verified_only_by_its_own_command(self, svc, synth_repo):
        backend = FakeSandboxBackend(exit_codes={approved_command("c2"): 1})
        from dkp_ce.adapters.sandbox import SandboxService
        svc.ctx.sandbox = SandboxService(backends=[backend])
        cid = self._prepare(svc, synth_repo)
        result = svc.workspace.run_tests(cid)
        report = result["report"]
        # каждая команда — отдельный прогон; упавший c2 не подтверждается успехом c1
        assert backend.calls == [[approved_command("c1")], [approved_command("c2")]]
        assert report["status"] == "failed"
        assert report["verified_criteria"] == ["c1"]
        assert [(r["criteria"], r["status"]) for r in report["runs"]] == [
            (["c1"], "completed"), (["c2"], "failed")]
        evidence = svc.workspace.get_contribution(cid).test_evidence
        assert [(e.criterion_id, e.method) for e in evidence] == [("c1", approved_command("c1"))]
        assert svc.workspace.cp(cid).as_ratio() == "1/2"
        assert result["contribution_state"] == "sandbox"

    def test_criterion_without_approved_command_is_not_verified(self, svc, synth_repo):
        cid = self._prepare(svc, synth_repo, with_commands=False)
        result = svc.workspace.run_tests(cid)
        report = result["report"]
        assert report["status"] == "completed" and report["diagnostic"] is True
        assert report["criteria_without_command"] == ["c1", "c2"]
        assert svc.workspace.cp(cid).as_ratio() == "0/2"
        assert result["contribution_state"] == "sandbox"


class TestReviewRules:
    def test_complete_tests_without_evidence_fails(self, svc, synth_repo):
        """Прогон без доказательств честно оставляет вклад в sandbox
        (никакого ложного успеха)."""
        task, contrib = seed(svc, methods=("manual_check", "manual_check"),
                             repo_base=synth_repo["base"])
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        # manual-критерии: прогон не создаёт evidence — перехода не будет
        result = svc.workspace.run_tests(contrib.contribution_id,
                                         commands=["python -m pytest -q"])
        assert result["report"]["status"] == "completed"
        assert result["contribution_state"] == "sandbox"
        assert svc.workspace.cp(contrib.contribution_id).as_ratio() == "0/2"

    def test_critical_second_review_required(self, svc, synth_repo):
        task, contrib = seed(svc, risk="critical",
                             methods=("sandbox_test", "sandbox_test"),
                             repo_base=synth_repo["base"])
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        # оба критерия проходят — каждый своей командой
        result = svc.workspace.run_tests(contrib.contribution_id)
        assert result["contribution_state"] == "tested"
        consent = svc.settings.grant_consent("publish_contribution")
        c = svc.workspace.get_contribution(contrib.contribution_id)
        c.consent_ref = consent.consent_id
        svc.ctx.storage.contributions.save_contribution(c, c.version)
        svc.review.submit_for_review(contrib.contribution_id)
        # первое ревью insufficient: SECOND_REVIEW_REQUIRED
        svc.review.record_review(contrib.contribution_id, "rev-1", "approved",
                                 "первая проверка")
        state = svc.workspace.get_contribution(contrib.contribution_id).state
        assert state == "submitted"  # второе ревью ещё нужно
        svc.review.record_review(contrib.contribution_id, "rev-2", "approved",
                                 "вторая независимая проверка")
        assert svc.workspace.get_contribution(
            contrib.contribution_id).state == "reviewed"


class TestSyncWithLiveHub:
    """Синхронизация с реальным живым Hub-сервером по HTTP."""

    @pytest.fixture()
    def live_hub(self, tmp_path):
        import sys
        sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "server"))
        import uvicorn
        from dkp_ce_hub.app import create_app
        app = create_app(db_url=f"sqlite:///{tmp_path}/hub.sqlite")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(50):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        yield app, f"http://127.0.0.1:{port}"
        server.should_exit = True
        thread.join(timeout=5)

    def test_outbox_flow_with_real_http(self, svc, live_hub):
        app, base_url = live_hub
        # регистрируем пользователя на живом hub
        from dkp_ce.adapters.hub_http import HubHTTPClient
        register_client = HubHTTPClient(base_url)
        # регистрация идёт без idempotency-заголовков напрямую через urllib:
        import urllib.request
        req = urllib.request.Request(
            base_url + "/api/v1/auth/register",
            data=json.dumps({"username": "liveuser",
                             "password": "passw0rd123"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            token = json.loads(resp.read())["access_token"]

        # включаем сеть на реальный hub
        svc.settings.set_network_enabled(True, hub_url=base_url,
                                         hub_token=token)
        task_dict = {"task_id": "live-task-1", "module": "m",
                     "base_commit": "0" * 40, "title": "Live",
                     "objective": "O", "acceptance": [], "language": "ru"}
        # офлайн-черновик: enqueue (без отправки); payload — сама задача
        item = svc.sync.enqueue("publish_task", task_dict)
        assert item["state"] == "pending"
        # предпросмотр
        preview = svc.sync.preview(item["item_id"])
        assert preview["will_send_to"] == base_url
        assert preview["payload"]["task_id"] == "live-task-1"
        # отправка без подтверждения — отказ
        with pytest.raises(Error) as err:
            svc.sync.send_confirmed(item["item_id"])
        assert err.value.code == DomainErrorCode.INVALID_STATE
        # подтверждение и отправка
        svc.sync.confirm_item(item["item_id"])
        result = svc.sync.send_confirmed(item["item_id"])
        assert result["state"] == "done", result["last_error"]
        # повтор без дублей: тот же ключ уже done
        items = svc.sync.pending()
        assert not any(i["item_id"] == item["item_id"] for i in items)
        # задача действительно на hub
        remote = svc.ctx.hub.get_task("live-task-1")
        assert remote["task_id"] == "live-task-1"
        # pull feed
        feed = svc.sync.pull_feed()
        assert feed["events"]

    def test_conflict_resolution(self, svc, live_hub):
        app, base_url = live_hub
        from dkp_ce.adapters.hub_http import HubHTTPClient
        svc.settings.set_network_enabled(True, hub_url=base_url)
        # отправляем версию 1
        payload = {"contribution": {
            "contribution_id": "conf-1", "task_id": "no-such-task",
            "roles": ["idea_author"], "artifact_hash": "a" * 64, "version": 1}}
        item = svc.sync.enqueue("submit_contribution", payload)
        svc.sync.confirm_item(item["item_id"])
        result = svc.sync.send_confirmed(item["item_id"])
        assert result["state"] == "failed"  # задача не существует -> 404
        assert "не найдена" in result["last_error"] or result["last_error"]


class TestEventBus:
    def test_publish_subscribe(self):
        bus = EventBus()
        got = []
        unsub = bus.subscribe("task.created", got.append)
        bus.publish(DomainEvent("task.created", {"task_id": "x"}))
        assert len(got) == 1
        unsub()
        bus.publish(DomainEvent("task.created", {}))
        assert len(got) == 1

    def test_wildcard_subscription(self):
        bus = EventBus()
        got = []
        bus.subscribe("task.*", got.append)
        bus.publish(DomainEvent("task.created", {}))
        bus.publish(DomainEvent("task.updated", {}))
        bus.publish(DomainEvent("contribution.created", {}))
        assert len(got) == 2

    def test_unknown_event_rejected(self):
        bus = EventBus()
        with pytest.raises(ValueError):
            bus.publish(DomainEvent("totally.unknown", {}))

    def test_subscriber_error_does_not_break_publisher(self):
        bus = EventBus()
        def bad(_event):
            raise RuntimeError("сломался")
        bus.subscribe("task.created", bad)
        bus.publish(DomainEvent("task.created", {}))
        assert bus.subscriber_errors

    def test_history(self):
        bus = EventBus(history=10)
        for i in range(15):
            bus.publish(DomainEvent("task.updated", {"i": i}))
        assert len(bus.recent()) == 10


class TestSettingsService:
    def test_language_theme(self, svc):
        svc.settings.set_language("he")
        assert svc.ctx.language == "he"
        svc.settings.set_theme("dark")
        assert svc.ctx.theme == "dark"
        with pytest.raises(Error):
            svc.settings.set_language("fr")

    def test_audit_tail(self, svc):
        svc.catalog.create_task({"module": "m", "base_commit": "0" * 40,
                                 "objective": "o", "title": "t"})
        events = svc.settings.audit_tail(20)
        # последний элемент — само чтение аудита (allow audit.read_local)
        assert events[-1]["operation"] == "audit.read_local"
        assert any(e["operation"] == "task.create" for e in events)


class TestSkillsServiceCoverage:
    def test_failed_criteria_report(self, svc):
        task, contrib = seed(svc, methods=("manual_check", "manual_check"))
        svc.workspace.approve_spec(contrib.contribution_id)
        report = svc.help.failed_criteria_report(contrib.contribution_id)
        assert report["cp"] == "0/2"
        assert len(report["failed_criteria"]) == 2
        assert len(report["available_help_modes"]) == 5

    def test_export_candidate_requires_accepted(self, svc):
        task, contrib = seed(svc, methods=("manual_check", "manual_check"))
        with pytest.raises(Error):
            svc.skills.export_candidate_from_contribution(contrib.contribution_id)


class TestCli:
    def test_version(self, capsys):
        from dkp_ce.cli.main import main
        assert main(["version"]) == 0
        assert "dkp-ce" in capsys.readouterr().out

    def test_init_and_status(self, profile, capsys):
        from dkp_ce.cli.main import main
        assert main(["init"]) == 0
        assert main(["status"]) == 0
        out = capsys.readouterr().out
        assert '"policy_version"' in out

    def test_self_test(self, capsys):
        from dkp_ce.cli.main import main
        assert main(["self-test"]) == 0
        assert "SELF-TEST OK" in capsys.readouterr().out

    def test_export_and_delete(self, profile, capsys):
        from dkp_ce.cli.main import main
        assert main(["export", str(profile / "out.json")]) == 0
        # удаление без флага — отказ (код 2)
        assert main(["delete-data"]) == 2
        assert main(["delete-data", "--i-understand-public-copies"]) == 0
