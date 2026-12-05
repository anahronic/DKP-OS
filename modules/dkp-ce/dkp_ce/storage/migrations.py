# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Миграции SQLite DKP-CE.

Каждая мигция — SQL-скрипт в списке MIGRATIONS (по порядку). Применяются в
транзакции; применённые фиксируются в schema_migrations. Откат — файлы
``down`` для схемных изменений (политика: см. docs/USER_GUIDUE §миграции).

Соглашения:
* каждая таблица с агрегатами имеет version (оптимистическая блокировка);
* внешние ключи ON; изменения — транзакционно;
* audit_events — append-only с цепочкой integrity;
* plaintext-секреты не хранятся (их в CE нет вообще).
"""
from __future__ import annotations

MIGRATIONS: list[tuple[str, str]] = [
    ("0001_initial", """
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    module TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    objective TEXT NOT NULL,
    title TEXT NOT NULL,
    acceptance_json TEXT NOT NULL DEFAULT '[]',
    risk_class TEXT NOT NULL DEFAULT 'low',
    prerequisites_json TEXT NOT NULL DEFAULT '[]',
    license TEXT NOT NULL DEFAULT 'AGPL-3.0-or-later',
    state TEXT NOT NULL DEFAULT 'draft',
    language TEXT NOT NULL DEFAULT 'ru',
    claimed_skills_json TEXT NOT NULL DEFAULT '[]',
    estimated_minutes INTEGER NOT NULL DEFAULT 30,
    contribution_type TEXT NOT NULL DEFAULT 'code_patch',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_module ON tasks(module);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON tasks(state);

CREATE TABLE IF NOT EXISTS contributions (
    contribution_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(task_id),
    author_alias TEXT,
    author_local_id TEXT NOT NULL,
    roles_json TEXT NOT NULL DEFAULT '[]',
    consent_ref TEXT,
    artifact_kind TEXT NOT NULL DEFAULT 'patch',
    artifact_hash TEXT NOT NULL DEFAULT '',
    artifact_json TEXT NOT NULL DEFAULT '{}',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    test_evidence_json TEXT NOT NULL DEFAULT '[]',
    model_provenance_json TEXT NOT NULL DEFAULT '[]',
    review_refs_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'draft',
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contrib_task ON contributions(task_id);
CREATE INDEX IF NOT EXISTS idx_contrib_state ON contributions(state);

CREATE TABLE IF NOT EXISTS consents (
    consent_id TEXT PRIMARY KEY,
    subject TEXT NOT NULL,
    scope TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id TEXT PRIMARY KEY,
    contribution_id TEXT NOT NULL REFERENCES contributions(contribution_id),
    reviewer_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    reasons TEXT NOT NULL DEFAULT '',
    artifact_digest TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_contrib ON reviews(contribution_id);

CREATE TABLE IF NOT EXISTS skills (
    skill_id TEXT PRIMARY KEY,
    source_contribution_id TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    applicability TEXT NOT NULL,
    tests_ref TEXT NOT NULL,
    license TEXT NOT NULL DEFAULT 'AGPL-3.0-or-later',
    consent_ref TEXT NOT NULL,
    signature_status TEXT NOT NULL DEFAULT 'unsigned',
    state TEXT NOT NULL DEFAULT 'candidate',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    actor TEXT NOT NULL,
    operation TEXT NOT NULL,
    resource TEXT NOT NULL,
    decision TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    correlation_id TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    prev_hash TEXT NOT NULL DEFAULT '',
    integrity TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_events(created_at);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    budget_json TEXT NOT NULL DEFAULT '{}',
    result_ref TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS outbox (
    item_id TEXT PRIMARY KEY,
    operation TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    idempotency_key TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    preview_acknowledged INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_error TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    UNIQUE(idempotency_key)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);
"""),
    ("0002_indexes_final", """
CREATE INDEX IF NOT EXISTS idx_skills_source ON skills(source_contribution_id);
CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state);
"""),
]
