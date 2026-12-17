# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Контракт 4 «Permission Manager» (A8): CT-PRM-001…006; изоляция рабочих областей; границы прав."""
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

from dkpreadeditor.core.audit import AuditService
from dkpreadeditor.core.grants import PermissionManager
from dkpreadeditor.core.workspaces import WorkspaceManager


@pytest.fixture
def env(tmp_path):
    audit = AuditService(tmp_path / "audit", fsync=False)
    ws = WorkspaceManager(tmp_path / "workspaces")
    return PermissionManager(audit=audit, workspaces=ws), audit, ws


def test_ct_prm_001_default_deny(env):
    pm, audit, _ = env
    d = pm.check("agent:claude", "command.read", "command:git.status")
    assert not d.allowed
    d = pm.authorize("agent:claude", "command.read", "command:git.status")
    assert not d.allowed and audit.query()[-1].decision == "deny"


def test_grant_allows_and_is_audited(env):
    pm, audit, _ = env
    g = pm.grant("agent:*", ["command.read"], ["command:git.*"], confirm=False, note="tools:read")
    d = pm.authorize("agent:claude", "command.read", "command:git.status", correlation_id="c1")
    assert d.allowed and d.grant_id == g.grant_id and not d.needs_confirmation
    rec = audit.query(correlation_id="c1")[-1]
    assert (rec.actor, rec.operation, rec.resource, rec.decision) == ("agent:claude", "command.read",
                                                                      "command:git.status", "allow")
    assert not pm.check("agent:claude", "command.write", "command:git.commit").allowed
    assert not pm.check("agent:claude", "command.read", "command:terminal.run").allowed
    assert not pm.check("plugin:dkp-ce", "command.read", "command:git.status").allowed


def test_ct_prm_002_expired_grant_does_not_work(tmp_path):
    now = [datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)]
    pm = PermissionManager(audit=AuditService(tmp_path, fsync=False), clock=lambda: now[0])
    pm.grant("agent:claude", ["command.read"], ["command:*"], ttl_seconds=60, confirm=False)
    assert pm.check("agent:claude", "command.read", "command:x.y").allowed
    now[0] += timedelta(seconds=61)
    assert not pm.check("agent:claude", "command.read", "command:x.y").allowed
    assert pm.grants("agent:claude") == []


def test_revocation_applies_to_next_call(env):
    pm, _, _ = env
    g = pm.grant("agent:claude", ["command.read"], ["command:*"], confirm=False)
    assert pm.authorize("agent:claude", "command.read", "command:a.b").allowed
    assert pm.revoke(g.grant_id)
    assert not pm.authorize("agent:claude", "command.read", "command:a.b").allowed


def test_ct_prm_003_unavailable_audit_denies(tmp_path):
    blocker = tmp_path / "audit"
    blocker.write_text("not a directory", encoding="utf-8")
    pm = PermissionManager(audit=AuditService(blocker, fsync=False))
    pm.grant("agent:claude", ["command.read"], ["command:*"], confirm=False)
    assert pm.check("agent:claude", "command.read", "command:a.b").allowed      # грант есть
    d = pm.authorize("agent:claude", "command.read", "command:a.b")
    assert not d.allowed and "аудит" in d.reason
    assert not PermissionManager().authorize("user", "command.read", "command:a.b").allowed  # аудит не настроен


def test_ct_prm_004_subsystem_cannot_grant_itself(env):
    pm, _, _ = env
    port = pm.scoped("plugin:dkp-ce")
    assert not hasattr(port, "grant") and not hasattr(port, "revoke")
    assert not port.check("command.read", "command:git.status").allowed
    pm.grant("plugin:dkp-ce", ["command.read"], ["command:community.*"], confirm=False)
    assert port.check("command.read", "command:community.list").allowed
    assert not port.check("command.read", "command:git.status").allowed
    assert [g.principal for g in port.grants()] == ["plugin:dkp-ce"]


