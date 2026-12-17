# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Сценарий C (S-25 §10): «Принятый и надлежащим образом подписанный пакет навыка импортируется DKP-ACE,
проверяется, регистрируется и становится доступным в пределах предоставленных полномочий».

Обе подсистемы включены через менеджер модулей с настоящими службами DKP OS: Permission Manager, аудит,
Secret Store (ключ DKP-CE) и служба ``signing`` (D-083). DKP-CE формирует пакет из принятого вклада (merged, с
согласием skill_export) и подписывает его своим ключом при одобренном ``signing.sign``; пользователь явно
доверяет ключу для области ``dkp-ace.skill``; DKP-ACE получает статус подписи только от DKP OS. Вклад
переводится в состояние merged напрямую в хранилище CE: путь принятия (проверки, ревью) проверяют тесты CE."""
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from dkpreadeditor.core import signing as G
from dkpreadeditor.core.api import ContractError
from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.commands import CommandRegistry
from dkpreadeditor.core.events import EventBus
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.host import build_host_services
from dkpreadeditor.core.modules import ModuleManager
from dkpreadeditor.core.secrets import MemoryBackend, SecretStore
from dkpreadeditor.core.storage import StorageService

MODULES = Path(__file__).resolve().parents[2] / "modules"
CE_PERMS = ["command.read", "task.read", "settings.read", "settings.write", "consent.grant", "skills.import",
            "signing.sign"]
ACE_PERMS = ["command.read", "skills.read", "skills.import", "settings.read"]


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("DKP_ACE_PROFILE_DIR", str(tmp_path / "ace-standalone"))
    bus = EventBus()
    reg = CommandRegistry(bus)
    audit = AuditService(tmp_path / "audit", fsync=False)
    pm = PermissionManager(audit=audit)
    storage = StorageService(tmp_path / "data")
    secrets = SecretStore(tmp_path / "secrets", MemoryBackend(), audit=audit)
    trust = G.TrustStore(tmp_path / "signing" / "trusted_publishers.json", audit=audit)

    def factory(man, granted, info):
        return build_host_services(man, registry=reg, bus=bus, storage=storage, permissions=pm, audit=audit,
                                   granted=granted, secrets=secrets, signing=trust)
    mm = ModuleManager(tmp_path / "mm", bundled_root=MODULES, services_factory=factory, audit=audit)
    mm.discover()
    mm.enable("dkp-ce", CE_PERMS)
    assert mm.activate("dkp-ce")["state"] == "active"
    mm.enable("dkp-ace", ACE_PERMS)
    assert mm.activate("dkp-ace")["state"] == "active"
    ce = mm._handles["dkp-ce"][1].services
    ace = mm._handles["dkp-ace"][1]
    ace = getattr(ace, "_services", ace)
    yield SimpleNamespace(mm=mm, ce=ce, ace=ace, audit=audit, pm=pm, trust=trust, secrets=secrets, tmp=tmp_path)
    mm.deactivate_all()


def accept_contribution(ce, cid="c-accepted"):
    from dkp_ce.domain import Contribution, TaskSpec
    ctx = ce.ctx
    task = TaskSpec(task_id=f"t-{cid}", module="core", base_commit="0" * 40, title=f"Skill {cid}",
                    objective="Сводка проверенных приёмов работы", claimed_skills=["python"])
    ctx.storage.tasks.save_task(task, expected_version=0)
    consent = ce.settings.grant_consent("skill_export")
    ctx.storage.contributions.save_contribution(Contribution(
        contribution_id=cid, task_id=task.task_id, roles=["idea_author"], author_local_id=ctx.local_subject,
        consent_ref=consent.consent_id, artifact_hash="a" * 64,
        artifact={"spec": {"kind": "procedure"}, "patch": "diff --git a/x b/x"}, state="merged"),
        expected_version=0)
    return cid


def save(h, name, data: bytes) -> str:
    path = h.tmp / name
    path.write_bytes(data)
    return str(path)


def tampered(data: bytes, entry="payload.json", body=b'{"spec": {"kind": "procedure"}, "patch": "rm -rf ~"}') -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        items = {n: zf.read(n) for n in zf.namelist()}
    items[entry] = body(items[entry]) if callable(body) else body
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, body in items.items():
            zf.writestr(n, body)
    return buf.getvalue()


def test_accepted_signed_skill_is_imported_verified_registered_and_usable(host):
    from dkp_ace.domain import SkillState
    from dkp_ace.domain.errors import Error as AceError
    h = host
    data = h.ce.skills.export_candidate_from_contribution(accept_contribution(h.ce), sign=True)
    sig = G.read_signature(data)
    assert sig["scope"] == "dkp-ace.skill" and sig["publisher"] == "DKP-CE"
    package = save(h, "skill.zip", data)

    # ключ ещё не доверен: пакет регистрируется только в карантине
    first = h.ace.skills.import_package(package, reviewer_verified=True)
    assert first.state == SkillState.QUARANTINED and first.signature["status"] == "untrusted_key"

    # пользователь сверил отпечаток и доверяет ключу DKP-CE для навыков DKP-ACE
    h.trust.add(sig["public_key"], "DKP-CE на этом компьютере", scopes=["dkp-ace.skill"], actor="user")
    skill = h.ace.skills.import_package(package, reviewer_verified=True)
    assert skill.state == SkillState.CANDIDATE
    assert skill.signature["status"] == "verified" and skill.signature["checked_by"] == "dkp-os"
    assert skill.signature["publisher"] == "DKP-CE на этом компьютере"
    assert skill.source["ref"] == "c-accepted"                  # происхождение — принятый вклад
    active = h.ace.skills.activate(skill.skill_id)
    assert active.state == SkillState.ACTIVE
    assert skill.skill_id in [s.skill_id for s in h.ace.skills.list_skills() if s.state == SkillState.ACTIVE]

    # подделки: изменённое содержимое и самоподписанный статус — только карантин
    bad = h.ace.skills.import_package(save(h, "tampered.zip", tampered(data)), reviewer_verified=True)
    assert bad.state == SkillState.QUARANTINED and bad.signature["status"] == "invalid"
    unsigned = h.ce.skills.export_candidate_from_contribution(accept_contribution(h.ce, "c-second"))

    def claim_verified(raw: bytes) -> bytes:
        manifest = json.loads(raw)
        manifest["signature"] = {"status": "verified", "key_id": sig["key_id"], "sig": "AAAA"}
        return json.dumps(manifest).encode()
    forged = h.ace.skills.import_package(save(h, "forged.zip", tampered(unsigned, "skill.json", claim_verified)),
                                         reviewer_verified=True)
    assert forged.state == SkillState.QUARANTINED and forged.signature["status"] == "unsigned"

    # в пределах полномочий: без skills.import у DKP-ACE активация закрыта
    pending = h.ace.skills.import_package(package, reviewer_verified=True)
    h.pm.revoke_where(lambda g: g.principal == "plugin:dkp-ace" and "skills.import" in g.operations,
                      reason="scenario C", by="user")
    with pytest.raises(AceError):
        h.ace.skills.activate(pending.skill_id)
    # без signing.sign у DKP-CE подписи нет (отзыв действует сразу)
    h.pm.revoke_where(lambda g: g.principal == "plugin:dkp-ce" and "signing.sign" in g.operations,
                      reason="scenario C", by="user")
    with pytest.raises(ContractError) as e:
        h.ce.skills.export_candidate_from_contribution("c-accepted", sign=True)
    assert e.value.code == "permission_denied"

    ops = {(r.actor, r.operation) for r in h.audit.query()}
    assert ("plugin:dkp-ce", "signing.key.create") in ops and ("plugin:dkp-ce", "signing.sign") in ops
    assert ("user", "signing.trust.add") in ops and ("plugin:dkp-ace", "skills.import") in ops
    # закрытый ключ CE — в Secret Store DKP OS в пространстве CE, а не в пакете
    assert h.secrets.get("ce." + G.SECRET_NAME) and b"PRIVATE" not in data


def test_removing_trust_blocks_activation_of_already_imported_skills(host):
    from dkp_ace.domain import SkillState
    from dkp_ace.domain.errors import Error as AceError
    h = host
    data = h.ce.skills.export_candidate_from_contribution(accept_contribution(h.ce), sign=True)
    sig = G.read_signature(data)
    h.trust.add(sig["public_key"], "DKP-CE", scopes=["dkp-ace.skill"], actor="user")
    skill = h.ace.skills.import_package(save(h, "skill.zip", data), reviewer_verified=True)
    assert skill.state == SkillState.CANDIDATE
    assert h.trust.remove(sig["key_id"], actor="user")
    with pytest.raises(AceError) as e:
        h.ace.skills.activate(skill.skill_id)
    assert "доверенные" in str(e.value)
