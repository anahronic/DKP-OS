# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты Policy Gate (ТЗ §9): default deny, fail-closed, аудит, версии, expiry."""
import json
import os

import pytest

from dkp_ce.domain import Error, DomainErrorCode
from dkp_ce.policy.gate import Actor, PolicyGate

POLICY = {
    "policy_id": "test-policy",
    "version": "t-1",
    "rules": [
        {"grant_id": "g-local", "actors": ["local_user"],
         "operations": ["task.read", "task.create", "contribution.*"],
         "resources": ["task:*", "contribution:*"]},
        {"grant_id": "g-expired", "actors": ["local_user"],
         "operations": ["skill.import"], "resources": ["skill:*"],
         "expires_at": "2000-01-01T00:00:00Z"},
        {"grant_id": "g-reviewer", "actors": ["hub_user:reviewer"],
         "operations": ["hub.review.decide"], "resources": ["contribution:*"]},
    ],
    "denied_operations": [
        {"operation": "custom.deny", "reason": "test"}],
}


class ListAudit:
    def __init__(self):
        self.events = []

    def append(self, event):
        self.events.append(event)


@pytest.fixture()
def gate():
    return PolicyGate(json.loads(json.dumps(POLICY)), audit=ListAudit())


class TestDefaultDeny:
    def test_no_grant_denied(self):
        gate = PolicyGate({"policy_id": "p", "version": "v", "rules": []})
        assert not gate.check(Actor.local_user(), "task.create", "task:x").allowed

    def test_unknown_actor_denied(self):
        assert not PolicyGate(POLICY).check(Actor.service("stranger"),
                                            "task.read", "task:x").allowed

    def test_forbidden_operations_always_denied(self):
        for op in ("policy.modify", "policy.bypass", "release.sign",
                   "review.self_approve", "tracking.inject", "custom.deny"):
            assert not PolicyGate(POLICY).check(Actor.local_user(), op, "*").allowed


class TestPositive:
    def test_exact_grant(self):
        gate = PolicyGate(POLICY)
        assert gate.check(Actor.local_user(), "task.read", "task:x").allowed

    def test_wildcard_operation(self):
        assert PolicyGate(POLICY).check(Actor.local_user(),
                                        "contribution.create", "contribution:y").allowed

    def test_reviewer_role(self):
        assert PolicyGate(POLICY).check(Actor.hub_user("bob", ["reviewer"]),
                                        "hub.review.decide", "contribution:z").allowed

    def test_all_roles_of_hub_user_count(self):
        """CE-F10: права ролей объединяются; порядок ролей не важен."""
        policy = json.loads(json.dumps(POLICY))
        policy["rules"].append({"grant_id": "g-moderator", "actors": ["hub_user:moderator"],
                                "operations": ["hub.report.resolve"], "resources": ["report:*"]})
        gate = PolicyGate(policy, audit=ListAudit())
        for roles in (["reviewer", "moderator"], ["moderator", "reviewer"]):
            actor = Actor.hub_user("carol", roles)
            assert gate.check(actor, "hub.review.decide", "contribution:z").allowed
            assert gate.check(actor, "hub.report.resolve", "report:r").allowed
            assert not gate.check(actor, "task.create", "task:x").allowed
            assert actor.id == "hub_user:moderator+reviewer"
        gate.authorize(Actor.hub_user("carol", ["reviewer", "moderator"]),
                       "hub.report.resolve", "report:r")
        assert gate.audit.events[-1].actor == "hub_user:moderator+reviewer"
        # одна роль — прежний идентификатор; без ролей — обычный пользователь
        assert Actor.hub_user("bob", ["reviewer"]).id == "hub_user:reviewer"
        assert Actor.hub_user("dan", []).principals == ("hub_user:user",)

    def test_expires_ok_when_future(self):
        policy = {"policy_id": "p", "version": "v", "rules": [
            {"grant_id": "g", "actors": ["local_user"], "operations": ["x.y"],
             "resources": ["*"], "expires_at": "2100-01-01T00:00:00Z"}]}
        assert PolicyGate(policy).check(Actor.local_user(), "x.y", "*").allowed


class TestFailClosed:
    def test_broken_audit_denies_allowed_operation(self):
        class BrokenAudit:
            def append(self, event):
                raise RuntimeError("недоступен")
        gate = PolicyGate(POLICY, audit=BrokenAudit())
        with pytest.raises(Error) as err:
            gate.authorize(Actor.local_user(), "task.read", "task:x")
        assert err.value.code == DomainErrorCode.AUDIT_UNAVAILABLE

    def test_no_audit_configured_denies(self):
        gate = PolicyGate(POLICY, audit=None)
        with pytest.raises(Error):
            gate.authorize(Actor.local_user(), "task.read", "task:x")

    def test_corrupted_document_raises(self):
        with pytest.raises(Error) as err:
            PolicyGate({"policy_id": "p", "version": "v"})
        assert err.value.code == DomainErrorCode.POLICY_UNAVAILABLE
        with pytest.raises(Error):
            PolicyGate("not-a-dict")
        with pytest.raises(Error):
            PolicyGate({"policy_id": "p", "version": "v", "rules": [
                {"grant_id": "g", "actors": ["a"], "operations": ["o"],
                 "resources": ["r"], "expires_at": 123}]})


class TestAudit:
    def test_every_decision_audited(self):
        audit = ListAudit()
        gate = PolicyGate(POLICY, audit=audit)
        gate.authorize(Actor.local_user(), "task.read", "task:x")
        with pytest.raises(Error):
            gate.authorize(Actor.local_user(), "skill.import", "skill:s")
        assert len(audit.events) == 2
        assert audit.events[0].decision == "allow"
        assert audit.events[1].decision == "deny"
        assert audit.events[0].policy_version == "t-1"

    def test_check_is_advisory_and_not_audited(self):
        audit = ListAudit()
        gate = PolicyGate(POLICY, audit=audit)
        assert gate.check(Actor.local_user(), "task.read", "task:x").allowed
        assert not gate.check(Actor.local_user(), "skill.import", "skill:s").allowed
        assert audit.events == []  # рекомендательный запрос не пишет аудит

    def test_policy_version_and_hash_pinned(self):
        gate = PolicyGate(POLICY)
        assert gate.version == "t-1"
        assert len(gate.policy_sha256) == 64

    def test_reload_changes_version(self):
        gate = PolicyGate(POLICY)
        updated = json.loads(json.dumps(POLICY))
        updated["version"] = "t-2"
        gate.reload(updated)
        assert gate.version == "t-2"


class TestExpiry:
    def test_expired_grant_denied(self):
        assert not PolicyGate(POLICY).check(Actor.local_user(),
                                           "skill.import", "skill:s").allowed


class TestDefaultPolicyFile:
    def test_default_policy_loads_and_local_user_allowed(self):
        import dkp_ce.policy
        policy_dir = os.path.dirname(dkp_ce.policy.__file__ or ".")
        doc_path = os.path.join(policy_dir, "policy_default.json")
        gate = PolicyGate.from_file(doc_path)
        assert gate.check(Actor.local_user(), "task.create", "task:*").allowed
        assert gate.check(Actor.local_user(), "hub.read", "hub:*").allowed is False
        assert gate.check(Actor.local_user(network_enabled=True),
                          "hub.read", "hub:*").allowed
        assert gate.check(Actor.local_user(), "policy.modify", "*").allowed is False
