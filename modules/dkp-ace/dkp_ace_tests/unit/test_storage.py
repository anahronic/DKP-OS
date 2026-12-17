# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit-тесты хранилища (ACE-R16) и StandaloneHostServices (контракты)."""
import json
import os

import pytest

from dkp_ace.adapters.host_standalone import build_standalone_services
from dkp_ace.domain import MemoryRecord, ModelInfo, new_id
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.storage import Storage, write_atomic
from dkp_ace.storage.sqlite_store import SCHEMA_VERSION


@pytest.fixture()
def storage(tmp_path):
    store = Storage(str(tmp_path / "ace" / "ace.sqlite"))
    yield store
    store.close()


class TestStorageCore:
    def test_schema_version(self, storage):
        assert storage.schema_version() == SCHEMA_VERSION

    def test_memory_fts_stays_consistent_on_updates(self, storage):
        """Многократное обновление записи не портит FTS (баг external
        content), поиск находит актуальное содержимое."""
        record = MemoryRecord(space="user:t", content="первая версия маркер")
        storage.memory_put(record)
        record.content = "вторая версия маркер"
        storage.memory_put(record)
        record.content = "третья версия маркер"
        storage.memory_put(record)
        assert storage.verify_integrity()
        found = storage.memory_search_fts("маркер", "user:t")
        assert len(found) == 1
        assert found[0].content == "третья версия маркер"

    def test_memory_delete_syncs_fts(self, storage):
        record = storage.memory_put(MemoryRecord(
            space="user:t", content="уникальный маркер"))
        assert storage.memory_delete(record.record_id)
        assert not storage.memory_search_fts("маркер", "user:t")
        assert storage.verify_integrity()

    def test_audit_chain_and_tamper_detection(self, storage):
        storage.audit_append(actor="user", operation="op", resource="r",
                             decision="allow")
        storage.audit_append(actor="user", operation="op2", resource="r",
                             decision="deny")
        assert storage.audit_verify_chain()
        # подделка записи обнаруживается
        conn = storage.conn
        conn.execute("UPDATE audit SET actor='hacker' WHERE actor='user'")
        conn.commit()
        assert not storage.audit_verify_chain()

    def test_backup_restore_roundtrip(self, storage, tmp_path):
        storage.memory_put(MemoryRecord(space="user:t", content="факт"))
        backup_path = str(tmp_path / "backup.sqlite")
        info = storage.backup_to(backup_path)
        assert len(info["sha256"]) == 64
        storage.memory_put(MemoryRecord(space="user:t", content="после"))
        result = storage.restore_from(backup_path, info["sha256"])
        assert result["status"] == "restored"
        # восстановленное состояние — как на момент снапшота
        records = storage.memory_list("user:t")
        assert [r.content for r in records] == ["факт"]

    def test_restore_rejects_wrong_checksum(self, storage, tmp_path):
        backup_path = str(tmp_path / "backup.sqlite")
        storage.backup_to(backup_path)
        with open(backup_path, "ab") as fh:
            fh.write(b"corruption")
        with pytest.raises(Error) as err:
            storage.restore_from(backup_path, "expected-hash")
        assert err.value.code == ErrorCode.BACKUP_CORRUPT

    def test_newer_snapshot_rejected(self, storage, tmp_path):
        from dkp_ace import storage as storage_module
        backup_path = str(tmp_path / "future.sqlite")
        import sqlite3
        conn = sqlite3.connect(backup_path)
        conn.execute("CREATE TABLE schema_info(key TEXT PRIMARY KEY, "
                     "value TEXT NOT NULL)")
        conn.execute("INSERT INTO schema_info VALUES('schema_version', ?)",
                     (str(SCHEMA_VERSION + 1),))
        conn.commit()
        conn.close()
        with pytest.raises(Error) as err:
            storage.restore_from(backup_path)
        assert err.value.code == ErrorCode.BACKUP_CORRUPT

    def test_settings_roundtrip(self, storage):
        storage.setting_set("language", "he")
        assert storage.setting_get("language") == "he"

    def test_models_crud(self, storage):
        model = ModelInfo(name="test.gguf", path="/tmp/test.gguf",
                          sha256="a" * 64, size_bytes=123)
        storage.model_save(model)
        assert storage.models()[0].name == "test.gguf"
        assert storage.model_delete(model.model_id)
        assert not storage.models()


class TestStandaloneHostServices:
    """Контрактные поведения локальной реализации (ACE-R02)."""

    def test_storage_write_outside_namespace_rejected(self, storage,
                                                       tmp_path):
        import dkp_ace.ports.host_services as hs
        from dkp_ace.adapters.host_standalone import StandaloneStorage
        host_storage = StandaloneStorage(str(tmp_path), storage)
        assert host_storage.data_dir("ace").endswith("ace")
        with pytest.raises(hs.ContractError):
            host_storage.data_dir("other")
        with pytest.raises(hs.ContractError):
            host_storage.write_atomic("/etc/passwd.copy", b"x")

    def test_settings_reject_secret_keys(self, storage, tmp_path):
        from dkp_ace.adapters.host_standalone import StandaloneStorage
        host_storage = StandaloneStorage(str(tmp_path), storage)
        settings = host_storage.settings("ace")
        import dkp_ace.ports.host_services as hs
        for key in ("secret_token", "password", "api_key"):
            with pytest.raises(hs.ContractError):
                settings.set(key, "value")

    def test_identity_secrets_disabled(self, storage):
        from dkp_ace.adapters.host_standalone import StandaloneIdentity
        import dkp_ace.ports.host_services as hs
        identity = StandaloneIdentity(storage)
        assert identity.local_subject().startswith("local-")
        assert identity.secret_get("any") is None
        with pytest.raises(hs.ContractError):
            identity.secret_set("k", "v")

    def test_network_deny_by_default(self, storage):
        from dkp_ace.adapters.host_standalone import StandaloneNetwork
        network = StandaloneNetwork(storage)
        assert not network.allowed("ace", "http://127.0.0.1:1").allowed
        assert not network.allowed("ace", "https://example.com").allowed
        storage.setting_set("allow_loopback_inference", True)
        assert network.allowed("ace", "http://127.0.0.1:8080").allowed
        assert not network.allowed("ace", "https://example.com").allowed

    def test_services_sandbox_is_none(self, storage, tmp_path):
        host = build_standalone_services(storage, str(tmp_path))
        assert host.sandbox is None
        assert host.agents is None
        assert host.workspaces is None
        assert host.git is None
        assert host.ui is None
        assert host.tasks is not None

    def test_api_info_version_ranges(self):
        from dkp_ace.ports.host_services import ApiInfo
        api = ApiInfo()
        assert api.supports("commands", ">=1.0,<2")
        assert not api.supports("commands", ">=2.0")
        assert not api.supports("nonexistent", ">=1.0")


def test_write_atomic(tmp_path):
    path = str(tmp_path / "sub" / "file.json")
    write_atomic(path, b'{"ok": true}')
    assert json.loads(open(path, "rb").read())["ok"] is True
    assert not os.path.exists(path + ".tmp." + str(os.getpid()))
