# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.corpus.store — SQLite storage with FTS5, versioning and
temporal queries (ТЗ §6.3, §6.5).

Design notes (ADR-0004): SQLite chosen as the v0.1.0 storage engine:
zero-configuration, transactional, FTS5 full-text search built in; a
PostgreSQL adapter can be added later behind the same StorageAdapter port.
Thread policy: the connection is created with check_same_thread=False and
every access is serialised by an RLock (FastAPI serves sync endpoints in
a threadpool).
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from typing import Iterable, List, Optional

from .models import LegalDocument

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    doc_uid TEXT PRIMARY KEY,
    doc_type TEXT NOT NULL,
    jurisdiction TEXT NOT NULL,
    title TEXT NOT NULL,
    title_en TEXT,
    source_name TEXT,
    source_url TEXT,
    fetch_date TEXT,
    validity_start TEXT,
    validity_end TEXT,
    validity_status TEXT,
    original_text TEXT,
    file_path TEXT,
    sha256 TEXT,
    verification_status TEXT,
    usage_restrictions TEXT,
    metadata_json TEXT
);
CREATE TABLE IF NOT EXISTS articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_uid TEXT NOT NULL REFERENCES documents(doc_uid) ON DELETE CASCADE,
    label TEXT,
    text TEXT
);
CREATE INDEX IF NOT EXISTS idx_articles_doc ON articles(doc_uid);
CREATE TABLE IF NOT EXISTS refs (
    from_uid TEXT, to_uid TEXT, ref_type TEXT,
    PRIMARY KEY (from_uid, to_uid, ref_type)
);
CREATE TABLE IF NOT EXISTS changelog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT DEFAULT (datetime('now')),
    kind TEXT, doc_uid TEXT, details_json TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    title, original_text, article_text,
    tokenize='unicode61 remove_diacritics 2'
);
"""


def _locked(fn):
    def wrapper(self, *a, **kw):
        with self._lock:
            return fn(self, *a, **kw)
    wrapper.__doc__ = fn.__doc__
    wrapper.__name__ = fn.__name__
    return wrapper


class CorpusStore:
    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.commit()
        self._batch = 0

    # -- writing -----------------------------------------------------------

    @contextlib.contextmanager
    def batch(self):
        """DKP OS: one commit for a whole build instead of one per document
        (thousands of synced commits made each corpus build take seconds).
        Writes inside are visible to this connection; committed at the end,
        also when a source fails midway (as with per-document commits)."""
        with self._lock:
            self._batch += 1
            try:
                yield self
            finally:
                self._batch -= 1
                if not self._batch:
                    self.db.commit()

    @_locked
    def upsert_document(self, doc: LegalDocument) -> bool:
        """Insert or update by doc_uid + content hash.  Returns True when the
        document is new or its content hash changed (dedup, ТЗ §6.5)."""
        doc.compute_sha256()
        row = self.db.execute(
            "SELECT sha256 FROM documents WHERE doc_uid=?", (doc.doc_uid,)).fetchone()
        if row and row["sha256"] == doc.sha256:
            return False  # deduplicated: identical content
        self.db.execute(
            """INSERT INTO documents
               (doc_uid, doc_type, jurisdiction, title, title_en, source_name,
                source_url, fetch_date, validity_start, validity_end,
                validity_status, original_text, file_path, sha256,
                verification_status, usage_restrictions, metadata_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(doc_uid) DO UPDATE SET
                 doc_type=excluded.doc_type, title=excluded.title,
                 title_en=excluded.title_en, source_name=excluded.source_name,
                 source_url=excluded.source_url, fetch_date=excluded.fetch_date,
                 validity_start=excluded.validity_start,
                 validity_end=excluded.validity_end,
                 validity_status=excluded.validity_status,
                 original_text=excluded.original_text,
                 file_path=excluded.file_path, sha256=excluded.sha256,
                 verification_status=excluded.verification_status,
                 usage_restrictions=excluded.usage_restrictions,
                 metadata_json=excluded.metadata_json""",
            (doc.doc_uid, doc.doc_type, doc.jurisdiction, doc.title,
             doc.title_en, doc.source_name, doc.source_url, doc.fetch_date,
             doc.validity_start, doc.validity_end, doc.validity_status,
             doc.original_text, doc.file_path, doc.sha256,
             doc.verification_status, doc.usage_restrictions,
             json.dumps(doc.metadata, ensure_ascii=False, sort_keys=True)))
        self.db.execute("DELETE FROM articles WHERE doc_uid=?", (doc.doc_uid,))
        for a in doc.articles:
            self.db.execute(
                "INSERT INTO articles (doc_uid, label, text) VALUES (?,?,?)",
                (doc.doc_uid, a.get("label"), a.get("text", "")))
        self.db.execute("DELETE FROM refs WHERE from_uid=?", (doc.doc_uid,))
        for r in doc.references:
            self.db.execute(
                "INSERT OR IGNORE INTO refs (from_uid, to_uid, ref_type) VALUES (?,?,?)",
                (doc.doc_uid, r["to_uid"], r.get("ref_type", "cites")))
        self._fts_reindex(doc)
        self.db.execute(
            "INSERT INTO changelog (kind, doc_uid, details_json) VALUES (?,?,?)",
            ("updated" if row else "added", doc.doc_uid,
             json.dumps({"sha256": doc.sha256}, ensure_ascii=False)))
        if not self._batch:
            self.db.commit()
        return True

    def _fts_reindex(self, doc: LegalDocument) -> None:
        """FTS5 index keyed by the documents table rowid."""
        row = self.db.execute("SELECT rowid FROM documents WHERE doc_uid=?",
                              (doc.doc_uid,)).fetchone()
        if not row:
            return
        rid = row["rowid"]
        self.db.execute("DELETE FROM docs_fts WHERE rowid=?", (rid,))
        at = " ".join(a.get("text", "") for a in doc.articles)
        self.db.execute(
            "INSERT INTO docs_fts (rowid, title, original_text, article_text) "
            "VALUES (?,?,?,?)",
            (rid, doc.title or "", doc.original_text or "", at))

    # -- reading -----------------------------------------------------------

    @_locked
    def get(self, doc_uid: str) -> Optional[LegalDocument]:
        row = self.db.execute("SELECT * FROM documents WHERE doc_uid=?",
                              (doc_uid,)).fetchone()
        if not row:
            return None
        d = LegalDocument(
            doc_uid=row["doc_uid"], doc_type=row["doc_type"],
            jurisdiction=row["jurisdiction"], title=row["title"],
            source_name=row["source_name"], source_url=row["source_url"],
            fetch_date=row["fetch_date"] or "",
            validity_start=row["validity_start"],
            validity_end=row["validity_end"],
            validity_status=row["validity_status"],
            original_text=row["original_text"], file_path=row["file_path"],
            sha256=row["sha256"],
            verification_status=row["verification_status"],
            usage_restrictions=row["usage_restrictions"] or "",
            title_en=row["title_en"],
            metadata=json.loads(row["metadata_json"] or "{}"))
        d.articles = [dict(a) for a in self.db.execute(
            "SELECT label, text FROM articles WHERE doc_uid=?", (doc_uid,))]
        d.references = [dict(r) for r in self.db.execute(
            "SELECT to_uid, ref_type FROM refs WHERE from_uid=?", (doc_uid,))]
        return d

    @_locked
    def find_by_title(self, title: str) -> List[LegalDocument]:
        """Exact and prefix matches: register titles usually continue with
        ', התש..."ג-1973' after the cited core title."""
        rows = self.db.execute(
            "SELECT doc_uid FROM documents WHERE title=? OR title LIKE ? "
            "ORDER BY doc_uid", (title, title + "%")).fetchall()
        return [d for d in (self.get(r["doc_uid"]) for r in rows) if d]

    @_locked
    def applicable_at(self, title: str, on_date: str) -> List[LegalDocument]:
        """ТЗ §6.3: which edition(s) of a named law apply on a given date.
        Exact or prefix title match (register titles append the year)."""
        rows = self.db.execute(
            """SELECT doc_uid FROM documents
               WHERE (title=? OR title LIKE ?)
               AND (validity_start IS NULL OR validity_start<=?)
               AND (validity_end IS NULL OR validity_end>=?)
               ORDER BY doc_uid""",
            (title, title + "%", on_date, on_date)).fetchall()
        return [d for d in (self.get(r["doc_uid"]) for r in rows) if d]

    @_locked
    def search_fts(self, query: str, limit: int = 20) -> List[LegalDocument]:
        """Full-text search (BM25-ranked by FTS5).  The query string must be
        FTS-safe (see search.py :func:`fts_sanitize`)."""
        try:
            rows = self.db.execute(
                "SELECT d.doc_uid FROM docs_fts f JOIN documents d ON d.rowid=f.rowid "
                "WHERE docs_fts MATCH ? ORDER BY bm25(docs_fts) LIMIT ?",
                (query, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        out: List[LegalDocument] = []
        for r in rows:
            d = self.get(r["doc_uid"])
            if d:
                out.append(d)
        return out

    @_locked
    def all_documents(self) -> Iterable[LegalDocument]:
        for r in self.db.execute("SELECT doc_uid FROM documents ORDER BY doc_uid"):
            d = self.get(r["doc_uid"])
            if d:
                yield d

    @_locked
    def stats(self) -> dict:
        def one(q, *a):
            return self.db.execute(q, a).fetchone()[0]
        return {
            "documents": one("SELECT COUNT(*) FROM documents"),
            "laws": one("SELECT COUNT(*) FROM documents WHERE doc_type='law'"),
            "with_full_text": one(
                "SELECT COUNT(*) FROM documents WHERE original_text IS NOT NULL"),
            "verified_official": one(
                "SELECT COUNT(*) FROM documents WHERE verification_status='VERIFIED_OFFICIAL'"),
            "by_jurisdiction": {
                r["jurisdiction"]: r["n"] for r in self.db.execute(
                    "SELECT jurisdiction, COUNT(*) n FROM documents GROUP BY jurisdiction")},
            "changelog_entries": one("SELECT COUNT(*) FROM changelog"),
        }

    @_locked
    def changelog(self, limit: int = 100) -> List[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM changelog ORDER BY id DESC LIMIT ?", (limit,))]

    def close(self) -> None:
        with self._lock:
            self.db.close()
