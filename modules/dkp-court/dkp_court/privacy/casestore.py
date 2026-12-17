# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.privacy.casestore — encrypted case persistence (ТЗ-002 §13).

Encryption by DEFAULT: every case payload (statements, evidence content,
private materials, negotiation history) is stored ONLY as an AES-256-GCM
blob under a per-case derived key.  Extracted evidence text lives inside
the encrypted payload — it is never written to the FTS index (which
contains only the public legal corpus), never logged, and never included
in diagnostics (tests enforce this).

Key management: master key from DKP_COURT_MASTER_KEY (env) or a generated
key file (0600).  DKP OS: an external key store (the DKP OS Secret Store,
``KeyRing(store=...)``) replaces the key file.  Key rotation re-encrypts every case blob under a new
master key; the old key is then removed from the keyring.

Vault format: b"DKPC2" | key_ver (1 byte) | nonce (12) | ciphertext+tag.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Dict, Optional

from ..case.case_builder import Case
from ..case.evidence import EvidenceGraph, EvidenceItem
from .crypto import CaseVault, hkdf, _load_master_key

BLOB_HEADER = b"DKPC2"
KEYFILE_NAME = ".master_key"


class KeyRing:
    """Current master key + prior versions (for rotation migration)."""

    def __init__(self, data_dir: str, store=None):
        self.data_dir = data_dir
        # DKP OS: ``store`` — external key store (DKP OS Secret Store):
        # ``load() -> list[bytes] | None``, ``save(keys)``.  With a store
        # no key file is written; a store in an unknown state raises (a new
        # key is never generated over keys that may exist).
        self.store = store
        env = os.environ.get("DKP_COURT_MASTER_KEY")
        if store is not None:
            keys = store.load()
            if not keys:
                import secrets as _s
                keys = [_s.token_bytes(32)]
                store.save(keys)
            self.keys = list(keys)
        elif env:
            self.keys = [hkdf(env.encode(), "dkp-court-master")]
        else:
            kf = os.path.join(data_dir, KEYFILE_NAME)
            if os.path.exists(kf):
                self.keys = self._read_keyfile(kf)
            else:
                import secrets as _s
                self.keys = [_s.token_bytes(32)]
                self._write_keyfile(kf, self.keys)
        self.rotation_dir = os.path.join(data_dir, "master_key_history")
        os.makedirs(self.rotation_dir, exist_ok=True)

    @staticmethod
    def _read_keyfile(path: str) -> list:
        with open(path, "rb") as f:
            data = f.read()
        # keyfile format: b"DKPK1" + n(1) + [len(1)+key]...
        if data.startswith(b"DKPK1"):
            n = data[5]
            keys, i = [], 6
            for _ in range(n):
                ln = data[i]; i += 1
                keys.append(data[i:i + ln]); i += ln
            return keys
        return [data]  # legacy single-key format (v0.1.0)

    def _write_keyfile(self, path: str, keys: list) -> None:
        payload = bytearray(b"DKPK1")
        payload.append(len(keys))
        for k in keys:
            payload.append(len(k))
            payload.extend(k)
        with open(path, "wb") as f:
            f.write(bytes(payload))
        os.chmod(path, 0o600)

    @property
    def current(self) -> bytes:
        return self.keys[0]

    def rotate(self, new_master: Optional[bytes] = None) -> bytes:
        """Generate/accept a new master key.  The old key stays in the keyring
        until :meth:`drop_old_keys` is called after successful re-encryption."""
        import secrets as _s
        new_key = new_master or _s.token_bytes(32)
        self.keys.insert(0, new_key)
        self._persist()
        return new_key

    def drop_old_keys(self) -> None:
        self.keys = self.keys[:1]
        self._persist()

    def _persist(self) -> None:
        if self.store is not None:          # DKP OS: Secret Store
            self.store.save(self.keys)
        else:
            self._write_keyfile(os.path.join(self.data_dir, KEYFILE_NAME), self.keys)


