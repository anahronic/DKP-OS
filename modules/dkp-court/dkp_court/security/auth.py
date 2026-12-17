# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""dkp_court.security.auth — Authentication & Authorization (ТЗ-002 §11, §12).

P0 requirements implemented here:
  * real user accounts (PBKDF2-HMAC-SHA256 password hashing, per-user salt);
  * server-side sessions (tokens stored ONLY as SHA-256 hashes, expiry,
    revocation);
  * case access control through membership — the party role of the acting
    user is derived from the membership table, NEVER from client input;
  * time-limited, single-use invitation tokens (hashed, replay-protected);
  * API keys for programmatic interfaces (MCP/CLI), revocable;
  * admin role separated from party roles (admins manage accounts, never
    act as parties; they cannot read case materials without membership);
  * all interfaces (REST/MCP/CLI) authorise through this single module.

Case isolation (§12): every case-data access passes through
:meth:`AuthService.authorize`; a user who is not a member of the case gets
403-style PermissionError.  Party-confidential materials are additionally
gated by visibility checks in the application layer.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Optional, Set

PBKDF2_ITERATIONS = int(os.environ.get("DKP_COURT_PBKDF2_ITERATIONS", "310000"))
SESSION_TTL_SECONDS = int(os.environ.get("DKP_COURT_SESSION_TTL", str(12 * 3600)))
INVITE_TTL_SECONDS = int(os.environ.get("DKP_COURT_INVITE_TTL", str(14 * 24 * 3600)))


class AuthError(Exception):
    """Authentication/authorisation failure (401 semantics)."""


class PermissionDenied(PermissionError):
    """Authorisation failure for an authenticated principal (403)."""


