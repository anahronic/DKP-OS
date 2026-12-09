# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Служба ``signing`` 1.0 (D-083): подпись пакетов и доверенные издатели.

CT-SIG-001 статус, который пакет объявляет сам, ничего не значит; CT-SIG-002 подпись доверенного ключа для своей
области — ``verified``; CT-SIG-003 любое изменение содержимого, состава, области или имени издателя — ``invalid``;
CT-SIG-004 неизвестный ключ или ключ другой области — ``untrusted_key``; CT-SIG-005 список доверия ведёт только
пользователь, изменения в аудите, повреждённый список — никому не доверять; CT-SIG-006 порт модуля: проверка без
прав, подпись — только при ``signing.sign`` (отзыв действует сразу), ключ — в Secret Store модуля."""
import base64
import io
import json
import zipfile

import pytest

from dkpreadeditor.core import signing as G
from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services

SCOPE = "dkp-ace.skill"


def package(entries=None) -> bytes:
    entries = entries or {"skill.json": json.dumps({"name": "demo", "signature": {"status": "verified"}}),
                          "payload.json": "{}"}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in entries.items():
            zf.writestr(name, body)
    return buf.getvalue()


def entries_of(data: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


@pytest.fixture
def trust(tmp_path):
    audit = AuditService(tmp_path / "audit", fsync=False)
    return G.TrustStore(tmp_path / "signing" / "trusted.json", audit=audit)


@pytest.fixture
def key():
    raw = G.generate_private_key()
    return raw, base64.b64encode(G.public_key_of(raw)).decode()


def test_self_declared_status_means_nothing(trust):
    """CT-SIG-001: манифест «verified» без подписи — unsigned; поддельная запись подписи — не verified."""
    assert G.verify_bytes(package(), trust, SCOPE).status == "unsigned"
    forged = package({"skill.json": "{}", "signature.json": json.dumps({"status": "verified"})})
    assert G.verify_bytes(forged, trust, SCOPE).status == "invalid"


def test_trusted_key_verifies_for_its_scope(trust, key):
    """CT-SIG-002."""
    raw, pub = key
    trust.add(pub, "Издатель навыков", scopes=[SCOPE])
    signed = G.sign_bytes(package(), raw, "заявленное имя", SCOPE)
    check = G.verify_bytes(signed, trust, SCOPE)
    assert check.status == "verified" and check.verified
    assert check.publisher == "Издатель навыков"          # имя — из списка пользователя, а не из пакета
    assert check.key_id == G.key_id_of(G.public_key_of(raw)) and len(check.package_sha256) == 64
    # повторная подпись заменяет прежнюю запись, а не добавляет вторую
    again = G.sign_bytes(signed, raw, "заявленное имя", SCOPE)
    assert list(entries_of(again)).count(G.SIGNATURE_ENTRY) == 1
    assert G.verify_bytes(again, trust, SCOPE).status == "verified"


@pytest.mark.parametrize("change", ["edit", "add", "remove", "rename", "scope", "publisher", "key_id"])
def test_any_change_invalidates(trust, key, change):
    """CT-SIG-003."""
    raw, pub = key
    trust.add(pub, "P", scopes=["*"])
    items = entries_of(G.sign_bytes(package(), raw, "P", SCOPE))
    sig = json.loads(items[G.SIGNATURE_ENTRY])
    if change == "edit":
        items["payload.json"] = b'{"x": 1}'
    elif change == "add":
        items["tests.json"] = b"[]"
    elif change == "remove":
        del items["payload.json"]
    elif change == "rename":
        items["README.md"] = items.pop("payload.json")
    elif change == "scope":
        sig["scope"] = "dkp-ce.candidate"
    elif change == "publisher":
        sig["publisher"] = "Другой"
    elif change == "key_id":
        sig["key_id"] = "0" * 16
    items[G.SIGNATURE_ENTRY] = json.dumps(sig).encode()
    check = G.verify_bytes(package(items), trust, "dkp-ce.candidate" if change == "scope" else SCOPE)
    expected = "untrusted_key" if change == "key_id" else "invalid"
    assert check.status == expected, check


def test_unknown_or_other_scope_key_is_untrusted(trust, key):
    """CT-SIG-004: подпись неизвестного ключа ничего не доказывает; доверие ограничено областью."""
    raw, pub = key
    signed = G.sign_bytes(package(), raw, "P", SCOPE)
    assert G.verify_bytes(signed, trust, SCOPE).status == "untrusted_key"
    trust.add(pub, "P", scopes=["dkp-ce.candidate"])
    check = G.verify_bytes(signed, trust, SCOPE)
    assert check.status == "untrusted_key" and "области" in check.reason
    # подпись для другой области не переносится
    assert G.verify_bytes(signed, trust, "dkp-ce.candidate").status == "invalid"


def test_archive_problems_are_invalid_not_errors(trust):
    for bad in (b"not a zip", package({"../evil": "x", "skill.json": "{}"}), package({"C:/evil": "x"}),
                package({"/abs": "x"})):
        assert G.verify_bytes(bad, trust, SCOPE).status == "invalid"
    with pytest.raises(ContractError):
        G.verify_bytes(package(), trust, "no-scope")


def test_trust_store_is_users_audited_and_fails_closed(trust, key, tmp_path):
    """CT-SIG-005."""
    raw, pub = key
    entry = trust.add(pub, "Издатель", scopes=[SCOPE])
    kid = entry["key_id"]
    assert trust.allows(kid, SCOPE) and not trust.allows(kid, "dkp-ce.candidate")
    assert trust.list()[0]["fingerprint"] == entry["fingerprint"]
    ops = [r.operation for r in trust.audit.query()]
    assert "signing.trust.add" in ops
    signed = G.sign_bytes(package(), raw, "P", SCOPE)
    assert G.verify_bytes(signed, trust, SCOPE).status == "verified"
    assert trust.remove(kid) and not trust.remove(kid)
    assert "signing.trust.remove" in [r.operation for r in trust.audit.query()]
    assert G.verify_bytes(signed, trust, SCOPE).status == "untrusted_key"
    # повреждённый список: никому не доверять, изменения — отказ (не перезаписать молча)
    trust.add(pub, "Издатель", scopes=[SCOPE])
    trust.path.write_text("{broken", encoding="utf-8")
    assert G.verify_bytes(signed, trust, SCOPE).status == "untrusted_key"
    with pytest.raises(ContractError) as e:
        trust.add(pub, "Издатель")
    assert e.value.code == "failed"
    # подменённый ключ под чужим идентификатором не принимается
    other = base64.b64encode(G.public_key_of(G.generate_private_key())).decode()
    doc = {"version": 1, "keys": [{"key_id": kid, "public_key": other, "publisher": "x", "scopes": ["*"]}]}
    trust.path.write_text(json.dumps(doc), encoding="utf-8")
    assert G.verify_bytes(signed, trust, SCOPE).status == "untrusted_key"
    with pytest.raises(ContractError):
        trust.add("not-base64!", "x")


def _manifest(perms=(), optional=None):
    return {"id": "signer-mod", "name": "S", "version": "1.0", "license": "AGPL-3.0-or-later",
            "requires": {"python": ">=3.12", "dkp_api": {"commands": ">=1.0,<2", "permissions": ">=1.0,<2"}},
            "optional": optional if optional is not None else {"signing": ">=1.0,<2"},
            "namespaces": {"commands": "signer", "data": "signer"}, "permissions": list(perms),
            "entry": "x:y"}


def test_module_port_verifies_and_signs_only_with_grant(trust, key, tmp_path):
    """CT-SIG-006."""
    from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
    audit = trust.audit
    pm = PermissionManager(audit=audit)
    secrets = SecretStore(tmp_path / "secrets", MemoryBackend(), audit=audit)
    kw = dict(permissions=pm, audit=audit, secrets=secrets, signing=trust)
    # служба не объявлена в манифесте — порта нет
    assert build_host_services(_manifest(optional={}), **kw).services.signing is None
    # объявлена, право не одобрено: проверять можно, подписывать нельзя
    h = build_host_services(_manifest(perms=["signing.sign"]), **kw)
    port = h.services.require("signing", "1.0")
    assert port.verify_package(package(), SCOPE)["status"] == "unsigned"
    with pytest.raises(ContractError) as e:
        port.sign_bytes(package(), SCOPE)
    assert e.value.code == "permission_denied"
    h.deactivate()
    # одобрено: ключ модуля создаётся в Secret Store в пространстве модуля, подписанный пакет проверяется
    h = build_host_services(_manifest(perms=["signing.sign"]), granted=["signing.sign"], **kw)
    port = h.services.signing
    pub = port.signing_key(SCOPE)
    assert secrets.get("signer." + G.SECRET_NAME) and "public_key" in pub
    signed = port.sign_bytes(package(), SCOPE, "Модуль S")
    assert port.verify_package(signed, SCOPE)["status"] == "untrusted_key"
    trust.add(pub["public_key"], "Модуль S", scopes=[SCOPE])
    assert port.verify_package(signed, SCOPE)["status"] == "verified" and port.trusted(pub["key_id"], SCOPE)
    assert G.key_id_of(G.public_key_of(port._private_key())) == pub["key_id"]     # ключ не меняется
    ops = [r.operation for r in audit.query()]
    assert "signing.key.create" in ops and "signing.sign" in ops
    # отзыв права действует со следующего вызова; после отключения порт недоступен
    pm.revoke_where(lambda g: g.principal == "plugin:signer-mod", reason="test", by="user")
    with pytest.raises(ContractError) as e:
        port.sign_bytes(package(), SCOPE)
    assert e.value.code == "permission_denied"
    h.deactivate()
    with pytest.raises(ContractError) as e:
        port.verify_package(signed, SCOPE)
    assert e.value.code == "unavailable"
