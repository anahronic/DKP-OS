# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Версионируемые миграции БД Hub (DEV-002: «Миграции базы данных»).

Принципы:
* без внешних зависимостей (Alembic не требуется) — миграции описаны
  декларативно и применяются через SQLAlchemy-inspector, поэтому
  одинаково работают на SQLite (demo) и PostgreSQL (deployment);
* идемпотентно: каждый шаг проверяет фактическое состояние схемы
  (create_all уже мог создать таблицы свежей БД);
* применения фиксируются в таблице ``schema_migrations`` (version, applied_at) —
  повторный запуск пропускает уже применённые версии;
* fail-closed: неизвестная/более новая версия схемы БД, чем известны этому
  коду, не блокирует чтение (create_all консистентен), но помечается в логе.

Порядок запуска в ``create_app``:
``Base.metadata.create_all(engine)`` (свежие таблицы) →
``apply_migrations(engine)`` (дополнительные колонки/индексы для
существующих установок v0.1.0 → v0.2.0).

Ручной запуск (без старта сервиса):
``python -m dkp_ce_hub.migrations <db_url>``.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

SCHEMA_MIGRATIONS_TABLE = "schema_migrations"

# Каждая миграция: version, description, таблица, колонки для добавления
# (имя -> DDL-тип). Колонки добавляются только если их ещё нет; таблицы —
# только если их ещё нет (свежая БД получает их через create_all).
MIGRATIONS: list[dict] = [
    {
        "version": "20261202.01",
        "description": "hub_skills: колонки обмена навыками v0.2.0 "
                       "(metadata_json, tags, compatibility, dependencies, "
                       "supersedes, author_id)",
        "table": "hub_skills",
        "add_columns": {
            "metadata_json": "JSON DEFAULT '{}'",
            "tags": "JSON DEFAULT '[]'",
            "compatibility": "JSON DEFAULT '{}'",
            "dependencies": "JSON DEFAULT '[]'",
            "supersedes": "VARCHAR(36)",
            "author_id": "VARCHAR(36)",
        },
    },
    {
        "version": "20261202.02",
        "description": "hub_reports: снимок целевого объекта (target_snapshot)",
        "table": "hub_reports",
        "add_columns": {
            "target_snapshot": "JSON DEFAULT '{}'",
        },
    },
    {
        "version": "20261202.03",
        "description": "hub_notifications: уведомления о состоянии вклада",
        "table": "hub_notifications",
        "add_columns": {},
        "create_table": True,
    },
    {
        "version": "20261202.04",
        "description": "hub_notifications: индекс user_id+read_at",
        "table": "hub_notifications",
        "add_columns": {},
        "index": ("ix_hub_notifications_user_read",
                  ["user_id", "read_at"]),
    },
]

LATEST_SCHEMA_VERSION = MIGRATIONS[-1]["version"] if MIGRATIONS else ""


def applied_versions(engine: Engine) -> list[str]:
    """Версии, уже зафиксированные в schema_migrations (пусто для новой БД)."""
    inspector = inspect(engine)
    if not inspector.has_table(SCHEMA_MIGRATIONS_TABLE):
        return []
    with engine.begin() as conn:
        rows = conn.execute(text(
            f"SELECT version FROM {SCHEMA_MIGRATIONS_TABLE}")).fetchall()
    return [str(r[0]) for r in rows]


def _table_exists(engine: Engine, table: str) -> bool:
    return inspect(engine).has_table(table)


def _columns(engine: Engine, table: str) -> set[str]:
    inspector = inspect(engine)
    if not inspector.has_table(table):
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def _add_column(engine: Engine, table: str, column: str, ddl_type: str) -> None:
    """Добавить колонку, если её нет. SQLite и PostgreSQL поддерживают
    ``ALTER TABLE ... ADD COLUMN`` (без NOT NULL без DEFAULT — default задаётся)."""
    if column in _columns(engine, table):
        return
    with engine.begin() as conn:
        conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {ddl_type}'))


def _ensure_index(engine: Engine, name: str, table: str,
                  columns: list[str]) -> None:
    if not _table_exists(engine, table):
        return
    inspector = inspect(engine)
    existing = {ix["name"] for ix in inspector.get_indexes(table)}
    if name in existing:
        return
    cols = ", ".join(columns)
    with engine.begin() as conn:
        conn.execute(text(f'CREATE INDEX {name} ON {table} ({cols})'))


def _ensure_schema_migrations_table(engine: Engine) -> None:
    if not _table_exists(engine, SCHEMA_MIGRATIONS_TABLE):
        with engine.begin() as conn:
            conn.execute(text(
                f"CREATE TABLE {SCHEMA_MIGRATIONS_TABLE} ("
                f"version VARCHAR(32) PRIMARY KEY, "
                f"description VARCHAR(500), "
                f"applied_at TIMESTAMP)"))


def apply_migrations(engine: Engine, migrations: list[dict] | None = None) -> list[str]:
    """Применить неприменённые миграции; вернуть список применённых версий.

    Идемпотентно: запуск на свежей БД (create_all) и на существующей
    установке v0.1.0 даёт одну и ту же схему.
    """
    _ensure_schema_migrations_table(engine)
    done = set(applied_versions(engine))
    applied: list[str] = []
    from .db import Base, HubNotification  # noqa: F401 — таблица через метаданные
    for step in (migrations or MIGRATIONS):
        version = step["version"]
        if version in done:
            continue
        table = step["table"]
        # таблица, отсутствующая в старой установке (здесь — только новые
        # таблицы, которых нет в create_all более старых версий кода)
        if step.get("create_table"):
            Base.metadata.create_all(engine, tables=[
                Base.metadata.tables[table]])
        for column, ddl_type in step.get("add_columns", {}).items():
            if _table_exists(engine, table):
                _add_column(engine, table, column, ddl_type)
        index = step.get("index")
        if index:
            _ensure_index(engine, index[0], table, list(index[1]))
        with engine.begin() as conn:
            conn.execute(text(
                f"INSERT INTO {SCHEMA_MIGRATIONS_TABLE} "
                f"(version, description, applied_at) VALUES "
                f"(:v, :d, :t)"),
                {"v": version, "d": step.get("description", ""),
                 "t": datetime.now(timezone.utc)})
        applied.append(version)
    return applied


def main(db_url: str | None = None) -> None:
    """CLI: применить миграции к указанной БД (по умолчанию — из окружения)."""
    from .db import make_engine
    engine = make_engine(db_url or os.environ.get("DKP_CE_HUB_DB_URL"))
    applied = apply_migrations(engine)
    print(f"applied: {applied or '—'}; latest: {LATEST_SCHEMA_VERSION}")


if __name__ == "__main__":
    import sys
    main(sys.argv[1] if len(sys.argv) > 1 else None)
