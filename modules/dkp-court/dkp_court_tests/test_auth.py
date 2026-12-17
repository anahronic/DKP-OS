# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""v0.2.0 Authentication & authorization tests (ТЗ-002 §11, §12)."""
import pytest

from dkp_court.security.auth import (AuthError, PermissionDenied,
                                     AuthService, Principal,
                                     hash_password, verify_password)


@pytest.fixture
def auth(tmp_path):
    return AuthService(str(tmp_path / "users.db"))


class TestPasswords:
    def test_hash_roundtrip(self):
        h = hash_password("correct horse battery staple")
        assert verify_password("correct horse battery staple", h)
        assert not verify_password("wrong", h)

    def test_unique_salts(self):
        assert hash_password("x") != hash_password("x")

    def test_reject_bad_password(self):
        with pytest.raises(AuthError):
            hash_password("")
        with pytest.raises(AuthError):
            hash_password("x" * 2000)


class TestSessions:
    def test_register_login(self, auth):
        p = auth.register("alice", "password-123")
        assert p.username == "alice" and not p.is_admin
        token = auth.login("alice", "password-123")
        pr = auth.principal_for_token(token)
        assert pr.user_id == p.user_id

    def test_bad_credentials(self, auth):
        auth.register("alice", "password-123")
        with pytest.raises(AuthError):
            auth.login("alice", "wrong")
        with pytest.raises(AuthError):
            auth.login("nobody", "x" * 20)

    def test_logout_invalidates(self, auth):
        auth.register("alice", "password-123")
        t = auth.login("alice", "password-123")
        auth.logout(t)
        with pytest.raises(AuthError):
            auth.principal_for_token(t)

    def test_expired_session(self, auth):
        import dkp_court.security.auth as A
        auth.register("alice", "password-123")
        t = auth.login("alice", "password-123")
        # force expiry
        with auth.store._lock:
            auth.store.db.execute(
                "UPDATE sessions SET expires_at=1 WHERE token_hash=?",
                (A._token_hash(t),))
            auth.store.db.commit()
        with pytest.raises(AuthError):
            auth.principal_for_token(t)

    def test_disabled_user(self, auth):
        auth.register("alice", "password-123")
        admin = auth.register("root", "root-password-1", is_admin=True)
        pa = auth.principal_for_token(auth.login("root", "root-password-1"))
        auth.admin_disable_user(pa, "alice")
        with pytest.raises(AuthError):
            auth.login("alice", "password-123")

    def test_api_key(self, auth):
        p = auth.register("alice", "password-123")
        pa = auth.principal_for_token(auth.login("alice", "password-123"))
        key = auth.create_api_key(pa, "ci")
        pr = auth.principal_for_token(key)
        assert pr.user_id == p.user_id
        auth.revoke_api_key(key)
        with pytest.raises(AuthError):
            auth.principal_for_token(key)

    def test_username_validation(self, auth):
        with pytest.raises(AuthError):
            auth.register("ab", "password-123")       # too short
        with pytest.raises(AuthError):
            auth.register("bad name!", "password-123")  # bad chars
        auth.register("good_name-1.x", "password-123")
        with pytest.raises(AuthError):
            auth.register("good_name-1.x", "password-456")  # taken


class TestInvitations:
    def _setup(self, auth):
        auth.register("alice", "password-123")
        auth.register("bob", "password-456")
        a = auth.principal_for_token(auth.login("alice", "password-123"))
        b = auth.principal_for_token(auth.login("bob", "password-456"))
        auth.create_case_membership(a, "CASE-1", "A")
        return a, b

    def test_issue_accept(self, auth):
        a, b = self._setup(auth)
        token = auth.issue_invite(a, "CASE-1", "B")
        case_id, party = auth.accept_invite(b, token)
        assert case_id == "CASE-1" and party == "B"
        assert auth.party_for(b, "CASE-1") == "B"

    def test_single_use_replay_rejected(self, auth):
        a, b = self._setup(auth)
        token = auth.issue_invite(a, "CASE-1", "B")
        auth.accept_invite(b, token)
        with pytest.raises(AuthError):
            auth.accept_invite(b, token)   # replay

    def test_expiry(self, auth):
        a, b = self._setup(auth)
        token = auth.issue_invite(a, "CASE-1", "B", ttl=-1)
        with pytest.raises(AuthError):
            auth.accept_invite(b, token)

    def test_nonmember_cannot_invite(self, auth):
        auth.register("alice", "password-123")
        auth.register("mallory", "password-999")
        a = auth.principal_for_token(auth.login("alice", "password-123"))
        m = auth.principal_for_token(auth.login("mallory", "password-999"))
        with pytest.raises(PermissionDenied):
            auth.issue_invite(m, "CASE-X", "B")

    def test_self_accept_blocked(self, auth):
        """Red-team: the inviter cannot accept their own invitation (would
        corrupt their party-A membership)."""
        a, _b = self._setup(auth)
        token = auth.issue_invite(a, "CASE-1", "B")
        with pytest.raises(PermissionDenied):
            auth.accept_invite(a, token)
        assert auth.party_for(a, "CASE-1") == "A"  # role intact


