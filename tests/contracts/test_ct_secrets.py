# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Хранилище секретов (2I, S-23 §3; контракт 11 «Identity Service», секреты): CT-IDN-001…003; хранение,
получение, удаление, отзыв, ротация, изоляция поставщиков и профилей, исключение из журналов и файлов,
поведение при недоступном системном хранилище, настоящее хранилище ОС."""
import json
import os
import uuid
from pathlib import Path

import pytest

from dkpreadeditor.core import redaction
from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.secrets import Backend, MemoryBackend, SecretStore, detect_backend

SECRET = "sk-test-" + "7f3a9c2e5d"     # не похоже на настоящий ключ поставщика


def files_contain(root: Path, needle: str) -> list[str]:
    hits = []
    for p in Path(root).rglob("*"):
        if p.is_file():
            try:
                if needle.encode("utf-8") in p.read_bytes():
                    hits.append(str(p))
            except OSError:
                pass
    return hits


@pytest.fixture
def store(tmp_path):
    audit = AuditService(tmp_path / "data" / "audit", fsync=False)
    s = SecretStore(tmp_path / "data" / "secrets", backend=MemoryBackend(), audit=audit)
    yield s, audit
    redaction.forget_secrets()


def test_store_get_delete_and_metadata_without_values(store, tmp_path):
    s, _ = store
    rec = s.set("github.token", SECRET)
    assert rec["version"] == 1 and s.get("github.token") == SECRET
    assert s.list() == [{"key": "github.token", "version": 1, "created": rec["created"], "updated": rec["updated"],
                         "revoked": None, "reason": "", "os_value": "present"}]
    assert files_contain(tmp_path, SECRET) == []                   # CT-IDN-001: значения нет в файлах профиля
    assert SECRET not in (tmp_path / "data" / "secrets" / "index.json").read_text(encoding="utf-8")
    res = s.delete("github.token")
    assert res == {"key": "github.token", "os_value": "deleted", "metadata_removed": True}
    assert s.get("github.token") is None and s.list() == []


def test_revoke_and_rotate(store):
    s, _ = store
    s.set("openai.key", SECRET)
    assert s.revoke("openai.key", "leaked")
    assert s.get("openai.key") is None and s.list()[0]["revoked"] and s.list()[0]["reason"] == "leaked"
    assert s.backend.read(s.target("openai.key")) is None           # значение удалено из хранилища ОС
    rec = s.rotate("openai.key", SECRET + "-v2")
    assert rec["version"] == 2 and rec["revoked"] is None and s.get("openai.key") == SECRET + "-v2"


def test_provider_and_profile_isolation(store, tmp_path):
    """CT-IDN-003: пространство одного поставщика не видит другое; профили контуров разделены."""
    s, _ = store
    s.set("github.token", SECRET)
    ce = s.scoped("ce")
    assert ce.get("token") is None and ce.get("github.token") is None   # «ce.github.token», не «github.token»
    ce.set("hub", "ce-secret-value")
    assert s.get("ce.hub") == "ce-secret-value" and [x["key"] for x in ce.list()] == ["ce.hub"]
    other_profile = SecretStore(tmp_path / "dev" / "data" / "secrets", backend=s.backend)
    assert other_profile.target("github.token") != s.target("github.token")
    assert other_profile.get("github.token") is None
    with pytest.raises(ContractError):
        s.scoped("Bad NS")
    for bad in ("token", "Github.token", "a.", ".x", "a.b c"):
        with pytest.raises(ContractError):
            s.set(bad, SECRET)


def test_audit_has_no_values_and_read_is_fail_closed(store, tmp_path):
    s, audit = store
    s.set("github.token", SECRET)
    s.get("github.token")
    s.revoke("github.token")
    s.get("github.token")
    ops = [(r.operation, r.decision) for r in audit.query(operation="secret.")]
    assert ops == [("secret.write", "done"), ("secret.read", "allow"), ("secret.revoke", "done"),
                   ("secret.read", "deny")]
    assert files_contain(tmp_path, SECRET) == []
    blocker = tmp_path / "blocked"
    blocker.write_text("x", encoding="utf-8")
    s2 = SecretStore(tmp_path / "data2" / "secrets", backend=s.backend, audit=AuditService(blocker, fsync=False))
    s2.backend.write(s2.target("github.token"), SECRET.encode())
    with pytest.raises(ContractError) as e:
        s2.get("github.token")          # без записи в аудит секрет не выдаётся
    assert e.value.code == "unavailable"


def test_values_are_scrubbed_from_logs_and_agent_results(store, tmp_path):
    s, _ = store
    s.set("github.token", SECRET)
    assert redaction.redact({"out": f"token={SECRET} ok"}) == {"out": "token=*** ok"}
    assert SECRET not in json.dumps(redaction.minimal({"note": f"use {SECRET}"}))
    from dkpreadeditor.agents.journal import AgentJournal
    j = AgentJournal(tmp_path / "journal")
    j.write("tool_call", text=f"agent printed {SECRET}")
    assert files_contain(tmp_path / "journal", SECRET) == []


def test_unavailable_os_store_refuses_and_writes_nothing(tmp_path):
    s = SecretStore(tmp_path / "data" / "secrets", backend=Backend())
    assert not s.available
    for call in (lambda: s.set("github.token", SECRET), lambda: s.get("github.token"),
                 lambda: s.revoke("github.token"), lambda: s.rotate("github.token", SECRET)):
        with pytest.raises(ContractError) as e:
            call()
        assert e.value.code == "unavailable"
    assert files_contain(tmp_path, SECRET) == [] and not (tmp_path / "data" / "secrets" / "index.json").exists()


def test_host_services_identity_port_requires_declared_and_approved_secret_access(store, tmp_path):
    from dkpreadeditor.core.host import build_host_services
    s, _ = store
    m = {"id": "dkp-ce", "name": "CE", "version": "0.2.0", "license": "AGPL-3.0-or-later",
         "requires": {"dkp_api": {"commands": ">=1.0,<2"}}, "optional": {"identity": ">=1.0,<2"},
         "entry": "dkp_ce.host:activate", "namespaces": {"commands": "community", "data": "ce"},
         "permissions": ["secret.read"], "isolation": "out-of-process", "default_enabled": False}
    assert build_host_services(m, secrets=s).services.identity is None               # не одобрено
    h = build_host_services(m, secrets=s, granted=["secret.read"])
    port = h.services.identity
    port.set("hub", "hub-token-value")
    assert s.get("ce.hub") == "hub-token-value" and port.get("hub") == "hub-token-value"
    h.deactivate()
    with pytest.raises(ContractError):
        port.get("hub")


def test_real_os_backend(tmp_path):
    """Настоящее системное хранилище (Windows Credential Manager, Secret Service, Keychain)."""
    backend = detect_backend()
    if not backend.available():
        if os.environ.get("DKP_REQUIRE_SECRET_BACKEND") == "1":
            pytest.fail("системное хранилище секретов недоступно, а проверка обязательна")
        pytest.skip("PLATFORM: системное хранилище учётных данных недоступно (проверяется отдельным шагом CI)")
    s = SecretStore(tmp_path / f"p-{uuid.uuid4().hex[:8]}" / "data" / "secrets", backend=backend)
    key = "dkptest.token"
    try:
        s.set(key, SECRET)
        assert s.get(key) == SECRET and backend.read(s.target(key)) == SECRET.encode()
        s.rotate(key, SECRET + "-2")
        assert s.get(key) == SECRET + "-2"
        s.revoke(key)
        assert s.get(key) is None and backend.read(s.target(key)) is None
        s.set(key, SECRET)
        assert files_contain(tmp_path, SECRET) == []
    finally:
        s.delete(key)
        redaction.forget_secrets()
    assert backend.read(s.target(key)) is None


# ---------------------------------------------------------------------- QA-002-002: отказ хранилища, повтор, согласованность
class StuckBackend(MemoryBackend):
    """Хранилище ОС, которое «соглашается» удалить, но значение остаётся (или отказывает)."""

    def __init__(self):
        super().__init__()
        self.broken = True

    def delete(self, target):
        if self.broken:
            return True            # ложный успех: значение не удалено
        return super().delete(target)


def test_qa_002_002_delete_failure_is_reported_and_metadata_kept(tmp_path):
    s = SecretStore(tmp_path / "data" / "secrets", backend=StuckBackend())
    s.set("github.token", SECRET)
    with pytest.raises(ContractError) as e:
        s.delete("github.token")
    assert e.value.code == "failed"
    assert [x["os_value"] for x in s.list()] == ["delete_failed"]      # запись не потеряна
    s.backend.broken = False
    assert s.retry_cleanup() == [{"key": "github.token", "os_value": "deleted"}]
    assert s.list() == [] and s.backend.read(s.target("github.token")) is None
    redaction.forget_secrets()


def test_qa_002_002_revoke_separates_logical_os_and_provider(tmp_path):
    s = SecretStore(tmp_path / "data" / "secrets", backend=StuckBackend())
    s.set("openai.key", SECRET)
    res = s.revoke("openai.key", "rotated at provider")
    assert res["revoked_in_dkp_os"] is True and res["os_value_deleted"] is False and res["provider_revoked"] is False
    assert "поставщик" in res["note"]
    assert s.get("openai.key") is None                                   # логический отзыв действует
    assert s.list()[0]["os_value"] == "delete_failed"
    s.backend.broken = False
    assert s.retry_cleanup()[0]["os_value"] == "deleted"
    assert s.list()[0]["revoked"] and s.list()[0]["os_value"] == "deleted"
    redaction.forget_secrets()


def test_qa_002_002_repeated_delete_is_idempotent(store):
    s, _ = store
    s.set("github.token", SECRET)
    assert s.delete("github.token")["os_value"] == "deleted"
    assert s.delete("github.token")["os_value"] == "absent"              # повтор: значения уже нет — не ошибка


def test_qa_002_002_reconcile_restores_metadata_consistency(store):
    s, _ = store
    s.set("a.one", SECRET)
    s.set("b.two", SECRET + "x")
    s.revoke("b.two")
    s.backend.data.pop(s.target("a.one"))                               # значение удалено вне DKP OS
    s.backend.write(s.target("b.two"), b"left behind")                  # значение отозванного вернулось
    rep = s.reconcile()
    assert rep == {"missing": ["a.one"], "cleaned": ["b.two"]}
    states = {x["key"]: x["os_value"] for x in s.list()}
    assert states == {"a.one": "missing", "b.two": "deleted"}
    assert s.backend.read(s.target("b.two")) is None


def test_qa_002_002_macos_keychain_is_not_used(monkeypatch):
    """macOS: ``security`` получает значение аргументом — бэкенд не выбирается автоматически."""
    import dkpreadeditor.core.secrets as sec
    monkeypatch.setattr(sec.sys, "platform", "darwin")
    monkeypatch.setattr(sec.P, "os_name", lambda plat=None: "macos")
    monkeypatch.setattr(sec.shutil, "which", lambda name: "/usr/bin/" + name)
    b = sec.detect_backend()
    assert not isinstance(b, sec.MacKeychainBackend) and not b.available()
