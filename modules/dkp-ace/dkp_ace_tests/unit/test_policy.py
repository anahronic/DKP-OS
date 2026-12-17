# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit-тесты нормативного шлюза (ACE-R12): default deny, гранты, срок,
бюджет, fail-closed аудит, запрещённые операции."""
from datetime import datetime, timedelta, timezone

import pytest

from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.policy import NullAuditSink
from dkp_ace.policy.gateway import (DEFAULT_POLICY_PATH, PolicyAuditSink,
                                    PolicyGate)


class ListAudit(PolicyAuditSink):
    def __init__(self):
        self.records = []

    def write(self, actor, operation, resource, decision,
              policy_version="", correlation_id="") -> None:
        self.records.append((actor, operation, decision))


class FailingAudit(PolicyAuditSink):
    def write(self, *args, **kwargs) -> None:
        raise RuntimeError("audit is down")


@pytest.fixture()
def gate():
    return PolicyGate.from_file(DEFAULT_POLICY_PATH, ListAudit())


class TestDefaultDeny:
    def test_unknown_operation_denied(self, gate):
        assert not gate.check("user", "unknown.op", "*").allowed

    def test_denied_operations_always_forbidden(self, gate):
        # включая пользователя: модель не может расширить полномочий
        for operation in ("policy.modify", "self.optimize", "human.manage",
                         "participation.optimize", "release.sign"):
            assert not gate.check("user", operation, "*").allowed

    def test_wildcards_rejected(self, gate):
        assert not gate.check("*", "memory.read", "*").allowed
        assert not gate.check("user", "*", "*").allowed

    def test_user_local_operations_allowed(self, gate):
        for operation in ("memory.read", "memory.write", "inference.generate",
                          "sleep.start", "lab.run", "skills.import"):
            assert gate.check("user", operation, "*").allowed, operation

    def test_principals_with_suffix_covered(self, gate):
        assert gate.check("user:llm_enabled", "inference.generate",
                          "net:host:127.0.0.1").allowed

    def test_resource_matching(self, gate):
        assert gate.check("service:ace-api", "jobs.submit", "job:explain"
                          ).allowed
        assert not gate.check("service:ace-api", "jobs.submit",
                              "something-else").allowed


class TestExpiryAndBudget:
    def test_expired_grant(self):
        policy = {"rules": [{
            "grant_id": "g1", "principal": "user",
            "operations": ["op.a"], "resources": ["*"],
            "expires_at": (datetime.now(timezone.utc) -
                           timedelta(hours=1)).isoformat()}]}
        gate = PolicyGate(policy, ListAudit())
        assert not gate.check("user", "op.a", "*").allowed

    def test_valid_expiry(self):
        policy = {"rules": [{
            "grant_id": "g1", "principal": "user",
            "operations": ["op.a"], "resources": ["*"],
            "expires_at": (datetime.now(timezone.utc) +
                           timedelta(hours=1)).isoformat()}]}
        gate = PolicyGate(policy, ListAudit())
        assert gate.check("user", "op.a", "*").allowed

    def test_budget_exhaustion(self, gate):
        gate.set_budget("user-local-base", "memory.read", 2)
        assert gate.check("user", "memory.read", "*").allowed
        assert gate.check("user", "memory.read", "*").allowed
        third = gate.check("user", "memory.read", "*")
        assert not third.allowed
        assert "Бюджет" in third.reason


class TestFailClosed:
    def test_authorize_writes_audit(self):
        audit = ListAudit()
        gate = PolicyGate.from_file(DEFAULT_POLICY_PATH, audit)
        gate.authorize("user", "memory.read", "*")
        assert audit.records and audit.records[-1][2] == "allow"

    def test_authorize_failure_raises_domain_error(self, gate):
        with pytest.raises(Error) as err:
            gate.authorize("user", "policy.modify", "*")
        assert err.value.code == ErrorCode.POLICY_DENIED

    def test_failing_audit_denies_allowed_operation(self):
        # DKP OS (ACE-S01): отказ аудита — исключение. Прежде authorize() возвращал решение «запрещено»,
        # а службы ACE его не проверяли — действие выполнялось без записи в журнал (fail-open)
        gate = PolicyGate.from_file(DEFAULT_POLICY_PATH, FailingAudit())
        with pytest.raises(Error) as err:
            gate.authorize("user", "memory.read", "*")
        assert err.value.code == ErrorCode.POLICY_DENIED and "fail-closed" in str(err.value)

    def test_null_audit_sink_fails_closed(self):
        gate = PolicyGate.from_file(DEFAULT_POLICY_PATH, NullAuditSink())
        with pytest.raises(Error):
            gate.authorize("user", "memory.read", "*")

    def test_service_action_is_not_performed_when_audit_fails(self, profile):
        """ACE-S01 на уровне служб: при отказе аудита запись в память не выполняется."""
        from dkp_ace.application import Services, build_context
        svc = Services(build_context(str(profile)))
        space = svc.ctx.user_space
        before = len(svc.memory.list_records(space))
        svc.ctx.gate.audit = FailingAudit()
        with pytest.raises(Error):
            svc.memory.observe(space, "должно не записаться")
        svc.ctx.gate.audit = ListAudit()
        assert len(svc.memory.list_records(space)) == before