class TestIsolation:
    def _mk(self, auth, name):
        auth.register(name, f"pw-{name}-12345")
        return auth.principal_for_token(auth.login(name, f"pw-{name}-12345"))

    def test_idor_blocked(self, auth):
        a = self._mk(auth, "alice")
        m = self._mk(auth, "mallory")
        auth.create_case_membership(a, "CASE-1", "A")
        with pytest.raises(PermissionDenied):
            auth.authorize(m, "CASE-1", "read_case")

    def test_admin_does_not_bypass_isolation(self, auth):
        a = self._mk(auth, "alice")
        auth.register("root", "root-password-1", is_admin=True)
        root = auth.principal_for_token(auth.login("root", "root-password-1"))
        auth.create_case_membership(a, "CASE-1", "A")
        with pytest.raises(PermissionDenied):
            auth.authorize(root, "CASE-1", "read_case")
        with pytest.raises(PermissionDenied):
            auth.authorize(root, "CASE-1", "submit_evidence")

    def test_party_actions(self, auth):
        a = self._mk(auth, "alice")
        auth.create_case_membership(a, "CASE-1", "A")
        assert auth.authorize(a, "CASE-1", "submit_evidence") == "A"
        with pytest.raises(PermissionDenied):
            auth.authorize(a, "CASE-1", "not_an_action")

    def test_neutral_limited(self, auth):
        n = self._mk(auth, "neutral")
        auth.create_case_membership(n, "CASE-1", "neutral")
        assert auth.authorize(n, "CASE-1", "read_case") == "neutral"
        with pytest.raises(PermissionDenied):
            auth.authorize(n, "CASE-1", "submit_evidence")


class TestAppLevelAuth:
    def test_server_requires_principal(self, tmp_path):
        from dkp_court.api.app import CourtApp
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False)
        with pytest.raises(AuthError):
            app.create_case(None, "t", "desc")   # server mode: no principal

    def test_party_param_never_trusted(self, tmp_path):
        from dkp_court.api.app import CourtApp
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False,
                       local_mode=True)
        r = app.create_case(None, "t", "desc text")
        cid = r["case_id"]
        with pytest.raises(PermissionDenied):
            app.add_evidence(None, cid, "contract", "c", party_asserted="B")
        ok = app.add_evidence(None, cid, "contract", "c",
                              content_text="contract text")
        assert ok["submitted_by"] == "A"

    def test_cross_case_access_blocked(self, tmp_path):
        from dkp_court.api.app import CourtApp
        from dkp_court.security.auth import PermissionDenied
        app = CourtApp(data_dir=str(tmp_path), build_corpus=True,
                       local_mode=True)
        r1 = app.create_case(None, "case one", "desc one text")
        # a real second user with NO membership on case one
        app.auth.register("eve", "pass-word-123")
        eve = app.principal_from_token(app.auth.login("eve", "pass-word-123"))
        with pytest.raises(PermissionDenied):
            app.run_simulation(eve, r1["case_id"], 10)
        with pytest.raises(PermissionDenied):
            app.export_report(eve, r1["case_id"])
        with pytest.raises(PermissionDenied):
            app.link_evidence(eve, r1["case_id"], "nonexistent")

    def test_mcp_requires_token(self, tmp_path):
        from dkp_court.api.app import CourtApp
        from dkp_court.ports.mcp import MCPServer
        app = CourtApp(data_dir=str(tmp_path), build_corpus=True,
                       local_mode=True)
        r = app.create_case(None, "t", "desc text")
        s = MCPServer(app)
        resp = s.handle('{"jsonrpc":"2.0","id":1,"method":"simulation.run",'
                        '"params":{"case_id":"%s"}}' % r["case_id"])
        assert "-32001" in resp  # authentication required
        assert "case_id" not in resp.split('"result"')[0]
