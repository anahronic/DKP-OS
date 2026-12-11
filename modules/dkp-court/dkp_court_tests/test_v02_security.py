# SPDX-FileCopyrightText: 2026 DKP Court project contributors
# SPDX-License-Identifier: MIT
"""v0.2.0 security tests: encryption by default, case store, key rotation,
secrets-exclusion from diagnostics (ТЗ-002 §13, §12)."""
import json
import os

import pytest

from dkp_court.api.app import CourtApp
from dkp_court.case.case_builder import Case, Party
from dkp_court.privacy.casestore import KeyRing, SecureCaseStore


def make_case(cid="C1", secret="my confidential case data"):
    c = Case(case_id=cid, title=cid, user_description=secret)
    c.add_party(Party("A", "P"))
    c.add_party(Party("B", "D"))
    c.add_statement(secret, "A")
    return c


class TestEncryptionByDefault:
    def test_payloads_encrypted_at_rest(self, tmp_path):
        """The case payload must NOT be readable in the database file."""
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        secret = "עדות סודית של הצד"
        store.save_case(make_case("C1", secret), "U1")
        raw = open(str(tmp_path / "cases.db"), "rb").read()
        assert secret.encode("utf-8") not in raw

    def test_roundtrip(self, tmp_path):
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        store.save_case(make_case("C1", "hello"), "U1")
        loaded = store.load_case("C1")
        assert loaded is not None
        assert "hello" in loaded.user_description

    def test_missing_key_with_saved_cases_is_refused_not_replaced(self, tmp_path):
        """DKP OS (S-28 §5): the key file is missing (data restored on another computer) while encrypted
        cases exist: no new key is created over them, so the loss is not hidden."""
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        store.save_case(make_case("C1", "kept"), "U1")
        store.db.close()
        os.remove(tmp_path / ".master_key")
        with pytest.raises(RuntimeError, match="no new key"):
            SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        assert not (tmp_path / ".master_key").exists()
        fresh = tmp_path / "fresh"
        fresh.mkdir()
        SecureCaseStore(str(fresh / "cases.db"), str(fresh))      # без дел новый ключ создаётся
        assert (fresh / ".master_key").exists()

    def test_evidence_file_encrypted(self, tmp_path):
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        blob = "contract contents secret text"
        store.save_evidence_file("C1", "E1", "contract.txt",
                                 blob.encode("utf-8"))
        raw = open(str(tmp_path / "cases.db"), "rb").read()
        assert b"contract contents secret text" not in raw
        data = store.load_evidence_file("C1", "E1")
        assert data.decode("utf-8") == blob

    def test_case_isolation_at_storage_level(self, tmp_path):
        """Different cases derive different keys: a blob cannot be
        decrypted as another case (AEAD binding)."""
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        store.save_case(make_case("C1", "x"), "U1")
        # grab C1's blob and try to decrypt as C2
        row = store.db.execute(
            "SELECT payload FROM cases WHERE case_id='C1'").fetchone()
        with pytest.raises(Exception):
            store.vault.decrypt("C2", row["payload"])


class TestKeyManagement:
    @pytest.mark.skipif(os.name == "nt", reason="PLATFORM: POSIX file mode 0600 does not apply on Windows; in DKP OS the master key lives in the secret store")
    def test_keyfile_0600(self, tmp_path):
        KeyRing(str(tmp_path))
        mode = os.stat(os.path.join(str(tmp_path), ".master_key")).st_mode \
            & 0o777
        assert mode == 0o600

    def test_env_master_key_priority(self, tmp_path, monkeypatch):
        monkeypatch.setenv("DKP_COURT_MASTER_KEY", "env-secret-key")
        kr = KeyRing(str(tmp_path))
        assert not os.path.exists(os.path.join(str(tmp_path), ".master_key"))

    def test_rotation_reencrypts(self, tmp_path):
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        store.save_case(make_case("C1", "secret one"), "U1")
        store.save_evidence_file("C1", "E1", "f", b"bytes one")
        report = store.rotate_master_key()
        assert report["cases_reencrypted"] == 1
        assert report["files_reencrypted"] == 1
        loaded = store.load_case("C1")
        assert "secret one" in loaded.user_description
        assert store.load_evidence_file("C1", "E1") == b"bytes one"

    def test_old_key_dropped_after_rotation(self, tmp_path):
        store = SecureCaseStore(str(tmp_path / "cases.db"), str(tmp_path))
        store.save_case(make_case("C1", "x"), "U1")
        store.rotate_master_key()
        assert len(store.keyring.keys) == 1


class TestNoSecretsInDiagnostics:
    def test_report_contains_no_session_material(self, tmp_path):
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False,
                       local_mode=True)
        r = app.create_case(None, "case one", "confidential description Xy7")
        token = app.auth.login("local-research",
                               "local-research-mode")
        report = json.dumps(app.export_report(None, r["case_id"]),
                            default=str)
        assert token not in report
        assert "password" not in report.lower()

    def test_fts_index_has_no_case_material(self, tmp_path):
        """The corpus FTS index contains only public legal corpus
        documents — case materials never enter it (§13)."""
        app = CourtApp(data_dir=str(tmp_path), build_corpus=True,
                       local_mode=True)
        marker = "ZxQ-unique-case-string"
        app.create_case(None, "t",
                        f"עבדתי ולא שילמו לי 6000 שקלים {marker}")
        hits = app.store.db.execute(
            "SELECT COUNT(*) FROM docs_fts WHERE docs_fts MATCH ?",
            (f'"{marker}"',)).fetchone()[0]
        assert hits == 0

    def test_journal_has_no_payloads(self, tmp_path):
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False,
                       local_mode=True)
        r = app.create_case(None, "t", "desc secret")
        app.export_report(None, r["case_id"])
        with open(os.path.join(str(tmp_path), "access_log.jsonl"),
                  encoding="utf-8") as f:
            log = f.read()
        assert "desc secret" not in log


class TestCaseStorageIntegration:
    def test_app_persists_and_reloads(self, tmp_path):
        app = CourtApp(data_dir=str(tmp_path), build_corpus=False,
                       local_mode=True)
        r = app.create_case(None, "persisted", "desc")
        cid = r["case_id"]
        app2 = CourtApp(data_dir=str(tmp_path), build_corpus=False,
                        local_mode=True)
        case = app2.get_case(cid)
        assert case is not None and case.title == "persisted"
        # membership persisted too (local principal initialised lazily)
        principal = app2._actor(None)
        assert app2.auth.party_for(principal, cid) == "A"