def hash_password(password: str, salt: Optional[bytes] = None,
                  iterations: int = PBKDF2_ITERATIONS) -> str:
    """PBKDF2-HMAC-SHA256; returns 'pbkdf2$iterations$salt_hex$dk_hex'."""
    if not password or len(password) > 1024:
        raise AuthError("invalid password")
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, iterations, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except (ValueError, AttributeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Principal:
    """The authenticated actor.  `party_for(case)` is derived from
    membership server-side; clients can never assert it."""
    user_id: str
    username: str
    is_admin: bool = False

    def party_for(self, case_id: str, memberships: dict) -> Optional[str]:
        return memberships.get((self.user_id, case_id))


class _Db:
    """SQLite-backed auth store (thread-safe via RLock)."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS users (
        user_id TEXT PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        created_at REAL NOT NULL,
        disabled INTEGER NOT NULL DEFAULT 0,
        is_admin INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS api_keys (
        key_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        label TEXT,
        created_at REAL NOT NULL,
        revoked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS case_members (
        user_id TEXT NOT NULL,
        case_id TEXT NOT NULL,
        party TEXT NOT NULL,          -- 'A' | 'B' | 'neutral'
        granted_at REAL NOT NULL,
        granted_by TEXT,
        PRIMARY KEY (user_id, case_id)
    );
    CREATE TABLE IF NOT EXISTS invites (
        invite_id TEXT PRIMARY KEY,
        token_hash TEXT UNIQUE NOT NULL,
        case_id TEXT NOT NULL,
        party TEXT NOT NULL,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        used_at REAL,
        used_by TEXT
    );
    """

    def __init__(self, db_path: str):
        self.path = db_path
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(self.SCHEMA)
        self.db.commit()


class AuthService:
    """Single authorisation model for REST, MCP and CLI."""

    def __init__(self, db_path: str):
        self.store = _Db(db_path)

    # -- users ---------------------------------------------------------------

    def register(self, username: str, password: str,
                 is_admin: bool = False) -> Principal:
        username = (username or "").strip()
        if not (3 <= len(username) <= 64) or not username.replace("_", "").replace("-", "").replace(".", "").isalnum():
            raise AuthError("username must be 3-64 chars, alphanumeric/-/_/.")
        with self.store._lock:
            row = self.store.db.execute(
                "SELECT user_id FROM users WHERE username=?", (username,)).fetchone()
            if row:
                raise AuthError("username already taken")
            user_id = f"U-{secrets.token_hex(8)}"
            self.store.db.execute(
                "INSERT INTO users (user_id, username, password_hash, created_at, is_admin) "
                "VALUES (?,?,?,?,?)",
                (user_id, username, hash_password(password), time.time(),
                 int(bool(is_admin))))
            self.store.db.commit()
        return Principal(user_id, username, bool(is_admin))

    def login(self, username: str, password: str) -> str:
        """Returns a session token (shown once; only its hash is stored)."""
        with self.store._lock:
            row = self.store.db.execute(
                "SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            # constant-ish time: always run a pbkdf2 round
            verify_password(password, row["password_hash"] if row else
                            "pbkdf2$310000$00$00")
            raise AuthError("invalid credentials")
        if row["disabled"]:
            raise AuthError("account disabled")
        token = secrets.token_urlsafe(32)
        with self.store._lock:
            self.store.db.execute(
                "INSERT INTO sessions (token_hash, user_id, created_at, expires_at) "
                "VALUES (?,?,?,?)",
                (_token_hash(token), row["user_id"], time.time(),
                 time.time() + SESSION_TTL_SECONDS))
            self.store.db.commit()
        return token

    def logout(self, token: str) -> None:
        with self.store._lock:
            self.store.db.execute(
                "UPDATE sessions SET revoked=1 WHERE token_hash=?",
                (_token_hash(token),))
            self.store.db.commit()

    def principal_for_token(self, token: str) -> Principal:
        """Session token OR api key (same bearer interface)."""
        if not token:
            raise AuthError("missing credentials")
        th = _token_hash(token)
        with self.store._lock:
            s = self.store.db.execute(
                "SELECT s.*, u.username, u.disabled, u.is_admin "
                "FROM sessions s JOIN users u ON u.user_id=s.user_id "
                "WHERE s.token_hash=?", (th,)).fetchone()
            if s:
                if s["revoked"] or s["expires_at"] < time.time() or s["disabled"]:
                    raise AuthError("session invalid or expired")
                return Principal(s["user_id"], s["username"], bool(s["is_admin"]))
            k = self.store.db.execute(
                "SELECT k.*, u.username, u.disabled, u.is_admin "
                "FROM api_keys k JOIN users u ON u.user_id=k.user_id "
                "WHERE k.key_hash=?", (th,)).fetchone()
            if k and not k["revoked"] and not k["disabled"]:
                return Principal(k["user_id"], k["username"], bool(k["is_admin"]))
        raise AuthError("invalid credentials")

    # -- api keys (programmatic access: MCP/CLI) ------------------------------

    def create_api_key(self, principal: Principal, label: str = "") -> str:
        key = "dkpk_" + secrets.token_urlsafe(32)
        with self.store._lock:
            self.store.db.execute(
                "INSERT INTO api_keys (key_hash, user_id, label, created_at) "
                "VALUES (?,?,?,?)",
                (_token_hash(key), principal.user_id, label[:100], time.time()))
            self.store.db.commit()
        return key

    def revoke_api_key(self, key: str) -> None:
        with self.store._lock:
            self.store.db.execute(
                "UPDATE api_keys SET revoked=1 WHERE key_hash=?",
                (_token_hash(key),))
            self.store.db.commit()

    # -- case membership & isolation -------------------------------------------

    def create_case_membership(self, principal: Principal, case_id: str,
                               party: str) -> None:
        """The case creator becomes a member (party A by convention)."""
        if party not in ("A", "B", "neutral"):
            raise AuthError("party must be A, B or neutral")
        with self.store._lock:
            self.store.db.execute(
                "INSERT OR REPLACE INTO case_members (user_id, case_id, party, granted_at, granted_by) "
                "VALUES (?,?,?,?,?)",
                (principal.user_id, case_id, party, time.time(), principal.user_id))
            self.store.db.commit()

    def memberships_of(self, principal: Principal) -> dict:
        with self.store._lock:
            rows = self.store.db.execute(
                "SELECT case_id, party FROM case_members WHERE user_id=?",
                (principal.user_id,)).fetchall()
        return {r["case_id"]: r["party"] for r in rows}

    def members_of_case(self, case_id: str) -> dict:
        with self.store._lock:
            rows = self.store.db.execute(
                "SELECT user_id, party FROM case_members WHERE case_id=?",
                (case_id,)).fetchall()
        return {r["user_id"]: r["party"] for r in rows}

    def party_for(self, principal: Principal, case_id: str) -> Optional[str]:
        """The ONLY way an actor's party role is determined: membership lookup.
        Client-supplied party parameters are never trusted (ТЗ-002 §11)."""
        with self.store._lock:
            row = self.store.db.execute(
                "SELECT party FROM case_members WHERE user_id=? AND case_id=?",
                (principal.user_id, case_id)).fetchone()
        return row["party"] if row else None

    # -- invitations (time-limited, single-use, replay-protected) ----------------

    def issue_invite(self, principal: Principal, case_id: str,
                      party: str = "B", ttl: int = INVITE_TTL_SECONDS) -> str:
        """Returns the invitation token ONCE; only its hash is stored."""
        if party not in ("B", "A", "neutral"):
            raise AuthError("bad invited party")
        # only a member of the case may invite
        if self.party_for(principal, case_id) is None and not principal.is_admin:
            raise PermissionDenied("not a member of this case")
        token = secrets.token_urlsafe(32)
        with self.store._lock:
            self.store.db.execute(
                "INSERT INTO invites (invite_id, token_hash, case_id, party, "
                "created_at, expires_at) VALUES (?,?,?,?,?,?)",
                (f"INV-{secrets.token_hex(6)}", _token_hash(token), case_id,
                 party, time.time(), time.time() + ttl))
            self.store.db.commit()
        return token

    def accept_invite(self, principal: Principal, token: str) -> tuple:
        """Single-use acceptance: returns (case_id, party).

        Replay protection: the row is marked used atomically; a second use
        of the same token raises AuthError.
        """
        th = _token_hash(token)
        with self.store._lock:
            row = self.store.db.execute(
                "SELECT * FROM invites WHERE token_hash=?", (th,)).fetchone()
            if not row:
                raise AuthError("unknown invitation")
            if row["used_at"] is not None:
                raise AuthError("invitation already used (replay rejected)")
            if row["expires_at"] < time.time():
                raise AuthError("invitation expired")
            # a user who is ALREADY a member of the case cannot accept an
            # invitation to it (the REPLACE of the (user, case) membership
            # would corrupt their existing party role — red-team finding)
            existing = self.store.db.execute(
                "SELECT party FROM case_members WHERE user_id=? AND case_id=?",
                (principal.user_id, row["case_id"])).fetchone()
            if existing:
                raise PermissionDenied(
                    f"user '{principal.username}' is already party "
                    f"'{existing['party']}' of this case; one user cannot "
                    "hold both sides of the same dispute")
            # atomic single-use claim: UPDATE ... WHERE used_at IS NULL
            cur = self.store.db.execute(
                "UPDATE invites SET used_at=?, used_by=? "
                "WHERE token_hash=? AND used_at IS NULL",
                (time.time(), principal.user_id, th))
            self.store.db.commit()
            if cur.rowcount != 1:
                raise AuthError("invitation already used (replay rejected)")
            self.store.db.execute(
                "INSERT OR REPLACE INTO case_members (user_id, case_id, party, granted_at, granted_by) "
                "VALUES (?,?,?,?,?)",
                (principal.user_id, row["case_id"], row["party"], time.time(),
                 principal.user_id))
            self.store.db.commit()
            return row["case_id"], row["party"]

    def decline_invite(self, token: str) -> None:
        """Declining also consumes the invitation (single-use by design)."""
        th = _token_hash(token)
        with self.store._lock:
            cur = self.store.db.execute(
                "UPDATE invites SET used_at=?, used_by='declined' "
                "WHERE token_hash=? AND used_at IS NULL",
                (time.time(), th))
            self.store.db.commit()
            if cur.rowcount != 1:
                raise AuthError("invitation already used or unknown")

    # -- authorisation -----------------------------------------------------------

    #: actions a party member may perform on their own case
    PARTY_ACTIONS = {
        "read_case", "submit_evidence", "link_evidence", "run_simulation",
        "propose_settlement", "confirm_settlement", "file_dispute",
        "invite_party", "answer_question", "add_argument", "export_report",
        "dkp_justice", "comparative", "strategy", "settlement_options",
        "joint_facts", "respond_invite", "negotiation_state",
    }
    NEUTRAL_ACTIONS = {"read_case", "run_simulation", "export_report"}

    def authorize(self, principal: Principal, case_id: str, action: str) -> str:
        """Authorize a case action.  Returns the party role.  Raises
        PermissionDenied for non-members (case isolation / IDOR defence)
        and for actions outside the role's power set."""
        party = self.party_for(principal, case_id)
        if party is None:
            # admins do NOT bypass case isolation (ТЗ-002 §11: разграничение
            # полномочий; §25: изменение результата администратором)
            raise PermissionDenied(
                f"user '{principal.username}' is not a member of case '{case_id}' "
                f"(case isolation)")
        allowed: Set[str]
        if party in ("A", "B"):
            allowed = self.PARTY_ACTIONS
        elif party == "neutral":
            allowed = self.NEUTRAL_ACTIONS
        else:  # pragma: no cover
            allowed = set()
        if action not in allowed:
            raise PermissionDenied(
                f"party '{party}' cannot perform '{action}' "
                f"(allowed: {sorted(allowed)})")
        return party

    # -- admin -------------------------------------------------------------------

    def admin_list_users(self, principal: Principal) -> list:
        if not principal.is_admin:
            raise PermissionDenied("admin only")
        with self.store._lock:
            rows = self.store.db.execute(
                "SELECT user_id, username, is_admin, disabled, created_at "
                "FROM users").fetchall()
        return [dict(r) for r in rows]

    def admin_disable_user(self, principal: Principal, username: str) -> None:
        """Admins manage accounts; sessions of the user are revoked."""
        if not principal.is_admin:
            raise PermissionDenied("admin only")
        with self.store._lock:
            self.store.db.execute("UPDATE users SET disabled=1 WHERE username=?",
                                  (username,))
            self.store.db.execute(
                "UPDATE sessions SET revoked=1 WHERE user_id="
                "(SELECT user_id FROM users WHERE username=?)", (username,))
            self.store.db.commit()

    def purge_expired(self) -> int:
        """Remove expired sessions and used invitations (operational hygiene)."""
        now = time.time()
        with self.store._lock:
            self.store.db.execute("DELETE FROM sessions WHERE expires_at < ?",
                                  (now - 7 * 86400,))
            self.store.db.execute("DELETE FROM invites WHERE expires_at < ?",
                                  (now - 30 * 86400,))
            self.store.db.commit()
        return 0
