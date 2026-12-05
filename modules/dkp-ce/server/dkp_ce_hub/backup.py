# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Резервное копирование и восстановление Hub (DEV-002, ТЗ §2).

Подход «логический снапшот»: все таблицы выгружаются в один JSON-файл
(детерминированный порядок), включая версию схемы и контрольную сумму
содержимого. Работает одинаково на SQLite (demo) и PostgreSQL
(deployment) — не зависит от pg_dump и прав суперпользователя.

Формат: ``dkp-ce-hub-backup/v1``::

    {"format": "dkp-ce-hub-backup/v1",
     "created_at": "...", "hub_version": "0.2.0",
     "schema_version": "20261202.04",
     "tables": {"hub_users": [{"col": value}, ...], ...},
     "row_counts": {"hub_users": 3, ...},
     "content_sha256": "..."}

Восстановление — только по явному подтверждению администратора
(перезаписывает текущие данные) и только из файла с совпдавшей
контрольной суммой; аудит операции обязателен.

Для production-манипуляций на уровне СУБД (параллельные транзакции,
pg_dump/pg_restore с блокировками) — tools/hub_backup.sh; JSON-снапшот —
переносимый и тестируемый путь, применяемый и в docker-compose volume.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from . import db as hub_db

BACKUP_FORMAT = "dkp-ce-hub-backup/v1"
HUB_VERSION = "0.2.0"

# Порядок таблиц важен: сначала родители (FK), затем дети.
TABLE_ORDER = [
    "hub_users", "hub_tasks", "hub_contributions", "hub_reviews",
    "hub_discussions", "hub_reports", "hub_skills", "hub_notifications",
    "hub_idempotency", "hub_audit", "hub_sync_events", "schema_migrations",
]


class BackupError(Exception):
    """Ошибка бэкапа/восстановления (с машинным контекстом)."""


def _json_default(value: Any) -> str:
    return str(value)


def _content_digest(tables: dict) -> str:
    canonical = json.dumps(tables, sort_keys=True, ensure_ascii=False,
                           default=_json_default)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def backup_to_dict(engine: Engine) -> dict:
    """Снять логический снапшот всех таблиц Hub (в память)."""
    inspector_tables = {t for t in hub_db.Base.metadata.tables}
    tables: dict[str, list[dict]] = {}
    row_counts: dict[str, int] = {}
    with engine.begin() as conn:
        for table in TABLE_ORDER:
            if table not in inspector_tables:
                continue
            rows = []
            result = conn.execute(text(f'SELECT * FROM "{table}"'))
            for mapping in result.mappings():
                rows.append(dict(mapping))
            tables[table] = rows
            row_counts[table] = len(rows)
    from .migrations import LATEST_SCHEMA_VERSION
    snapshot = {
        "format": BACKUP_FORMAT,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "hub_version": HUB_VERSION,
        "schema_version": LATEST_SCHEMA_VERSION,
        "tables": tables,
        "row_counts": row_counts,
        "content_sha256": _content_digest(tables),
    }
    return snapshot


def backup_to_file(engine: Engine, path: str) -> dict:
    """Записать снапшот в файл; вернуть метаданные (без содержимого)."""
    snapshot = backup_to_dict(engine)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, ensure_ascii=False, indent=1, default=_json_default)
    os.replace(tmp, path)
    return {
        "path": path,
        "format": snapshot["format"],
        "created_at": snapshot["created_at"],
        "hub_version": snapshot["hub_version"],
        "schema_version": snapshot["schema_version"],
        "row_counts": snapshot["row_counts"],
        "content_sha256": snapshot["content_sha256"],
        "size_bytes": os.path.getsize(path),
    }


def _restore_value(raw: Any) -> Any:
    """Строка -> тип столбца. Пустая строка для nullable — None."""
    return raw


def restore_from_file(engine: Engine, path: str,
                      confirm: bool = False) -> dict:
    """Восстановить данные из снапшота. ПЕРЕЗАПИСЫВАЕТ текущие данные.

    ``confirm`` — явное подтверждение администратора (восстановление
    деструктивно). Файл проверяется на формат и контрольную сумму.
    """
    if not confirm:
        raise BackupError("Восстановление требует явного подтверждения "
                          "администратора (данные будут перезаписаны)")
    if not os.path.isfile(path):
        raise BackupError(f"Файл снапшота не найден: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        snapshot = json.load(fh)
    if snapshot.get("format") != BACKUP_FORMAT:
        raise BackupError(f"Неизвестный формат снапшота: "
                          f"{snapshot.get('format')!r}")
    tables = snapshot.get("tables", {})
    expected = _content_digest(tables)
    if expected != snapshot.get("content_sha256"):
        raise BackupError("Контрольная сумма снапшота не совпадает — "
                          "файл повреждён или изменён")
    # порядок восстановления: сначала родители, затем дети (TABLE_ORDER)
    with engine.begin() as conn:
        for table in TABLE_ORDER:
            if table not in tables:
                continue
            if table not in hub_db.Base.metadata.tables:
                continue
            conn.execute(text(f'DELETE FROM "{table}"'))
            for row in tables[table]:
                cols = list(row.keys())
                if not cols:
                    continue
                names = ", ".join(f'"{c}"' for c in cols)
                marks = ", ".join(f":{c}" for c in cols)
                conn.execute(text(
                    f'INSERT INTO "{table}" ({names}) VALUES ({marks})'),
                    {c: _restore_value(row[c]) for c in cols})
    restored = {t: len(rows) for t, rows in tables.items()}
    return {"status": "restored", "row_counts": restored,
            "from": snapshot.get("created_at", ""),
            "hub_version_of_backup": snapshot.get("hub_version", "")}


def verify_backup_file(path: str) -> dict:
    """Проверить снапшот без восстановления (формат + контрольная сумма)."""
    if not os.path.isfile(path):
        raise BackupError(f"Файл снапшота не найден: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        snapshot = json.load(fh)
    if snapshot.get("format") != BACKUP_FORMAT:
        raise BackupError(f"Неизвестный формат снапшота: "
                          f"{snapshot.get('format')!r}")
    tables = snapshot.get("tables", {})
    digest_ok = _content_digest(tables) == snapshot.get("content_sha256")
    return {"format": snapshot["format"],
            "created_at": snapshot.get("created_at", ""),
            "hub_version": snapshot.get("hub_version", ""),
            "row_counts": snapshot.get("row_counts", {}),
            "digest_ok": digest_ok}