class SecureVault:
    """AES-256-GCM envelope with explicit key versions."""

    def __init__(self, keyring: KeyRing):
        self.keyring = keyring

    def _case_key(self, case_id: str, master: bytes) -> bytes:
        return hkdf(master, f"case:{case_id}")

    def encrypt(self, case_id: str, plaintext: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        master = self.keyring.current
        key_ver = 0  # index of current key in keyring
        nonce = os.urandom(12)
        ct = AESGCM(self._case_key(case_id, master)).encrypt(
            nonce, plaintext, case_id.encode("utf-8"))
        return BLOB_HEADER + bytes([key_ver]) + nonce + ct

    def decrypt(self, case_id: str, blob: bytes) -> bytes:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not blob.startswith(BLOB_HEADER):
            raise ValueError("unknown vault format")
        key_ver = blob[len(BLOB_HEADER)]
        nonce = blob[len(BLOB_HEADER) + 1:len(BLOB_HEADER) + 13]
        ct = blob[len(BLOB_HEADER) + 13:]
        if key_ver >= len(self.keyring.keys):
            raise ValueError("key version not in keyring")
        # DKP OS: the version byte is the key's index at encryption time;
        # a rotation interrupted after the new key was persisted shifts the
        # indices, so the other keys of the ring are tried as well (AES-GCM
        # authenticates: a wrong key never yields plaintext)
        from cryptography.exceptions import InvalidTag
        keys = self.keyring.keys
        for i in [key_ver] + [j for j in range(len(keys)) if j != key_ver]:
            try:
                return AESGCM(self._case_key(case_id, keys[i])).decrypt(
                    nonce, ct, case_id.encode("utf-8"))
            except InvalidTag:
                continue
        raise InvalidTag()

    def re_encrypt_all(self, rows: list):
        """Rotation helper: rows = [(case_id, blob)] -> [(case_id, new_blob)]."""
        out = []
        for case_id, blob in rows:
            plaintext = self.decrypt(case_id, blob)
            out.append((case_id, self.encrypt(case_id, plaintext)))
        return out


def _has_encrypted_rows(db_path: str) -> bool:
    """DKP OS: the database already holds encrypted case data (unknown -> True)."""
    if not os.path.exists(db_path):
        return False
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return any(con.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                   for t in ("cases", "case_files", "validation_cases", "validation_reviews") if t in tables)
    except sqlite3.Error:
        return True
    finally:
        con.close()


class SecureCaseStore:
    """SQLite-backed case persistence; payloads are always encrypted."""

    def __init__(self, db_path: str, data_dir: str, key_store=None):
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        # DKP OS (S-28 §5): the key file is missing (e.g. a data backup restored on another computer) while
        # encrypted cases exist — a new key would hide the loss of the old one: refuse instead.
        if (key_store is None and not os.environ.get("DKP_COURT_MASTER_KEY")
                and not os.path.exists(os.path.join(data_dir, KEYFILE_NAME)) and _has_encrypted_rows(db_path)):
            raise RuntimeError("case master key is missing while encrypted cases exist: the saved cases cannot "
                               "be decrypted; no new key is created (restore the key file or the secret store)")
        self.keyring = KeyRing(data_dir, store=key_store)
        self.vault = SecureVault(self.keyring)
        self._lock = threading.RLock()
        # DKP OS: every encrypted column — (table, column, scope prefix);
        # the vault scope is prefix + case_id.  Key rotation re-encrypts all
        # of them (validation data registers its own columns)
        self.encrypted_columns = [("cases", "payload", ""),
                                  ("case_files", "content", "")]
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS cases (
            case_id TEXT PRIMARY KEY,
            owner_user_id TEXT NOT NULL,
            title TEXT NOT NULL,          -- non-sensitive handle only
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            payload BLOB NOT NULL         -- AES-256-GCM encrypted
        );
        CREATE TABLE IF NOT EXISTS case_files (
            file_id TEXT PRIMARY KEY,
            case_id TEXT NOT NULL,
            name TEXT NOT NULL,
            content BLOB NOT NULL,        -- encrypted evidence bytes
            created_at REAL NOT NULL
        );
        """)
        self.db.commit()

    # -- cases ------------------------------------------------------------

    def save_case(self, case: Case, owner_user_id: str) -> None:
        payload = json.dumps({
            "case": _case_to_dict(case),
            "evidence": getattr(case, "_evidence_snapshot",
                                {"items": [], "edges": []}),
            "settlement": getattr(case, "_settlement_state", None),
        }, ensure_ascii=False, default=str).encode("utf-8")
        blob = self.vault.encrypt(case.case_id, payload)
        with self._lock:
            self.db.execute(
                """INSERT INTO cases (case_id, owner_user_id, title, created_at, updated_at, payload)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(case_id) DO UPDATE SET
                     title=excluded.title, updated_at=excluded.updated_at,
                     payload=excluded.payload""",
                (case.case_id, owner_user_id, case.title, case.created_at,
                 time.time(), blob))
            self.db.commit()

    def load_case(self, case_id: str) -> Optional[Case]:
        with self._lock:
            row = self.db.execute(
                "SELECT payload FROM cases WHERE case_id=?", (case_id,)).fetchone()
        if not row:
            return None
        data = json.loads(self.vault.decrypt(case_id, row["payload"]).decode("utf-8"))
        case = _case_from_dict(data["case"])
        case._evidence_snapshot = data.get("evidence", {"items": [], "edges": []})
        case._settlement_state = data.get("settlement")
        return case

    def exists(self, case_id: str) -> bool:
        with self._lock:
            return self.db.execute(
                "SELECT 1 FROM cases WHERE case_id=?", (case_id,)).fetchone() is not None

    def list_cases_for(self, user_id: str, memberships: Dict[str, str]) -> list:
        """Titles visible to a user: only cases they are a member of (isolation)."""
        out = []
        for case_id, party in memberships.items():
            with self._lock:
                row = self.db.execute(
                    "SELECT case_id, title, updated_at FROM cases WHERE case_id=?",
                    (case_id,)).fetchone()
            if row:
                out.append({"case_id": row["case_id"], "title": row["title"],
                            "party": party, "updated_at": row["updated_at"]})
        return sorted(out, key=lambda r: -r["updated_at"])

    # -- evidence files ------------------------------------------------------

    def save_evidence_file(self, case_id: str, file_id: str, name: str,
                           content: bytes) -> None:
        blob = self.vault.encrypt(case_id, content)
        with self._lock:
            self.db.execute(
                "INSERT OR REPLACE INTO case_files (file_id, case_id, name, content, created_at) "
                "VALUES (?,?,?,?,?)",
                (file_id, case_id, name, blob, time.time()))
            self.db.commit()

    def load_evidence_file(self, case_id: str, file_id: str) -> Optional[bytes]:
        with self._lock:
            row = self.db.execute(
                "SELECT content FROM case_files WHERE case_id=? AND file_id=?",
                (case_id, file_id)).fetchone()
        return self.vault.decrypt(case_id, row["content"]) if row else None

    # -- rotation -------------------------------------------------------------

    def rotate_master_key(self) -> dict:
        """Rotate the master key and re-encrypt every stored case payload.

        Order matters: all blobs are decrypted with the CURRENT keyring
        BEFORE the new key becomes current (a rotated key changes key
        indices); then every payload is re-encrypted under the new master
        key, verified, and only then are the old keys dropped.

        DKP OS: every column in ``encrypted_columns`` is re-encrypted
        (cases, evidence files and the validation programme data)."""
        with self._lock:
            # 1. decrypt everything with the OLD key (keyring still unchanged)
            plain = []
            for table, column, prefix in self.encrypted_columns:
                for rid, case_id, blob in self.db.execute(
                        f"SELECT rowid AS rid, case_id, {column} FROM {table} "
                        f"WHERE {column} IS NOT NULL").fetchall():
                    scope = prefix + case_id
                    plain.append((table, column, rid, scope,
                                  self.vault.decrypt(scope, blob)))
            # 2. rotate: new key becomes current
            self.keyring.rotate()
            # 3. re-encrypt under the new current key
            fresh = [(t, c, rid, scope, self.vault.encrypt(scope, blob))
                     for t, c, rid, scope, blob in plain]
            for t, c, rid, scope, blob in fresh:
                self.db.execute(f"UPDATE {t} SET {c}=? WHERE rowid=?",
                                (blob, rid))
            self.db.commit()
            # 4. verify before dropping old keys
            for t, c, rid, scope, blob in fresh:
                self.vault.decrypt(scope, blob)
            self.keyring.drop_old_keys()
        count = {}
        for t, *_ in fresh:
            count[t] = count.get(t, 0) + 1
        return {"cases_reencrypted": count.get("cases", 0),
                "files_reencrypted": count.get("case_files", 0),
                "validation_reencrypted": sum(
                    v for k, v in count.items() if k.startswith("validation_"))}


# ---------------------------------------------------------------------------
# serialisation helpers
# ---------------------------------------------------------------------------

def _case_to_dict(case: Case) -> dict:
    from ..case.statements import StatementState
    return {
        "case_id": case.case_id, "title": case.title,
        "jurisdiction": case.jurisdiction, "case_type": case.case_type,
        "created_at": case.created_at,
        "parties": {k: vars(p) for k, p in case.parties.items()},
        "timeline": [vars(e) for e in case.timeline],
        "statements": {sid: {
            "statement_id": s.statement_id, "text": s.text, "party": s.party,
            "state": s.state.value, "evidence_ids": s.evidence_ids,
            "contradicted_by": s.contradicted_by,
            "is_fact_claim": s.is_fact_claim, "note": s.note,
        } for sid, s in case.statements.items()},
        "claims": [vars(c) for c in case.claims],
        "evidence_ids": case.evidence_ids,
        "damages": [vars(d) for d in case.damages],
        "applicable_norms": case.applicable_norms,
        "causal_links": case.causal_links,
        "procedural_status": case.procedural_status,
        "user_description": case.user_description,
    }


def _evidence_to_dict(case: Case) -> dict:
    # evidence graph lives on the case's EvidenceGraph in the app layer;
    # persisted here for durability (items + edges)
    return getattr(case, "_evidence_snapshot", {"items": [], "edges": []})


def _case_from_dict(data: dict) -> Case:
    from ..case.case_builder import (Case, Claim, DamageAssessment, Party,
                                     TimelineEvent)
    from ..case.statements import Statement, StatementState
    c = Case(
        case_id=data["case_id"], title=data["title"],
        jurisdiction=data.get("jurisdiction", "IL"),
        case_type=data.get("case_type", "small_claim"),
        created_at=float(data.get("created_at", time.time())),
        procedural_status=data.get("procedural_status", "draft"),
        user_description=data.get("user_description", ""))
    for pid, p in data.get("parties", {}).items():
        c.parties[pid] = Party(pid, p.get("display_name", ""),
                               p.get("kind", "individual"),
                               p.get("represented_by_ai", ""))
    for e in data.get("timeline", []):
        c.timeline.append(TimelineEvent(e["event_id"], e["date"],
                                        e["description"], e.get("channel", "facts"),
                                        e.get("evidence_ids", [])))
    for sid, s in data.get("statements", {}).items():
        c.statements[sid] = Statement(
            statement_id=sid, text=s["text"], party=s["party"],
            state=StatementState(s["state"]),
            evidence_ids=s.get("evidence_ids", []),
            contradicted_by=s.get("contradicted_by", []),
            is_fact_claim=s.get("is_fact_claim", True),
            note=s.get("note"))
    for cl in data.get("claims", []):
        c.claims.append(Claim(cl["claim_id"], cl["party"], cl["kind"],
                              cl.get("amount"), cl.get("currency", "ILS"),
                              cl.get("legal_basis", []),
                              cl.get("supports_statement_ids", [])))
    for d in data.get("damages", []):
        c.damages.append(DamageAssessment(d["kind"], d["description"],
                                          d.get("amount"), d.get("proven_amount"),
                                          d.get("evidence_ids", [])))
    c.evidence_ids = data.get("evidence_ids", [])
    c.applicable_norms = data.get("applicable_norms", [])
    c.causal_links = data.get("causal_links", [])
    ev = data.get("evidence", {})
    c._evidence_snapshot = ev
    return c
