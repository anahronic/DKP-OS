# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты Hub-сервера v0.2.0 (DEV-002): уведомления о состоянии вклада,
история изменений, очередь модерации со снимками, список вкладов,
обмен навыками (публикация/версии/lineage/пакет), бэкап и восстановление,
миграции с v0.1.0 и одновременная работа нескольких клиентов."""
import io
import json
import os
import zipfile

import pytest


@pytest.fixture()
def users(hub_app):
    """Три пользователя: alice (admin), bob (reviewer/moderator), carol."""
    app, client = hub_app
    tokens = {}
    for name in ("alice", "bob", "carol"):
        reg = client.post("/api/v1/auth/register",
                          json={"username": name, "password": "passw0rd123"})
        assert reg.status_code == 201, reg.text
        tokens[name] = reg.json()["access_token"]
    from dkp_ce_hub.db import User, session_scope
    with session_scope(app.state.session_factory) as session:
        session.query(User).filter_by(username="alice").first() \
            .roles = ["user", "admin", "reviewer", "moderator"]
        session.query(User).filter_by(username="bob").first() \
            .roles = ["user", "reviewer", "moderator"]
        session.add_all(session.new)
    return app, client, tokens


def publish_task(client, token, task_id="T1", risk="low"):
    return client.post("/api/v1/tasks", json={"task": {
        "task_id": task_id, "module": "core", "base_commit": "0" * 40,
        "title": f"Task {task_id}", "objective": "Objective text",
        "risk_class": risk, "acceptance": [], "language": "ru"}},
        headers={"Authorization": f"Bearer {token}",
                 "Idempotency-Key": f"pub-{task_id}"})


def submit_contribution(client, token, cid="C1", task_id="T1", version=1):
    return client.post("/api/v1/contributions", json={"contribution": {
        "contribution_id": cid, "task_id": task_id, "author_alias": "al",
        "roles": ["idea_author"], "artifact_hash": "a" * 64,
        "artifact": {"spec": {"kind": "demo"}}, "test_evidence": [],
        "model_provenance": [], "version": version,
        "consent_ref": "consent-1"}},
        headers={"Authorization": f"Bearer {token}",
                 "Idempotency-Key": f"sub-{cid}-v{version}"})


def merged_contribution(client, tokens, cid="C1", task_id="T1"):
    """Полный цикл до merged: задача, вклад, ревью, внешние доказательства."""
    publish_task(client, tokens["alice"], task_id)
    assert submit_contribution(client, tokens["alice"], cid, task_id) \
        .status_code == 201
    review = client.post("/api/v1/reviews", json={"review": {
        "contribution_id": cid, "decision": "approved",
        "reasons": "Требования выполнены", "artifact_digest": "a" * 64}},
        headers={"Authorization": f"Bearer {tokens['bob']}",
                 "Idempotency-Key": f"rev-{cid}"})
    assert review.status_code == 201, review.text
    evidence = client.post(
        f"/api/v1/contributions/{cid}/external-evidence",
        json={"contribution_id": cid, "kind": "pr_merged",
              "ref": "https://example.invalid/pr/1", "verified_by": "int"},
        headers={"Authorization": f"Bearer {tokens['alice']}"})
    assert evidence.status_code == 200, evidence.text
    return evidence.json()


class TestNotifications:
    """Уведомления о состоянии вклада (DEV-002 §1)."""

    def test_contribution_submit_creates_notification(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        assert submit_contribution(client, tokens["alice"]).status_code == 201
        result = client.get("/api/v1/notifications",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        assert result.status_code == 200
        data = result.json()
        assert data["total"] >= 1
        assert data["unread"] >= 1
        kinds = [n["kind"] for n in data["notifications"]]
        assert "contribution_submitted" in kinds

    def test_review_creates_notification_for_author(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        submit_contribution(client, tokens["alice"])
        client.post("/api/v1/reviews", json={"review": {
            "contribution_id": "C1", "decision": "approved",
            "reasons": "Всё хорошо здесь", "artifact_digest": "a" * 64}},
            headers={"Authorization": f"Bearer {tokens['bob']}",
                     "Idempotency-Key": "rev-1"})
        result = client.get("/api/v1/notifications",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        kinds = [n["kind"] for n in result.json()["notifications"]]
        assert "review_recorded" in kinds
        # ревьюер получает только своё собственное подтверждение отправки
        reviewer = client.get("/api/v1/notifications",
                              headers={"Authorization":
                                       f"Bearer {tokens['bob']}"})
        reviewer_kinds = [n["kind"] for n in reviewer.json()["notifications"]]
        assert "review_recorded" not in reviewer_kinds

    def test_mark_read_and_unread_filter(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        submit_contribution(client, tokens["alice"])
        result = client.get("/api/v1/notifications",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        nid = result.json()["notifications"][0]["notification_id"]
        # отметить прочитанным
        marked = client.post(
            "/api/v1/notifications/read", json={"notification_ids": [nid]},
            headers={"Authorization": f"Bearer {tokens['alice']}"})
        assert marked.status_code == 200
        unread = client.get("/api/v1/notifications?unread_only=true",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        assert unread.json()["total"] == 0
        assert unread.json()["unread"] == 0
        # чужие уведомления не читаются
        other = client.get("/api/v1/notifications?unread_only=true",
                           headers={"Authorization":
                                    f"Bearer {tokens['bob']}"})
        assert other.json()["total"] == 0

    def test_notifications_require_auth(self, hub_app):
        _, client = hub_app
        assert client.get("/api/v1/notifications").status_code == 401

    def test_state_change_notification_on_evidence(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        result = client.get("/api/v1/notifications",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        kinds = [n["kind"] for n in result.json()["notifications"]]
        assert "contribution_state_changed" in kinds


class TestHistory:
    """Просмотр истории изменений (DEV-002 §1)."""

    def test_task_history(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        submit_contribution(client, tokens["alice"])
        result = client.get("/api/v1/tasks/T1/history",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        assert result.status_code == 200
        data = result.json()
        assert data["task_id"] == "T1"
        assert data["events"], "события задачи записаны"
        assert len(data["contributions"]) == 1
        assert data["contributions"][0]["contribution_id"] == "C1"

    def test_contribution_history_full_lifecycle(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        result = client.get(
            "/api/v1/contributions/C1/history",
            headers={"Authorization": f"Bearer {tokens['alice']}"})
        assert result.status_code == 200
        data = result.json()
        assert data["state"] == "merged"
        assert data["events"], "события вклада записаны"
        assert len(data["reviews"]) == 1
        assert data["external_evidence"]["kind"] == "pr_merged"

    def test_history_404_unknown(self, users):
        _, client, tokens = users
        assert client.get("/api/v1/tasks/no-such/history",
                          headers={"Authorization":
                                   f"Bearer {tokens['alice']}"}).status_code == 404
        assert client.get("/api/v1/contributions/no-such/history",
                          headers={"Authorization":
                                   f"Bearer {tokens['alice']}"}).status_code == 404


class TestContributionsListing:
    """Список вкладов с фильтрами (для своих вкладов и очереди ревью)."""

    def test_mine_filter(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        assert submit_contribution(client, tokens["alice"], "C1") \
            .status_code == 201
        assert submit_contribution(client, tokens["carol"], "C2") \
            .status_code == 201
        mine = client.get("/api/v1/contributions?mine=true",
                          headers={"Authorization":
                                   f"Bearer {tokens['alice']}"})
        assert mine.status_code == 200
        ids = [c["contribution_id"]
               for c in mine.json()["contributions"]]
        assert ids == ["C1"]
        # приватный author_id не возвращается
        assert "author_id" not in mine.json()["contributions"][0]

    def test_state_filter_for_review_queue(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        submit_contribution(client, tokens["alice"], "C1")
        submit_contribution(client, tokens["alice"], "C2")
        # C1 получает ревью → needs_changes; C2 остаётся submitted
        client.post("/api/v1/reviews", json={
            "contribution_id": "C1", "decision": "changes_requested",
            "reasons": "Доработать критерий", "artifact_digest": "a" * 64},
            headers={"Authorization": f"Bearer {tokens['bob']}",
                     "Idempotency-Key": "rev-c1"})
        queue = client.get("/api/v1/contributions?state=submitted",
                           headers={"Authorization":
                                    f"Bearer {tokens['bob']}"})
        ids = [c["contribution_id"] for c in queue.json()["contributions"]]
        assert ids == ["C2"]

    def test_mine_requires_auth(self, users):
        _, client, _ = users
        assert client.get("/api/v1/contributions?mine=true").status_code == 401


class TestModerationQueue:
    """Очередь жалоб со снимками целевого объекта (DEV-002 §1)."""

    def _report_discussion(self, client, tokens):
        publish_task(client, tokens["alice"])
        post = client.post("/api/v1/discussions",
                            json={"post": {"task_id": "T1",
                                           "body": "Спорное сообщение"}},
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}",
                                     "Idempotency-Key": "post-1"})
        post_id = post.json()["post_id"]
        report = client.post("/api/v1/reports",
                             json={"report": {
                                 "target_type": "discussion",
                                 "target_id": post_id,
                                 "reason": "Нарушение правил сообщества"}},
                             headers={"Authorization":
                                      f"Bearer {tokens['carol']}",
                                      "Idempotency-Key": "rep-1"})
        assert report.status_code == 201, report.text
        return post_id, report.json()["report_id"]

    def test_report_captures_target_snapshot(self, users):
        app, client, tokens = users
        post_id, report_id = self._report_discussion(client, tokens)
        queue = client.get("/api/v1/reports",
                          headers={"Authorization":
                                   f"Bearer {tokens['bob']}"})
        assert queue.status_code == 200
        report = queue.json()["reports"][0]
        assert report["target_snapshot"]["body"] == "Спорное сообщение"

    def test_moderator_sees_queue_user_forbidden(self, users):
        app, client, tokens = users
        self._report_discussion(client, tokens)
        assert client.get("/api/v1/reports",
                          headers={"Authorization":
                                   f"Bearer {tokens['carol']}"}
                          ).status_code == 403
        queue = client.get("/api/v1/reports",
                           headers={"Authorization": f"Bearer {tokens['bob']}"})
        assert queue.status_code == 200
        assert queue.json()["total"] == 1

    def test_resolve_with_hide_action_hides_post(self, users):
        app, client, tokens = users
        post_id, report_id = self._report_discussion(client, tokens)
        resolved = client.post(
            f"/api/v1/reports/{report_id}/resolve",
            json={"resolution": "Сообщение скрыто за нарушение",
                  "action": "hide_discussion"},
            headers={"Authorization": f"Bearer {tokens['bob']}"})
        assert resolved.status_code == 200
        posts = client.get("/api/v1/discussions?task_id=T1",
                           headers={"Authorization":
                                    f"Bearer {tokens['alice']}"})
        assert posts.json()["total"] == 0, "скрытый пост не виден"
        # репортёр получил уведомление о решении
        notifs = client.get("/api/v1/notifications",
                            headers={"Authorization":
                                     f"Bearer {tokens['carol']}"})
        kinds = [n["kind"] for n in notifs.json()["notifications"]]
        assert "report_resolved" in kinds

    def test_report_detail_endpoint(self, users):
        app, client, tokens = users
        _, report_id = self._report_discussion(client, tokens)
        detail = client.get(f"/api/v1/reports/{report_id}",
                            headers={"Authorization":
                                     f"Bearer {tokens['bob']}"})
        assert detail.status_code == 200
        assert detail.json()["status"] == "open"


class TestSkillExchange:
    """Обмен навыками между экземплярами (DEV-002 §3)."""

    def _publishable(self, cid="C1"):
        return {"name": "Demo Skill", "source_contribution_id": cid,
                "applicability": "Автоматизация X", "tests_ref": "t#1",
                "consent_ref": "consent-1", "payload": {"spec": {"x": 1}},
                "tags": ["demo", "core"],
                "compatibility": {"dkp_ce_min": "0.1.0",
                                  "dkp_ce_max": "0.3.0"},
                "dependencies": [], "metadata": {"author": "alice"}}

    def test_publish_requires_accepted_contribution(self, users):
        app, client, tokens = users
        publish_task(client, tokens["alice"])
        submit_contribution(client, tokens["alice"])
        result = client.post("/api/v1/skills",
                             json={"skill": self._publishable()},
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}",
                                      "Idempotency-Key": "sk-1"})
        assert result.status_code == 409
        assert result.json()["error"] == "invalid_state"

    def test_only_author_publishes(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        result = client.post("/api/v1/skills",
                             json={"skill": self._publishable()},
                             headers={"Authorization": f"Bearer {tokens['bob']}",
                                      "Idempotency-Key": "sk-bob"})
        assert result.status_code == 403

    def test_publish_and_versioning_lineage(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        first = client.post("/api/v1/skills",
                            json={"skill": self._publishable()},
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}",
                                     "Idempotency-Key": "sk-1"})
        assert first.status_code == 201, first.text
        skill_id = first.json()["skill"]["skill_id"]
        assert first.json()["skill"]["version"] == 1
        # дубликат того же имени v1 → конфликт
        dup = client.post("/api/v1/skills",
                          json={"skill": self._publishable()},
                          headers={"Authorization":
                                   f"Bearer {tokens['alice']}",
                                   "Idempotency-Key": "sk-2"})
        assert dup.status_code == 409
        # новая версия через /versions
        v2_data = dict(self._publishable())
        v2_data["applicability"] = "Автоматизация X v2"
        second = client.post(
            f"/api/v1/skills/{skill_id}/versions", json={"skill": v2_data},
            headers={"Authorization": f"Bearer {tokens['alice']}",
                     "Idempotency-Key": "sk-3"})
        assert second.status_code == 201, second.text
        v2_id = second.json()["skill"]["skill_id"]
        assert second.json()["skill"]["version"] == 2
        assert second.json()["skill"]["supersedes"] == skill_id
        # lineage: полная история версий
        lineage = client.get(f"/api/v1/skills/{v2_id}/versions",
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}"})
        versions = [v["version"] for v in lineage.json()["versions"]]
        assert versions == [1, 2]
        assert lineage.json()["origin"]["source_contribution_id"] == "C1"
        # каталог по умолчанию — только последняя активная версия
        catalog = client.get(
            "/api/v1/skills", params={"latest_only": "true"},
            headers={"Authorization": f"Bearer {tokens['alice']}"})
        names = [s["name"] for s in catalog.json()["skills"]]
        assert names.count("Demo Skill") == 1
        assert catalog.json()["skills"][0]["version"] == 2

    def test_dependency_validation(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        first = client.post("/api/v1/skills",
                            json={"skill": self._publishable()},
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}",
                                     "Idempotency-Key": "sk-1"})
        skill_id = first.json()["skill"]["skill_id"]
        # зависимость от существующего активного навыка — ок
        dependent = dict(self._publishable())
        dependent["name"] = "Dependent Skill"
        dependent["dependencies"] = [
            {"skill_id": skill_id, "version_min": 1, "version_max": 5}]
        result = client.post("/api/v1/skills", json={"skill": dependent},
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}",
                                      "Idempotency-Key": "sk-dep"})
        assert result.status_code == 201, result.text
        # зависимость от несуществующего навыка → отказ
        broken = dict(dependent)
        broken["name"] = "Broken Skill"
        broken["dependencies"] = [
            {"skill_id": "no-such-skill", "version_min": 1}]
        result = client.post("/api/v1/skills", json={"skill": broken},
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}",
                                      "Idempotency-Key": "sk-broken"})
        assert result.status_code == 409
        assert result.json()["error"] == "dependency_unmet"

    def test_compatibility_schema_validation(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        bad = dict(self._publishable())
        bad["compatibility"] = {"dkp_ce_min": "not-semver"}
        result = client.post("/api/v1/skills", json={"skill": bad},
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}",
                                      "Idempotency-Key": "sk-bad"})
        assert result.status_code == 400

    def test_package_download_and_search(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        first = client.post("/api/v1/skills",
                            json={"skill": self._publishable()},
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}",
                                     "Idempotency-Key": "sk-1"})
        skill_id = first.json()["skill"]["skill_id"]
        package = client.get(f"/api/v1/skills/{skill_id}/package",
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}"})
        assert package.status_code == 200
        zf = zipfile.ZipFile(io.BytesIO(package.content))
        assert set(zf.namelist()) == {"skill.json", "payload.json", "README.md"}
        manifest = json.loads(zf.read("skill.json"))
        assert manifest["name"] == "Demo Skill"
        assert manifest["origin_hub_skill_id"] == skill_id
        assert manifest["tags"] == ["demo", "core"]
        assert manifest["compatibility"]["dkp_ce_min"] == "0.1.0"
        # поиск по подстроке и тегу
        found = client.get("/api/v1/skills", params={"q": "demo"},
                           headers={"Authorization":
                                    f"Bearer {tokens['alice']}"})
        assert found.json()["total"] == 1
        by_tag = client.get("/api/v1/skills", params={"tag": "core"},
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        assert by_tag.json()["total"] == 1
        by_missing_tag = client.get("/api/v1/skills", params={"tag": "nope"},
                                    headers={"Authorization":
                                             f"Bearer {tokens['alice']}"})
        assert by_missing_tag.json()["total"] == 0

    def test_revoke_notifies_author_and_quarantines(self, users):
        app, client, tokens = users
        merged_contribution(client, tokens)
        first = client.post("/api/v1/skills",
                            json={"skill": self._publishable()},
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}",
                                     "Idempotency-Key": "sk-1"})
        skill_id = first.json()["skill"]["skill_id"]
        revoked = client.post(
            f"/api/v1/skills/{skill_id}/revoke", json={"reason": "Битые тесты"},
            headers={"Authorization": f"Bearer {tokens['bob']}"})
        assert revoked.status_code == 200
        notifs = client.get("/api/v1/notifications",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        kinds = [n["kind"] for n in notifs.json()["notifications"]]
        assert "skill_state_changed" in kinds
        # отозванный навык исчезает из активного каталога
        catalog = client.get("/api/v1/skills",
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}"})
        assert catalog.json()["total"] == 0


class TestBackupRestore:
    """Резервное копирование и восстановление (DEV-002 §2)."""

    def test_backup_restore_roundtrip(self, users, tmp_path, monkeypatch):
        app, client, tokens = users
        monkeypatch.setenv("DKP_CE_HUB_BACKUP_DIR", str(tmp_path / "backups"))
        merged_contribution(client, tokens)
        before = client.get("/api/v1/tasks/T1",
                            headers={"Authorization":
                                     f"Bearer {tokens['alice']}"})
        backup = client.post("/api/v1/admin/backup", json={},
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}"})
        assert backup.status_code == 200, backup.text
        info = backup.json()
        assert info["content_sha256"]
        assert info["row_counts"]["hub_tasks"] == 1
        # снапшот в списке
        listing = client.get("/api/v1/admin/backups",
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}"})
        assert listing.json()["backups"][0]["digest_ok"] is True
        # восстановление без флага оператора → 403; без confirm → 400;
        # с обоими — восстановление
        name = listing.json()["backups"][0]["name"]
        assert client.post(
            "/api/v1/admin/restore", json={"path": name, "confirm": True},
            headers={"Authorization": f"Bearer {tokens['alice']}"}
        ).status_code == 403
        monkeypatch.setenv("DKP_CE_HUB_ALLOW_RESTORE", "1")
        assert client.post(
            "/api/v1/admin/restore", json={"path": name},
            headers={"Authorization": f"Bearer {tokens['alice']}"}
        ).status_code == 400
        restored = client.post(
            "/api/v1/admin/restore", json={"path": name, "confirm": True},
            headers={"Authorization": f"Bearer {tokens['alice']}"})
        assert restored.status_code == 200, restored.text
        assert restored.json()["row_counts"]["hub_tasks"] == 1
        after = client.get("/api/v1/tasks/T1",
                           headers={"Authorization":
                                    f"Bearer {tokens['alice']}"})
        assert after.json() == before.json()

    def test_restore_rejects_path_traversal(self, users, tmp_path, monkeypatch):
        app, client, tokens = users
        monkeypatch.setenv("DKP_CE_HUB_BACKUP_DIR", str(tmp_path))
        monkeypatch.setenv("DKP_CE_HUB_ALLOW_RESTORE", "1")
        for bad_path in ("/etc/passwd", "../../etc/passwd", ""):
            result = client.post(
                "/api/v1/admin/restore",
                json={"path": bad_path, "confirm": True},
                headers={"Authorization": f"Bearer {tokens['alice']}"})
            assert result.status_code == 400, bad_path

    def test_backup_requires_admin(self, users, tmp_path, monkeypatch):
        _, client, tokens = users
        monkeypatch.setenv("DKP_CE_HUB_BACKUP_DIR", str(tmp_path))
        assert client.post("/api/v1/admin/backup", json={},
                           headers={"Authorization":
                                    f"Bearer {tokens['carol']}"}
                           ).status_code == 403

    def test_backup_module_roundtrip_direct(self, hub_app, tmp_path):
        """Прямой вызов модуля бэкапа: снапшот → изменение → восстановление."""
        from dkp_ce_hub.backup import (BackupError, backup_to_file,
                                       restore_from_file, verify_backup_file)
        app, _ = hub_app
        path = str(tmp_path / "snap.json")
        info = backup_to_file(app.state.engine, path)
        assert info["row_counts"]["hub_users"] == 0
        assert verify_backup_file(path)["digest_ok"] is True
        # повреждение файла ломает контрольную сумму
        with open(path, "r", encoding="utf-8") as fh:
            snapshot = json.load(fh)
        snapshot["tables"]["hub_users"] = [{"id": "fake"}]
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh)
        assert verify_backup_file(path)["digest_ok"] is False
        with pytest.raises(BackupError):
            restore_from_file(app.state.engine, path, confirm=True)
        with pytest.raises(BackupError):
            restore_from_file(app.state.engine, path, confirm=False)


class TestMigrations:
    """Миграции v0.1.0 → v0.2.0 на существующей установке (DEV-002 §2)."""

    def test_upgrade_v010_database(self, tmp_path):
        """Схема v0.1.0 (без новых колонок/таблиц) обновляется до v0.2.0."""
        from sqlalchemy import create_engine, inspect
        from dkp_ce_hub import db as hub_db
        from dkp_ce_hub.migrations import (LATEST_SCHEMA_VERSION,
                                           applied_versions, apply_migrations)
        engine = create_engine(f"sqlite:///{tmp_path}/v010.sqlite")
        # схема v0.1.0: старые модели БЕЗ новых колонок — создаём
        # через SQL старой формы (как выглядела v0.1.0)
        from dkp_ce_hub.db import Base
        # удаляем новые колонки у модели — эмулируем старую таблицу
        skills_v010_columns = [
            "skill_id", "source_contribution_id", "name", "version",
            "applicability", "tests_ref", "license", "consent_ref",
            "signature_status", "state", "payload", "created_at"]
        reports_v010_columns = [
            "report_id", "reporter_id", "target_type", "target_id",
            "reason", "status", "resolution", "resolved_by", "created_at"]
        with engine.begin() as conn:
            conn.execute(__import__("sqlalchemy").text(
                "CREATE TABLE hub_skills (skill_id VARCHAR(36) PRIMARY KEY, "
                + ", ".join(
                    f"{c} VARCHAR(200)" for c in skills_v010_columns[1:])
                + ")"))
            conn.execute(__import__("sqlalchemy").text(
                "CREATE TABLE hub_reports (report_id VARCHAR(36) PRIMARY KEY, "
                + ", ".join(
                    f"{c} VARCHAR(200)" for c in reports_v010_columns[1:])
                + ")"))
        # применяем миграции
        applied = apply_migrations(engine)
        assert applied, "миграции применились"
        assert LATEST_SCHEMA_VERSION in applied_versions(engine)
        inspector = inspect(engine)
        skill_columns = {c["name"] for c in
                         inspector.get_columns("hub_skills")}
        for column in ("metadata_json", "tags", "compatibility",
                       "dependencies", "supersedes", "author_id"):
            assert column in skill_columns, column
        report_columns = {c["name"] for c in
                          inspector.get_columns("hub_reports")}
        assert "target_snapshot" in report_columns
        # таблица уведомлений создана
        assert inspector.has_table("hub_notifications")
        # повторный запуск — no-op
        assert apply_migrations(engine) == []
        # create_app на обновлённой БД работает
        from dkp_ce_hub.app import create_app
        app = create_app(db_url=f"sqlite:///{tmp_path}/v010.sqlite")
        from fastapi.testclient import TestClient
        client = TestClient(app)
        assert client.get("/api/v1/health").json()["status"] == "healthy"

    def test_fresh_database_records_migrations(self, tmp_path):
        from dkp_ce_hub.migrations import (LATEST_SCHEMA_VERSION,
                                           applied_versions, apply_migrations)
        from dkp_ce_hub.app import create_app
        url = f"sqlite:///{tmp_path}/fresh.sqlite"
        create_app(db_url=url)
        assert LATEST_SCHEMA_VERSION in applied_versions(
            __import__("sqlalchemy").create_engine(url))


class TestConcurrentClients:
    """Одновременное взаимодействие нескольких клиентов (DEV-002 §2).

    Файловая SQLite (как в многопользовательском deployment через
    docker-compose — PostgreSQL): запросы идут параллельно из разных
    потоков TestClient, соединения независимы, записи сериализуются
    блокировкой файла.
    """

    @pytest.fixture()
    def file_hub(self, tmp_path):
        from fastapi.testclient import TestClient
        from dkp_ce_hub.app import create_app
        app = create_app(db_url=f"sqlite:///{tmp_path}/hub.sqlite")
        client = TestClient(app)
        tokens = {}
        for name in ("alice", "bob"):
            reg = client.post("/api/v1/auth/register",
                              json={"username": name,
                                    "password": "passw0rd123"})
            tokens[name] = reg.json()["access_token"]
        return app, client, tokens

    def test_parallel_submissions(self, file_hub):
        """Потоки-клиенты одновременно отправляют вклады — без потерь."""
        import threading
        app, client, tokens = file_hub
        publish_task(client, tokens["alice"])
        results = []
        errors = []

        def submit(index: int):
            try:
                response = submit_contribution(
                    client, tokens["alice"], f"parallel-{index}")
                results.append(response.status_code)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=submit, args=(i,))
                   for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not errors, errors
        assert results.count(201) == 8, results
        listing = client.get("/api/v1/contributions?task_id=T1",
                             headers={"Authorization":
                                      f"Bearer {tokens['alice']}"})
        assert listing.json()["total"] == 8

    def test_parallel_reads_and_writes(self, file_hub):
        """Чтения не блокируются записями и наоборот."""
        import threading
        app, client, tokens = file_hub
        publish_task(client, tokens["alice"])
        submit_contribution(client, tokens["alice"])
        stop = threading.Event()
        read_errors = []

        def reader():
            while not stop.is_set():
                try:
                    response = client.get(
                        "/api/v1/tasks",
                        headers={"Authorization":
                                 f"Bearer {tokens['alice']}"})
                    assert response.status_code == 200
                except Exception as exc:  # noqa: BLE001
                    read_errors.append(exc)
                    return

        threads = [threading.Thread(target=reader) for _ in range(4)]
        for thread in threads:
            thread.start()
        for index in range(5):
            submit_contribution(client, tokens["alice"], f"mixed-{index}")
        stop.set()
        for thread in threads:
            thread.join(timeout=5)
        assert not read_errors, read_errors
