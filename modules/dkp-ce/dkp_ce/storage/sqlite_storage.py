# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQLite-хранилище DKP-CE: репозитории агрегатов, аудит, outbox, настройки.

Свойства (ТЗ §4): UTC-время, UUID, оптимистическая блокировка (version),
внешние ключи, транзакционные изменения; экспорт/импорт со схемной валидацией
и обработкой конфликтов; удаление и отзыв. Аудит — append-only с цепочкой
integrity-хешей: подделка любой записи детектируется ``verify_chain``.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Any, Optional

from dkp_ce.domain import (AuditEvent, Consent, Contribution, Evidence, Job,
                          JobBudget, JobStatus, Review, Skill, TaskSpec,
                          DomainErrorCode, Error, sha256_hex, to_iso, utc_now)
from dkp_ce.domain.model import (AcceptanceCriterion, AIProvenance, Attachment,
                                 ConsentScope, EvidenceStatus, Role)
from .migrations import MIGRATIONS


class StorageError(Exception):
    """Ошибка хранилища (конфликт версии, сбой)."""


# ---------------------------------------------------------------------------
# Репозитории
# ---------------------------------------------------------------------------

class TaskRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def save_task(self, task: TaskSpec, expected_version: int) -> None:
        data = task.to_dict()
        with self._lock:
            cur = self._conn.execute("SELECT version FROM tasks WHERE task_id=?",
                                     (task.task_id,))
            row = cur.fetchone()
            if row is None:
                if expected_version != 0:
                    raise StorageError(f"Задача {task.task_id} не найдена (expected 0)")
                self._conn.execute(
                    """INSERT INTO tasks (task_id, module, base_commit, objective, title,
                       acceptance_json, risk_class, prerequisites_json, license, state, language,
                       claimed_skills_json, estimated_minutes, contribution_type, version,
                       created_at, updated_at, content_hash)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (data["task_id"], data["module"], data["base_commit"], data["objective"],
                     data["title"], json.dumps(data["acceptance"], ensure_ascii=False),
                     data["risk_class"], json.dumps(data["prerequisites"]), data["license"],
                     data["state"], data["language"], json.dumps(data["claimed_skills"]),
                     data["estimated_minutes"], data["contribution_type"], task.version,
                     data["created_at"], data["updated_at"], task.content_hash()))
            else:
                if row[0] != expected_version:
                    raise StorageError(
                        f"Конфликт версии задачи {task.task_id}: ожидалась {expected_version}, в БД {row[0]}")
                self._conn.execute(
                    """UPDATE tasks SET module=?, base_commit=?, objective=?, title=?,
                       acceptance_json=?, risk_class=?, prerequisites_json=?, license=?, state=?,
                       language=?, claimed_skills_json=?, estimated_minutes=?, contribution_type=?,
                       version=?, updated_at=?, content_hash=? WHERE task_id=? AND version=?""",
                    (data["module"], data["base_commit"], data["objective"], data["title"],
                     json.dumps(data["acceptance"], ensure_ascii=False), data["risk_class"],
                     json.dumps(data["prerequisites"]), data["license"], data["state"],
                     data["language"], json.dumps(data["claimed_skills"]), data["estimated_minutes"],
                     data["contribution_type"], task.version, data["updated_at"],
                     task.content_hash(), task.task_id, expected_version))
            self._conn.commit()

    def get_task(self, task_id: str) -> Optional[TaskSpec]:
        cur = self._conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,))
        row = cur.fetchone()
        return self._row_to_task(row) if row else None

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> TaskSpec:
        return TaskSpec.from_dict({
            "task_id": row["task_id"], "module": row["module"],
            "base_commit": row["base_commit"], "objective": row["objective"],
            "title": row["title"], "acceptance": json.loads(row["acceptance_json"]),
            "risk_class": row["risk_class"], "prerequisites": json.loads(row["prerequisites_json"]),
            "license": row["license"], "state": row["state"], "language": row["language"],
            "claimed_skills": json.loads(row["claimed_skills_json"]),
            "estimated_minutes": row["estimated_minutes"],
            "contribution_type": row["contribution_type"], "version": row["version"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        })

    def list_tasks(self) -> list[TaskSpec]:
        cur = self._conn.execute("SELECT * FROM tasks ORDER BY created_at DESC")
        return [self._row_to_task(r) for r in cur.fetchall()]

    def delete_task(self, task_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM tasks WHERE task_id=?", (task_id,))
            self._conn.commit()


class ContributionRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def _to_row(self, contrib: Contribution) -> tuple:
        d = contrib.to_dict()
        return (d["contribution_id"], d["task_id"], d["author_alias"], d["author_local_id"],
                json.dumps(d["roles"]), d["consent_ref"], d["artifact_kind"], d["artifact_hash"],
                json.dumps(d["artifact"], ensure_ascii=False),
                json.dumps([a.to_dict() for a in contrib.attachments]),
                json.dumps([e.to_dict() for e in contrib.test_evidence]),
                json.dumps([p.to_dict() for p in contrib.model_provenance]),
                json.dumps(d["review_refs"]), d["state"], contrib.version,
                d["created_at"], d["updated_at"])

    def save_contribution(self, contrib: Contribution, expected_version: int) -> None:
        data = self._to_row(contrib)
        with self._lock:
            cur = self._conn.execute(
                "SELECT version FROM contributions WHERE contribution_id=?",
                (contrib.contribution_id,))
            row = cur.fetchone()
            if row is None:
                if expected_version != 0:
                    raise StorageError(f"Вклад {contrib.contribution_id} не найден")
                self._conn.execute(
                    """INSERT INTO contributions (contribution_id, task_id, author_alias,
                       author_local_id, roles_json, consent_ref, artifact_kind, artifact_hash,
                       artifact_json, attachments_json, test_evidence_json,
                       model_provenance_json, review_refs_json, state, version, created_at,
                       updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", data)
            else:
                if row[0] != expected_version:
                    raise StorageError(
                        f"Конфликт версии вклада {contrib.contribution_id}: "
                        f"ожидалась {expected_version}, в БД {row[0]}")
                self._conn.execute(
                    """UPDATE contributions SET task_id=?, author_alias=?, author_local_id=?,
                       roles_json=?, consent_ref=?, artifact_kind=?, artifact_hash=?,
                       artifact_json=?, attachments_json=?, test_evidence_json=?,
                       model_provenance_json=?, review_refs_json=?, state=?, version=?,
                       updated_at=? WHERE contribution_id=? AND version=?""",
                    (*data[1:15], data[16], contrib.contribution_id, expected_version))
            self._conn.commit()

    @staticmethod
    def _row_to_contribution(row: sqlite3.Row) -> Contribution:
        return Contribution.from_dict({
            "contribution_id": row["contribution_id"], "task_id": row["task_id"],
            "author_alias": row["author_alias"], "author_local_id": row["author_local_id"],
            "roles": json.loads(row["roles_json"]), "consent_ref": row["consent_ref"],
            "artifact_kind": row["artifact_kind"], "artifact_hash": row["artifact_hash"],
            "artifact": json.loads(row["artifact_json"]),
            "attachments": json.loads(row["attachments_json"]),
            "test_evidence": json.loads(row["test_evidence_json"]),
            "model_provenance": json.loads(row["model_provenance_json"]),
            "review_refs": json.loads(row["review_refs_json"]), "state": row["state"],
            "version": row["version"], "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        })

    def get_contribution(self, contribution_id: str) -> Optional[Contribution]:
        cur = self._conn.execute("SELECT * FROM contributions WHERE contribution_id=?",
                                 (contribution_id,))
        row = cur.fetchone()
        return self._row_to_contribution(row) if row else None

    def list_contributions(self, task_id: Optional[str] = None) -> list[Contribution]:
        if task_id is None:
            cur = self._conn.execute("SELECT * FROM contributions ORDER BY created_at DESC")
        else:
            cur = self._conn.execute(
                "SELECT * FROM contributions WHERE task_id=? ORDER BY created_at DESC",
                (task_id,))
        return [self._row_to_contribution(r) for r in cur.fetchall()]

    def delete_contribution(self, contribution_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM contributions WHERE contribution_id=?",
                               (contribution_id,))
            self._conn.commit()


class ConsentRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def save_consent(self, consent: Consent) -> None:
        d = consent.to_dict()
        with self._lock:
            self._conn.execute(
                """INSERT INTO consents (consent_id, subject, scope, expires_at, revoked_at,
                   version, created_at) VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(consent_id) DO UPDATE SET revoked_at=excluded.revoked_at,
                   expires_at=excluded.expires_at, version=excluded.version""",
                (d["consent_id"], d["subject"], d["scope"], d["expires_at"],
                 d["revoked_at"], d["version"], d["created_at"]))
            self._conn.commit()

    def get_consent(self, consent_id: str) -> Optional[Consent]:
        cur = self._conn.execute("SELECT * FROM consents WHERE consent_id=?", (consent_id,))
        row = cur.fetchone()
        return Consent.from_dict({
            "consent_id": row["consent_id"], "subject": row["subject"], "scope": row["scope"],
            "expires_at": row["expires_at"], "revoked_at": row["revoked_at"],
            "version": row["version"], "created_at": row["created_at"],
        }) if row else None

    def list_consents(self, subject: Optional[str] = None) -> list[Consent]:
        if subject is None:
            cur = self._conn.execute("SELECT * FROM consents ORDER BY created_at DESC")
        else:
            cur = self._conn.execute(
                "SELECT * FROM consents WHERE subject=? ORDER BY created_at DESC", (subject,))
        result = []
        for row in cur.fetchall():
            result.append(Consent.from_dict({
                "consent_id": row["consent_id"], "subject": row["subject"],
                "scope": row["scope"], "expires_at": row["expires_at"],
                "revoked_at": row["revoked_at"], "version": row["version"],
                "created_at": row["created_at"]}))
        return result


class ReviewRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def save_review(self, review: Review) -> None:
        d = review.to_dict()
        with self._lock:
            self._conn.execute(
                """INSERT INTO reviews (review_id, contribution_id, reviewer_id, decision,
                   reasons, artifact_digest, policy_version, created_at)
                   VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(review_id) DO NOTHING""",
                (d["review_id"], d["contribution_id"], d["reviewer_id"], d["decision"],
                 d["reasons"], d["artifact_digest"], d["policy_version"], d["created_at"]))
            self._conn.commit()

    def get_review(self, review_id: str) -> Optional[Review]:
        cur = self._conn.execute("SELECT * FROM reviews WHERE review_id=?", (review_id,))
        row = cur.fetchone()
        return self._row_to_review(row) if row else None

    @staticmethod
    def _row_to_review(row: sqlite3.Row) -> Review:
        return Review.from_dict({
            "review_id": row["review_id"], "contribution_id": row["contribution_id"],
            "reviewer_id": row["reviewer_id"], "decision": row["decision"],
            "reasons": row["reasons"], "artifact_digest": row["artifact_digest"],
            "policy_version": row["policy_version"], "created_at": row["created_at"],
        })

    def list_reviews(self, contribution_id: Optional[str] = None) -> list[Review]:
        if contribution_id is None:
            cur = self._conn.execute("SELECT * FROM reviews ORDER BY created_at")
        else:
            cur = self._conn.execute(
                "SELECT * FROM reviews WHERE contribution_id=? ORDER BY created_at",
                (contribution_id,))
        return [self._row_to_review(r) for r in cur.fetchall()]


class SkillRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def save_skill(self, skill: Skill) -> None:
        d = skill.to_dict()
        with self._lock:
            self._conn.execute(
                """INSERT INTO skills (skill_id, source_contribution_id, name, version,
                   applicability, tests_ref, license, consent_ref, signature_status, state,
                   payload_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(skill_id) DO UPDATE SET state=excluded.state,
                   signature_status=excluded.signature_status, payload_json=excluded.payload_json,
                   version=excluded.version""",
                (d["skill_id"], d["source_contribution_id"], d["name"], d["version"],
                 d["applicability"], d["tests_ref"], d["license"], d["consent_ref"],
                 d["signature_status"], d["state"], json.dumps(d["payload"], ensure_ascii=False),
                 d["created_at"]))
            self._conn.commit()

    def get_skill(self, skill_id: str) -> Optional[Skill]:
        cur = self._conn.execute("SELECT * FROM skills WHERE skill_id=?", (skill_id,))
        row = cur.fetchone()
        return self._row_to_skill(row) if row else None

    @staticmethod
    def _row_to_skill(row: sqlite3.Row) -> Skill:
        return Skill.from_dict({
            "skill_id": row["skill_id"],
            "source_contribution_id": row["source_contribution_id"], "name": row["name"],
            "version": row["version"], "applicability": row["applicability"],
            "tests_ref": row["tests_ref"], "license": row["license"],
            "consent_ref": row["consent_ref"], "signature_status": row["signature_status"],
            "state": row["state"], "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
        })

    def list_skills(self) -> list[Skill]:
        cur = self._conn.execute("SELECT * FROM skills ORDER BY created_at DESC")
        return [self._row_to_skill(r) for r in cur.fetchall()]

    def delete_skill(self, skill_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM skills WHERE skill_id=?", (skill_id,))
            self._conn.commit()


class JobRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def save_job(self, job: Job) -> None:
        d = job.to_dict()
        with self._lock:
            self._conn.execute(
                """INSERT INTO jobs (job_id, job_type, status, budget_json, result_ref,
                   error_code, created_at, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET status=excluded.status,
                   result_ref=excluded.result_ref, error_code=excluded.error_code,
                   started_at=excluded.started_at, finished_at=excluded.finished_at""",
                (d["job_id"], d["job_type"], d["status"], json.dumps(d["budget"]),
                 d["result_ref"], d["error_code"], d["created_at"], d["started_at"],
                 d["finished_at"]))
            self._conn.commit()

    def get_job(self, job_id: str) -> Optional[Job]:
        cur = self._conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,))
        row = cur.fetchone()
        if not row:
            return None
        return Job.from_dict({
            "job_id": row["job_id"], "job_type": row["job_type"], "status": row["status"],
            "budget": json.loads(row["budget_json"]), "result_ref": row["result_ref"],
            "error_code": row["error_code"], "created_at": row["created_at"],
            "started_at": row["started_at"], "finished_at": row["finished_at"],
        })

    def list_jobs(self, limit: int = 50) -> list[Job]:
        cur = self._conn.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                                 (limit,))
        return [Job.from_dict({
            "job_id": r["job_id"], "job_type": r["job_type"], "status": r["status"],
            "budget": json.loads(r["budget_json"]), "result_ref": r["result_ref"],
            "error_code": r["error_code"], "created_at": r["created_at"],
            "started_at": r["started_at"], "finished_at": r["finished_at"],
        }) for r in cur.fetchall()]


class AuditRepo:
    """Аудит: append-only, цепочка SHA-256, детекция подделки."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock
        self._chain_lock = threading.RLock()

    def append(self, event: AuditEvent) -> None:
        with self._chain_lock, self._lock:
            prev = self._conn.execute(
                "SELECT integrity FROM audit_events ORDER BY seq DESC LIMIT 1").fetchone()
            prev_hash = prev[0] if prev else ""
            if event.prev_hash and event.prev_hash != prev_hash:
                raise StorageError("Конфликт цепочки аудита: prev_hash не совпадает")
            enriched = AuditEvent.from_dict({**event.payload_dict(),
                                             "prev_hash": prev_hash})
            self._conn.execute(
                """INSERT INTO audit_events (event_id, actor, operation, resource, decision,
                   policy_version, created_at, correlation_id, metadata_json, prev_hash,
                   integrity) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (enriched.event_id, enriched.actor, enriched.operation, enriched.resource,
                 enriched.decision, enriched.policy_version, enriched.created_at,
                 enriched.correlation_id, json.dumps(enriched.metadata, ensure_ascii=False),
                 prev_hash, enriched.compute_integrity()))
            self._conn.commit()

    def tail(self, limit: int = 100) -> list[AuditEvent]:
        cur = self._conn.execute(
            "SELECT * FROM audit_events ORDER BY seq DESC LIMIT ?", (limit,))
        events = []
        for row in cur.fetchall():
            events.append(AuditEvent.from_dict({
                "event_id": row["event_id"], "actor": row["actor"],
                "operation": row["operation"], "resource": row["resource"],
                "decision": row["decision"], "policy_version": row["policy_version"],
                "created_at": row["created_at"], "correlation_id": row["correlation_id"],
                "metadata": json.loads(row["metadata_json"]), "prev_hash": row["prev_hash"],
                "integrity": row["integrity"],
            }))
        return events

    def verify_chain(self) -> bool:
        cur = self._conn.execute("SELECT * FROM audit_events ORDER BY seq ASC")
        prev_hash = ""
        for row in cur.fetchall():
            event = AuditEvent.from_dict({
                "event_id": row["event_id"], "actor": row["actor"],
                "operation": row["operation"], "resource": row["resource"],
                "decision": row["decision"], "policy_version": row["policy_version"],
                "created_at": row["created_at"], "correlation_id": row["correlation_id"],
                "metadata": json.loads(row["metadata_json"]), "prev_hash": row["prev_hash"],
                "integrity": row["integrity"],
            })
            if row["prev_hash"] != prev_hash:
                return False
            if not event.verify():
                return False
            prev_hash = row["integrity"]
        return True


class SettingsRepo:
    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def get(self, key: str, default: Any = None) -> Any:
        cur = self._conn.execute("SELECT value_json FROM settings WHERE key=?", (key,))
        row = cur.fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value_json) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json",
                (key, json.dumps(value, ensure_ascii=False)))
            self._conn.commit()

    def delete(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM settings WHERE key=?", (key,))
            self._conn.commit()

    def all(self) -> dict:
        cur = self._conn.execute("SELECT key, value_json FROM settings")
        return {row[0]: json.loads(row[1]) for row in cur.fetchall()}

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM settings")
            self._conn.commit()


class OutboxRepo:
    """Офлайн-очередь отправки. Отправка — только после явного подтверждения (ТЗ §7)."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock):
        self._conn = conn
        self._lock = lock

    def put(self, item_id: str, operation: str, payload: dict, idempotency_key: str,
            created_at: str) -> None:
        with self._lock:
            try:
                self._conn.execute(
                    """INSERT INTO outbox (item_id, operation, payload_json, idempotency_key,
                       state, created_at) VALUES (?,?,?,?, 'pending', ?)""",
                    (item_id, operation, json.dumps(payload, ensure_ascii=False),
                     idempotency_key, created_at))
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise StorageError(f"Дубликат idempotency_key {idempotency_key}") from exc

    def get(self, item_id: str) -> Optional[dict]:
        cur = self._conn.execute("SELECT * FROM outbox WHERE item_id=?", (item_id,))
        row = cur.fetchone()
        return self._row_to_outbox(row) if row else None

    @staticmethod
    def _row_to_outbox(row: sqlite3.Row) -> dict:
        return {
            "item_id": row["item_id"], "operation": row["operation"],
            "payload": json.loads(row["payload_json"]),
            "idempotency_key": row["idempotency_key"], "state": row["state"],
            "preview_acknowledged": bool(row["preview_acknowledged"]),
            "created_at": row["created_at"], "last_error": row["last_error"],
            "attempts": row["attempts"],
        }

    def list(self, state: Optional[str] = None) -> list[dict]:
        if state is None:
            cur = self._conn.execute("SELECT * FROM outbox ORDER BY created_at")
        else:
            cur = self._conn.execute("SELECT * FROM outbox WHERE state=? ORDER BY created_at",
                                     (state,))
        return [self._row_to_outbox(r) for r in cur.fetchall()]

    def update(self, item_id: str, **fields: Any) -> None:
        allowed = {"state", "preview_acknowledged", "last_error", "attempts"}
        if not fields or set(fields) - allowed:
            raise StorageError(f"Недопустимые поля outbox: {sorted(set(fields) - allowed)}")
        assignments = ", ".join(f"{k}=?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE outbox SET {assignments} WHERE item_id=?",
                               (*fields.values(), item_id))
            self._conn.commit()

    def delete(self, item_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM outbox WHERE item_id=?", (item_id,))
            self._conn.commit()


# ---------------------------------------------------------------------------
# Составное хранилище
# ---------------------------------------------------------------------------

class SQLiteStorage:
    """Локальное хранилище CE в отдельном профиле (не в БД хост-ОС, ТЗ §10).

    Один файл SQLite; подключение потокобезопасно через check_same_thread=False
    + собственный RLock. Миграции — ``migrate()`` (идемпотентно).
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.tasks = TaskRepo(self._conn, self._lock)
        self.contributions = ContributionRepo(self._conn, self._lock)
        self.consents = ConsentRepo(self._conn, self._lock)
        self.reviews = ReviewRepo(self._conn, self._lock)
        self.skills = SkillRepo(self._conn, self._lock)
        self.jobs = JobRepo(self._conn, self._lock)
        self.audit = AuditRepo(self._conn, self._lock)
        self.settings = SettingsRepo(self._conn, self._lock)
        self.outbox = OutboxRepo(self._conn, self._lock)

    # -- жизненный цикл ------------------------------------------------------

    def migrate(self) -> list[str]:
        """Применить миграции; вернуть список применённых имён."""
        applied: list[str] = []
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            done = {row[0] for row in self._conn.execute(
                "SELECT name FROM schema_migrations").fetchall()}
            for name, script in MIGRATIONS:
                if name in done:
                    continue
                try:
                    self._conn.executescript(script)
                    self._conn.execute(
                        "INSERT INTO schema_migrations (name, applied_at) VALUES (?,?)",
                        (name, to_iso(utc_now())))
                    self._conn.commit()
                    applied.append(name)
                except sqlite3.Error as exc:
                    self._conn.rollback()
                    raise StorageError(f"Миграция {name} не удалась: {exc}") from exc
        return applied

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- экспорт/импорт (ТЗ §4) ----------------------------------------------

    def export_all(self) -> dict:
        """Экспорт всех данных профиля (private-проекция: локальные идентичности включены)."""
        return {
            "schema": "dkp-ce-export/v1",
            "exported_at": to_iso(utc_now()),
            "tasks": [t.to_dict() for t in self.tasks.list_tasks()],
            "contributions": [c.to_dict() for c in self.contributions.list_contributions()],
            "consents": [c.to_dict() for c in self.consents.list_consents()],
            "reviews": [r.to_dict() for r in self.reviews.list_reviews()],
            "skills": [s.to_dict() for s in self.skills.list_skills()],
            "jobs": [j.to_dict() for j in self.jobs.list_jobs(limit=1000)],
            "settings": self.settings.all(),
            "outbox": self.outbox.list(),
        }

    def import_all(self, data: dict, on_conflict: str = "skip") -> dict:
        """Импорт с валидацией схемы и обработкой конфликтов версий.

        ``on_conflict``: ``skip`` (оставить локальную версию), ``overwrite``
        (заменить локальную), ``fail`` (ошибка на первом конфликте).
        Возвращает отчёт {imported, skipped, overwritten, errors}.
        """
        if data.get("schema") != "dkp-ce-export/v1":
            raise StorageError("Неизвестная схема экспорта (нужна dkp-ce-export/v1)")
        report = {"imported": 0, "skipped": 0, "overwritten": 0, "errors": []}
        if on_conflict not in ("skip", "overwrite", "fail"):
            raise StorageError("on_conflict: skip | overwrite | fail")

        def _resolve(kind: str, key: str, local_version: Optional[int],
                     incoming_version: int) -> Optional[int]:
            """Решить конфликт версий: возвращает expected_version для записи
            или None (пропустить). ``fail`` — исключение на любом расхождении."""
            if local_version is None:
                return 0
            if local_version == incoming_version:
                return None
            if on_conflict == "skip":
                return None
            if on_conflict == "overwrite":
                return local_version
            raise StorageError(f"Конфликт {kind} {key}: локальная версия {local_version}, "
                               f"импортируемая {incoming_version}")

        for t in data.get("tasks", []):
            task = TaskSpec.from_dict(t)
            local = self.tasks.get_task(task.task_id)
            expected = _resolve("task", task.task_id,
                                None if local is None else local.version, task.version)
            if expected is None:
                report["skipped"] += 1
            else:
                self.tasks.save_task(task, expected)
                report["imported" if expected == 0 else "overwritten"] += 1
        for c in data.get("contributions", []):
            contrib = Contribution.from_dict(c)
            local = self.contributions.get_contribution(contrib.contribution_id)
            expected = _resolve("contribution", contrib.contribution_id,
                                None if local is None else local.version, contrib.version)
            if expected is None:
                report["skipped"] += 1
            else:
                self.contributions.save_contribution(contrib, expected)
                report["imported" if expected == 0 else "overwritten"] += 1
        for ct in data.get("consents", []):
            consent = Consent.from_dict(ct)
            if self.consents.get_consent(consent.consent_id) is None:
                self.consents.save_consent(consent)
                report["imported"] += 1
            else:
                report["skipped"] += 1
        for rv in data.get("reviews", []):
            review = Review.from_dict(rv)
            if self.reviews.get_review(review.review_id) is None:
                self.reviews.save_review(review)
                report["imported"] += 1
            else:
                report["skipped"] += 1
        for sk in data.get("skills", []):
            skill = Skill.from_dict(sk)
            local = self.skills.get_skill(skill.skill_id)
            if local is None:
                self.skills.save_skill(skill)
                report["imported"] += 1
            elif on_conflict == "overwrite":
                self.skills.save_skill(skill)
                report["overwritten"] += 1
            else:
                report["skipped"] += 1
        for key, value in data.get("settings", {}).items():
            self.settings.set(key, value)
        return report

    def wipe(self) -> None:
        """Удалить все данные CE (локальные; публичные Git-копии необратимы —
        это явно сообщается пользователю до вызова)."""
        with self._lock:
            for table in ("contributions", "reviews", "consents", "skills", "jobs",
                          "outbox", "audit_events", "tasks", "settings"):
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.commit()


def open_storage(profile_dir: str) -> SQLiteStorage:
    """Открыть (и мигрировать) хранилище в изолированном профиле CE."""
    storage = SQLiteStorage(os.path.join(profile_dir, "ce_data.sqlite"))
    storage.migrate()
    return storage
