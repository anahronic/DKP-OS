# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты HTTP-клиента Hub v0.2.0 (DEV-002): восстановление соединения
(повторы с экспоненциальной задержкой), умная обёртка payload, полный
набор методов на живом сервере, reconnect после остановки сервера."""
import json
import socket
import threading
import time

import pytest

from dkp_ce.adapters.hub_http import HubHTTPClient, NullHubClient
from dkp_ce.domain.errors import DomainErrorCode, Error


@pytest.fixture()
def live_hub(tmp_path):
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
    yield {"app": app, "base_url": f"http://127.0.0.1:{port}",
           "port": port, "server": server}
    server.should_exit = True
    thread.join(timeout=5)


class TestRetryAndReconnect:
    """Восстановление соединения: повторы при обрывах и таймаутах."""

    def test_unreachable_raises_after_retries(self):
        client = HubHTTPClient("http://127.0.0.1:1", timeout_seconds=1,
                               max_retries=1, retry_base_delay=0.01)
        start = time.monotonic()
        with pytest.raises(Error) as err:
            client.health()
        assert err.value.code == DomainErrorCode.HUB_UNAVAILABLE
        # было 2 попытки (начальная + 1 повтор) с задержкой >= 0.01с
        assert time.monotonic() - start >= 0.01

    def test_zero_retries_fails_fast(self):
        client = HubHTTPClient("http://127.0.0.1:1", timeout_seconds=1,
                               max_retries=0)
        with pytest.raises(Error) as err:
            client.health()
        assert err.value.code == DomainErrorCode.HUB_UNAVAILABLE

    def test_reconnect_after_server_restart(self, tmp_path):
        """Сервер остановлен → ошибка; сервер поднят на том же порту →
        соединение восстанавливается без пересоздания клиента."""
        import uvicorn
        from dkp_ce_hub.app import create_app
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"

        def start_server(db_file):
            app = create_app(db_url=f"sqlite:///{db_file}")
            config = uvicorn.Config(app, host="127.0.0.1", port=port,
                                    log_level="error")
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, daemon=True)
            thread.start()
            for _ in range(50):
                try:
                    with socket.create_connection(("127.0.0.1", port),
                                                   timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.1)
            return server, thread

        server, thread = start_server(tmp_path / "hub1.sqlite")
        client = HubHTTPClient(base_url, timeout_seconds=2, max_retries=1,
                               retry_base_delay=0.05)
        assert client.health()["status"] == "healthy"
        # останавливаем сервер
        server.should_exit = True
        thread.join(timeout=5)
        # соединение оборвано → после повторов понятная ошибка
        with pytest.raises(Error) as err:
            client.health()
        assert err.value.code == DomainErrorCode.HUB_UNAVAILABLE
        # сервер возвращается на тот же порт (восстановление соединения)
        server2, thread2 = start_server(tmp_path / "hub2.sqlite")
        try:
            state = client.connection_state()
            assert state["available"] is True
            assert client.health()["status"] == "healthy"
        finally:
            server2.should_exit = True
            thread2.join(timeout=5)

    def test_connection_state_offline_is_not_exception(self):
        client = HubHTTPClient("http://127.0.0.1:1", timeout_seconds=1)
        state = client.connection_state()
        assert state["available"] is False
        assert state["reason"]


class TestClientAgainstLiveHub:
    """Полный набор клиентских методов на живом сервере (включая v0.2.0)."""

    def _register(self, client, base_url, name):
        token = None
        import urllib.request
        req = urllib.request.Request(
            base_url + "/api/v1/auth/register",
            data=json.dumps({"username": name,
                             "password": "passw0rd123"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            token = json.loads(resp.read())["access_token"]
        return token

    def test_full_flow_client_methods(self, live_hub):
        base_url = live_hub["base_url"]
        app = live_hub["app"]
        # роли через БД (demo-режим)
        from dkp_ce_hub.db import User, session_scope
        alice_token = self._register(None, base_url, "alice")
        bob_token = self._register(None, base_url, "bob")
        with session_scope(app.state.session_factory) as session:
            session.query(User).filter_by(username="bob").first() \
                .roles = ["user", "reviewer", "moderator", "admin"]
            session.add_all(session.new)
        alice = HubHTTPClient(base_url, token=alice_token)
        bob = HubHTTPClient(base_url, token=bob_token)

        # поиск задач (исправленный контракт: плоский q + фильтры)
        assert alice.search_tasks(q="")["total"] == 0
        task = {"task_id": "cli-task-1", "module": "core",
                "base_commit": "0" * 40, "title": "Client flow",
                "objective": "O", "acceptance": [], "language": "ru",
                "risk_class": "low"}
        result = alice.publish_task(task, "idem-task-1")
        assert result["task"]["task_id"] == "cli-task-1"
        assert alice.search_tasks(q="Client")["total"] == 1
        assert alice.search_tasks(module="core")["total"] == 1
        assert alice.search_tasks(module="nope")["total"] == 0

        # вклад (плоский payload — клиент оборачивает сам)
        contribution = {"contribution_id": "cli-c-1", "task_id": "cli-task-1",
                        "author_alias": "alice", "roles": ["idea_author"],
                        "artifact_hash": "b" * 64, "artifact": {"spec": {}},
                        "version": 1, "consent_ref": "con-1"}
        assert alice.submit_contribution(contribution, "idem-c-1") \
            ["contribution"]["state"] == "submitted"
        mine = alice.list_contributions(mine=True)
        assert mine["total"] == 1

        # уведомления клиента
        notifications = alice.list_notifications()
        assert notifications["total"] >= 1
        unread_before = notifications["unread"]
        assert unread_before >= 1
        nid = notifications["notifications"][0]["notification_id"]
        assert alice.mark_notifications_read([nid])["status"] == "ok"
        assert alice.list_notifications(unread_only=True)["total"] == 0

        # ревью (обёрнутая форма): замечания → needs_changes
        review = {"contribution_id": "cli-c-1",
                  "decision": "changes_requested",
                  "reasons": "Переделать оформление",
                  "artifact_digest": "b" * 64}
        assert bob.submit_review(review, "idem-rev-1") \
            ["contribution_state"] == "needs_changes"
        # автор исправляет: версия 2 с новым артефактом
        contribution_v2 = dict(contribution)
        contribution_v2["version"] = 2
        contribution_v2["artifact_hash"] = "c" * 64
        assert alice.submit_contribution(contribution_v2, "idem-c-2") \
            ["contribution"]["version"] == 2
        # одобрение (плоская форма v0.1.0) → reviewed
        flat_review = {"contribution_id": "cli-c-1", "decision": "approved",
                       "reasons": "Всё в порядке теперь",
                       "artifact_digest": "c" * 64}
        assert bob.submit_review(flat_review, "idem-rev-2") \
            ["contribution_state"] == "reviewed"
        reviews = bob.list_reviews("cli-c-1")
        assert len(reviews["reviews"]) == 2

        # история
        history = alice.task_history("cli-task-1")
        assert history["events"]
        contrib_history = alice.contribution_history("cli-c-1")
        assert len(contrib_history["reviews"]) == 2

        # обсуждения через клиента (обёрнутый payload не задваивается)
        post_payload = {"task_id": "cli-task-1", "body": "Первое сообщение"}
        post = alice.post_discussion(post_payload, "idem-post-1")
        assert "post_id" in post
        posts = alice.list_discussions(task_id="cli-task-1")
        assert posts["total"] == 1

        # жалоба и очередь модерации
        report_payload = {"target_type": "discussion",
                          "target_id": post["post_id"],
                          "reason": "Спам в сообщении"}
        assert bob.submit_report(report_payload, "idem-rep-1")["report_id"]
        queue = bob.list_reports("open")
        assert queue["total"] == 1
        resolved = bob.resolve_report(queue["reports"][0]["report_id"],
                                      "Скрыто за спам",
                                      action="hide_discussion")
        assert resolved["status"] == "resolved"
        assert bob.list_reports("open")["total"] == 0

        # навыки: публикация (после merge), версия, lineage, пакет
        evidence = bob._request("POST",
                                "/api/v1/contributions/cli-c-1/external-evidence",
                                payload={"contribution_id": "cli-c-1",
                                         "kind": "pr_merged", "ref": "x",
                                         "verified_by": "int"})
        assert evidence["state"] == "merged"
        skill = {"name": "CLI Skill", "source_contribution_id": "cli-c-1",
                 "applicability": "A", "tests_ref": "t", "consent_ref": "con-1",
                 "payload": {}, "tags": ["cli"],
                 "compatibility": {"dkp_ce_min": "0.1.0"},
                 "dependencies": []}
        published = alice.publish_skill(skill, "idem-skill-1")
        skill_id = published["skill"]["skill_id"]
        v2 = dict(skill)
        v2["applicability"] = "A2"
        alice.publish_skill_version(skill_id, v2, "idem-skill-2")
        lineage = alice.skill_versions(published["skill"]["skill_id"])
        assert [v["version"] for v in lineage["versions"]] == [1, 2]
        package = alice.download_skill_package(skill_id)
        assert package[:2] == b"PK", "zip-пакет навыка"
        catalog = alice.search_skills(q="cli")
        assert catalog["total"] == 1
        assert bob.revoke_skill(
            lineage["versions"][-1]["skill_id"],
            "Битые тесты пакета")["state"] == "revoked"

        # feed
        feed = alice.pull_feed("")
        assert feed["events"]

    def test_null_client_offline_everywhere(self):
        null = NullHubClient()
        assert null.health()["status"] == "offline"
        state = null.connection_state()
        assert state["available"] is False
        for method, args in [
                ("version", ()), ("register", ("u", "p")),
                ("login", ("u", "p")),
                ("search_tasks", ()), ("get_task", ("t",)),
                ("publish_task", ({}, "k")),
                ("task_history", ("t",)),
                ("submit_contribution", ({}, "k")),
                ("get_contribution", ("c",)),
                ("list_contributions", ()),
                ("contribution_history", ("c",)),
                ("submit_review", ({}, "k")),
                ("list_reviews", ("c",)),
                ("list_discussions", ()),
                ("post_discussion", ({}, "k")),
                ("submit_report", ({}, "k")),
                ("list_reports", ()), ("get_report", ("r",)),
                ("resolve_report", ("r", "x")),
                ("search_skills", ()), ("list_skills", ()),
                ("get_skill", ("s",)), ("skill_versions", ("s",)),
                ("download_skill_package", ("s",)),
                ("publish_skill", ({}, "k")),
                ("publish_skill_version", ("s", {}, "k")),
                ("revoke_skill", ("s", "r")),
                ("list_notifications", ()),
                ("mark_notifications_read", ()),
                ("export_my_data", ()), ("pull_feed", ("",))]:
            with pytest.raises(Error) as err:
                getattr(null, method)(*args)
            assert err.value.code == DomainErrorCode.NETWORK_DISABLED, method

    def test_smart_wrapping(self):
        """Плоский payload оборачивается; обёрнутый не задваивается."""
        assert HubHTTPClient._wrapped({"task_id": "x"}, "task") == \
            {"task": {"task_id": "x"}}
        assert HubHTTPClient._wrapped({"task": {"task_id": "x"}}, "task") == \
            {"task": {"task_id": "x"}}
        assert HubHTTPClient._wrapped({"review": {"a": 1}}, "review") == \
            {"review": {"a": 1}}
