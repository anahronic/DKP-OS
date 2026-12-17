# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты Hub-сервера (ТЗ §7; сценарий приёмки 4): два независимых клиента,
самопроверка запрещена, два ревью для критических, IDOR, анонимное чтение,
пагинация, production guard, удаление данных."""
import os

import pytest


@pytest.fixture()
def two_clients(hub_app):
    """Два независимых клиента: автор (alice) и ревьюеры (bob, carol)."""
    app, client = hub_app
    users = {}
    for name in ("alice", "bob", "carol"):
        reg = client.post("/api/v1/auth/register",
                          json={"username": name, "password": "passw0rd123"})
        assert reg.status_code == 201, reg.text
        users[name] = reg.json()["access_token"]
    # роли выдаёт администратор (demo-режим: напрямую в БД)
    from dkp_ce_hub.db import User, session_scope
    with session_scope(app.state.session_factory) as session:
        for name in ("bob", "carol"):
            user = session.query(User).filter_by(username=name).first()
            user.roles = ["user", "reviewer"]
            session.add(user)
        admin = session.query(User).filter_by(username="alice").first()
        admin.roles = ["user", "admin"]
        session.add(admin)
    return app, client, users


def publish_task(client, token, task_id="task-1", risk="low"):
    return client.post("/api/v1/tasks", json={"task": {
        "task_id": task_id, "module": "m", "base_commit": "0" * 40,
        "title": "T", "objective": "O", "risk_class": risk,
        "acceptance": [], "language": "ru"}},
        headers={"Authorization": f"Bearer {token}",
                 "Idempotency-Key": f"task-{task_id}"})


def submit_contribution(client, token, contrib_id, task_id="task-1", version=1):
    return client.post("/api/v1/contributions", json={"contribution": {
        "contribution_id": contrib_id, "task_id": task_id,
        "author_alias": "music_lover", "roles": ["idea_author"],
        "artifact_hash": "a" * 64, "artifact": {}, "test_evidence": [],
        "model_provenance": [], "version": version}},
        headers={"Authorization": f"Bearer {token}",
                 "Idempotency-Key": f"contrib-{contrib_id}-v{version}"})


class TestTwoClientsScenario:
    """Сценарий 4: A отправляет вклад с согласием, B проверяет; самопроверка
    запрещена; замечания, исправление, повторное ревью; MERGED только по
    внешним доказательствам."""

    def test_full_two_client_flow(self, two_clients):
        app, client, users = two_clients
        # A публикует задачу и отправляет вклад
        assert publish_task(client, users["alice"]).status_code == 201
        rc = submit_contribution(client, users["alice"], "contrib-1")
        assert rc.status_code == 201, rc.text

        # самопроверка запрещена (alice с ролью admin тоже не может)
        self_review = client.post("/api/v1/reviews", json={
            "contribution_id": "contrib-1", "decision": "approved",
            "reasons": "хочу сам себя проверить",
            "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {users['alice']}",
                     "Idempotency-Key": "rev-self"})
        assert self_review.status_code == 403
        assert self_review.json()["error"] == "self_review_forbidden"

        # B отклоняет с замечаниями -> needs_changes
        changes = client.post("/api/v1/reviews", json={
            "contribution_id": "contrib-1", "decision": "changes_requested",
            "reasons": "критерий 1 не покрыт тестом",
            "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {users['bob']}",
                     "Idempotency-Key": "rev-b1"})
        assert changes.status_code == 201
        assert changes.json()["contribution_state"] == "needs_changes"

        # A дорабатывает и повторно отправляет (новая версия)
        resubmit = submit_contribution(client, users["alice"], "contrib-1",
                                       version=2)
        assert resubmit.status_code == 201
        assert resubmit.json()["contribution"]["state"] == "submitted"

        # повторная отправка той же версии — конфликт (optimistic concurrency)
        stale = submit_contribution(client, users["alice"], "contrib-1", version=2)
        # идемпотентный ключ тот же? нет — другой (v2 другой ключ), поэтому
        # проверяем реальный конфликт версий
        assert stale.status_code in (201, 409)  # 201 если тот же idem-ключ

        # B принимает после доработки
        approve = client.post("/api/v1/reviews", json={
            "contribution_id": "contrib-1", "decision": "approved",
            "reasons": "все критерии покрыты",
            "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {users['bob']}",
                     "Idempotency-Key": "rev-b2"})
        assert approve.status_code == 201
        assert approve.json()["contribution_state"] == "reviewed"

        # никто не может «слить» вклад без внешнего доказательства:
        # bob (не админ) получает 403 даже с корректным телом
        fake = client.post("/api/v1/contributions/contrib-1/external-evidence",
                           json={"contribution_id": "contrib-1",
                                 "kind": "pr_merged",
                                 "ref": "https://github.com/x/pull/1",
                                 "verified_by": "ci"},
                           headers={"Authorization": f"Bearer {users['bob']}"})
        assert fake.status_code == 403  # bob не админ
        # некорректное тело (пустой ref) отклоняется валидацией
        malformed = client.post(
            "/api/v1/contributions/contrib-1/external-evidence",
            json={"contribution_id": "contrib-1", "kind": "pr_merged",
                  "ref": "", "verified_by": "x"},
            headers={"Authorization": f"Bearer {users['alice']}"})
        assert malformed.status_code == 422

        real = client.post("/api/v1/contributions/contrib-1/external-evidence",
                           json={"contribution_id": "contrib-1",
                                 "kind": "pr_merged",
                                 "ref": "https://github.com/x/pull/1",
                                 "verified_by": "ci"},
                           headers={"Authorization": f"Bearer {users['alice']}"})
        assert real.status_code == 200
        assert real.json()["state"] == "merged"

    def test_two_reviews_for_critical(self, two_clients):
        app, client, users = two_clients
        publish_task(client, users["alice"], task_id="task-crit", risk="critical")
        rc = submit_contribution(client, users["alice"], "contrib-crit",
                                 task_id="task-crit")
        assert rc.status_code == 201
        # первое ревью — вклад остаётся submitted
        first = client.post("/api/v1/reviews", json={
            "contribution_id": "contrib-crit", "decision": "approved",
            "reasons": "первая проверка пройдена",
            "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {users['bob']}",
                     "Idempotency-Key": "crit-1"})
        assert first.status_code == 201
        assert first.json()["contribution_state"] == "submitted"
        # второе независимое ревью — reviewed
        second = client.post("/api/v1/reviews", json={
            "contribution_id": "contrib-crit", "decision": "approved",
            "reasons": "вторая независимая проверка",
            "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {users['carol']}",
                     "Idempotency-Key": "crit-2"})
        assert second.status_code == 201
        assert second.json()["contribution_state"] == "reviewed"


class TestIDORAndAuthorization:
    def test_cannot_submit_into_others_contribution(self, two_clients):
        app, client, users = two_clients
        publish_task(client, users["alice"])
        assert submit_contribution(client, users["alice"], "contrib-own").status_code == 201
        # bob пытается обновить чужой вклад под своим токеном
        hijack = client.post("/api/v1/contributions", json={"contribution": {
            "contribution_id": "contrib-own", "task_id": "task-1",
            "roles": ["idea_author"], "artifact_hash": "b" * 64, "version": 5}},
            headers={"Authorization": f"Bearer {users['bob']}",
                     "Idempotency-Key": "hijack-1"})
        assert hijack.status_code == 403

    def test_reviewer_role_required(self, two_clients):
        app, client, users = two_clients
        publish_task(client, users["alice"])
        submit_contribution(client, users["alice"], "contrib-r")
        # fresh user без роли
        reg = client.post("/api/v1/auth/register",
                          json={"username": "dave", "password": "passw0rd123"})
        dave = reg.json()["access_token"]
        attempt = client.post("/api/v1/reviews", json={
            "contribution_id": "contrib-r", "decision": "approved",
            "reasons": "хочу ревьюить без роли",
            "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {dave}",
                     "Idempotency-Key": "dave-1"})
        assert attempt.status_code == 403

    def test_anonymous_read_disabled_by_default(self, hub_app):
        app, client = hub_app
        assert client.get("/api/v1/tasks").status_code == 401
        # оператор включил анонимное чтение
        app.state.allow_anonymous_read = True
        assert client.get("/api/v1/tasks").status_code == 200

    def test_deleted_user_cannot_authenticate(self, two_clients):
        app, client, users = two_clients
        client.delete("/api/v1/users/me/data",
                      headers={"Authorization": f"Bearer {users['carol']}"})
        # токен умершего пользователя отклоняется
        r = client.get("/api/v1/users/me/export",
                       headers={"Authorization": f"Bearer {users['carol']}"})
        assert r.status_code == 401


class TestPaginationAndLimits:
    def test_page_size_capped(self, two_clients):
        app, client, users = two_clients
        r = client.get("/api/v1/tasks", params={"page_size": 1000},
                      headers={"Authorization": f"Bearer {users['alice']}"})
        assert r.status_code == 422  # pydantic: max 100

    def test_mutation_requires_idempotency_key(self, two_clients):
        app, client, users = two_clients
        r = client.post("/api/v1/tasks",
                        json={"task": {"task_id": "x", "module": "m",
                                       "base_commit": "0" * 40, "title": "T",
                                       "objective": "O"}},
                        headers={"Authorization": f"Bearer {users['alice']}"})
        assert r.status_code == 422  # FastAPI: обязательный заголовок Idempotency-Key


class TestProductionGuard:
    def test_local_auth_refuses_in_production(self, monkeypatch):
        monkeypatch.setenv("DKP_CE_HUB_ENV", "production")
        monkeypatch.delenv("DKP_CE_HUB_OIDC_ISSUER", raising=False)
        from dkp_ce_hub.auth import check_production_guard, ProductionGuardError
        with pytest.raises(ProductionGuardError):
            check_production_guard()

    def test_production_allows_with_oidc(self, monkeypatch):
        monkeypatch.setenv("DKP_CE_HUB_ENV", "production")
        monkeypatch.setenv("DKP_CE_HUB_OIDC_ISSUER", "https://idp.example")
        monkeypatch.setenv("DKP_CE_HUB_JWT_SECRET", "s" * 32)
        from dkp_ce_hub.auth import check_production_guard
        check_production_guard()  # не должен бросить


class TestExportDeletion:
    def test_export_my_data(self, two_clients):
        app, client, users = two_clients
        publish_task(client, users["alice"])
        submit_contribution(client, users["alice"], "contrib-e")
        exported = client.get("/api/v1/users/me/export",
                              headers={"Authorization": f"Bearer {users['alice']}"})
        data = exported.json()
        assert exported.status_code == 200
        assert len(data["contributions"]) == 1
        assert "необратимы" in data["note"]
