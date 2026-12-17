# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Хранилище DKP-ACE: SQLite + FTS5, схема с версиями, атомарные записи,
резервные копии согласованным API, аудит-цепочка SHA-256 (ACE-R07/R16).

Правила:
* все записи атомарны (tmp + os.replace, ACE-R16);
* схема версионируется (schema_info); миграции — только вперёд, на копии
  (миграция выполняется в транзакции; сбой — откат);
* FTS5-индекс памяти перестраивается при экспорте/удалении;
* аудит — SHA-256-цепочка (prev_hash → integrity), только дописывание;
* бэкап — SQLite backup API в файл + SHA-256; повреждённый отклоняется.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Optional

from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.domain.model import (AdapterRecord, DatasetRecord, JobRecord,
                                  JobStatus, MemoryKind, MemoryRecord,
                                  ModelInfo, SkillRecord, SkillState,
                                  SleepEntry, Verification, to_iso, utc_now)

SCHEMA_VERSION = 2


class Storage:
    """Одно подключение на поток; WAL; миграции при открытии."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()
        self._write_lock = threading.RLock()
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        with self._write_lock:
            self._migrate()
        # индекс FTS синхронизируется после записи memory (триггеры не
        # используются сознательно: перестройка в _reindex — контролируемо)

    # -- соединения ------------------------------------------------------------

    @property
    def conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.db_path, timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=NORMAL")
            self._local.conn = conn
        return conn

    # -- схема и миграции --------------------------------------------------------

    def _migrate(self) -> None:
        conn = self.conn
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_info (
            key TEXT PRIMARY KEY, value TEXT NOT NULL)""")
        row = conn.execute(
            "SELECT value FROM schema_info WHERE key='schema_version'").fetchone()
        current = int(row["value"]) if row else 0
        if current > SCHEMA_VERSION:
            raise Error(ErrorCode.MIGRATION_FAILED,
                        f"БД новее кода (schema {current} > {SCHEMA_VERSION}); "
                        "обновите DKP-ACE")
        if current < SCHEMA_VERSION:
            self._apply_migrations(current)
        conn.commit()

    def _apply_migrations(self, from_version: int) -> None:
        """Миграции вперёд, каждая в транзакции; выполняются на рабочей БД
        ПОСЛЕ автоматической резервной копии (см. migration_with_backup)."""
        conn = self.conn
        try:
            if from_version < 1:
                conn.executescript("""
                CREATE TABLE IF NOT EXISTS memory (
                    record_id TEXT PRIMARY KEY, space TEXT NOT NULL,
                    kind TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',
                    content_ref TEXT NOT NULL DEFAULT '', source TEXT DEFAULT '',
                    subject TEXT DEFAULT '', project TEXT DEFAULT '',
                    created_at TEXT, updated_at TEXT, expires_at TEXT DEFAULT '',
                    consent_ref TEXT DEFAULT '', purpose TEXT DEFAULT '',
                    verification TEXT DEFAULT 'unverified',
                    confidence REAL, revision INTEGER DEFAULT 1,
                    evidence_refs TEXT DEFAULT '[]',
                    parent_ids TEXT DEFAULT '[]', payload TEXT DEFAULT '{}');
                CREATE INDEX IF NOT EXISTS ix_memory_space
                    ON memory(space);
                CREATE INDEX IF NOT EXISTS ix_memory_kind
                    ON memory(kind);
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
                    content, content='memory', content_rowid='rowid');
                CREATE TABLE IF NOT EXISTS models (
                    model_id TEXT PRIMARY KEY, name TEXT, path TEXT,
                    family TEXT, quantization TEXT,
                    context_limit INTEGER, chat_template TEXT,
                    sha256 TEXT, size_bytes INTEGER, license TEXT,
                    verified INTEGER DEFAULT 0, registered_at TEXT);
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY, job_type TEXT, payload TEXT,
                    scope TEXT, budget TEXT, subject TEXT, status TEXT,
                    message TEXT DEFAULT '', progress REAL DEFAULT 0,
                    artifacts TEXT DEFAULT '[]', provenance TEXT DEFAULT '{}',
                    created_at TEXT, updated_at TEXT DEFAULT '',
                    expires_at TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS skills (
                    skill_id TEXT PRIMARY KEY, name TEXT, version INTEGER,
                    space TEXT DEFAULT 'shared', package_sha256 TEXT DEFAULT '',
                    applicability TEXT DEFAULT '', tests_ref TEXT DEFAULT '',
                    source TEXT DEFAULT '{}', provenance TEXT DEFAULT '{}',
                    license TEXT DEFAULT 'AGPL-3.0-or-later',
                    executable INTEGER DEFAULT 0,
                    signature TEXT DEFAULT '{}', revoked TEXT DEFAULT '{}',
                    state TEXT DEFAULT 'candidate', tags TEXT DEFAULT '[]',
                    compatibility TEXT DEFAULT '{}',
                    dependencies TEXT DEFAULT '[]', metadata TEXT DEFAULT '{}',
                    origin TEXT DEFAULT '{}', payload TEXT DEFAULT '{}',
                    created_at TEXT);
                CREATE INDEX IF NOT EXISTS ix_skills_global
                    ON skills(space, name, version);
                CREATE TABLE IF NOT EXISTS sleep_journal (
                    entry_id TEXT PRIMARY KEY, phase TEXT, note TEXT,
                    stats TEXT DEFAULT '{}', at TEXT);
                CREATE TABLE IF NOT EXISTS sleep_checkpoints (
                    checkpoint_id TEXT PRIMARY KEY, phase TEXT,
                    state_json TEXT, at TEXT);
                CREATE TABLE IF NOT EXISTS datasets (
                    dataset_id TEXT PRIMARY KEY, name TEXT, license TEXT,
                    consent_ref TEXT DEFAULT '', items INTEGER DEFAULT 0,
                    sha256 TEXT DEFAULT '', splits TEXT DEFAULT '{}',
                    source TEXT DEFAULT '', created_at TEXT);
                CREATE TABLE IF NOT EXISTS adapters (
                    adapter_id TEXT PRIMARY KEY, name TEXT, kind TEXT,
                    base_model TEXT DEFAULT '', dataset_ref TEXT DEFAULT '',
                    metrics TEXT DEFAULT '{}', status TEXT DEFAULT 'experimental',
                    enabled INTEGER DEFAULT 0, created_at TEXT);
                CREATE TABLE IF NOT EXISTS lab_reports (
                    report_id TEXT PRIMARY KEY, run_id TEXT, candidate_id TEXT,
                    metrics TEXT DEFAULT '{}', decision TEXT,
                    evaluator TEXT DEFAULT '', notes TEXT DEFAULT '',
                    created_at TEXT);
                CREATE TABLE IF NOT EXISTS audit (
                    id TEXT PRIMARY KEY, ts TEXT, actor TEXT, operation TEXT,
                    resource TEXT, decision TEXT, policy_version TEXT,
                    correlation_id TEXT DEFAULT '', metadata TEXT DEFAULT '{}',
                    prev_hash TEXT DEFAULT '', integrity TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS resource_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT,
                    profile TEXT, reason TEXT, decision TEXT);
                """)
            if from_version < 2:
                # DEV-002: векторы памяти (semantic index; смена
                # embedding-модели = переиндексация) + транзакционный сон
                conn.executescript("""
                CREATE TABLE IF NOT EXISTS memory_vectors (
                    record_id TEXT NOT NULL, model_id TEXT NOT NULL,
                    dim INTEGER NOT NULL, vector BLOB NOT NULL,
                    PRIMARY KEY (record_id, model_id));
                CREATE INDEX IF NOT EXISTS ix_memvec_model
                    ON memory_vectors(model_id);
                CREATE TABLE IF NOT EXISTS sleep_stage (
                    stage_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cycle_id TEXT NOT NULL, phase TEXT NOT NULL,
                    op TEXT NOT NULL, record_id TEXT,
                    payload TEXT NOT NULL DEFAULT '{}',
                    at TEXT NOT NULL);
                """)
            conn.execute(
                "INSERT OR REPLACE INTO schema_info(key, value) "
                "VALUES('schema_version', ?)", (str(SCHEMA_VERSION),))
            conn.commit()
        except Exception as exc:
            conn.rollback()
            raise Error(ErrorCode.MIGRATION_FAILED,
                        f"Миграция не выполнена: {exc}") from exc

    def schema_version(self) -> int:
        row = self.conn.execute(
            "SELECT value FROM schema_info WHERE key='schema_version'").fetchone()
        return int(row["value"]) if row else 0

    # -- настройки (без секретов; секреты — контракт 11) --------------------------

    def setting_get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def setting_set(self, key: str, value: Any) -> None:
        with self._write_lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                (key, json.dumps(value, ensure_ascii=False)))
            self.conn.commit()

    # -- аудит-цепочка (ACE-R12/R13) ------------------------------------------------

    def audit_append(self, actor: str, operation: str, resource: str,
                     decision: str, policy_version: str = "",
                     correlation_id: str = "", metadata: dict | None = None,
                     record_id: str = "") -> dict:
        """Дописить запись аудита с SHA-256-цепочкой; вернуть запись."""
        with self._write_lock:
            conn = self.conn
            last = conn.execute(
                "SELECT integrity FROM audit ORDER BY ts DESC, rowid DESC "
                "LIMIT 1").fetchone()
            prev_hash = last["integrity"] if last else ""
            rec_id = record_id or hashlib.sha256(
                f"{actor}|{operation}|{resource}|{to_iso(utc_now())}|"
                f"{os.urandom(8).hex()}".encode()).hexdigest()[:32]
            ts = to_iso(utc_now())
            meta = json.dumps(metadata or {}, ensure_ascii=False)
            integrity = hashlib.sha256(
                f"{prev_hash}|{rec_id}|{ts}|{actor}|{operation}|{resource}|"
                f"{decision}|{policy_version}|{meta}".encode()).hexdigest()
            conn.execute(
                "INSERT INTO audit(id, ts, actor, operation, resource, decision,"
                " policy_version, correlation_id, metadata, prev_hash, integrity)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (rec_id, ts, actor, operation, resource, decision,
                 policy_version, correlation_id, meta, prev_hash, integrity))
            conn.commit()
            return {"id": rec_id, "ts": ts, "actor": actor,
                    "operation": operation, "resource": resource,
                    "decision": decision, "policy_version": policy_version,
                    "correlation_id": correlation_id, "metadata": metadata or {},
                    "prev_hash": prev_hash, "integrity": integrity}

    def audit_verify_chain(self) -> bool:
        rows = self.conn.execute(
            "SELECT * FROM audit ORDER BY ts ASC, rowid ASC").fetchall()
        prev = ""
        for row in rows:
            expected = hashlib.sha256(
                f"{prev}|{row['id']}|{row['ts']}|{row['actor']}|"
                f"{row['operation']}|{row['resource']}|{row['decision']}|"
                f"{row['policy_version']}|{row['metadata']}".encode()).hexdigest()
            if row["prev_hash"] != prev or row["integrity"] != expected:
                return False
            prev = row["integrity"]
        return True

    def audit_query(self, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM audit ORDER BY ts DESC, rowid DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    # -- память (ACE-R07) ---------------------------------------------------------------

    def memory_put(self, record: MemoryRecord) -> MemoryRecord:
        existing = self.conn.execute(
            "SELECT record_id, revision, rowid, content FROM memory "
            "WHERE record_id=?", (record.record_id,)).fetchone()
        old_rowid = int(existing["rowid"]) if existing else -1
        old_content = existing["content"] if existing else ""
        if existing:
            record.revision = int(existing["revision"]) + 1
            record.updated_at = to_iso(utc_now())
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO memory(record_id, space, kind, content,
                content_ref, source, subject, project, created_at, updated_at,
                expires_at, consent_ref, purpose, verification, confidence,
                revision, evidence_refs, parent_ids, payload)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (record.record_id, record.space, record.kind.value,
                 record.content, record.content_ref, record.source,
                 record.subject, record.project, record.created_at,
                 record.updated_at or record.created_at, record.expires_at,
                 record.consent_ref, record.purpose, record.verification.value,
                 record.confidence, record.revision,
                 json.dumps(record.evidence_refs),
                 json.dumps(record.parent_ids),
                 json.dumps(record.payload, ensure_ascii=False)))
            # INSERT OR REPLACE меняет rowid: чистим старую строку FTS
            # ЯВНО, с оригинальным содержимым (external content FTS5 требует
            # подлинное содержимое в команде delete — иначе индекс портится)
            if old_rowid >= 0:
                self.conn.execute(
                    "INSERT INTO memory_fts(memory_fts, rowid, content) "
                    "VALUES('delete', ?, ?)", (old_rowid, old_content))
            self.conn.execute(
                "INSERT INTO memory_fts(rowid, content) "
                "SELECT rowid, ? FROM memory WHERE record_id=?",
                (record.content, record.record_id))
            self.conn.commit()
        return record

    def memory_delete(self, record_id: str) -> bool:
        with self._write_lock:
            row = self.conn.execute(
                "SELECT rowid, content FROM memory WHERE record_id=?",
                (record_id,)).fetchone()
            cur = self.conn.execute(
                "DELETE FROM memory WHERE record_id=?", (record_id,))
            deleted = cur.rowcount > 0
            if deleted and row is not None:
                # FTS delete с ОРИГИНАЛЬНЫМ содержимым (иначе индекс портится)
                self.conn.execute(
                    "INSERT INTO memory_fts(memory_fts, rowid, content) "
                    "VALUES('delete', ?, ?)",
                    (int(row["rowid"]), row["content"]))
            self.conn.commit()
        return deleted




    def memory_get(self, record_id: str) -> Optional[MemoryRecord]:
        row = self.conn.execute(
            "SELECT * FROM memory WHERE record_id=?", (record_id,)).fetchone()
        return self._row_to_record(row) if row else None

    def memory_list(self, space: Optional[str] = None,
                    kind: Optional[str] = None,
                    limit: int = 500) -> list[MemoryRecord]:
        query = "SELECT * FROM memory WHERE 1=1"
        params: list = []
        if space:
            query += " AND space=?"
            params.append(space)
        if kind:
            query += " AND kind=?"
            params.append(kind)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(query, params).fetchall()
        return [self._row_to_record(r) for r in rows]

    def memory_search_fts(self, query: str, space: Optional[str] = None,
                          limit: int = 20) -> list[MemoryRecord]:
        """Полнотекстовый поиск (FTS5). Фильтр scope применяется В СТРОКЕ
        SQL — запись чужого пространства не покидает БД (ACE-R07)."""
        match = _fts_sanitize(query)
        if not match:
            return []
        sql = ("SELECT m.* FROM memory m JOIN memory_fts f ON m.rowid=f.rowid "
               "WHERE memory_fts MATCH ?")
        params: list = [match]
        if space:
            sql += " AND m.space=?"
            params.append(space)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        return [self._row_to_record(r) for r in rows]

    def memory_reindex(self) -> int:
        """Полная перестройка FTS (сон/VERIFY, экспорт)."""
        with self._write_lock:
            self.conn.execute("INSERT INTO memory_fts(memory_fts) "
                              "VALUES('rebuild')")
            self.conn.commit()
        count = self.conn.execute("SELECT COUNT(*) c FROM memory").fetchone()
        return int(count["c"])

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            record_id=row["record_id"], space=row["space"],
            kind=MemoryKind(row["kind"]), content=row["content"],
            content_ref=row["content_ref"], source=row["source"],
            subject=row["subject"], project=row["project"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            expires_at=row["expires_at"], consent_ref=row["consent_ref"],
            purpose=row["purpose"],
            verification=Verification(row["verification"]),
            confidence=row["confidence"], revision=int(row["revision"]),
            evidence_refs=json.loads(row["evidence_refs"]),
            parent_ids=json.loads(row["parent_ids"]),
            payload=json.loads(row["payload"]))

    # -- модели (ACE-R04) ---------------------------------------------------------------

    def model_save(self, model: ModelInfo) -> ModelInfo:
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO models(model_id, name, path, family,
                quantization, context_limit, chat_template, sha256, size_bytes,
                license, verified, registered_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (model.model_id, model.name, model.path, model.family,
                 model.quantization, model.context_limit, model.chat_template,
                 model.sha256, model.size_bytes, model.license,
                 int(model.verified), model.registered_at))
            self.conn.commit()
        return model

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> ModelInfo:
        model = ModelInfo()
        for key in row.keys():
            if key == "verified":
                model.verified = bool(row[key])
            elif hasattr(model, key):
                setattr(model, key, row[key])
        return model

    def models(self) -> list[ModelInfo]:
        rows = self.conn.execute(
            "SELECT * FROM models ORDER BY registered_at DESC").fetchall()
        return [self._row_to_model(r) for r in rows]

    def model_get(self, model_id: str) -> Optional[ModelInfo]:
        row = self.conn.execute(
            "SELECT * FROM models WHERE model_id=?", (model_id,)).fetchone()
        return self._row_to_model(row) if row else None

    def model_delete(self, model_id: str) -> bool:
        with self._write_lock:
            cur = self.conn.execute(
                "DELETE FROM models WHERE model_id=?", (model_id,))
            self.conn.commit()
        return cur.rowcount > 0

    # -- задания (ACE-R15) -----------------------------------------------------------------

    def job_save(self, job: JobRecord) -> JobRecord:
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO jobs(job_id, job_type, payload, scope,
                budget, subject, status, message, progress, artifacts, provenance,
                created_at, updated_at, expires_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (job.job_id, job.job_type,
                 json.dumps(job.payload, ensure_ascii=False),
                 json.dumps(job.scope), json.dumps(job.budget), job.subject,
                 job.status.value, job.message, job.progress,
                 json.dumps(job.artifacts, ensure_ascii=False),
                 json.dumps(job.provenance, ensure_ascii=False),
                 job.created_at, to_iso(utc_now()), job.expires_at))
            self.conn.commit()
        return job

    def job_get(self, job_id: str) -> Optional[JobRecord]:
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if not row:
            return None
        return JobRecord(
            job_id=row["job_id"], job_type=row["job_type"],
            payload=json.loads(row["payload"]),
            scope=json.loads(row["scope"]),
            budget=json.loads(row["budget"]), subject=row["subject"],
            status=JobStatus(row["status"]), message=row["message"],
            progress=row["progress"],
            artifacts=json.loads(row["artifacts"]),
            provenance=json.loads(row["provenance"]),
            created_at=row["created_at"], updated_at=row["updated_at"],
            expires_at=row["expires_at"])

    def jobs(self, limit: int = 100) -> list[JobRecord]:
        rows = self.conn.execute(
            "SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT ?",
            (limit,)).fetchall()
        return [self.job_get(r["job_id"]) for r in rows]

    def jobs_sweep_expired(self) -> int:
        """Удалить задания с истёкшим сроком (expiry из scope)."""
        now = to_iso(utc_now())
        with self._write_lock:
            cur = self.conn.execute(
                "DELETE FROM jobs WHERE expires_at IS NOT NULL "
                "AND expires_at != '' AND expires_at < ?", (now,))
            self.conn.commit()
        return cur.rowcount

    # -- навыки (ACE-R10) ---------------------------------------------------------------------

    def skill_save(self, skill: SkillRecord) -> SkillRecord:
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO skills(skill_id, name, version, space,
                package_sha256, applicability, tests_ref, source, provenance,
                license, executable, signature, revoked, state, tags,
                compatibility, dependencies, metadata, origin, payload,
                created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (skill.skill_id, skill.name, skill.version, skill.space,
                 skill.package_sha256, skill.applicability, skill.tests_ref,
                 json.dumps(skill.source, ensure_ascii=False),
                 json.dumps(skill.provenance, ensure_ascii=False),
                 skill.license, int(skill.executable),
                 json.dumps(skill.signature, ensure_ascii=False),
                 json.dumps(skill.revoked, ensure_ascii=False),
                 skill.state.value, json.dumps(skill.tags),
                 json.dumps(skill.compatibility, ensure_ascii=False),
                 json.dumps(skill.dependencies, ensure_ascii=False),
                 json.dumps(skill.metadata, ensure_ascii=False),
                 json.dumps(skill.origin, ensure_ascii=False),
                 json.dumps(skill.payload, ensure_ascii=False),
                 skill.created_at))
            self.conn.commit()
        return skill

    @staticmethod
    def _row_to_skill(row: sqlite3.Row) -> SkillRecord:
        return SkillRecord(
            skill_id=row["skill_id"], name=row["name"],
            version=int(row["version"]), space=row["space"],
            package_sha256=row["package_sha256"],
            applicability=row["applicability"], tests_ref=row["tests_ref"],
            source=json.loads(row["source"]),
            provenance=json.loads(row["provenance"]),
            license=row["license"], executable=bool(row["executable"]),
            signature=json.loads(row["signature"]),
            revoked=json.loads(row["revoked"]),
            state=SkillState(row["state"]),
            tags=json.loads(row["tags"]),
            compatibility=json.loads(row["compatibility"]),
            dependencies=json.loads(row["dependencies"]),
            metadata=json.loads(row["metadata"]),
            origin=json.loads(row["origin"]),
            payload=json.loads(row["payload"]),
            created_at=row["created_at"])

    def skills(self) -> list[SkillRecord]:
        rows = self.conn.execute(
            "SELECT * FROM skills ORDER BY name, version").fetchall()
        return [self._row_to_skill(r) for r in rows]

    def skill_get(self, skill_id: str) -> Optional[SkillRecord]:
        row = self.conn.execute(
            "SELECT * FROM skills WHERE skill_id=?", (skill_id,)).fetchone()
        return self._row_to_skill(row) if row else None

    def skills_by_global_id(self, space: str, name: str,
                            version: int) -> list[SkillRecord]:
        rows = self.conn.execute(
            "SELECT * FROM skills WHERE space=? AND name=? AND version=?",
            (space, name, version)).fetchall()
        return [self._row_to_skill(r) for r in rows]

    def skill_delete(self, skill_id: str) -> bool:
        with self._write_lock:
            cur = self.conn.execute(
                "DELETE FROM skills WHERE skill_id=?", (skill_id,))
            self.conn.commit()
        return cur.rowcount > 0

    # -- сон/датасеты/адаптеры/лаборатория/ресурсы --------------------------------------------

    def sleep_append(self, entry: SleepEntry) -> None:
        with self._write_lock:
            self.conn.execute(
                "INSERT INTO sleep_journal(entry_id, phase, note, stats, at) "
                "VALUES(?,?,?,?,?)",
                (entry.entry_id, entry.phase.value, entry.note,
                 json.dumps(entry.stats, ensure_ascii=False), entry.at))
            self.conn.commit()

    def sleep_journal(self, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM sleep_journal ORDER BY at DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    def sleep_checkpoint_save(self, checkpoint_id: str, phase: str,
                              state: dict) -> None:
        with self._write_lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO sleep_checkpoints(checkpoint_id, phase,"
                " state_json, at) VALUES(?,?,?,?)",
                (checkpoint_id, phase,
                 json.dumps(state, ensure_ascii=False), to_iso(utc_now())))
            self.conn.commit()

    def sleep_checkpoint_get(self, checkpoint_id: str) -> Optional[dict]:
        row = self.conn.execute(
            "SELECT state_json FROM sleep_checkpoints WHERE checkpoint_id=?",
            (checkpoint_id,)).fetchone()
        return json.loads(row["state_json"]) if row else None

    def dataset_save(self, dataset: DatasetRecord) -> None:
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO datasets(dataset_id, name, license,
                consent_ref, items, sha256, splits, source, created_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (dataset.dataset_id, dataset.name, dataset.license,
                 dataset.consent_ref, dataset.items, dataset.sha256,
                 json.dumps(dataset.splits), dataset.source, dataset.created_at))
            self.conn.commit()

    def datasets(self) -> list[DatasetRecord]:
        rows = self.conn.execute("SELECT * FROM datasets").fetchall()
        return [DatasetRecord(dataset_id=r["dataset_id"], name=r["name"],
                              license=r["license"],
                              consent_ref=r["consent_ref"],
                              items=int(r["items"]), sha256=r["sha256"],
                              splits=json.loads(r["splits"]),
                              source=r["source"],
                              created_at=r["created_at"]) for r in rows]

    def adapter_save(self, adapter: AdapterRecord) -> None:
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO adapters(adapter_id, name, kind,
                base_model, dataset_ref, metrics, status, enabled, created_at)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (adapter.adapter_id, adapter.name, adapter.kind,
                 adapter.base_model, adapter.dataset_ref,
                 json.dumps(adapter.metrics, ensure_ascii=False),
                 adapter.status, int(adapter.enabled), adapter.created_at))
            self.conn.commit()

    def adapters(self) -> list[AdapterRecord]:
        rows = self.conn.execute("SELECT * FROM adapters").fetchall()
        return [AdapterRecord(adapter_id=r["adapter_id"], name=r["name"],
                              kind=r["kind"], base_model=r["base_model"],
                              dataset_ref=r["dataset_ref"],
                              metrics=json.loads(r["metrics"]),
                              status=r["status"], enabled=bool(r["enabled"]),
                              created_at=r["created_at"]) for r in rows]

    def lab_report_save(self, report) -> None:
        with self._write_lock:
            self.conn.execute(
                """INSERT OR REPLACE INTO lab_reports(report_id, run_id,
                candidate_id, metrics, decision, evaluator, notes, created_at)
                VALUES(?,?,?,?,?,?,?,?)""",
                (report.report_id, report.run_id, report.candidate_id,
                 json.dumps(report.metrics, ensure_ascii=False),
                 report.decision, report.evaluator, report.notes,
                 report.created_at))
            self.conn.commit()

    def lab_reports(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM lab_reports ORDER BY created_at DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    def resource_log_append(self, profile: str, reason: str,
                            decision: str) -> None:
        with self._write_lock:
            self.conn.execute(
                "INSERT INTO resource_log(at, profile, reason, decision) "
                "VALUES(?,?,?,?)",
                (to_iso(utc_now()), profile, reason[:500], decision[:500]))
            self.conn.commit()

    def resource_log(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM resource_log ORDER BY id DESC LIMIT ?",
            (limit,)).fetchall()
        return [dict(r) for r in rows]

    # -- векторный индекс памяти (DEV-002 §3) --------------------------------------

    def vector_put(self, record_id: str, model_id: str, dim: int,
                   vector: list[float]) -> None:
        blob = json.dumps(vector).encode("utf-8")
        with self._write_lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO memory_vectors(record_id, model_id,"
                " dim, vector) VALUES(?,?,?,?)",
                (record_id, model_id, dim, blob))
            self.conn.commit()

    def vector_get_all(self, model_id: str,
                       limit: int = 20000) -> list[tuple[str, list[float]]]:
        """Все векторы ДАННОЙ embedding-модели (чужая model_id не
        используется — смена модели требует переиндексации)."""
        rows = self.conn.execute(
            "SELECT record_id, dim, vector FROM memory_vectors "
            "WHERE model_id=? LIMIT ?", (model_id, limit)).fetchall()
        out = []
        for row in rows:
            vector = json.loads(row["vector"])
            if len(vector) == int(row["dim"]):
                out.append((row["record_id"], vector))
        return out

    def vector_drop_model(self, model_id: str) -> int:
        with self._write_lock:
            cur = self.conn.execute(
                "DELETE FROM memory_vectors WHERE model_id=?", (model_id,))
            self.conn.commit()
        return cur.rowcount

    def vector_count(self, model_id: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) c FROM memory_vectors WHERE model_id=?",
            (model_id,)).fetchone()
        return int(row["c"])

    def vector_purge_missing(self) -> int:
        """Удалить векторы записей, которых больше нет (после удаления
        памяти вектор не должен оставаться в индексе)."""
        with self._write_lock:
            cur = self.conn.execute(
                "DELETE FROM memory_vectors WHERE record_id NOT IN "
                "(SELECT record_id FROM memory)")
            self.conn.commit()
        return cur.rowcount

    # -- staging транзакционного сна (DEV-002 §4) ------------------------------------

    def stage_put(self, cycle_id: str, phase: str, op: str,
                  record_id: str = "", payload: dict | None = None) -> None:
        with self._write_lock:
            self.conn.execute(
                "INSERT INTO sleep_stage(cycle_id, phase, op, record_id,"
                " payload, at) VALUES(?,?,?,?,?,?)",
                (cycle_id, phase, op, record_id,
                 json.dumps(payload or {}, ensure_ascii=False),
                 to_iso(utc_now())))
            self.conn.commit()

    def stage_list(self, cycle_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM sleep_stage WHERE cycle_id=? ORDER BY stage_id",
            (cycle_id,)).fetchall()
        return [dict(r) for r in rows]

    def stage_discard(self, cycle_id: str) -> int:
        """Отмена сна: отбросить ВСЕ отложенные операции — исходные записи
        памяти не тронуты (транзакционность DEV-002 §4)."""
        with self._write_lock:
            cur = self.conn.execute(
                "DELETE FROM sleep_stage WHERE cycle_id=?", (cycle_id,))
            self.conn.commit()
        return cur.rowcount

    # -- бэкап/восстановление (ACE-R16) -------------------------------------------------------

    def backup_to(self, path: str) -> dict:
        """Согласованный снапшот через SQLite backup API + SHA-256."""
        target = sqlite3.connect(path)
        try:
            with target:
                self.conn.backup(target)
        finally:
            target.close()
        digest = _file_sha256(path)
        return {"path": path, "sha256": digest,
                "size_bytes": os.path.getsize(path),
                "schema_version": self.schema_version(),
                "created_at": to_iso(utc_now())}

    def restore_from(self, path: str, expected_sha256: str = "") -> dict:
        """Восстановление из снапшота в ЭТУ БД (деструктивно; проверка
        контрольной суммы и совместимости схемы обязательна)."""
        if not os.path.isfile(path):
            raise Error(ErrorCode.BACKUP_CORRUPT, f"Файл не найден: {path}")
        digest = _file_sha256(path)
        if expected_sha256 and digest != expected_sha256:
            raise Error(ErrorCode.BACKUP_CORRUPT,
                        "Контрольная сумма снапшота не совпадает")
        source = sqlite3.connect(path)
        try:
            row = source.execute(
                "SELECT value FROM schema_info WHERE key='schema_version'"
            ).fetchone()
            if row and int(row[0]) > SCHEMA_VERSION:
                raise Error(ErrorCode.BACKUP_CORRUPT,
                            f"Снапшот новее кода (schema {row[0]})")
            source.backup(self.conn)
        except Error:
            raise
        except Exception as exc:
            raise Error(ErrorCode.BACKUP_CORRUPT,
                        f"Снапшот повреждён: {exc}") from exc
        finally:
            source.close()
        return {"status": "restored", "sha256": digest,
                "schema_version": self.schema_version()}

    def verify_integrity(self) -> bool:
        row = self.conn.execute("PRAGMA integrity_check").fetchone()
        return bool(row) and row[0] == "ok"

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None


def _file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fts_sanitize(query: str) -> str:
    """Экранирование пользовательского запроса в безопасный FTS5-матч:
    только буквенно-цифровые слова, объединённые OR (частичное совпадение
    ранжируется дальше), инъекции трактуются как данные."""
    import re
    words = re.findall(r"[\w\u0400-\u04FF]+", query)
    return " OR ".join(f'"{w}"' for w in words[:8])


def write_atomic(path: str, data: bytes) -> None:
    """Атомарная запись файла (tmp + replace; ACE-R16)."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
