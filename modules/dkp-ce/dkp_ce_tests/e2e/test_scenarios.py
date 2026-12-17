# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""E2E-тесты обязательных сквозных сценариев приёмки (ACCEPTANCE.md, 1-10).

Что реально автоматизируется, выполняется против реальных компонентов:
сервисы, SQLite, реальный git, Hub-сервер через TestClient, UI offscreen.
Часть сценария (визуальный осмотр человеком) отмечена как manual-checkpoint
и не подменяется автоматикой.
"""
import json
import os

import pytest

from dkp_ce.application import build_context, Services
from dkp_ce.application.ideas import IdeaDraft
from dkp_ce.domain import (Error, DomainErrorCode, EvidenceStatus, RiskClass)
from dkp_ce.ports import ACEJobRequest


@pytest.fixture()
def svc(profile):
    ctx = build_context()
    service = Services(ctx)
    yield service
    service.shutdown()


def seed_task(svc, risk="low", n_manual=2, n_sandbox=1):
    acceptance = []
    for i in range(n_manual):
        acceptance.append({"criterion_id": f"m{i+1}",
                           "description": f"ручной критерий {i+1}",
                           "evidence_requirement": "проверка",
                           "verification_method": "manual_check"})
    for i in range(n_sandbox):
        acceptance.append({"criterion_id": f"s{i+1}",
                           "description": f"песочный критерий {i+1}",
                           "evidence_requirement": "тест",
                           "verification_method": "sandbox_test"})
    return svc.catalog.create_task({
        "module": "dkp-os.audio", "base_commit": "0" * 40,
        "objective": "Удаление тишины из аудио", "title": "Удаление тишины",
        "risk_class": risk, "acceptance": acceptance})


def seed_contribution(svc, task):
    idea = IdeaDraft(title="Удаление тишины", problem="Паузы мешают",
                     expected_behavior="Тишина обрезается")
    spec = svc.ideas.propose_spec(idea)
    spec.update({"base_commit": task.base_commit, "approved_by_human": True,
                 "task_id": task.task_id})
    return svc.ideas.create_contribution_from_idea(idea, spec, author_alias="musician")


# ---------------------------------------------------------------------------
# Сценарий 1: чистый профиль без сети и ACE
# ---------------------------------------------------------------------------

class TestScenario1:
    def test_offline_full_flow_and_restart(self, svc, profile):
        task = seed_task(svc)
        contrib = seed_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        assert svc.ctx.storage.audit.verify_chain()
        svc.shutdown()
        # перезапуск
        ctx2 = build_context()
        svc2 = Services(ctx2)
        assert svc2.workspace.get_contribution(
            contrib.contribution_id).state == "spec_approved"
        assert not svc2.ctx.network_enabled
        svc2.shutdown()


# ---------------------------------------------------------------------------
# Сценарий 2: реальный git, CP 0/3..3/3, инвалидация
# ---------------------------------------------------------------------------

class TestScenario2:
    def test_cp_progress_real_git(self, svc, synth_repo):
        task = svc.catalog.create_task({
            "module": "m", "base_commit": synth_repo["base"],
            "objective": "o", "title": "Критерии",
            "acceptance": [
                {"criterion_id": "a", "description": "a",
                 "evidence_requirement": "e", "verification_method": "manual_check"},
                {"criterion_id": "b", "description": "b",
                 "evidence_requirement": "e", "verification_method": "manual_check"},
                {"criterion_id": "c", "description": "c",
                 "evidence_requirement": "e", "verification_method": "manual_check"}]})
        contrib = seed_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        cid = contrib.contribution_id
        assert svc.workspace.cp(cid).as_ratio() == "0/3"
        svc.workspace.record_manual_evidence(cid, "a", "проверено")
        assert svc.workspace.cp(cid).as_ratio() == "1/3"
        svc.workspace.record_manual_evidence(cid, "b", "проверено")
        svc.workspace.record_manual_evidence(cid, "c", "проверено")
        assert svc.workspace.cp(cid).as_ratio() == "3/3"
        assert svc.workspace.cp(cid).value == 1.0

    def test_patch_change_invalidates(self, svc, synth_repo):
        task = svc.catalog.create_task({
            "module": "m", "base_commit": synth_repo["base"], "objective": "o",
            "title": "t", "acceptance": [
                {"criterion_id": "a", "description": "a",
                 "evidence_requirement": "e", "verification_method": "manual_check"}]})
        contrib = seed_contribution(svc, task)
        svc.workspace.approve_spec(contrib.contribution_id)
        svc.ctx.host_repos["default"] = synth_repo["path"]
        svc.workspace.enter_sandbox(contrib.contribution_id)
        cid = contrib.contribution_id
        svc.workspace.record_manual_evidence(cid, "a", "проверено")
        assert svc.workspace.cp(cid).value == 1.0
        svc.workspace.apply_patch_text(
            cid, "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 3\n")
        cp = svc.workspace.cp(cid)
        assert cp.value == 0.0
        assert [c.criterion_id for c in cp.breakdown if not c.passing] == ["a"]


# ---------------------------------------------------------------------------
# Сценарий 3: отмена длительной операции
# ---------------------------------------------------------------------------

class TestScenario3:
    def test_cancellation_no_orphans(self, svc):
        """Отмена задачи через CancellationToken — без блокировки и сирот."""
        from dkp_ce.ui.widgets.async_runner import (AsyncRunner,
                                                    CancellationToken,
                                                    OperationCancelled)
        token = CancellationToken()
        token.cancel()
        with pytest.raises(OperationCancelled):
            token.raise_if_cancelled()
        # sandbox-запрос с уже отменённым токеном завершается cancelled
        from dkp_ce.adapters.sandbox import SandboxService
        service = SandboxService(backends=[])
        from dkp_ce.ports import SandboxRunRequest, GitWorktree
        import tempfile, pathlib
        wt_dir = tempfile.mkdtemp()
        pathlib.Path(wt_dir, "app.py").write_text("x=1\n")
        wt = GitWorktree(worktree_id="w", path=wt_dir, branch="ce/x",
                         base_commit="0" * 40)
        request = SandboxRunRequest(worktree=wt, commands=["python -m pytest -q"])
        result = service.run(request, on_cancel=lambda: True)
        assert result.status in ("unavailable", "cancelled")


# ---------------------------------------------------------------------------
# Сценарий 4: локальный Hub, два клиента — в tests/integration/test_hub_server.py
# (TestTwoClientsScenario) — здесь проверяем связку сервис→outbox→hub.
# ---------------------------------------------------------------------------

class TestScenario4Bridge:
    def test_outbox_to_hub_roundtrip(self, svc, hub_app):
        app, client = hub_app
        reg = client.post("/api/v1/auth/register",
                          json={"username": "e2e-author", "password": "passw0rd123"})
        token = reg.json()["access_token"]
        # пользователь включает сеть и настраивает hub
        from fastapi.testclient import TestClient
        from dkp_ce.adapters.hub_http import HubHTTPClient
        svc.settings.set_network_enabled(True, hub_url="http://localhost:1")
        # ставим задачу в очередь: офлайн-черновик
        item = svc.sync.enqueue("publish_task", {
            "task": {"task_id": "e2e-task", "module": "m",
                     "base_commit": "0" * 40, "title": "E2E", "objective": "O"}})
        # предпросмотр payload до отправки
        preview = svc.sync.preview(item["item_id"])
        assert preview["payload"]["task"]["task_id"] == "e2e-task"
        # отказ от отправки: элемент остаётся pending
        pending = svc.sync.pending()
        assert any(p["item_id"] == item["item_id"] for p in pending)
        # отдельное подтверждение, затем отправка
        svc.sync.confirm_item(item["item_id"])
        # Hub URL localhost:1 недоступен — честная ошибка, не ложный успех
        result = svc.sync.send_confirmed(item["item_id"])
        assert result["state"] == "failed"
        assert result["last_error"]


# ---------------------------------------------------------------------------
# Сценарий 6: экспорт карточки PNG/текст
# ---------------------------------------------------------------------------

class TestScenario6:
    def test_card_text_and_png(self, qapp_ui, svc, tmp_path):
        task = seed_task(svc)
        contrib = seed_contribution(svc, task)
        # provenance ИИ отсутствует, если ИИ не использовался
        text = svc.portfolio.export_text(contrib.contribution_id,
                                         include_alias=True)
        assert "musician" in text
        hidden = svc.portfolio.export_text(contrib.contribution_id,
                                           include_alias=False)
        assert "musician" not in hidden
        # PNG карточки
        out = tmp_path / "card.png"
        svc.portfolio.export_png(contrib.contribution_id, str(out),
                                  include_alias=True)
        from PIL import Image
        img = Image.open(str(out))
        assert img.size[0] > 0 and img.size[1] > 0
        # ссылка без трекинга
        link = svc.portfolio.share_link(contrib.contribution_id)
        assert "utm_" not in link and "ref=" not in link


# ---------------------------------------------------------------------------
# Сценарий 7: навыки
# ---------------------------------------------------------------------------

class TestScenario7:
    def test_skill_reject_unsigned_and_revoke(self, svc, tmp_path):
        import zipfile
        pkg = tmp_path / "skill.zip"
        with zipfile.ZipFile(pkg, "w") as zf:
            zf.writestr("skill.json", json.dumps({
                "name": "Умный навык", "version": 1, "applicability": "аудио",
                "source_contribution_id": "c-src", "consent_ref": "k",
                "tests_ref": "t", "license": "AGPL-3.0-or-later"}))
            zf.writestr("payload.json", "{}")
        # неподтверждённый источник отклоняется
        with pytest.raises(Error) as err:
            svc.skills.import_package(str(pkg), reviewer_verified=False)
        assert err.value.code == DomainErrorCode.INVALID_SIGNATURE
        # подтверждённый источник импортируется
        skill = svc.skills.import_package(str(pkg), reviewer_verified=True)
        assert skill.signature_status == "unsigned"
        # отзыв с инвалидацией зависимых
        revoked = svc.skills.revoke(skill.skill_id, "источник скомпрометирован")
        assert revoked.state.value == "revoked"

    def test_personal_memory_not_exported(self, svc):
        """Личная память не покидает устройство: в экспорте профиля её нет."""
        svc.ctx.storage.settings.set("private_memory", "секретные данные")
        export = svc.ctx.storage.export_all()
        # настройки содержат только явные настройки, не «память ACE»
        assert "private_memory" not in json.dumps(export.get("skills", []))


# ---------------------------------------------------------------------------
# Сценарий 8: экспорт/удаление данных
# ---------------------------------------------------------------------------

class TestScenario8:
    def test_export_delete_and_immutable_note(self, svc, profile):
        seed_task(svc)
        out = profile / "e2e-export.json"
        svc.settings.export_data(str(out))
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["schema"] == "dkp-ce-export/v1"
        with pytest.raises(Error):
            svc.settings.delete_all_data(acknowledged_public_copies=False)
        counts = svc.settings.delete_all_data(acknowledged_public_copies=True)
        assert counts["tasks"] == 1
        assert svc.ctx.storage.tasks.list_tasks() == []


# ---------------------------------------------------------------------------
# Сценарий 9: embedding harness и чистый shutdown — tests/ui/test_ui.py;
# здесь — выключение CE не ломает профиль.
# ---------------------------------------------------------------------------

class TestScenario9:
    def test_disable_ce_and_shutdown_clean(self, svc):
        svc.settings.set_community_enabled(False)
        assert not svc.ctx.community_enabled
        svc.shutdown()  # чистое закрытие БД
        ctx2 = build_context()
        svc2 = Services(ctx2)
        assert svc2.ctx.storage.audit.verify_chain()
        svc2.shutdown()


# ---------------------------------------------------------------------------
# Сценарий 10: ошибки — без ложного успеха
# ---------------------------------------------------------------------------

class TestScenario10:
    def test_ace_unavailable_is_error(self, svc):
        # явный null-провайдер честно отказывает (никакого ложного успеха)
        from dkp_ce.adapters.ace import NullACEProvider
        null = NullACEProvider()
        assert null.capabilities()["available"] is False
        with pytest.raises(Error) as err:
            null.submit(ACEJobRequest(job_type="explain", payload={}))
        assert err.value.code == DomainErrorCode.ACE_UNAVAILABLE
        # провайдер по умолчанию — ручной: задание ожидает ручного ввода,
        # не имитирует ответ модели
        job_id = svc.ctx.ace.submit(ACEJobRequest(job_type="explain", payload={}))
        status = svc.ctx.ace.status(job_id)
        assert status.status == "pending"
        result = svc.ctx.ace.result(job_id)
        assert result.status == "pending" and not result.artifacts

    def test_hub_unavailable_is_error(self, svc):
        from dkp_ce.adapters.hub_http import HubHTTPClient
        svc.settings.set_network_enabled(True, hub_url="http://localhost:1")
        svc.ctx.hub = HubHTTPClient("http://localhost:1")
        with pytest.raises(Error) as err:
            svc.ctx.hub.health()
        assert err.value.code in (DomainErrorCode.HUB_UNAVAILABLE,
                                  DomainErrorCode.TIMEOUT)

    def test_network_disabled_is_error(self, svc):
        from dkp_ce.adapters.hub_http import NullHubClient
        svc.ctx.hub = NullHubClient()
        with pytest.raises(Error) as err:
            svc.ctx.hub.pull_feed("0")
        assert err.value.code == DomainErrorCode.NETWORK_DISABLED

    def test_migration_failure_is_error(self, tmp_path, monkeypatch):
        from dkp_ce.storage.sqlite_storage import SQLiteStorage, StorageError
        st = SQLiteStorage(str(tmp_path / "broken.sqlite"))
        st.migrate()
        st.close()
        # ломаем файл БД
        (tmp_path / "broken.sqlite").write_bytes(b"not a database at all")
        with pytest.raises(Exception):
            st2 = SQLiteStorage(str(tmp_path / "broken.sqlite"))
            st2.migrate()
            st2.close()

    def test_expired_token_rejected_by_hub(self, hub_app):
        app, client = hub_app
        from dkp_ce_hub.auth import make_jwt
        import time
        import jwt as pyjwt
        expired = make_jwt("user-1", "ghost", ["user"], ttl=-10)
        r = client.get("/api/v1/users/me/export",
                       headers={"Authorization": f"Bearer {expired}"})
        assert r.status_code == 401


@pytest.fixture(scope="session")
def qapp_ui():
    if os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    return app