def test_ct_prm_005_dangerous_needs_confirmation_even_with_grant(env):
    pm, _, _ = env
    pm.grant("agent:claude", ["command.dangerous", "command.read"], ["command:*"], confirm=False)
    assert not pm.check("agent:claude", "command.read", "command:a.b").needs_confirmation
    d = pm.check("agent:claude", "command.dangerous", "command:debug.evaluate")
    assert d.allowed and d.needs_confirmation
    assert not pm.authorize("agent:claude", "command.dangerous", "command:debug.evaluate").allowed
    assert not pm.authorize("agent:claude", "command.dangerous", "command:debug.evaluate",
                            confirm=lambda text: False).allowed
    asked = []
    d = pm.authorize("agent:claude", "command.dangerous", "command:debug.evaluate",
                     confirm=lambda text: asked.append(text) or True)
    assert d.allowed and asked and "debug.evaluate" in asked[0]


def _link_dir(link, target):
    """Символическая ссылка на каталог; на Windows без прав — точка соединения (junction)."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return "symlink"
    except OSError:
        if sys.platform != "win32":
            raise
    r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if r.returncode != 0:
        pytest.skip("PLATFORM: ни символическая ссылка, ни точка соединения не создаются")
    return "junction"


def test_ct_prm_006_resource_outside_workspace_is_rejected(env, tmp_path):
    pm, _, wsm = env
    a = wsm.create_scratch("agent:claude")
    b = wsm.create_scratch("agent:codex")
    pm.grant("agent:claude", ["fs.read", "fs.write"], [f"fs:{a.id}/**", f"fs:{a.id}/*"], confirm=False)
    assert pm.authorize("agent:claude", "fs.write", f"fs:{a.id}/src/x.py").allowed
    for res in (f"fs:{a.id}/../{b.id}/x", f"fs:{b.id}/x", f"fs:{a.id}//etc/passwd", "fs:unknown/x"):
        assert not pm.authorize("agent:claude", "fs.write", res).allowed, res
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key.txt").write_text("k", encoding="utf-8")
    _link_dir(os.path.join(a.root, "escape"), str(secret))
    d = pm.authorize("agent:claude", "fs.read", f"fs:{a.id}/escape/key.txt")
    assert not d.allowed and "предел" in d.reason


def test_workspace_isolation_between_agents(env):
    """Агенту выдана только своя область: доступ к чужой отклоняется, свой — разрешён."""
    pm, _, wsm = env
    mine, other = wsm.create_scratch("agent:claude"), wsm.create_scratch("agent:codex")
    pm.grant("agent:claude", ["fs.write"], [f"fs:{mine.id}/**"], confirm=False)
    pm.grant("agent:codex", ["fs.write"], [f"fs:{other.id}/**"], confirm=False)
    assert pm.check("agent:claude", "fs.write", f"fs:{mine.id}/a/b.txt").allowed
    assert not pm.check("agent:claude", "fs.write", f"fs:{other.id}/a/b.txt").allowed
    assert not pm.check("agent:codex", "fs.write", f"fs:{mine.id}/a/b.txt").allowed


# ---------------------------------------------------------------------- QA-002-001: изменения во время подтверждения
def test_qa_002_001_revoked_during_confirmation_is_denied(env):
    pm, audit, _ = env
    g = pm.grant("agent:claude", ["command.write"], ["command:*"], confirm=True)

    def confirm(_text):
        pm.revoke(g.grant_id)            # пока пользователь думал, право отозвано
        return True
    d = pm.authorize("agent:claude", "command.write", "command:git.commit", confirm=confirm)
    assert not d.allowed and "отозвано" in d.reason
    assert audit.query(operation="command.write")[-1].decision == "deny"


def test_qa_002_001_expired_during_confirmation_is_denied(tmp_path):
    now = [datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)]
    pm = PermissionManager(audit=AuditService(tmp_path, fsync=False), clock=lambda: now[0])
    pm.grant("agent:claude", ["command.write"], ["command:*"], ttl_seconds=30, confirm=True)

    def confirm(_text):
        now[0] += timedelta(seconds=31)  # срок истёк, пока ждали ответа
        return True
    assert not pm.authorize("agent:claude", "command.write", "command:a.b", confirm=confirm).allowed


def test_qa_002_001_confirmation_with_still_valid_grant_is_allowed(env):
    pm, _, _ = env
    pm.grant("agent:claude", ["command.write"], ["command:*"], confirm=True)
    d = pm.authorize("agent:claude", "command.write", "command:a.b", confirm=lambda _t: True)
    assert d.allowed and d.needs_confirmation
