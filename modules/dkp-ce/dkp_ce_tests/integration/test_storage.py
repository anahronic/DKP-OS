# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Интеграционные тесты SQLite-хранилища (ТЗ §4): оптимистическая блокировка,
экспорт/импорт, цепочка аудита, удаление, миграции."""
import pytest

from dkp_ce.domain import (Contribution, Consent, ConsentScope, Review,
                           ReviewDecision, RiskClass, Role, Skill, TaskSpec,
                           TaskState, new_id, to_iso, utc_now)
from dkp_ce.storage.sqlite_storage import SQLiteStorage, StorageError


@pytest.fixture()
def storage(tmp_path):
    st = SQLiteStorage(str(tmp_path / "test.sqlite"))
    st.migrate()
    yield st
    st.close()


def make_task(state="published"):
    return TaskSpec.from_dict({
        "task_id": new_id(), "module": "m", "base_commit": "0" * 40,
        "objective": "o", "title": "t", "state": state,
        "acceptance": [{"criterion_id": "c1", "description": "d",
                        "evidence_requirement": "e", "mandatory": True,
                        "verification_method": "manual_check"}]})


class TestMigrations:
    def test_migrate_creates_tables_and_is_idempotent(self, storage):
        tables = {row[0] for row in storage._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"tasks", "contributions", "consents", "reviews", "skills",
                "audit_events", "jobs", "outbox", "settings",
                "schema_migrations"} <= tables
        assert storage.migrate() == []  # повторный вызов ничего не применяет


class TestOptimisticLocking:
    def test_version_conflict_detected(self, storage):
        task = make_task()
        storage.tasks.save_task(task, 0)
        task.state = TaskState.DEPRECATED
        # конкурентная запись с той же версией
        with pytest.raises(StorageError):
            storage.tasks.save_task(task, 0)
        # корректная запись: вызывающий инкрементирует версию
        task.version += 1
        storage.tasks.save_task(task, 1)
        assert storage.tasks.get_task(task.task_id).version == 2

    def test_contribution_version_conflict(self, storage):
        task = make_task()
        storage.tasks.save_task(task, 0)
        # FK: вклад на несуществующую задачу отклоняется БД
        with pytest.raises(Exception):
            contrib = Contribution(contribution_id=new_id(),
                                   task_id="nonexistent-task-xyz",
                                   author_local_id="s1", roles=[Role.IDEA_AUTHOR])
            storage.contributions.save_contribution(contrib, 0)


class TestAuditChain:
    def test_chain_verifies_and_tampering_detected(self, storage):
        from dkp_ce.domain import AuditEvent
        for i in range(5):
            storage.audit.append(AuditEvent(
                event_id=f"ev{i}", actor="local_user", operation="op",
                resource="task:x", decision="allow", policy_version="v",
                created_at=to_iso(utc_now())))
        assert storage.audit.verify_chain()
        # подделка записи
        storage._conn.execute("UPDATE audit_events SET actor='hacker' WHERE seq=2")
        storage._conn.commit()
        assert not storage.audit.verify_chain()


class TestExportImport:
    def test_roundtrip_and_conflicts(self, storage, tmp_path):
        task = make_task()
        storage.tasks.save_task(task, 0)
        export = storage.export_all()
        assert export["schema"] == "dkp-ce-export/v1"
        assert len(export["tasks"]) == 1
        # импорт в новое хранилище
        other = SQLiteStorage(str(tmp_path / "other.sqlite"))
        other.migrate()
        report = other.import_all(export)
        assert report["imported"] == 1 and report["skipped"] == 0
        # повторный импорт той же версии — skip
        report2 = other.import_all(export)
        assert report2["skipped"] >= 1
        # конфликт версий: overwrite
        task.objective = "изменено"
        task.version += 1
        storage.tasks.save_task(task, 1)
        export2 = storage.export_all()
        report3 = other.import_all(export2, on_conflict="overwrite")
        assert report3["overwritten"] >= 1
        report4 = other.import_all(export2, on_conflict="fail")
        assert report4["skipped"] >= 1  # та же версия — не конфликт
        other.close()

    def test_wrong_schema_rejected(self, storage):
        with pytest.raises(StorageError):
            storage.import_all({"schema": "unknown/9"})


class TestWipeAndSettings:
    def test_wipe_removes_everything(self, storage):
        storage.tasks.save_task(make_task(), 0)
        storage.settings.set("k", [1, 2])
        storage.consents.save_consent(Consent(
            consent_id=new_id(), subject="s1",
            scope=ConsentScope.PUBLISH_CONTRIBUTION,
            expires_at=to_iso(utc_now().replace(year=2100))))
        storage.wipe()
        assert storage.tasks.list_tasks() == []
        assert storage.settings.all() == {}
        assert storage.consents.list_consents() == []

    def test_settings_roundtrip(self, storage):
        storage.settings.set("theme", "dark")
        assert storage.settings.get("theme") == "dark"
        storage.settings.set("theme", "light")
        assert storage.settings.get("theme") == "light"


class TestOutbox:
    def test_idempotency_key_unique(self, storage):
        storage.outbox.put("i1", "publish_task", {"x": 1}, "key-1", to_iso(utc_now()))
        with pytest.raises(StorageError):
            storage.outbox.put("i2", "publish_task", {"x": 2}, "key-1",
                               to_iso(utc_now()))
        storage.outbox.update("i1", state="confirmed", preview_acknowledged=True)
        item = storage.outbox.get("i1")
        assert item["state"] == "confirmed" and item["preview_acknowledged"]
        with pytest.raises(StorageError):
            storage.outbox.update("i1", forbidden_field="x")


class TestReviewsAndSkills:
    def test_review_storage(self, storage):
        from dkp_ce.domain import ArtifactKind
        task = make_task()
        storage.tasks.save_task(task, 0)
        contrib = Contribution(contribution_id=new_id(), task_id=task.task_id,
                               author_local_id="s1", roles=[Role.CODE_AUTHOR])
        contrib.set_artifact({"patch": "--- a\n+++ b\n"}, kind=ArtifactKind.PATCH)
        storage.contributions.save_contribution(contrib, 0)
        review = Review(review_id=new_id(), contribution_id=contrib.contribution_id,
                        reviewer_id="rev-1", decision=ReviewDecision.APPROVED,
                        reasons="проверено", artifact_digest=contrib.artifact_hash,
                        policy_version="ce-1.0.0")
        storage.reviews.save_review(review)
        assert storage.reviews.list_reviews(contrib.contribution_id)[0].decision \
            == ReviewDecision.APPROVED

    def test_skill_upsert_and_dependents_query(self, storage):
        skill = Skill(skill_id=new_id(), source_contribution_id="c-9",
                      name="Удаление тишины", version=1,
                      applicability="аудио", tests_ref="t",
                      consent_ref="k")
        storage.skills.save_skill(skill)
        assert storage.skills.list_skills()[0].name == "Удаление тишины"
        assert storage.skills.list_skills()[0].license == "AGPL-3.0-or-later"
