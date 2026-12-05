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
                         "revoked": None, "reason": "", "os_value": "present", "pending_delete": False}]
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
    assert rep == {"missing": ["a.one"], "cleaned": ["b.two"], "unknown": []}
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


# ---------------------------------------------------------------------- QA-002-002-R1: три состояния хранилища
class FlakyBackend(MemoryBackend):
    """Хранилище ОС, которое временно недоступно: состояние значения неизвестно, удаление не выполняется."""

    def __init__(self):
        super().__init__()
        self.down = False

    def lookup(self, target):
        if self.down:
            return "unknown", None, "служба недоступна"
        return super().lookup(target)

    def delete(self, target):
        if self.down:
            raise OSError("служба недоступна")
        return super().delete(target)


def _decisions(audit, op):
    """Решение и состояние значения: неподтверждённое удаление — ``failed`` с ``os_value=unknown``."""
    return [f"{r.decision}:{r.metadata.get('os_value', '')}" for r in audit.query() if r.operation == op]


def test_qa_002_002_r1_delete_with_unknown_state_is_not_confirmed(tmp_path):
    audit = AuditService(tmp_path / "data" / "audit", fsync=False)
    s = SecretStore(tmp_path / "data" / "secrets", backend=FlakyBackend(), audit=audit)
    s.set("github.token", SECRET)
    s.backend.down = True
    with pytest.raises(ContractError) as e:
        s.delete("github.token")
    assert e.value.code == "unavailable"                                 # не «успех» и не «значения нет»
    [rec] = s.list()
    assert rec["os_value"] == "unknown" and rec["pending_delete"] is True   # метаданные сохранены
    s.backend.down = False
    assert s.get("github.token") is None                                 # выдача заблокирована до подтверждения
    assert s.backend.read(s.target("github.token")) == SECRET.encode()   # значение действительно осталось
    assert s.retry_cleanup() == [{"key": "github.token", "os_value": "deleted"}]
    assert s.list() == [] and s.backend.read(s.target("github.token")) is None
    assert "failed:unknown" in _decisions(audit, "secret.delete") and "deny:" in _decisions(audit, "secret.read")
    assert "done:deleted" in _decisions(audit, "secret.cleanup")
    assert SECRET not in json.dumps([r.to_dict() for r in audit.query()], ensure_ascii=False)  # аудит — без значения
    redaction.forget_secrets()


def test_qa_002_002_r1_revoke_with_unknown_state_blocks_and_reconciles(tmp_path):
    s = SecretStore(tmp_path / "data" / "secrets", backend=FlakyBackend())
    s.set("openai.key", SECRET)
    s.backend.down = True
    res = s.revoke("openai.key", "leaked")
    assert res["revoked_in_dkp_os"] is True and res["os_value"] == "unknown" and res["os_value_deleted"] is False
    assert res["provider_revoked"] is False
    assert s.get("openai.key") is None                                   # логический отзыв действует сразу
    rep = s.reconcile()
    assert rep == {"missing": [], "cleaned": [], "unknown": ["openai.key"]}
    assert s.list()[0]["os_value"] == "unknown"                          # не «deleted» и не «missing»
    s.backend.down = False
    assert s.reconcile() == {"missing": [], "cleaned": ["openai.key"], "unknown": []}
    assert s.list()[0]["os_value"] == "deleted" and s.backend.read(s.target("openai.key")) is None
    redaction.forget_secrets()


def test_qa_002_002_r1_unknown_state_is_not_reported_as_absent(tmp_path):
    s = SecretStore(tmp_path / "data" / "secrets", backend=FlakyBackend())
    s.set("a.one", SECRET)
    s.backend.down = True
    with pytest.raises(ContractError) as e:
        s.get("a.one")                                                   # не None: отсутствие не доказано
    assert e.value.code == "unavailable"
    assert s.reconcile() == {"missing": [], "cleaned": [], "unknown": ["a.one"]}
    assert s.list()[0]["os_value"] == "present"                          # действующая запись не тронута
    assert s.retry_cleanup() == []
    s.backend.down = False
    assert s.get("a.one") == SECRET
    redaction.forget_secrets()


def test_qa_002_002_r1_retry_cleanup_keeps_unknown_until_confirmed(tmp_path):
    s = SecretStore(tmp_path / "data" / "secrets", backend=FlakyBackend())
    s.set("b.two", SECRET)
    s.backend.down = True
    with pytest.raises(ContractError):
        s.delete("b.two")
    assert s.retry_cleanup() == [{"key": "b.two", "os_value": "unknown"}]   # всё ещё неизвестно
    assert s.list()[0]["pending_delete"] is True
    s.set("b.two", SECRET + "-new")                                      # новое значение снимает удаление
    assert s.list()[0]["pending_delete"] is False
    s.backend.down = False
    assert s.get("b.two") == SECRET + "-new"
    redaction.forget_secrets()


def test_qa_002_002_r1_windows_cred_read_error_mapping():
    from dkpreadeditor.core import platform as P
    assert P.cred_read_state(True, 0) == "present"
    assert P.cred_read_state(False, P.WIN_ERROR_NOT_FOUND) == "absent"
    for err in (5, 1312, 1004, 0):          # отказ доступа, нет сеанса входа, неверные флаги, нет кода
        assert P.cred_read_state(False, err) == "unknown"


def test_qa_002_002_r1_windows_missing_credential_is_absent():
    from dkpreadeditor.core import platform as P
    if P.os_name() != "windows":
        pytest.skip("PLATFORM: Windows Credential Manager только в Windows")
    state, value, detail = P.win_cred_lookup(f"DKP OS/test/{uuid.uuid4().hex}/missing")
    assert (state, value, detail) == ("absent", None, "")


def test_qa_002_002_r1_secret_tool_distinguishes_absent_from_unavailable():
    import subprocess
    from dkpreadeditor.core.secrets import SecretToolBackend

    class Fake(SecretToolBackend):
        def __init__(self, lookup, alive=True):
            super().__init__(exe="secret-tool")
            self.lookup_result, self.alive = lookup, alive

        def _run(self, args, value=None, timeout=15):
            if args[0] == "lookup" and args[-1] == "dkp-os-probe":
                return subprocess.CompletedProcess(args, 0 if self.alive else 1, b"1" if self.alive else b"", b"")
            if args[0] in ("store", "clear"):
                return subprocess.CompletedProcess(args, 0 if self.alive else 1, b"", b"")
            if isinstance(self.lookup_result, Exception):
                raise self.lookup_result
            rc, out, err = self.lookup_result
            return subprocess.CompletedProcess(args, rc, out, err)

    assert Fake((0, b"v", b"")).lookup("t")[:2] == ("present", b"v")
    assert Fake((1, b"", b"")).lookup("t")[:2] == ("absent", None)               # молчит, служба жива
    assert Fake((1, b"", b"")).read("t") is None
    assert Fake((1, b"", b""), alive=False).lookup("t")[0] == "unknown"          # молчит, но служба мертва
    st, _, detail = Fake((1, b"", b"Cannot autolaunch D-Bus without X11 $DISPLAY")).lookup("t")
    assert st == "unknown" and "D-Bus" in detail                                 # ошибка службы
    assert Fake(OSError("no exe")).lookup("t")[0] == "unknown"
    assert Fake(subprocess.TimeoutExpired("secret-tool", 15)).lookup("t")[0] == "unknown"

